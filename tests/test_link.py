"""Link-level behaviour learned from the vendor DLL and the first real-hardware log."""
import time

from dsptuner import protocol as P
from dsptuner.device import DspDevice
from dsptuner.simulator import SimulatedDsp
from dsptuner.transport import Link, TrafficLog


def wait(cond, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_handshake_like_real_jbl_unit():
    # Real DSP 4086: echoes CONNECT, sends MCU_VERSION [02 8f], links after the PC's LINK_COMPLETE.
    sim = SimulatedDsp()
    log = TrafficLog()
    dev = DspDevice(Link(sim, traffic=log))
    assert dev.connect()
    sent = [f.cmd for f in sim.received]
    assert sent[:3] == [P.Cmd.CONNECT, P.Cmd.LINK_COMPLETE, P.Cmd.REQUEST_PARAMETERS]
    assert sim.received[1].data == bytes([0, 1])
    assert dev.link.mcu_type == 2 and dev.link.mcu_version == 0x8F
    assert any("DSP 4086" in line for line in log.lines)
    assert wait(lambda: dev.params_complete)
    dev.close()


def test_handshake_with_older_firmware():
    sim = SimulatedDsp(legacy_link=True)
    dev = DspDevice(Link(sim))
    assert dev.connect()
    assert P.Cmd.LINK_COMPLETE not in [f.cmd for f in sim.received]
    dev.close()


def test_status_chatter_is_logged_once_and_not_unknown():
    sim = SimulatedDsp()
    log = TrafficLog()
    dev = DspDevice(Link(sim, traffic=log))
    assert dev.connect() and wait(lambda: dev.params_complete)
    status = [l for l in log.lines if "MCU_STATUS" in l and " RX " in l]
    assert len(status) == 1          # streamed on every reply, logged once
    assert dev.link.heartbeats > 3
    assert not [f for f in dev.unknown_frames if f.cmd == P.Cmd.MCU_STATUS]
    dev.close()


def test_no_writes_before_settings_download_finishes():
    sim = SimulatedDsp()
    log = TrafficLog()
    dev = DspDevice(Link(sim, traffic=log))
    dev.set_level(1, -3.0)        # not connected / not downloaded yet
    assert not dev.save_slot(1)
    time.sleep(0.1)
    assert not [f for f in sim.received if f.cmd in (P.Cmd.CH1_LEVEL, P.Cmd.SAVE_PRESET)]
    assert any("held back" in l for l in log.lines)
    dev.close()


def test_writes_wait_for_echo_and_resend_once():
    sim = SimulatedDsp(echo_sets=False)
    log = TrafficLog()
    dev = DspDevice(Link(sim, traffic=log))
    assert dev.connect() and wait(lambda: dev.params_complete)
    job = dev.link.submit(P.ch_level_frame(2, -1.0), ack_timeout=0.1)
    assert not job.wait(2)
    sent = [f for f in sim.received if f.cmd == P.ch_level_cmd(2)]
    assert len(sent) == 2                       # vendor re-sends once
    assert any("no echo" in l for l in log.lines)
    sim.echo_sets = True
    assert dev.link.submit(P.ch_level_frame(2, -2.0)).wait(2)
    dev.close()


def test_slider_drags_coalesce():
    sim = SimulatedDsp()
    dev = DspDevice(Link(sim))
    assert dev.connect() and wait(lambda: dev.params_complete)
    sim.received.clear()
    for v in range(20):
        dev.set_level(3, -float(v))
    assert wait(lambda: dev.link.idle())
    sent = [f for f in sim.received if f.cmd == P.ch_level_cmd(3)]
    assert 1 <= len(sent) < 20 and sent[-1].data[1] == P.level_db_to_raw(-19.0)
    assert dev.state.channels[2].level_db == -19.0
    dev.close()


def test_dsp_that_never_answers_link_complete_still_gets_read():
    sim = SimulatedDsp()
    sim.answer_link = False
    log = TrafficLog()
    dev = DspDevice(Link(sim, traffic=log))
    assert dev.connect()
    assert any("trying a settings request anyway" in l for l in log.lines)
    assert wait(lambda: dev.params_complete, 5)
    dev.close()


def test_a_lost_settings_page_is_asked_for_again():
    sim = SimulatedDsp()
    handle, lost = sim._handle, []

    def drop_one(f):
        if f.cmd == P.Cmd.REQUEST_PARAMETERS and f.data[1] == 2 and not lost:
            lost.append(f)
            return
        handle(f)
    sim._handle = drop_one
    dev = DspDevice(Link(sim))
    dev.PAGE_TIMEOUT_S = 0.1
    assert dev.connect()
    assert wait(lambda: bool(lost)) and not dev.params_complete
    assert wait(lambda: dev.check_download() or dev.params_complete)
    dev.close()


def test_a_dead_download_gives_up_and_says_so():
    sim = SimulatedDsp()
    handle = sim._handle
    sim._handle = lambda f: None if f.cmd == P.Cmd.REQUEST_PARAMETERS and f.data[1] == 2 else handle(f)
    dev = DspDevice(Link(sim))
    dev.PAGE_TIMEOUT_S = 0.05
    assert dev.connect()
    assert wait(lambda: dev.check_download() or dev.download_failed)
    assert not dev.params_complete
    dev.close()
