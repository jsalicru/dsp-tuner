"""Automatic EQ: fit the DSP's parametric bands so a measured response meets a target.

Constraints come from the device: 31 bands per output, 21 on one command
and 10 on another (we keep bands at or below 2 kHz in the first group and
above 2 kHz in the second, matching the vendor layout), gain -15..+10 dB in
0.1 dB steps, Q 0.1..10 in 0.1 steps, integer Hz.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
from scipy.optimize import least_squares

from . import protocol as P
from .device import EqBand
from .dspmath import db, fractional_octave_smooth, peaking


# ------------------------------------------------------------ targets

@dataclass
class TargetCurve:
    """Car-cabin style target: bass shelf, flat mids, gentle treble tilt.

    bass_db   extra level below bass_corner_hz (in-car listeners usually like 6-10 dB)
    treble_db_per_oct  slope above 1 kHz (negative = smoother / darker)
    """
    name: str = "Car (balanced)"
    bass_db: float = 7.0
    bass_corner_hz: float = 90.0
    treble_db_per_oct: float = -0.6
    treble_start_hz: float = 1000.0

    def curve(self, f: np.ndarray) -> np.ndarray:
        # smooth low shelf (first-order-ish blend)
        x = np.log2(f / self.bass_corner_hz)
        shelf = self.bass_db / (1 + np.exp(2.2 * x))
        tilt = np.where(f > self.treble_start_hz, self.treble_db_per_oct * np.log2(f / self.treble_start_hz), 0.0)
        return shelf + tilt


PRESET_TARGETS = {
    "flat": TargetCurve("Flat", 0.0, 90, 0.0),
    "balanced": TargetCurve("Car (balanced)", 7.0, 90, -0.6),
    "bass": TargetCurve("Bass lover", 11.0, 100, -0.8),
    "vocal": TargetCurve("Vocal / smooth", 5.0, 80, -1.0),
    "bright": TargetCurve("Bright / detailed", 6.0, 90, -0.2),
}


# ------------------------------------------------------------ fitting

@dataclass
class FitOptions:
    fmin: float = 20.0
    fmax: float = 16000.0
    max_bands: int = 20
    max_boost_db: float = 6.0          # never boost more than this (protects amps and drivers)
    max_cut_db: float = 15.0
    q_min: float = 0.5
    q_max: float = 8.0
    smoothing_oct: float = 6.0          # 1/6 octave smoothing of the measurement
    tolerance_db: float = 0.8           # stop adding bands when residual is below this
    min_gain_db: float = 0.5            # drop bands smaller than this


@dataclass
class FitResult:
    bands: List[EqBand]                 # only the active bands, sorted by frequency
    level_offset_db: float              # the target was moved by this much to meet the measurement
    rms_before_db: float
    rms_after_db: float
    predicted_db: np.ndarray            # smoothed measurement with the EQ applied (log freq grid)
    target_db: np.ndarray
    freqs: np.ndarray

    def device_bands(self) -> List[EqBand]:
        return to_device_layout(self.bands)


def _eq_db(f: np.ndarray, params: np.ndarray) -> np.ndarray:
    total = np.zeros_like(f)
    for i in range(0, len(params), 3):
        fc, g, q = np.exp(params[i]), params[i + 1], np.exp(params[i + 2])
        total += db(peaking(f, fc, g, q))
    return total


def _weights(f: np.ndarray, err: np.ndarray, opts: FitOptions) -> np.ndarray:
    w = np.ones_like(f)
    w[(f < opts.fmin) | (f > opts.fmax)] = 0.0
    w[f > 10000] *= 0.4                # high treble varies a lot with mic position
    # deep narrow dips are usually acoustic cancellations: boosting them wastes power
    w[err > opts.max_boost_db] *= 0.25
    return w


def fit_eq(freqs: np.ndarray, measured_db: np.ndarray, target: TargetCurve,
           opts: Optional[FitOptions] = None, level_ref: Tuple[float, float] = (300.0, 3000.0)) -> FitResult:
    opts = opts or FitOptions()
    f = np.asarray(freqs, float)
    meas = fractional_octave_smooth(f, np.asarray(measured_db, float), opts.smoothing_oct)
    tgt = target.curve(f)
    lo, hi = max(level_ref[0], opts.fmin), min(level_ref[1], opts.fmax)
    ref = (f >= lo) & (f <= hi)
    if not ref.any():
        ref = (f >= opts.fmin) & (f <= opts.fmax)
    offset = float(np.mean(meas[ref] - tgt[ref]))
    tgt = tgt + offset
    err = tgt - meas
    err = np.clip(err, -opts.max_cut_db, opts.max_boost_db)
    w = _weights(f, tgt - meas, opts)
    band_sel = w > 0

    def rms(x):
        return float(np.sqrt(np.sum(w * x * x) / max(np.sum(w), 1e-9)))

    rms_before = rms(err)
    params = np.zeros(0)
    lb_one = [np.log(opts.fmin), -opts.max_cut_db, np.log(opts.q_min)]
    ub_one = [np.log(opts.fmax), opts.max_boost_db, np.log(opts.q_max)]

    def residual(p):
        return np.sqrt(w) * (err - _eq_db(f, p))

    for _ in range(opts.max_bands):
        r = err - _eq_db(f, params)
        if rms(r) < opts.tolerance_db:
            break
        # pick the largest weighted residual area (smoothed over 1/3 oct) as the next band centre
        sm = np.convolve(r * w, np.ones(9) / 9, mode="same")
        sm[~band_sel] = 0
        k = int(np.argmax(np.abs(sm)))
        g0 = float(np.clip(sm[k], -opts.max_cut_db, opts.max_boost_db))
        # estimate width: where residual drops to half on either side
        half = abs(sm[k]) / 2
        left, right = k, k
        while left > 0 and abs(sm[left]) > half and np.sign(sm[left]) == np.sign(sm[k]):
            left -= 1
        while right < len(f) - 1 and abs(sm[right]) > half and np.sign(sm[right]) == np.sign(sm[k]):
            right += 1
        bw_oct = max(np.log2(f[right] / f[left]), 0.1)
        q0 = float(np.clip(np.sqrt(2 ** bw_oct) / (2 ** bw_oct - 1), opts.q_min, opts.q_max))
        params = np.concatenate([params, [np.log(f[k]), g0, np.log(q0)]])
        n = len(params) // 3
        sol = least_squares(residual, params, bounds=(lb_one * n, ub_one * n), max_nfev=200 * n)
        params = sol.x

    bands = []
    for i in range(0, len(params), 3):
        b = EqBand(freq=float(P.eq_freq_clamp(np.exp(params[i]))), gain_db=round(float(params[i + 1]), 1),
                   q=round(float(np.exp(params[i + 2])), 1))
        if abs(b.gain_db) >= opts.min_gain_db:
            bands.append(b)
    bands = _enforce_groups(sorted(bands, key=lambda b: b.freq))
    from .dspmath import eq_response
    pred = meas + db(eq_response(f, bands))
    rms_after = rms(np.clip(tgt - pred, -opts.max_cut_db, opts.max_boost_db))
    return FitResult(bands, offset, rms_before, rms_after, pred, tgt, f)


def _enforce_groups(bands: List[EqBand]) -> List[EqBand]:
    """At most 21 bands <= 2 kHz and 10 above; drop the smallest if over."""
    low = [b for b in bands if b.freq <= 2000]
    high = [b for b in bands if b.freq > 2000]
    low = sorted(sorted(low, key=lambda b: -abs(b.gain_db))[:P.NUM_GEQ_BANDS], key=lambda b: b.freq)
    high = sorted(sorted(high, key=lambda b: -abs(b.gain_db))[:P.NUM_PEQ_BANDS], key=lambda b: b.freq)
    return low + high


def to_device_layout(bands: List[EqBand]) -> List[EqBand]:
    """Return exactly 31 bands in device slot order. Unused slots sit flat at
    their default frequencies."""
    bands = _enforce_groups(bands)
    low = [b for b in bands if b.freq <= 2000]
    high = [b for b in bands if b.freq > 2000]
    out: List[EqBand] = []
    lf = list(P.DEFAULT_GEQ_FREQS)
    used = [b.freq for b in low]
    spare_low = [f for f in lf if f not in used][:P.NUM_GEQ_BANDS - len(low)]
    out += sorted(low + [EqBand(float(f)) for f in spare_low], key=lambda b: b.freq)
    hf = list(P.DEFAULT_PEQ_FREQS)
    used = [b.freq for b in high]
    spare_high = [f for f in hf if f not in used][:P.NUM_PEQ_BANDS - len(high)]
    out += sorted(high + [EqBand(float(f)) for f in spare_high], key=lambda b: b.freq)
    assert len(out) == P.NUM_EQ_BANDS
    return [EqBand(b.freq, b.gain_db, b.q if b.gain_db else 3.0) for b in out]
