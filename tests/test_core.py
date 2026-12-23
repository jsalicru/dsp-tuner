import json
import time

import numpy as np
import pytest

from dsptuner import protocol as P
from dsptuner.autoeq import TargetCurve, fit_eq, to_device_layout
from dsptuner.autotune import AutoTuner, polarity_chains
from dsptuner.device import DEFAULT_NAMES, DspDevice, DspState, name_after_move
from dsptuner.dspmath import db, log_freqs, peaking
from dsptuner.measure import exp_sweep, impulse_response, ir_to_measurement, MicCalibration
from dsptuner.simulator import SimulatedDsp, VirtualCar
from dsptuner.transport import Link


def test_frame_layout_matches_vendor_dll():
    # SetMainVolume(-10 dB) -> raw (60-10)*2 = 100 -> A5 5A 05 00 00 | 00 64 | chk
    raw = P.single(P.Cmd.MAIN_VOLUME, P.level_db_to_raw(-10))
    assert raw == bytes([0xA5, 0x5A, 0x05, 0x00, 0x00, 0x00, 0x64, 0x64])
    assert P.connect_frame() == bytes([0xA5, 0x5A, 0x05, 0x00, 0x28, 0x00, 0x01, 0x29])
    f = P.phase_frame(3, True)
    assert f[4] == 0x19 and f[5:8] == bytes([0x04, 0x00, 0x01])


def test_parser_handles_noise_split_and_bad_checksum():
    good = P.build_frame(P.Cmd.CH_DELAY, [1, 2, 3], header=P.RX_HEADER)
    bad = bytearray(good); bad[-1] ^= 0xFF
    stream = b"\x00\xff" + bytes(bad) + good[:4]
    p = P.FrameParser()
    assert p.feed(stream) == []
    frames = p.feed(good[4:] + good)
    assert [f.cmd for f in frames] == [P.Cmd.CH_DELAY, P.Cmd.CH_DELAY]
    assert frames[0].data == bytes([1, 2, 3]) and frames[0].from_dsp
    assert p.bad_checksums == 1


def test_sub_level_uses_the_main_volume_scale():
    sim, dev = make_device()
    assert dev.connect() and dev.wait_ready(2)
    dev.set_sub_level(-6)
    time.sleep(0.3)
    assert dev.state.sub_level_db == -6
    assert sim.state.sub_level_db == -6
    frames = [f for f in sim.received if f.cmd == P.Cmd.SUB_LEVEL]
    assert frames and frames[-1].data[1] == P.level_db_to_raw(-6)
    dev.close()


def test_amp_status_reading():
    assert P.amp_reading(bytes([144, 0, 36])) == (14.4, 36)
    assert P.amp_reading(bytes([120, 1, 246])) == (12.0, -10)
    assert P.amp_reading(b"") is None


def test_eq_band_for_a_pair_is_one_frame():
    sim, dev = make_device()
    assert dev.connect() and dev.wait_ready(2)
    dev.set_eq_band_on([1, 2], 3, 100, -2.5, 2.0)
    time.sleep(0.3)
    for ch in (0, 1):
        b = sim.state.channels[ch].eq[2]
        assert b.freq == 100 and b.gain_db == pytest.approx(-2.5) and b.q == pytest.approx(2.0)
        assert dev.state.channels[ch].eq[2].gain_db == pytest.approx(-2.5)
    frames = [f for f in sim.received if f.cmd == P.Cmd.OUT_EQ_A and len(f.data) >= 2 and f.data[1] == 3]
    assert len(frames) == 1 and frames[0].data[0] == P.ch_mask(1, 2)
    dev.close()


def test_crossover_for_a_pair_is_one_frame():
    sim, dev = make_device()
    assert dev.connect() and dev.wait_ready(2)
    dev.set_highpass_on([3, 4], 300, 24)
    dev.set_lowpass_on([3, 4], 2500, 12)
    time.sleep(0.3)
    for ch in (2, 3):
        c = sim.state.channels[ch]
        assert (c.hp_freq, c.hp_slope, c.lp_freq, c.lp_slope) == (300, 24, 2500, 12)
        assert (dev.state.channels[ch].hp_freq, dev.state.channels[ch].lp_freq) == (300, 2500)
    mask = P.ch_mask(3, 4)
    hp = [f for f in sim.received if f.cmd == P.Cmd.HIGHPASS_FREQ]
    hps = [f for f in sim.received if f.cmd == P.Cmd.HIGHPASS_SLOPE]
    lp = [f for f in sim.received if f.cmd == P.Cmd.LOWPASS_FREQ]
    lps = [f for f in sim.received if f.cmd == P.Cmd.LOWPASS_SLOPE]
    assert len(hp) == 1 and hp[0].data[0] == mask and ((hp[0].data[1] << 8) | hp[0].data[2]) == 300
    assert len(hps) == 1 and hps[0].data[0] == mask and hps[0].data[2] == P.slope_to_index(24)
    assert len(lp) == 1 and lp[0].data[0] == mask and ((lp[0].data[1] << 8) | lp[0].data[2]) == 2500
    assert len(lps) == 1 and lps[0].data[0] == mask and lps[0].data[2] == P.slope_to_index(12)
    dev.close()


def test_eq_band_encoding_round_trip():
    raw = P.eq_band_frame(P.ch_mask(2), 25, 6300, -4.3, 2.5)
    (f,) = P.iter_frames(raw)
    assert f.cmd == P.Cmd.OUT_EQ_B and f.data[1] == 4
    st = DspState()
    assert st.apply_frame(f)
    b = st.channels[1].eq[24]
    assert (b.freq, b.gain_db, b.q) == (6300, -4.3, 2.5)


def make_device():
    sim = SimulatedDsp()
    dev = DspDevice(Link(sim))
    dev.PACE_S = 0
    return sim, dev


def test_handshake_and_state_sync():
    sim, dev = make_device()
    sim.state.channels[4].delay_raw = 321
    sim.state.channels[0].inverted = True
    assert dev.connect()
    deadline = time.time() + 2
    while time.time() < deadline and dev.state.channels[4].delay_raw != 321:
        time.sleep(0.02)
    assert dev.state.channels[4].delay_raw == 321 and dev.state.channels[0].inverted
    dev.set_lowpass(7, 70, 24)
    time.sleep(0.1)
    assert sim.state.channels[6].lp_freq == 70 and sim.state.channels[6].lp_slope == 24
    dev.close()


def test_autoeq_hits_target():
    f = log_freqs()
    room = db(peaking(f, 120, 8, 4) * peaking(f, 900, -6, 2) * peaking(f, 4000, 5, 3))
    res = fit_eq(f, room, TargetCurve("Flat", 0, 90, 0))
    assert res.rms_after_db < res.rms_before_db / 3
    layout = to_device_layout(res.bands)
    assert len(layout) == 31
    assert all(b.freq <= 2000 for b in layout[:21]) and all(b.freq > 2000 for b in layout[21:])
    assert all(P.EQ_GAIN_MIN_DB <= b.gain_db <= P.EQ_GAIN_MAX_DB for b in layout)


def test_sweep_measurement_recovers_delay_and_response():
    fs = 48000
    sweep, inv = exp_sweep(fs, 1.5)
    delay = 0.00437
    ir = np.zeros(4096); ir[int(delay * fs)] = 1.0; ir[int(delay * fs) + 300] = 0.3   # direct + reflection
    rec = np.convolve(sweep, ir)
    m = ir_to_measurement(impulse_response(rec, inv, len(sweep)), fs)
    assert abs(m.arrival_s - delay) < 1 / fs
    mid = (m.freqs > 200) & (m.freqs < 8000)
    assert np.std(m.mag_db[mid]) < 3.0   # flat-ish apart from the comb from the reflection


def test_mic_calibration_parser(tmp_path):
    p = tmp_path / "cal.txt"
    p.write_text('"Sens Factor =-1.23dB, SERNO: 7000000"\n10 -3.0\n1000 0.0\n20000 2.0\n')
    cal = MicCalibration.load(str(p))
    assert cal.sensitivity_db == pytest.approx(-1.23)
    assert cal.correction_db(np.array([1000.0]))[0] == pytest.approx(0.0)


def test_full_autotune_on_virtual_car():
    sim, dev = make_device()
    assert dev.connect()
    car = VirtualCar()
    tuner = AutoTuner(dev, lambda ch: car.measure(dev.state, ch))
    before_state = sim.state.to_json()
    res = tuner.run()
    time.sleep(0.3)
    assert sim.state.to_json() == before_state, "measuring must leave the DSP as it was"
    sel = (res.freqs > 30) & (res.freqs < 12000)
    before = np.std((res.before_db - res.target_db)[sel])
    after = np.std((res.after_db - res.target_db)[sel])
    assert after < before * 0.5
    # nearest driver gets the most delay, farthest gets none
    delays = {r.ch: r.delay_ms for r in res.reports}
    assert delays[5] == max(delays.values()) and min(delays.values()) == 0
    tuner.apply(res)
    time.sleep(0.3)
    assert [c.delay_raw for c in sim.state.channels] == [c.delay_raw for c in res.state.channels]
    # tweeters were never measured without a high-pass
    assert all(c.hp_freq >= 2000 for c in tuner.measured_state.channels if c.role == "tweeter")
    dev.close()


def test_reference_timing_cancels_changing_latency():
    from dsptuner.measure import measurement_from_pair
    fs = 48000
    sweep, inv = exp_sweep(fs, 1.0)
    gap = int(1.0 * fs)
    rel = []
    for latency in (0.013, 0.087):            # wireless lag differs between recordings
        out = []
        for d in (0.0042, 0.0071):            # reference speaker, speaker under test
            ir = np.zeros(int(0.2 * fs)); ir[int((latency + d) * fs)] = 1.0
            y = np.convolve(sweep, ir)
            out.append(np.pad(y, (0, len(sweep) + gap - len(y))))
        rec = np.concatenate([out[0], out[1]])
        rel.append(measurement_from_pair(rec, sweep, inv, gap, fs).arrival_s)
    assert rel[0] == pytest.approx(0.0071 - 0.0042, abs=1.5 / fs)
    assert rel[1] == pytest.approx(rel[0], abs=1.5 / fs)


def test_autotune_with_reference_channel_calls_switch():
    sim, dev = make_device()
    assert dev.connect()
    car = VirtualCar()
    switched = []

    def measure(ch, switch=None):
        assert switch is not None
        switch(); switched.append(ch)
        assert not dev.state.channels[ch - 1].muted
        assert all(c.muted for i, c in enumerate(dev.state.channels, start=1) if i != ch)
        return car.measure(dev.state, ch)

    tuner = AutoTuner(dev, measure)
    tuner.reference_ch = 5
    tuner.run()
    assert switched == list(range(1, 9))
    dev.close()


def test_late_echo_does_not_undo_newer_change():
    sim, dev = make_device()
    assert dev.connect()
    time.sleep(0.2)
    stale = next(P.iter_frames(P.ch_level_frame(2, -3.0)))
    dev.set_level(2, -3.0)
    dev.set_level(2, -9.0)
    time.sleep(0.2)                       # both echoes from the simulator have arrived
    dev._on_frame(stale)                  # a late duplicate of the older value
    dev.set_level(2, -9.0)
    dev._on_frame(stale)                  # stale echo arriving before the newest one
    assert dev.state.channels[1].level_db == -9.0
    dev.close()


def test_polarity_chains_keep_front_and_rear_apart():
    state = DspState()
    state.channels[3].location = "rear-door-l"   # CH4, was front door right
    state.channels[3].role = "midrange"
    chains = polarity_chains(state.channels, list(range(1, 9)))
    front_l = next(c for c in chains if 5 in c and 1 in c)
    rear_l = next(c for c in chains if 4 in c)
    assert 4 not in front_l
    assert 1 not in rear_l and 5 not in rear_l
    assert 6 not in front_l
    # both trunk subs are checked against the front left and the rear left
    assert {7, 8} <= set(front_l)
    assert {7, 8} <= set(rear_l)


def test_a_typed_name_stays_when_the_speaker_moves():
    assert name_after_move("Morel in the kick", "dash-l", "trunk-c", []) == "Morel in the kick"
    assert name_after_move("Dash L", "dash-l", "rear-deck-c", []) == "Rear deck C"
    assert name_after_move("Front door L 2", "front-door-l", "trunk-l", ["Trunk L"]) == "Trunk L 2"
    assert name_after_move("Dash L", "dash-l", "dash-l", []) == "Dash L"


def test_tune_file_omits_channel_names_and_roles():
    current = DspState()
    current.channels[0].name = "Kick L"
    current.channels[0].role = "woofer"
    current.channels[0].location = "front-door-l"
    current.channels[0].level_db = -2.0

    tune = DspState()
    tune.channels[0].name = "Door left"
    tune.channels[0].role = "midrange"
    tune.channels[0].location = "front-door-l"
    tune.channels[0].level_db = -4.5
    text = tune.to_tune_json()
    raw = json.loads(text)
    assert "name" not in raw["channels"][0]
    assert "role" not in raw["channels"][0]
    assert "location" not in raw["channels"][0]
    assert raw["channels"][0]["level_db"] == -4.5

    # A full state dump still round-trips the layout. Tune files do not.
    roundtrip = DspState.from_json(tune.to_json())
    assert roundtrip.channels[0].name == "Door left"
    assert roundtrip.channels[0].location == "front-door-l"

    loaded = DspState.from_json(text)
    assert loaded.channels[0].name == DEFAULT_NAMES[0]
    assert loaded.channels[0].level_db == -4.5
    loaded.keep_layout_of(current)
    assert loaded.channels[0].name == "Kick L"
    assert loaded.channels[0].role == "woofer"
    assert loaded.channels[0].location == "front-door-l"
    assert loaded.channels[0].level_db == -4.5

    # An older tune file that still carries names must not win over the car.
    old = json.loads(tune.to_json())
    loaded = DspState.from_json(json.dumps(old))
    loaded.keep_layout_of(current)
    assert loaded.channels[0].name == "Kick L"
    assert loaded.channels[0].role == "woofer"
    assert loaded.channels[0].location == "front-door-l"
    assert loaded.channels[0].level_db == -4.5


def test_autotune_waits_for_the_dsp_before_every_sweep():
    """Setters only queue commands, so check what the DSP itself has when a sweep starts."""
    sim, dev = make_device()
    assert dev.connect() and dev.wait_ready(2)
    write = sim.write

    def slow_write(data):          # a real unit takes tens of ms per command
        time.sleep(0.004)
        write(data)
    sim.write = slow_write
    car = VirtualCar()
    seen = []

    def measure(ch):
        c = sim.state.channels[ch - 1]
        seen.append((ch, c.role, c.hp_freq, [i for i, x in enumerate(sim.state.channels, 1) if not x.muted]))
        return car.measure(dev.state, ch)

    AutoTuner(dev, measure).run()
    assert [s[3] for s in seen] == [[ch] for ch in range(1, 9)]
    assert all(hp >= 2000 for _ch, role, hp, _m in seen if role == "tweeter")
    dev.close()


def test_autotune_plays_nothing_when_the_dsp_does_not_confirm():
    sim, dev = make_device()
    assert dev.connect() and dev.wait_ready(2)
    sim.echo_sets = False
    submit = dev.link.submit
    dev.link.submit = lambda raw, ack_timeout=None, key=None: submit(raw, 0.005, key)
    played = []
    with pytest.raises(RuntimeError, match="did not confirm"):
        AutoTuner(dev, played.append).run()
    assert played == []
    dev.close()


def test_autotune_plays_nothing_before_the_settings_are_read():
    sim, dev = make_device()          # never connected, so writes are held back
    dev.wait_ready = lambda timeout=0: False
    played = []
    with pytest.raises(RuntimeError, match="not finished loading"):
        AutoTuner(dev, played.append).run()
    assert played == []
    dev.close()


def test_phone_mic_range_limits_the_eq():
    from dsptuner.autoeq import FitOptions
    sim, dev = make_device()
    assert dev.connect() and dev.wait_ready(2)
    car = VirtualCar()
    tuner = AutoTuner(dev, lambda ch: car.measure(dev.state, ch), fit_opts=FitOptions(fmin=45.0, fmax=12000.0))
    res = tuner.run()
    used = [b.freq for c in res.state.channels for b in c.eq if b.gain_db]
    assert used and min(used) >= 45 and max(used) <= 12000
    dev.close()


def test_loading_a_tune_keeps_the_units_band_types():
    live, tune = DspState(), DspState()
    for b in live.channels[0].eq:
        b.eq_type, b.shelf_q = 1, 7
    tune.channels[0].eq[0].gain_db = -3.0
    tune.keep_band_types_of(live)
    b = tune.channels[0].eq[0]
    assert (b.eq_type, b.shelf_q, b.gain_db) == (1, 7, -3.0)


def test_version_is_the_same_everywhere():
    import pathlib
    import re
    import dsptuner
    text = (pathlib.Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "(.+)"', text, re.M).group(1) == dsptuner.__version__
