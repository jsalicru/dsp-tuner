"""A fake DSP and a virtual car, so the whole app can be tried without hardware.

SimulatedDsp speaks the same wire protocol as the real unit (as far as we
know it). VirtualCar turns the DSP state into what a microphone at the
driver's head would hear: driver responses, cabin gain, reflections and
distances to each speaker.
"""
from __future__ import annotations

import copy
import queue
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from . import protocol as P
from .device import DspState
from .dspmath import channel_response, log_freqs
from .measure import Measurement
from .transport import Transport


class SimulatedDsp(Transport):
    def __init__(self, state: Optional[DspState] = None, echo_sets: bool = True,
                 legacy_link: bool = False, chatter: bool = True):
        self.state = state or DspState()
        self.state.mcu_version = 0x0102
        self._rx: "queue.Queue[bytes]" = queue.Queue()
        self._parser = P.FrameParser()
        self.linked = False
        self.echo_sets = echo_sets
        self.received: List[P.Frame] = []
        self._lock = threading.Lock()
        # Preset slots. The real firmware keeps these in flash; here they live in memory.
        self.slots: Dict[int, DspState] = {}
        self.slot_map = 0
        self.slot_names: Dict[int, str] = {}
        self.current_slot = 1
        self.ack_presets = True     # False mimics firmware that never confirms
        # legacy_link: answer CONNECT with LINK_COMPLETE straight away (what the DLL also
        # accepts). Default is what a real JBL unit did: echo CONNECT, send MCU_VERSION,
        # and link once the PC sends LINK_COMPLETE.
        self.legacy_link = legacy_link
        self.chatter = chatter
        self.answer_link = True     # False: never answers the PC's LINK_COMPLETE (unseen, but handled)
        self.mcu_type, self.mcu_fw = 2, 0x8F

    def _send_state(self) -> None:
        for raw in self.state.all_frames():
            for fr in P.iter_frames(raw):
                self._reply(fr.cmd, fr.data)

    def _reply(self, cmd: int, data) -> None:
        self._rx.put(P.build_frame(cmd, data, header=P.RX_HEADER))

    def write(self, data: bytes) -> None:
        with self._lock:
            for f in self._parser.feed(data):
                self.received.append(f)
                self._handle(f)

    def _handle(self, f: P.Frame) -> None:
        if self.chatter:
            self._reply(P.Cmd.MCU_STATUS, [0, 0])     # the real unit streams this all the time
        if f.cmd == P.Cmd.CONNECT:
            if self.legacy_link:
                self.linked = True
                self._reply(P.Cmd.LINK_COMPLETE, [0, 1])
            else:
                self._reply(P.Cmd.CONNECT, f.data)
                self._reply(P.Cmd.MCU_VERSION, [self.mcu_type, self.mcu_fw])
            return
        if f.cmd == P.Cmd.LINK_COMPLETE:
            self.linked = True
            if self.answer_link:
                self._reply(P.Cmd.LINK_COMPLETE, [0, 1])
            return
        if not self.linked:
            return  # the real firmware ignores everything until linked
        if f.cmd == P.Cmd.REQUEST_PARAMETERS:
            page = f.data[1] if len(f.data) >= 2 else 1
            # Which page carries what on the real unit is unknown; here page 1
            # has the sound settings and page 4 the slot list.
            if page == 1:
                self._send_state()
            elif page == P.NUM_PARAM_PAGES:
                self._reply(P.Cmd.CUR_SCENE, P.u16(self.slot_map))
                for n, name in sorted(self.slot_names.items()):
                    self._reply(P.Cmd.SCENE_NAME, bytes([n]) + name.encode("latin-1"))
            self._reply(P.Cmd.REQUEST_PARAMETERS, [0, page])
            return
        slot = f.data[1] if len(f.data) >= 2 else 0
        if f.cmd in (P.Cmd.MANAGER_PRESET, P.Cmd.SAVE_PRESET, P.Cmd.DELETE_PRESET):
            if not 1 <= slot <= P.MAX_PRESET_SLOTS:
                return
            if f.cmd == P.Cmd.SAVE_PRESET:
                self.slots[slot] = copy.deepcopy(self.state)
                self.current_slot = slot
            elif f.cmd == P.Cmd.DELETE_PRESET:
                self.slots.pop(slot, None)
            else:
                self.current_slot = slot
                if slot in self.slots:
                    keep = self.state.mcu_version
                    self.state = copy.deepcopy(self.slots[slot])
                    self.state.mcu_version = keep
            if self.ack_presets:
                self._reply(f.cmd, [0, slot])
                if f.cmd == P.Cmd.MANAGER_PRESET:
                    self._send_state()
            return
        if f.cmd == P.Cmd.CUR_SCENE and len(f.data) >= 2:
            self.slot_map = (f.data[0] << 8) | f.data[1]
            self._reply(f.cmd, f.data)
            return
        if f.cmd == P.Cmd.SCENE_NAME:
            parsed = P.parse_preset_name(f.data)
            if parsed:
                self.slot_names[parsed[0]] = parsed[1]
                self._reply(f.cmd, f.data)
            return
        self.state.apply_frame(f)
        if self.echo_sets:
            self._reply(f.cmd, f.data)

    def read(self, timeout: float) -> bytes:
        try:
            chunk = self._rx.get(timeout=timeout)
        except queue.Empty:
            return b""
        while not self._rx.empty() and len(chunk) < 4096:
            chunk += self._rx.get_nowait()
        return chunk


@dataclass
class Driver:
    kind: str                 # tweeter / midrange / woofer / sub / full
    distance_cm: float
    f_low: float              # natural -3 dB points of the bare driver
    f_high: float
    sensitivity_db: float = 0.0
    seed: int = 0


def _driver_raw(f: np.ndarray, d: Driver) -> np.ndarray:
    s_lo = 1j * f / d.f_low
    hp = (s_lo ** 2) / (s_lo ** 2 + s_lo / 0.9 + 1)          # 2nd order acoustic roll-off
    s_hi = 1j * f / d.f_high
    lp = 1 / (s_hi ** 2 + s_hi / 0.8 + 1)
    rng = np.random.default_rng(d.seed)
    ripple = np.ones_like(f, dtype=complex)
    for _ in range(6):                                           # breakup, door panel, dash reflections
        fc = np.exp(rng.uniform(np.log(max(d.f_low * 1.5, 40)), np.log(min(d.f_high * 0.9, 15000))))
        g = rng.uniform(-6, 5)
        q = rng.uniform(1.5, 6)
        a = 10 ** (g / 40)
        s = 1j * f / fc
        ripple *= (s * s + s * (a / q) + 1) / (s * s + s / (a * q) + 1)
    return hp * lp * ripple * 10 ** (d.sensitivity_db / 20)


def _cabin(f: np.ndarray) -> np.ndarray:
    """Cabin gain below ~60 Hz plus two strong low-frequency modes."""
    s = 1j * f / 55.0
    gain = (1 + 3.5 / (1 + s * 1.4))
    for fc, g, q in ((48, 7, 5), (110, -6, 4), (190, 4, 6)):
        a = 10 ** (g / 40)
        ss = 1j * f / fc
        gain = gain * (ss * ss + ss * (a / q) + 1) / (ss * ss + ss / (a * q) + 1)
    return gain


DEFAULT_CAR = [
    Driver("tweeter", 95, 1800, 22000, 2.0, 1),
    Driver("tweeter", 135, 1800, 22000, 1.0, 2),
    Driver("midrange", 105, 250, 9000, 0.0, 3),
    Driver("midrange", 145, 250, 9000, -1.0, 4),
    Driver("woofer", 80, 45, 3000, 1.0, 5),
    Driver("woofer", 150, 45, 3000, 0.0, 6),
    Driver("sub", 230, 18, 300, 4.0, 7),
    Driver("sub", 235, 18, 300, 4.0, 8),
]


class VirtualCar:
    def __init__(self, drivers: Optional[List[Driver]] = None, freqs: Optional[np.ndarray] = None):
        self.drivers = drivers or DEFAULT_CAR
        self.f = log_freqs() if freqs is None else freqs
        self._cabin = _cabin(self.f)

    def acoustic(self, ch: int) -> np.ndarray:
        d = self.drivers[ch - 1]
        prop = np.exp(-2j * np.pi * self.f * d.distance_cm / P.SPEED_OF_SOUND_CM_S) * (100.0 / d.distance_cm)
        return _driver_raw(self.f, d) * prop * self._cabin

    def channel(self, state: DspState, ch: int) -> np.ndarray:
        c = state.channels[ch - 1]
        return channel_response(self.f, c) * self.acoustic(ch) * 10 ** (state.main_volume_db / 20)

    def measure(self, state: DspState, ch: int, noise_db: float = -60.0, rng_seed: int = 0) -> Measurement:
        h = self.channel(state, ch)
        rng = np.random.default_rng(rng_seed + ch)
        noise = 10 ** (noise_db / 20) * (rng.normal(size=h.shape) + 1j * rng.normal(size=h.shape))
        d = self.drivers[ch - 1]
        arrival = d.distance_cm / P.SPEED_OF_SOUND_CM_S + state.channels[ch - 1].delay_raw * P.DELAY_S_PER_RAW
        return Measurement(self.f, h + noise, arrival, label=f"CH{ch}")

    def system(self, state: DspState, channels: Optional[List[int]] = None) -> np.ndarray:
        chans = channels or list(range(1, 9))
        return sum(self.channel(state, ch) for ch in chans if not state.channels[ch - 1].muted)
