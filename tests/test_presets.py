"""On-device preset slots, checked against the vendor DLL's byte layout."""
import time

from dsptuner import protocol as P
from dsptuner.device import DspDevice
from dsptuner.simulator import SimulatedDsp
from dsptuner.transport import Link


def wait(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def make():
    sim = SimulatedDsp()
    dev = DspDevice(Link(sim))
    dev.PACE_S = 0
    return sim, dev


def test_slot_frames_match_vendor_dll():
    # SetManagerPreset(0, 3): A5 5A 05 00 06 00 03 09
    assert P.recall_preset_frame(3) == bytes([0xA5, 0x5A, 0x05, 0x00, 0x06, 0x00, 0x03, 0x09])
    assert P.save_preset_frame(8)[4:7] == bytes([0x07, 0x00, 0x08])
    assert P.delete_preset_frame(1)[4:7] == bytes([0x08, 0x00, 0x01])
    assert P.request_parameters_frame(3)[4:7] == bytes([0x24, 0x00, 0x03])
    # SetSceneName: slot byte, then the name, no padding
    (f,) = P.iter_frames(P.preset_name_frame(2, "Daily drive!"))
    assert f.cmd == P.Cmd.SCENE_NAME and f.data == b"\x02Daily driv"
    assert P.parse_preset_name(f.data) == (2, "Daily driv")


def test_slot_map_bits_match_vendor_app():
    # MainWindow.SetSceneStatusToMcu: slots 1-8 -> bits 8-15, slots 9-10 -> bits 0-1
    m = P.slot_map_with(0, 1, True)
    assert m == 0x0100
    m = P.slot_map_with(m, 8, True)
    assert m == 0x8100
    m = P.slot_map_with(m, 9, True)
    assert m == 0x8101
    assert P.slot_map_frame(m)[5:7] == bytes([0x81, 0x01])
    assert [n for n in range(1, 11) if P.slot_used(m, n)] == [1, 8, 9]
    assert P.slot_map_with(m, 8, False) == 0x0101


def test_connect_reads_all_pages_and_slot_list():
    sim, dev = make()
    sim.slot_map = P.slot_map_with(P.slot_map_with(0, 2, True), 5, True)
    sim.slot_names = {2: "Daily", 5: "Show"}
    assert dev.connect()
    assert wait(lambda: dev.params_complete)
    pages = [f.data[1] for f in sim.received if f.cmd == P.Cmd.REQUEST_PARAMETERS]
    assert pages == [1, 1, 2, 2, 3, 3, 4, 4]
    slots = dev.slots()
    assert len(slots) == 8
    assert [s.slot for s in slots if s.used] == [2, 5]
    assert slots[1].label == "Daily" and slots[0].label == "Slot 1"
    dev.close()


def test_save_recall_delete_round_trip():
    sim, dev = make()
    assert dev.connect() and wait(lambda: dev.params_complete)
    dev.set_level(3, -6.0)
    assert wait(lambda: sim.state.channels[2].level_db == -6.0)
    assert dev.save_slot(4, "Bass")
    assert wait(lambda: P.slot_used(sim.slot_map, 4))
    assert sim.slot_names[4] == "Bass" and sim.slots[4].channels[2].level_db == -6.0
    assert [s.slot for s in dev.slots() if s.used] == [4]

    dev.set_level(3, 0.0)
    assert wait(lambda: sim.state.channels[2].level_db == 0.0)
    # recall right after a local change: the slot's value must still win
    assert dev.recall_slot(4)
    assert wait(lambda: dev.state.channels[2].level_db == -6.0)
    assert dev.active_slot == 4 and dev.slots()[3].active

    assert dev.delete_slot(4)
    assert wait(lambda: not P.slot_used(sim.slot_map, 4))
    assert 4 not in sim.slots and not dev.slots()[3].used
    dev.close()


def test_unconfirmed_save_reports_failure():
    sim, dev = make()
    sim.ack_presets = False
    assert dev.connect()
    assert not dev.save_slot(1, timeout=0.3)
    assert not P.slot_used(dev.slot_map, 1)
    dev.close()


class SlowDownloadDsp(SimulatedDsp):
    """Answers each settings-page request late, like a busy MCU."""

    def _handle(self, f):
        if f.cmd == P.Cmd.REQUEST_PARAMETERS and self.linked:
            import threading
            t = threading.Timer(0.4, lambda: SimulatedDsp._handle(self, f))
            t.daemon = True
            t.start()
            return
        super()._handle(f)


def test_autotune_waits_for_settings_download():

    from dsptuner.autotune import AutoTuner
    from dsptuner.simulator import VirtualCar
    sim = SlowDownloadDsp()
    sim.state.channels[2].delay_raw = 77      # differs from the app's defaults
    dev = DspDevice(Link(sim))
    dev.PACE_S = 0
    assert dev.connect()
    car = VirtualCar()
    before_state = sim.state.to_json()
    AutoTuner(dev, lambda ch: car.measure(dev.state, ch)).run()
    time.sleep(0.3)
    assert sim.state.to_json() == before_state, "auto-tune must restore what the DSP really had"
    dev.close()
