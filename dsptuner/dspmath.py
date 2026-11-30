"""Frequency responses of what the DSP does to one output channel.

Uses analog prototypes (s-domain), which match a digital implementation
closely below about 15 kHz at the sample rates these DSPs run at.
"""
from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np
from scipy import signal

FILTER_MODES = ("Butterworth", "Linkwitz-Riley", "Bessel")


def log_freqs(n: int = 480, fmin: float = 20.0, fmax: float = 20000.0) -> np.ndarray:
    return np.geomspace(fmin, fmax, n)


def peaking(f: np.ndarray, f0: float, gain_db: float, q: float) -> np.ndarray:
    if abs(gain_db) < 1e-9:
        return np.ones_like(f, dtype=complex)
    a = 10 ** (gain_db / 40.0)
    s = 1j * f / f0
    return (s * s + s * (a / q) + 1) / (s * s + s / (a * q) + 1)


def eq_response(f: np.ndarray, bands: Iterable) -> np.ndarray:
    h = np.ones_like(f, dtype=complex)
    for b in bands:
        h *= peaking(f, b.freq, b.gain_db, b.q)
    return h


def _xover(f: np.ndarray, fc: float, slope_db: int, kind: str, mode: int) -> np.ndarray:
    order = max(1, slope_db // 6)
    w = 2 * np.pi * f
    wc = 2 * np.pi * fc
    name = FILTER_MODES[mode] if 0 <= mode < len(FILTER_MODES) else "Butterworth"
    if name == "Linkwitz-Riley" and order % 2 == 0:
        b, a = signal.butter(order // 2, wc, btype=kind, analog=True)
        _, h = signal.freqs(b, a, worN=w)
        return h * h
    if name == "Bessel":
        b, a = signal.bessel(order, wc, btype=kind, analog=True, norm="phase")
    else:
        b, a = signal.butter(order, wc, btype=kind, analog=True)
    _, h = signal.freqs(b, a, worN=w)
    return h


def channel_response(f: np.ndarray, ch, include_delay: bool = True) -> np.ndarray:
    """Complex response of the DSP processing for one Channel."""
    from .protocol import DELAY_S_PER_RAW

    h = eq_response(f, ch.eq)
    if ch.hp_freq > 20:
        h = h * _xover(f, ch.hp_freq, ch.hp_slope, "highpass", ch.filter_mode)
    if ch.lp_freq < 20000:
        h = h * _xover(f, ch.lp_freq, ch.lp_slope, "lowpass", ch.filter_mode)
    h = h * 10 ** (ch.level_db / 20.0)
    if ch.inverted:
        h = -h
    if include_delay and ch.delay_raw:
        h = h * np.exp(-2j * np.pi * f * ch.delay_raw * DELAY_S_PER_RAW)
    if ch.muted:
        h = h * 0
    return h


def db(h: np.ndarray, floor: float = -200.0) -> np.ndarray:
    return np.maximum(20 * np.log10(np.abs(h) + 1e-20), floor)


def fractional_octave_smooth(f: np.ndarray, mag_db: np.ndarray, fraction: float = 6.0) -> np.ndarray:
    """Smooth a log-spaced magnitude curve over 1/fraction octave (power average)."""
    p = 10 ** (mag_db / 10.0)
    lf = np.log2(f)
    half = 0.5 / fraction
    out = np.empty_like(p)
    for i, x in enumerate(lf):
        sel = (lf >= x - half) & (lf <= x + half)
        out[i] = p[sel].mean()
    return 10 * np.log10(out)
