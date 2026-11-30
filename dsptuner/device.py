"""High-level model of the DSP: state, parsing of state frames, and setters."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional

from . import protocol as P

ROLES = ("full", "tweeter", "midrange", "woofer", "sub", "unused")


@dataclass
class EqBand:
    freq: float
    gain_db: float = 0.0
    q: float = 3.0
    eq_type: int = 0
    shelf_q: int = 0


def default_eq() -> List[EqBand]:
    return [EqBand(float(f)) for f in P.DEFAULT_EQ_FREQS]


@dataclass
class Channel:
    name: str
    role: str = "full"
    level_db: float = 0.0
    muted: bool = False
    inverted: bool = False
    delay_raw: int = 0
    hp_freq: int = 20
    hp_slope: int = 12
    lp_freq: int = 20000
    lp_slope: int = 12
    filter_mode: int = 0
    eq: List[EqBand] = field(default_factory=default_eq)

    @property
    def delay_ms(self) -> float:
        return P.delay_raw_to_seconds(self.delay_raw) * 1000.0

    @property
    def delay_cm(self) -> float:
        return self.delay_raw * P.DELAY_CM_PER_RAW


DEFAULT_NAMES = ("Front L tweeter", "Front R tweeter", "Front L mid", "Front R mid",
                 "Front L woofer", "Front R woofer", "Sub 1", "Sub 2")
DEFAULT_ROLES = ("tweeter", "tweeter", "midrange", "midrange", "woofer", "woofer", "sub", "sub")


@dataclass
class DspState:
    channels: List[Channel] = field(default_factory=lambda: [Channel(n, r) for n, r in zip(DEFAULT_NAMES, DEFAULT_ROLES)])
    main_volume_db: float = 0.0
    muted: bool = False
    sub_level_db: float = 0.0
    input_source: int = 0
    analog_mix: List[List[int]] = field(default_factory=lambda: [[100 if i == (o % 2) else 0 for i in range(6)] for o in range(8)])
    mcu_version: Optional[int] = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @staticmethod
    def from_json(text: str) -> "DspState":
        d = json.loads(text)
        chans = []
        for c in d.pop("channels"):
            c["eq"] = [EqBand(**b) for b in c["eq"]]
            chans.append(Channel(**c))
        return DspState(channels=chans, **d)

    def apply_frame(self, f: P.Frame) -> bool:
        """Update state from a frame the DSP sent. Returns True if understood."""
        d = f.data
        c = f.cmd
        try:
            if c == P.Cmd.MAIN_VOLUME and len(d) >= 2:
                self.main_volume_db = P.level_raw_to_db(d[1])
            elif c == P.Cmd.MUTE and len(d) >= 2:
                self.muted = bool(d[1])
            elif c == P.Cmd.SUB_LEVEL and len(d) >= 2:
                self.sub_level_db = P.level_raw_to_db(d[1])
            elif c == P.Cmd.INPUT_SOURCE and len(d) >= 2:
                self.input_source = d[1]
            elif P.Cmd.CH1_LEVEL <= c < P.Cmd.CH1_LEVEL + 8 and len(d) >= 2:
                self.channels[c - P.Cmd.CH1_LEVEL].level_db = P.level_raw_to_db(d[1])
            elif c in (P.Cmd.OUT_EQ_A, P.Cmd.OUT_EQ_B) and len(d) >= 9:
                offset = 0 if c == P.Cmd.OUT_EQ_A else P.NUM_GEQ_BANDS
                band = offset + d[1] - 1
                if not 0 <= band < P.NUM_EQ_BANDS:
                    return False
                for ch in P.mask_channels(d[0]):
                    self.channels[ch - 1].eq[band] = EqBand(
                        freq=float((d[2] << 8) | d[3]), gain_db=P.eq_gain_from_raw((d[4] << 8) | d[5]),
                        q=max(P.EQ_Q_MIN, d[7] / 10.0), eq_type=d[8], shelf_q=d[6])
            elif c in (P.Cmd.CH_PHASE, P.Cmd.CH_MUTE, P.Cmd.HIGHPASS_SLOPE, P.Cmd.LOWPASS_SLOPE,
                       P.Cmd.FILTER_MODE) and len(d) >= 3:
                for ch in P.mask_channels(d[0]):
                    chan = self.channels[ch - 1]
                    if c == P.Cmd.CH_PHASE:
                        chan.inverted = bool(d[2])
                    elif c == P.Cmd.CH_MUTE:
                        chan.muted = bool(d[2])
                    elif c == P.Cmd.HIGHPASS_SLOPE and d[2] < len(P.SLOPES_DB_OCT):
                        chan.hp_slope = P.SLOPES_DB_OCT[d[2]]
                    elif c == P.Cmd.LOWPASS_SLOPE and d[2] < len(P.SLOPES_DB_OCT):
                        chan.lp_slope = P.SLOPES_DB_OCT[d[2]]
                    elif c == P.Cmd.FILTER_MODE:
                        chan.filter_mode = d[2]
            elif c in (P.Cmd.CH_DELAY, P.Cmd.HIGHPASS_FREQ, P.Cmd.LOWPASS_FREQ) and len(d) >= 3:
                v = (d[1] << 8) | d[2]
                for ch in P.mask_channels(d[0]):
                    chan = self.channels[ch - 1]
                    if c == P.Cmd.CH_DELAY:
                        chan.delay_raw = v
                    elif c == P.Cmd.HIGHPASS_FREQ:
                        chan.hp_freq = v
                    else:
                        chan.lp_freq = v
            elif c == P.Cmd.ANALOG_MIX and len(d) >= 7:
                for ch in P.mask_channels(d[0]):
                    self.analog_mix[ch - 1] = list(d[1:7])
            else:
                return False
        except (IndexError, ValueError):
            return False
        return True

    # ------------------------------------------------ full state as frames
    def all_frames(self) -> List[bytes]:
        out = [P.single(P.Cmd.MAIN_VOLUME, P.level_db_to_raw(self.main_volume_db)),
               P.single(P.Cmd.SUB_LEVEL, P.level_db_to_raw(self.sub_level_db))]
        for i, ch in enumerate(self.channels, start=1):
            out += channel_frames(i, ch)
            out.append(P.analog_mix_frame(i, self.analog_mix[i - 1]))
        return out


def channel_frames(i: int, ch: Channel) -> List[bytes]:
    out = [P.ch_level_frame(i, ch.level_db), P.mute_frame(i, ch.muted), P.phase_frame(i, ch.inverted),
           P.delay_frame(i, ch.delay_raw), P.highpass_frame(i, ch.hp_freq), P.highpass_slope_frame(i, ch.hp_slope),
           P.lowpass_frame(i, ch.lp_freq), P.lowpass_slope_frame(i, ch.lp_slope)]
    out += eq_frames(i, ch)
    return out


def eq_frames(i: int, ch: Channel) -> List[bytes]:
    return [P.eq_band_frame(P.ch_mask(i), b + 1, band.freq, band.gain_db, band.q, band.eq_type, band.shelf_q)
            for b, band in enumerate(ch.eq)]


class DspDevice:
    """Talks to a DSP over a Link and keeps DspState in sync."""

    PACE_S = 0.02   # the vendor app spaces commands; the MCU is slow

    def __init__(self, link, on_change: Optional[Callable[[P.Frame], None]] = None):
        self.state = DspState()
        self.link = link
        self.on_change = on_change
        self.unknown_frames: List[P.Frame] = []
        self._lock = threading.Lock()
        self._pending: Dict[tuple, List[float]] = {}
        link.on_frame = self._on_frame

    ECHO_WINDOW_S = 1.5

    @staticmethod
    def _key(cmd: int, data: bytes):
        """What a frame writes to: command, channel mask and (for EQ) band."""
        if cmd in (P.Cmd.OUT_EQ_A, P.Cmd.OUT_EQ_B):
            return (cmd, data[:2])
        if len(data) >= 3 and cmd not in (P.Cmd.MAIN_VOLUME, P.Cmd.MUTE, P.Cmd.SUB_LEVEL):
            return (cmd, data[:1])
        return (cmd, b"")

    def _on_frame(self, f: P.Frame) -> None:
        # The DSP may echo what we send. An echo (or any report) for a setting we
        # wrote moments ago must not overwrite newer local changes, so skip it.
        key = self._key(f.cmd, f.data)
        now = time.monotonic()
        with self._lock:
            sent = self._pending.get(key)
            if sent and now - sent[-1] < self.ECHO_WINDOW_S:
                sent.pop(0)
                if not sent:
                    del self._pending[key]
                ok = True
            else:
                self._pending.pop(key, None)
                ok = self.state.apply_frame(f)
        if not ok and f.cmd not in (P.Cmd.LINK_COMPLETE,):
            self.unknown_frames.append(f)
            del self.unknown_frames[:-200]
        if self.on_change:
            self.on_change(f)

    def connect(self) -> bool:
        return self.link.handshake()

    def _send(self, raw: bytes) -> None:
        now = time.monotonic()
        with self._lock:
            for f in P.iter_frames(raw):
                self._pending.setdefault(self._key(f.cmd, f.data), []).append(now)
        self.link.send(raw, pace=self.PACE_S)

    # Setters update local state first, then the DSP.
    def set_main_volume(self, db: float) -> None:
        self.state.main_volume_db = db
        self._send(P.single(P.Cmd.MAIN_VOLUME, P.level_db_to_raw(db)))

    def set_level(self, ch: int, db: float) -> None:
        self.state.channels[ch - 1].level_db = db
        self._send(P.ch_level_frame(ch, db))

    def set_mute(self, ch: int, muted: bool) -> None:
        self.state.channels[ch - 1].muted = muted
        self._send(P.mute_frame(ch, muted))

    def set_phase(self, ch: int, inverted: bool) -> None:
        self.state.channels[ch - 1].inverted = inverted
        self._send(P.phase_frame(ch, inverted))

    def set_delay_raw(self, ch: int, raw: int) -> None:
        self.state.channels[ch - 1].delay_raw = raw
        self._send(P.delay_frame(ch, raw))

    def set_highpass(self, ch: int, freq: int, slope: Optional[int] = None) -> None:
        c = self.state.channels[ch - 1]
        c.hp_freq = freq
        self._send(P.highpass_frame(ch, freq))
        if slope is not None:
            c.hp_slope = slope
            self._send(P.highpass_slope_frame(ch, slope))

    def set_lowpass(self, ch: int, freq: int, slope: Optional[int] = None) -> None:
        c = self.state.channels[ch - 1]
        c.lp_freq = freq
        self._send(P.lowpass_frame(ch, freq))
        if slope is not None:
            c.lp_slope = slope
            self._send(P.lowpass_slope_frame(ch, slope))

    def set_eq_band(self, ch: int, band: int, freq: float, gain_db: float, q: float) -> None:
        b = self.state.channels[ch - 1].eq[band - 1]
        b.freq, b.gain_db, b.q = float(P.eq_freq_clamp(freq)), gain_db, q
        self._send(P.eq_band_frame(P.ch_mask(ch), band, freq, gain_db, q, b.eq_type, b.shelf_q))

    def set_eq(self, ch: int, bands: List[EqBand], force: bool = False) -> None:
        """Send only the bands that differ from what the DSP already has."""
        cur = self.state.channels[ch - 1].eq
        for i, b in enumerate(bands[:P.NUM_EQ_BANDS], start=1):
            c = cur[i - 1]
            same = (P.eq_freq_clamp(c.freq), P.eq_gain_to_raw(c.gain_db), P.eq_q_to_raw(c.q)) == \
                (P.eq_freq_clamp(b.freq), P.eq_gain_to_raw(b.gain_db), P.eq_q_to_raw(b.q))
            if force or not same:
                self.set_eq_band(ch, i, b.freq, b.gain_db, b.q)

    def set_mix(self, out_ch: int, percents: List[int]) -> None:
        self.state.analog_mix[out_ch - 1] = list(percents)
        self._send(P.analog_mix_frame(out_ch, percents))

    def push_all(self) -> None:
        for raw in self.state.all_frames():
            self._send(raw)

    def refresh(self) -> None:
        self._send(P.request_parameters_frame())

    def close(self) -> None:
        self.link.close()
