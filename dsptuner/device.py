"""High-level model of the DSP: state, parsing of state frames, and setters."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from . import protocol as P

ROLES = ("full", "tweeter", "midrange", "woofer", "sub", "unused")

# Where the speaker is mounted. The side is part of the location so a door
# cannot be given a center. Ids are what gets stored; labels are for the UI.
LOCATIONS = (
    ("dash-l", "Dash L"), ("dash-c", "Dash C"), ("dash-r", "Dash R"),
    ("front-door-l", "Front door L"), ("front-door-r", "Front door R"),
    ("rear-door-l", "Rear door L"), ("rear-door-r", "Rear door R"),
    ("rear-deck-l", "Rear deck L"), ("rear-deck-c", "Rear deck C"), ("rear-deck-r", "Rear deck R"),
    ("trunk-l", "Trunk L"), ("trunk-c", "Trunk C"), ("trunk-r", "Trunk R"),
)
LOCATION_IDS = tuple(loc for loc, _label in LOCATIONS)
_LOCATION_LABELS = dict(LOCATIONS)


def location_label(location: str) -> str:
    return _LOCATION_LABELS.get(location, location)


def names_for_locations(locations: Sequence[str]) -> List[str]:
    """The label of each mounting spot. A second speaker there is 'Front door L 2'."""
    seen: Dict[str, int] = {}
    names: List[str] = []
    for loc in locations:
        n = seen.get(loc, 0) + 1
        seen[loc] = n
        label = location_label(loc)
        names.append(label if n == 1 else f"{label} {n}")
    return names


def is_generated_name(name: str, location: str) -> bool:
    """True when `name` is still the label this location would have been given."""
    label = location_label(location)
    if name == label:
        return True
    prefix = f"{label} "
    suffix = name[len(prefix):] if name.startswith(prefix) else ""
    return suffix.isdigit() and int(suffix) >= 2


def generated_name(location: str, taken: Sequence[str]) -> str:
    """The first location label not already used by another channel."""
    label = location_label(location)
    used = set(taken)
    if label not in used:
        return label
    n = 2
    while f"{label} {n}" in used:
        n += 1
    return f"{label} {n}"


def name_after_move(name: str, old_location: str, new_location: str, taken: Sequence[str]) -> str:
    """Keep a typed name. A name that is still the old spot's label follows the move."""
    if new_location == old_location or not is_generated_name(name, old_location):
        return name
    return generated_name(new_location, taken)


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
    location: str = "front-door-l"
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


DEFAULT_ROLES = ("tweeter", "tweeter", "midrange", "midrange", "woofer", "woofer", "sub", "sub")
DEFAULT_LOCATIONS = ("dash-l", "dash-r", "front-door-l", "front-door-r",
                     "front-door-l", "front-door-r", "trunk-l", "trunk-r")
DEFAULT_NAMES = tuple(names_for_locations(DEFAULT_LOCATIONS))


def _default_channels() -> List[Channel]:
    return [Channel(n, r, loc) for n, r, loc in zip(DEFAULT_NAMES, DEFAULT_ROLES, DEFAULT_LOCATIONS)]


@dataclass
class DspState:
    channels: List[Channel] = field(default_factory=_default_channels)
    main_volume_db: float = 0.0
    muted: bool = False
    sub_level_db: float = 0.0
    input_source: int = 0
    analog_mix: List[List[int]] = field(default_factory=lambda: [[100 if i == (o % 2) else 0 for i in range(6)] for o in range(8)])
    mcu_version: Optional[int] = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def to_tune_json(self) -> str:
        """Audio settings for a tune file.

        Channel names, types, and locations belong to the car profile, so a
        tune file leaves them out. Older files that still have them still load.
        """
        d = asdict(self)
        for c in d["channels"]:
            c.pop("name", None)
            c.pop("role", None)
            c.pop("location", None)
        return json.dumps(d, indent=2)

    def keep_layout_of(self, other: "DspState") -> None:
        """Copy channel names, types, and locations from other. Audio settings stay."""
        for dst, src in zip(self.channels, other.channels):
            dst.name = src.name
            dst.role = src.role
            dst.location = src.location

    def keep_band_types_of(self, other: "DspState") -> None:
        """Copy the EQ type and shelf Q bytes from other. What they mean is not known
        yet, and files made in the simulator hold 0 where a real unit reports 1 and 7,
        so a file must not change them on the DSP."""
        for dst, src in zip(self.channels, other.channels):
            for b, sb in zip(dst.eq, src.eq):
                b.eq_type, b.shelf_q = sb.eq_type, sb.shelf_q

    @staticmethod
    def from_json(text: str) -> "DspState":
        d = json.loads(text)
        chans = []
        for i, c in enumerate(d.pop("channels")):
            c["eq"] = [EqBand(**b) for b in c["eq"]]
            if not isinstance(c.get("name"), str) or not c["name"].strip():
                c["name"] = DEFAULT_NAMES[i] if i < len(DEFAULT_NAMES) else f"CH{i + 1}"
            if c.get("role") not in ROLES:
                c["role"] = DEFAULT_ROLES[i] if i < len(DEFAULT_ROLES) else "full"
            if c.get("location") not in LOCATION_IDS:
                c["location"] = DEFAULT_LOCATIONS[i] if i < len(DEFAULT_LOCATIONS) else "front-door-l"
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


@dataclass
class PresetSlot:
    slot: int
    used: bool
    name: str = ""
    active: bool = False

    @property
    def label(self) -> str:
        return self.name or f"Slot {self.slot}"


# Frames about preset slots and the state download, handled by DspDevice itself.
_SLOT_CMDS = (P.Cmd.REQUEST_PARAMETERS, P.Cmd.CUR_SCENE, P.Cmd.SCENE_NAME,
              P.Cmd.MANAGER_PRESET, P.Cmd.SAVE_PRESET, P.Cmd.DELETE_PRESET)


class DspDevice:
    """Talks to a DSP over a Link and keeps DspState in sync."""

    ACK_TIMEOUT_S = None   # None: the vendor DLL's per-command timeouts (transport.ACK_TIMEOUTS_S)

    PACE_S = 0.02   # the vendor app spaces commands; the MCU is slow

    def __init__(self, link, on_change: Optional[Callable[[P.Frame], None]] = None):
        self.state = DspState()
        self.link = link
        self.on_change = on_change
        self.unknown_frames: List[P.Frame] = []
        self.amp_status: Optional[bytes] = None
        self._downloading = False
        self._lock = threading.Lock()
        self._pending: Dict[tuple, List[float]] = {}
        self._unconfirmed_seen = 0
        # On-device preset slots
        self.num_slots = P.NUM_PRESET_SLOTS
        self.slot_map = 0
        self.slot_names: Dict[int, str] = {}
        self.active_slot: Optional[int] = None
        self.slot_map_seen = False
        self.params_complete = False
        self._ready = threading.Event()
        self._page_retry = 0
        self._reload_after_recall = False
        self._page = 1
        self._page_at = time.monotonic()
        self._page_resends = 0
        self.download_failed = False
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
        if f.cmd in P.CHATTY_CMDS or f.cmd in (P.Cmd.MCU_VERSION, P.Cmd.CONNECT, P.Cmd.LINK_COMPLETE):
            if f.cmd == P.Cmd.MCU_VERSION and len(f.data) >= 2:
                self.state.mcu_version = (f.data[0] << 8) | f.data[1]
            elif f.cmd == P.Cmd.AMP_STATUS:
                self.amp_status = bytes(f.data)
            return   # link housekeeping and status chatter, not settings
        self._page_at = time.monotonic()
        if f.cmd in _SLOT_CMDS:
            self._on_slot_frame(f)
            if self.on_change:
                self.on_change(f)
            return
        # The DSP may echo what we send. An echo (or any report) for a setting we
        # wrote moments ago must not overwrite newer local changes, so skip it.
        key = self._key(f.cmd, f.data)
        now = time.monotonic()
        with self._lock:
            sent = self._pending.get(key)
            if sent and now - sent[-1] < self.ECHO_WINDOW_S:
                # Echoes and state-download frames for a setting we just wrote
                # are all ignored until the window ends; ours is the newest.
                ok = True
            else:
                self._pending.pop(key, None)
                ok = self.state.apply_frame(f)
        if not ok and f.cmd not in (P.Cmd.LINK_COMPLETE,):
            self.unknown_frames.append(f)
            del self.unknown_frames[:-200]
        if self.on_change:
            self.on_change(f)

    def connect(self, progress=None) -> bool:
        self.params_complete = False
        self._ready.clear()
        self._page_retry = 0
        self._start_download_clock()
        ok = self.link.handshake(progress=progress)
        self._page_at = time.monotonic()
        # A short download can finish before the handshake call returns.
        self._downloading = ok and not self.params_complete
        t = self.link.mcu_type
        if t is not None:
            self.link.traffic.note(f"model: {P.model_name(t)}, firmware {self.link.mcu_version}")
            if t in P.SIX_CHANNEL_TYPES:
                self.link.traffic.note("warning: the vendor app treats this model as 6-channel; "
                                       "DSP Tuner has only been worked out for 8-channel units")
        return ok

    def describe(self) -> List[str]:
        """Plain-text facts for the support log."""
        out = []
        if self.link.mcu_type is not None:
            out.append(f"DSP model: {P.model_name(self.link.mcu_type)} (type {self.link.mcu_type}), "
                       f"firmware {self.link.mcu_version}")
        reading = P.amp_reading(self.amp_status) if self.amp_status else None
        if reading and self.amp_status:
            volts, temp = reading
            out.append(f"Amp status raw: {self.amp_status.hex(' ')} "
                       f"(supply {volts:.1f} V, temperature {temp} C)")
        out.append(f"Status frames from the DSP: {self.link.heartbeats}, "
                   f"last frame {time.monotonic() - self.link.last_rx:.1f} s ago")
        out.append(f"Commands the DSP did not confirm in a row: {self.link.unacked_in_a_row}")
        if self.unknown_frames:
            from collections import Counter
            counts = Counter(f.name() for f in self.unknown_frames)
            out.append("Frames not yet understood: " + ", ".join(f"{k} x{v}" for k, v in counts.most_common()))
        return out

    def wait_ready(self, timeout: float = 5.0) -> bool:
        """Wait until the settings download has finished (all 4 pages).

        Returns False on timeout, e.g. if a unit does not acknowledge pages.
        """
        return self._ready.wait(timeout)

    PAGE_TIMEOUT_S = 8.0       # the vendor DLL asks again after this long
    PAGE_MAX_RESENDS = 3

    def _start_download_clock(self) -> None:
        self._page = 1
        self._page_at = time.monotonic()
        self._page_resends = 0
        self.download_failed = False

    def check_download(self) -> None:
        """Call now and then. Asks for a settings page again when the DSP went quiet
        in the middle of the download; without that, one lost frame would hold back
        every later change. Only sends the read-only settings request."""
        if not self._downloading or self.params_complete or self.download_failed:
            return
        if time.monotonic() - self._page_at < self.PAGE_TIMEOUT_S:
            return
        if self._page_resends >= self.PAGE_MAX_RESENDS:
            self.download_failed = True
            self.link.traffic.note(f"settings page {self._page} never finished; giving up")
            return
        self._page_resends += 1
        self._page_at = time.monotonic()
        self.link.traffic.note(f"settings page {self._page} stalled, asking for it again")
        self.link.send(P.request_parameters_frame(self._page))

    def settle(self, timeout: float = 60.0) -> bool:
        """Wait until every change made so far has reached the DSP. Setters only queue
        their commands. True when the DSP confirmed all of them since the last call."""
        done = self.link.settle(timeout)
        missed = self.link.unconfirmed - self._unconfirmed_seen
        self._unconfirmed_seen = self.link.unconfirmed
        return done and missed == 0

    # --------------------------------------------- state pages and preset slots
    def _on_slot_frame(self, f: P.Frame) -> None:
        d = f.data
        c = f.cmd
        if c == P.Cmd.REQUEST_PARAMETERS:
            # End of a state page. Same sequence as the vendor DLL: ask for each
            # page twice, then move on, until page 4 has been acked twice.
            if len(d) < 2 or not 1 <= d[1] <= P.NUM_PARAM_PAGES:
                return
            page = d[1]
            if self._page_retry < 1:
                self._page_retry += 1
                self.link.send(P.request_parameters_frame(page), pace=self.PACE_S)
            else:
                self._page_retry = 0
                if page < P.NUM_PARAM_PAGES:
                    self._page = page + 1
                    self._page_resends = 0
                    self.link.send(P.request_parameters_frame(page + 1), pace=self.PACE_S)
                else:
                    self.params_complete = True
                    self.download_failed = False
                    self._downloading = False
                    self._ready.set()
            return
        if c == P.Cmd.CUR_SCENE and len(d) >= 2:
            self.slot_map = (d[0] << 8) | d[1]
            self.slot_map_seen = True
            return
        if c == P.Cmd.SCENE_NAME:
            parsed = P.parse_preset_name(d)
            if parsed:
                self.slot_names[parsed[0]] = parsed[1]
            return
        if len(d) >= 2 and 1 <= d[1] <= P.MAX_PRESET_SLOTS:
            if c == P.Cmd.MANAGER_PRESET:
                self.active_slot = d[1]
                # Settings that follow come from the slot and must win over
                # anything we wrote just before.
                with self._lock:
                    self._pending.clear()
                if self._reload_after_recall:
                    # The vendor app relies on the DSP sending the recalled
                    # settings by itself; ask for them too so the screen matches.
                    self._reload_after_recall = False
                    self.refresh()

    def _writes_allowed(self, what) -> bool:
        """The vendor DLL refuses every write until the settings download has
        finished; so do we, which also keeps the first connect read-only."""
        if self.params_complete:
            return True
        self.link.traffic.note(f"held back {what}: the settings download has not finished")
        return False

    def _send_and_wait(self, raw: bytes, ack_cmd: int, timeout: Optional[float]) -> bool:
        # Preset actions run off the UI thread, so they may wait for a re-read
        # (e.g. the one after a recall) to finish instead of being refused.
        if not self.params_complete and self._downloading:
            self._ready.wait(15.0)
        if not self._writes_allowed(", ".join(str(f) for f in P.iter_frames(raw))):
            return False
        t = self.ACK_TIMEOUT_S if timeout is None else timeout
        job = self.link.submit(raw, ack_timeout=t)
        wait = None if t is None else 2 * t + 1.0
        return job.wait(wait if wait is not None else 2 * 15.0 + 1.0)

    def slots(self) -> List[PresetSlot]:
        return [PresetSlot(n, P.slot_used(self.slot_map, n), self.slot_names.get(n, ""), self.active_slot == n)
                for n in range(1, self.num_slots + 1)]

    def _write_slot_map(self) -> None:
        self.link.submit(P.slot_map_frame(self.slot_map))

    def rename_slot(self, slot: int, name: str) -> None:
        name = P.clean_preset_name(name)
        if not self._writes_allowed(f"rename of slot {slot}"):
            return
        self.slot_names[slot] = name
        self.link.submit(P.preset_name_frame(slot, name))

    def save_slot(self, slot: int, name: Optional[str] = None, timeout: Optional[float] = None) -> bool:
        """Store the DSP's live settings in a slot. True once the DSP confirms.

        Push any unsent changes first: the DSP saves what it is running, not
        what is on screen.
        """
        if name is not None:
            self.rename_slot(slot, name)
        if not self._send_and_wait(P.save_preset_frame(slot), P.Cmd.SAVE_PRESET, timeout):
            return False
        self.slot_map = P.slot_map_with(self.slot_map, slot, True)
        self.active_slot = slot
        self._write_slot_map()
        return True

    def recall_slot(self, slot: int, timeout: Optional[float] = None) -> bool:
        """Make the DSP load a slot, then read the settings back."""
        self._reload_after_recall = True
        ok = self._send_and_wait(P.recall_preset_frame(slot), P.Cmd.MANAGER_PRESET, timeout)
        if not ok:
            self._reload_after_recall = False
        return ok

    def delete_slot(self, slot: int, timeout: Optional[float] = None) -> bool:
        if not self._send_and_wait(P.delete_preset_frame(slot), P.Cmd.DELETE_PRESET, timeout):
            return False
        self.slot_map = P.slot_map_with(self.slot_map, slot, False)
        self.slot_names.pop(slot, None)
        if self.active_slot == slot:
            self.active_slot = None
        self._write_slot_map()
        return True

    def _send(self, raw: bytes) -> None:
        frames = list(P.iter_frames(raw))
        if not self._writes_allowed(", ".join(str(f) for f in frames)):
            return
        now = time.monotonic()
        with self._lock:
            for f in frames:
                self._pending.setdefault(self._key(f.cmd, f.data), []).append(now)
        for f in frames:
            self.link.submit(P.build_frame(f.cmd, f.data, f.hi), key=self._key(f.cmd, f.data))

    # Setters update local state first, then the DSP.
    def set_main_volume(self, db: float) -> None:
        self.state.main_volume_db = db
        self._send(P.single(P.Cmd.MAIN_VOLUME, P.level_db_to_raw(db)))

    def set_sub_level(self, db: float) -> None:
        self.state.sub_level_db = db
        self._send(P.single(P.Cmd.SUB_LEVEL, P.level_db_to_raw(db)))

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

    def set_highpass_on(self, channels: Sequence[int], freq: int, slope: Optional[int] = None) -> None:
        """Write one high-pass to every listed channel. Frequency and slope are one frame each."""
        if not channels:
            return
        freq = int(freq)
        mask = P.ch_mask(*channels)
        for ch in channels:
            self.state.channels[ch - 1].hp_freq = freq
        self._send(P.highpass_channels_frame(mask, freq))
        if slope is not None:
            slope = int(slope)
            for ch in channels:
                self.state.channels[ch - 1].hp_slope = slope
            self._send(P.highpass_slope_channels_frame(mask, slope))

    def set_lowpass_on(self, channels: Sequence[int], freq: int, slope: Optional[int] = None) -> None:
        """Write one low-pass to every listed channel. Frequency and slope are one frame each."""
        if not channels:
            return
        freq = int(freq)
        mask = P.ch_mask(*channels)
        for ch in channels:
            self.state.channels[ch - 1].lp_freq = freq
        self._send(P.lowpass_channels_frame(mask, freq))
        if slope is not None:
            slope = int(slope)
            for ch in channels:
                self.state.channels[ch - 1].lp_slope = slope
            self._send(P.lowpass_slope_channels_frame(mask, slope))

    def set_highpass(self, ch: int, freq: int, slope: Optional[int] = None) -> None:
        self.set_highpass_on([ch], freq, slope)

    def set_lowpass(self, ch: int, freq: int, slope: Optional[int] = None) -> None:
        self.set_lowpass_on([ch], freq, slope)

    def set_eq_band_on(self, channels: Sequence[int], band: int, freq: float, gain_db: float, q: float) -> None:
        """Write one band to every listed channel in a single frame (channel mask)."""
        if not channels:
            return
        freq_f = float(P.eq_freq_clamp(freq))
        src = self.state.channels[channels[0] - 1].eq[band - 1]
        for ch in channels:
            b = self.state.channels[ch - 1].eq[band - 1]
            b.freq, b.gain_db, b.q = freq_f, gain_db, q
            b.eq_type, b.shelf_q = src.eq_type, src.shelf_q
        self._send(P.eq_band_frame(P.ch_mask(*channels), band, freq_f, gain_db, q, src.eq_type, src.shelf_q))

    def set_eq_band(self, ch: int, band: int, freq: float, gain_db: float, q: float) -> None:
        self.set_eq_band_on([ch], band, freq, gain_db, q)

    def set_eq_on(self, channels: Sequence[int], bands: List[EqBand], force: bool = False) -> None:
        """Send bands that differ on any listed channel, one frame per band."""
        for i, b in enumerate(bands[:P.NUM_EQ_BANDS], start=1):
            want = (P.eq_freq_clamp(b.freq), P.eq_gain_to_raw(b.gain_db), P.eq_q_to_raw(b.q))
            same = all(
                (P.eq_freq_clamp(self.state.channels[ch - 1].eq[i - 1].freq),
                 P.eq_gain_to_raw(self.state.channels[ch - 1].eq[i - 1].gain_db),
                 P.eq_q_to_raw(self.state.channels[ch - 1].eq[i - 1].q)) == want
                for ch in channels)
            if force or not same:
                self.set_eq_band_on(channels, i, b.freq, b.gain_db, b.q)

    def set_eq(self, ch: int, bands: List[EqBand], force: bool = False) -> None:
        """Send only the bands that differ from what the DSP already has."""
        self.set_eq_on([ch], bands, force)

    def set_mix(self, out_ch: int, percents: List[int]) -> None:
        self.state.analog_mix[out_ch - 1] = list(percents)
        self._send(P.analog_mix_frame(out_ch, percents))

    def push_all(self) -> None:
        for raw in self.state.all_frames():
            self._send(raw)

    def refresh(self) -> None:
        """Read everything from the DSP again (all pages, slot list included)."""
        self.params_complete = False
        self._downloading = True
        self._ready.clear()
        self._page_retry = 0
        self._start_download_clock()
        with self._lock:
            self._pending.clear()
        self.link.send(P.request_parameters_frame(1), pace=self.PACE_S)

    def close(self) -> None:
        self.link.close()
