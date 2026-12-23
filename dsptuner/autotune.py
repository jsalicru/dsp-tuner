"""The self-adjusting part: measure every output, then work out crossovers,
time alignment, levels, polarity and EQ, and predict the result before
anything is sent to the DSP."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from . import protocol as P
from .autoeq import FitOptions, FitResult, TargetCurve, fit_eq, to_device_layout
from .device import Channel, DspState, EqBand, default_eq
from .dspmath import channel_response, db, fractional_octave_smooth
from .measure import Measurement

ROLE_ORDER = {"sub": 0, "woofer": 1, "full": 1, "midrange": 2, "tweeter": 3}

# Safe starting crossovers. Tweeters always get a high-pass before any sweep is played.
SAFE_TWEETER_HP = 2000


def location_side(location: str) -> str:
    if location.endswith("-l"):
        return "L"
    if location.endswith("-r"):
        return "R"
    return "C"


def location_end(location: str) -> str:
    """front (dash, front door), rear (rear door, rear deck), or trunk."""
    if location.startswith("dash-") or location.startswith("front-door-"):
        return "front"
    if location.startswith("trunk-"):
        return "trunk"
    return "rear"


def polarity_chains(channels, measured: List[int]) -> List[List[int]]:
    """Channels whose crossover polarity is checked together.

    Front and rear are separate, so a rear speaker is not treated as the
    midrange of the front. A trunk sub is added to every chain and checked
    against each side.
    """
    groups: Dict[Tuple[str, str], List[int]] = {}
    trunk_subs: List[int] = []
    for ch in measured:
        c = channels[ch - 1]
        if c.role == "sub" and location_end(c.location) == "trunk":
            trunk_subs.append(ch)
            continue
        end = location_end(c.location)
        if end == "trunk":
            end = "rear"
        groups.setdefault((end, location_side(c.location)), []).append(ch)
    return [sorted({*chans, *trunk_subs}, key=lambda ch: ROLE_ORDER.get(channels[ch - 1].role, 1))
            for chans in groups.values()]


def suggest_crossovers(state: DspState) -> Dict[int, Tuple[int, int, int, int]]:
    """(hp_freq, hp_slope, lp_freq, lp_slope) per channel from the speaker roles in use."""
    roles = {c.role for c in state.channels}
    has_sub, has_mid, has_tw, has_woof = "sub" in roles, "midrange" in roles, "tweeter" in roles, "woofer" in roles
    mid_tw = 3500 if has_mid else 3000
    woof_mid = 400
    out = {}
    for i, c in enumerate(state.channels, start=1):
        if c.role == "tweeter":
            out[i] = (mid_tw, 24, 20000, 12)
        elif c.role == "midrange":
            out[i] = (woof_mid if has_woof else (80 if has_sub else 60), 24, mid_tw if has_tw else 20000, 24)
        elif c.role == "woofer":
            lp = woof_mid if has_mid else (mid_tw if has_tw else 20000)
            out[i] = (80 if has_sub else 25, 24, lp, 24)
        elif c.role == "sub":
            out[i] = (25, 24, 80, 24)
        elif c.role == "full":
            out[i] = (80 if has_sub else 25, 12, 20000, 12)
        else:
            out[i] = (c.hp_freq, c.hp_slope, c.lp_freq, c.lp_slope)
    return out


def passband(ch: Channel) -> Tuple[float, float]:
    lo = max(ch.hp_freq * 1.2, 22.0)
    hi = min(ch.lp_freq / 1.2, 16000.0)
    if ch.role == "sub":
        lo = max(lo, 25.0)
    return lo, max(hi, lo * 1.5)


def eq_range(ch: Channel, opts: FitOptions) -> Tuple[float, float]:
    """Where a channel is levelled and equalised: its passband, cut down to the range
    the mic can be trusted in (opts.fmin..fmax, narrower for phone mics)."""
    lo, hi = passband(ch)
    mic_lo, mic_hi = max(lo, opts.fmin), min(hi, opts.fmax)
    # A channel that plays almost entirely outside the mic's range still needs a level.
    return (mic_lo, mic_hi) if mic_hi >= mic_lo * 1.25 else (lo, hi)


@dataclass
class ChannelReport:
    ch: int
    name: str
    role: str
    arrival_ms: float
    delay_ms: float
    level_trim_db: float
    inverted: bool
    eq_rms_before: float
    eq_rms_after: float
    bands_used: int
    crossover: Tuple[int, int, int, int]
    notes: List[str] = field(default_factory=list)


@dataclass
class TuneResult:
    state: DspState
    reports: List[ChannelReport]
    freqs: np.ndarray
    before_db: np.ndarray            # predicted listening-position response, current settings
    after_db: np.ndarray             # predicted response with the proposed settings
    target_db: np.ndarray
    fits: Dict[int, FitResult]
    measurements: Dict[int, Measurement]


class AutoTuner:
    def __init__(self, device, measure_fn: Callable[[int], Measurement],
                 target: Optional[TargetCurve] = None, fit_opts: Optional[FitOptions] = None,
                 progress: Optional[Callable[[str], None]] = None):
        """device: a DspDevice (or anything with .state and the set_* methods).
        measure_fn(ch): play a sweep and return what the mic heard for that output
        while all other outputs are muted."""
        self.device = device
        self.measure_fn = measure_fn
        self.target = target or TargetCurve()
        self.fit_opts = fit_opts or FitOptions()
        self.progress = progress or (lambda s: None)
        self.measured_state: Optional[DspState] = None
        # When set, every measurement starts with a sweep through this channel and
        # timing is taken relative to it (for wireless mics with changing lag).
        self.reference_ch: Optional[int] = None

    # ---------------------------------------------------------------- steps
    def active_channels(self) -> List[int]:
        return [i for i, c in enumerate(self.device.state.channels, start=1) if c.role != "unused"]

    def prepare(self, use_suggested_crossovers: bool = True) -> None:
        """Flat EQ, no delay, normal polarity, 0 dB trims, safe crossovers."""
        dev = self.device
        xo = suggest_crossovers(dev.state)
        for i, c in enumerate(dev.state.channels, start=1):
            hp, hps, lp, lps = xo[i] if use_suggested_crossovers else (c.hp_freq, c.hp_slope, c.lp_freq, c.lp_slope)
            if c.role == "tweeter":
                hp = max(hp, SAFE_TWEETER_HP)
            dev.set_highpass(i, hp, hps)
            dev.set_lowpass(i, lp, lps)
            dev.set_delay_raw(i, 0)
            dev.set_phase(i, False)
            dev.set_level(i, 0.0)
            dev.set_eq(i, default_eq())

    def _settle(self, what: str) -> None:
        """Setters only queue commands. Block until the DSP has confirmed them, so no
        sweep plays through a speaker whose high-pass or mute is still on its way."""
        settle = getattr(self.device, "settle", None)
        if settle and not settle():
            raise RuntimeError(f"The DSP did not confirm {what}, so the measurement was stopped before "
                               "playing any more sound. Check the USB cable and try again.")

    def measure_all(self) -> Dict[int, Measurement]:
        dev = self.device
        chans = self.active_channels()
        original_mutes = {i: c.muted for i, c in enumerate(dev.state.channels, start=1)}
        results = {}
        try:
            for ch in chans:
                for other in range(1, P.NUM_OUTPUTS + 1):
                    want = other != ch
                    if dev.state.channels[other - 1].muted != want:
                        dev.set_mute(other, want)
                self.progress(f"Measuring {dev.state.channels[ch - 1].name}")
                if self.reference_ch and self.reference_ch in chans:
                    ref = self.reference_ch
                    if ref != ch:
                        dev.set_mute(ch, True)
                        dev.set_mute(ref, False)

                    def switch(ch=ch, ref=ref):
                        if ref != ch:
                            dev.set_mute(ref, True)
                            dev.set_mute(ch, False)
                    self._settle("the speaker mutes")
                    results[ch] = self.measure_fn(ch, switch)
                else:
                    self._settle("the speaker mutes")
                    results[ch] = self.measure_fn(ch)
        finally:
            for i, m in original_mutes.items():
                if dev.state.channels[i - 1].muted != m:
                    dev.set_mute(i, m)
        self.measured_state = copy.deepcopy(dev.state)
        for i in results:
            self.measured_state.channels[i - 1].muted = False
        return results

    def compute(self, ms: Dict[int, Measurement]) -> TuneResult:
        assert self.measured_state is not None, "measure_all() first"
        base = self.measured_state
        new = copy.deepcopy(base)
        for c_new, c_old in zip(new.channels, self._pre_state().channels):
            c_new.muted = c_old.muted
        f = next(iter(ms.values())).freqs
        reports: Dict[int, ChannelReport] = {}

        # Acoustic responses with the measurement-time processing removed
        raw = {}
        for ch, m in ms.items():
            h_dsp = channel_response(f, base.channels[ch - 1])
            raw[ch] = m.response / np.where(np.abs(h_dsp) < 1e-4, 1e-4, h_dsp)

        # 1. Crossover sanity from the measurement
        notes: Dict[int, List[str]] = {ch: [] for ch in ms}
        for ch, m in ms.items():
            c = new.channels[ch - 1]
            mag = fractional_octave_smooth(f, db(raw[ch]), 3)
            if c.role == "tweeter":
                ref = np.median(mag[(f > 4000) & (f < 10000)])
                hp = c.hp_freq
                while hp < 5000 and np.interp(hp, f, mag) < ref - 6:
                    hp = int(hp * 1.12)
                if hp != c.hp_freq:
                    notes[ch].append(f"tweeter falls off early, high-pass raised to {hp} Hz")
                    c.hp_freq = hp

        # 2. Time alignment: delay the nearer speakers so all arrive together
        arrivals = {ch: m.arrival_s for ch, m in ms.items()}
        latest = max(arrivals.values())
        for ch, a in arrivals.items():
            raw_delay = P.delay_seconds_to_raw(latest - a)
            new.channels[ch - 1].delay_raw = raw_delay
            if latest - a > P.DELAY_RAW_MAX * P.DELAY_S_PER_RAW:
                notes[ch].append("needs more delay than the DSP allows; set to maximum")

        # 3. Levels: bring every channel's passband to a common reference
        tgt_full = self.target.curve(f)
        offsets = {}
        for ch in ms:
            c = new.channels[ch - 1]
            lo, hi = eq_range(c, self.fit_opts)
            sel = (f >= lo) & (f <= hi)
            h = raw[ch] * channel_response(f, c, include_delay=False)
            offsets[ch] = float(np.mean(db(h)[sel] - tgt_full[sel]))
        non_sub = [o for ch, o in offsets.items() if new.channels[ch - 1].role != "sub"] or list(offsets.values())
        reference = float(np.median(non_sub))
        for ch in ms:
            trim = float(np.clip(reference - offsets[ch], -20.0, 6.0))
            new.channels[ch - 1].level_db = round(trim * 2) / 2   # device uses 0.5 dB steps

        # 4. Per-channel EQ inside each passband
        fits: Dict[int, FitResult] = {}
        for ch in ms:
            c = new.channels[ch - 1]
            lo, hi = eq_range(c, self.fit_opts)
            h = raw[ch] * channel_response(f, c, include_delay=False)
            opts = copy.copy(self.fit_opts)
            opts.fmin, opts.fmax = lo, hi
            fit = fit_eq(f, db(h), self.target, opts, level_ref=(lo, hi))
            # fit_eq moves the target to the channel; correct the band gains for the common reference
            fits[ch] = fit
            c.eq = to_device_layout(fit.bands)

        # 5. Polarity at each crossover between neighbours in one end of the car
        def h_new(ch, state):
            return raw[ch] * channel_response(f, state.channels[ch - 1])

        for chain in polarity_chains(new.channels, list(ms)):
            for lo_ch, hi_ch in zip(chain, chain[1:]):
                lo, hi = new.channels[lo_ch - 1], new.channels[hi_ch - 1]
                if lo.role == "sub" and hi.role == "sub":
                    continue
                fc = np.sqrt(max(lo.lp_freq, 20) * max(hi.hp_freq, 20))
                sel = (f > fc / 1.6) & (f < fc * 1.6)
                if not sel.any():
                    continue
                normal = np.mean(np.abs(h_new(lo_ch, new) + h_new(hi_ch, new))[sel] ** 2)
                flipped = np.mean(np.abs(h_new(lo_ch, new) - h_new(hi_ch, new))[sel] ** 2)
                if 10 * np.log10(flipped / normal) > 1.0 and hi.role != "sub":
                    hi.inverted = not hi.inverted
                    notes[hi_ch].append(f"polarity flipped for a cleaner crossover with CH{lo_ch} near {fc:.0f} Hz")

        for ch in ms:
            c = new.channels[ch - 1]
            reports[ch] = ChannelReport(
                ch=ch, name=c.name, role=c.role, arrival_ms=arrivals[ch] * 1000,
                delay_ms=c.delay_ms, level_trim_db=c.level_db, inverted=c.inverted,
                eq_rms_before=fits[ch].rms_before_db, eq_rms_after=fits[ch].rms_after_db,
                bands_used=sum(1 for b in c.eq if b.gain_db), crossover=(c.hp_freq, c.hp_slope, c.lp_freq, c.lp_slope),
                notes=notes[ch])

        before = sum(raw[ch] * channel_response(f, self._pre_state().channels[ch - 1]) for ch in ms)
        after = sum(h_new(ch, new) for ch in ms)
        before_db = fractional_octave_smooth(f, db(before), 6)
        after_db = fractional_octave_smooth(f, db(after), 6)
        ref_sel = (f > 300) & (f < 3000)
        target_db = tgt_full + float(np.mean(after_db[ref_sel] - tgt_full[ref_sel]))
        before_db = before_db - float(np.mean(before_db[ref_sel] - target_db[ref_sel]))   # same loudness for comparison
        return TuneResult(new, [reports[k] for k in sorted(reports)], f, before_db, after_db, target_db, fits, ms)

    def _pre_state(self) -> DspState:
        return getattr(self, "_original_state", None) or self.measured_state

    def run(self, use_suggested_crossovers: bool = True) -> TuneResult:
        # Snapshot only after the DSP has sent all its settings, or the
        # "restore" step would write back half-downloaded defaults.
        wait = getattr(self.device, "wait_ready", None)
        if wait and not wait(0):
            self.progress("Waiting for the DSP's settings")
            if not wait(15.0):
                raise RuntimeError("The DSP's settings have not finished loading, so nothing was played. "
                                   "Use File → Read everything from DSP, then try again.")
        settle = getattr(self.device, "settle", None)
        if settle:
            settle()        # let earlier edits finish; only what follows has to be confirmed
        self._original_state = copy.deepcopy(self.device.state)
        try:
            self.prepare(use_suggested_crossovers)
            self._settle("the protective crossovers")
            ms = self.measure_all()
        finally:
            # leave the DSP exactly as it was until the user presses Apply
            self.progress("Restoring your previous settings")
            self.apply_state(self._original_state)
        self.progress("Calculating")
        return self.compute(ms)

    def apply(self, result: TuneResult) -> None:
        self.apply_state(result.state, skip_unused=True)

    def apply_state(self, state: DspState, skip_unused: bool = False) -> None:
        dev = self.device
        for i, c in enumerate(state.channels, start=1):
            if skip_unused and c.role == "unused":
                continue
            dev.set_mute(i, c.muted)
            dev.set_highpass(i, c.hp_freq, c.hp_slope)
            dev.set_lowpass(i, c.lp_freq, c.lp_slope)
            dev.set_delay_raw(i, c.delay_raw)
            dev.set_phase(i, c.inverted)
            dev.set_level(i, c.level_db)
            dev.set_eq(i, c.eq)
            self.progress(f"Sent settings for {c.name}")
