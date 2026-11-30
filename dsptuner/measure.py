"""Acoustic measurement: log sweeps, impulse responses, mic calibration, audio I/O."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
from scipy import signal

from .dspmath import log_freqs


@dataclass
class Measurement:
    freqs: np.ndarray                 # Hz, log spaced
    response: np.ndarray              # complex, relative units, includes propagation delay
    arrival_s: float                  # time of first arrival (relative to the session clock)
    ir: Optional[np.ndarray] = None
    fs: int = 48000
    label: str = ""

    @property
    def mag_db(self) -> np.ndarray:
        return 20 * np.log10(np.abs(self.response) + 1e-20)


# ------------------------------------------------------------ sweeps

def exp_sweep(fs: int = 48000, duration: float = 3.0, f1: float = 15.0, f2: float = 22000.0,
              fade: float = 0.02) -> Tuple[np.ndarray, np.ndarray]:
    """Exponential sine sweep and its inverse filter (Farina method)."""
    f2 = min(f2, fs / 2 * 0.95)
    n = int(round(duration * fs))
    t = np.arange(n) / fs
    r = np.log(f2 / f1)
    sweep = np.sin(2 * np.pi * f1 * duration / r * (np.exp(t * r / duration) - 1))
    nf = int(fade * fs)
    win = np.ones(n)
    win[:nf] = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, nf))
    win[-nf:] = 0.5 - 0.5 * np.cos(np.linspace(np.pi, 0, nf))
    sweep *= win
    inv = sweep[::-1] * np.exp(-t * r / duration)
    # normalise so that sweep * inv has unit gain in the passband
    h = signal.fftconvolve(sweep, inv)
    spec = np.abs(np.fft.rfft(h))
    fr = np.fft.rfftfreq(len(h), 1 / fs)
    band = (fr > f1 * 2) & (fr < f2 / 2)
    inv /= np.median(spec[band])
    return sweep.astype(np.float64), inv


def impulse_response(recording: np.ndarray, inv: np.ndarray, sweep_len: int) -> np.ndarray:
    """Deconvolve; sample index 0 of the result is the moment playback started."""
    full = signal.fftconvolve(recording, inv)
    start = sweep_len - 1
    return full[start:]


def arrival_index(ir: np.ndarray, fs: int) -> float:
    """Arrival time in samples: peak of the energy envelope, refined to a fraction
    of a sample by parabolic interpolation. The peak is what we align by, since
    the ear locks on to the strongest early energy."""
    env = np.abs(signal.hilbert(ir))
    k = int(np.argmax(env))
    if 0 < k < len(env) - 1:
        a, b, c = np.log(env[k - 1] + 1e-30), np.log(env[k] + 1e-30), np.log(env[k + 1] + 1e-30)
        den = a - 2 * b + c
        if den < 0:
            return k + 0.5 * (a - c) / den
    return float(k)


def ir_to_measurement(ir: np.ndarray, fs: int, freqs: Optional[np.ndarray] = None,
                      window_ms: float = 120.0, pre_ms: float = 2.0, label: str = "",
                      mic_cal: Optional["MicCalibration"] = None) -> Measurement:
    freqs = log_freqs() if freqs is None else freqs
    a = arrival_index(ir, fs)
    start = max(0, int(a - pre_ms * 1e-3 * fs))
    n = int(window_ms * 1e-3 * fs)
    seg = ir[start:start + n].copy()
    if len(seg) < n:
        seg = np.pad(seg, (0, n - len(seg)))
    w = np.ones(n)
    tail = n // 4
    w[-tail:] = 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, tail))
    head = max(1, int(pre_ms * 1e-3 * fs))
    w[:head] = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, head))
    seg *= w
    nfft = 1 << int(np.ceil(np.log2(max(n * 4, fs // 2))))
    spec = np.fft.rfft(seg, nfft)
    fr = np.fft.rfftfreq(nfft, 1 / fs)
    # put the window start back as linear phase so the absolute delay is kept
    resp = np.interp(freqs, fr, spec.real) + 1j * np.interp(freqs, fr, spec.imag)
    resp *= np.exp(-2j * np.pi * freqs * start / fs)
    if mic_cal is not None:
        resp /= 10 ** (mic_cal.correction_db(freqs) / 20)
    return Measurement(freqs, resp, a / fs, ir, fs, label)


def average(ms: List[Measurement]) -> Measurement:
    """Power average of magnitudes (for multiple mic positions); phase/arrival from the first."""
    p = np.mean([np.abs(m.response) ** 2 for m in ms], axis=0)
    first = ms[0]
    return Measurement(first.freqs, np.sqrt(p) * np.exp(1j * np.angle(first.response)), first.arrival_s,
                       first.ir, first.fs, first.label)


def measurement_from_pair(rec: np.ndarray, sweep: np.ndarray, inv: np.ndarray, gap: int, fs: int,
                          label: str = "", mic_cal: Optional["MicCalibration"] = None) -> Measurement:
    """Split a reference+target recording; arrival_s is target arrival minus reference arrival."""
    second = len(sweep) + gap
    ir_ref = impulse_response(rec[:second], inv, len(sweep))
    ir_tgt = impulse_response(rec[second:], inv, len(sweep))
    t_ref = arrival_index(ir_ref[: int(0.5 * fs)], fs)
    m = ir_to_measurement(ir_tgt, fs, label=label, mic_cal=mic_cal)
    m.arrival_s = m.arrival_s - t_ref / fs
    return m


# ------------------------------------------------------------ mic calibration

@dataclass
class MicCalibration:
    freqs: np.ndarray
    db: np.ndarray
    sensitivity_db: float = 0.0

    def correction_db(self, f: np.ndarray) -> np.ndarray:
        return np.interp(np.log(f), np.log(self.freqs), self.db)

    @staticmethod
    def load(path: str) -> "MicCalibration":
        """Reads miniDSP UMIK / REW style text files: 'freq dB [phase]' rows,
        optional quoted header with Sens Factor."""
        fs, ds, sens = [], [], 0.0
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                if "sens factor" in s.lower():
                    try:
                        sens = float(s.lower().split("sens factor")[1].split("=")[1].split("db")[0].strip())
                    except (IndexError, ValueError):
                        pass
                    continue
                if s[0] in "\"*#;" or s[0].isalpha():
                    continue
                parts = s.replace(",", " ").replace("\t", " ").split()
                try:
                    f, d = float(parts[0]), float(parts[1])
                except (IndexError, ValueError):
                    continue
                if f > 0:
                    fs.append(f)
                    ds.append(d)
        if len(fs) < 2:
            raise ValueError("no calibration rows found")
        order = np.argsort(fs)
        return MicCalibration(np.array(fs)[order], np.array(ds)[order], sens)


# ------------------------------------------------------------ audio I/O

class AudioSession:
    """Keeps one full-duplex stream open for the whole tuning session.

    Every sweep is scheduled on the same sample clock, so arrival times of
    different channels are directly comparable even over Bluetooth or USB
    interfaces with large (but fixed) latency. If a loopback reference input
    is given, timing is taken relative to that instead.
    """

    def __init__(self, input_device=None, output_device=None, fs: int = 48000, mic_channel: int = 0,
                 ref_channel: Optional[int] = None, output_channels: int = 2):
        import sounddevice as sd

        self.fs = fs
        self.mic_channel = mic_channel
        self.ref_channel = ref_channel
        in_ch = max(mic_channel, ref_channel or 0) + 1
        self._clock = 0
        self._jobs: List[dict] = []
        self._lock = threading.Lock()
        self._stream = sd.Stream(samplerate=fs, device=(input_device, output_device),
                                 channels=(in_ch, output_channels), dtype="float32",
                                 callback=self._callback, latency="high")
        self._stream.start()

    def _callback(self, indata, outdata, frames, time_info, status):  # pragma: no cover - needs audio HW
        outdata.fill(0)
        t0 = self._clock
        with self._lock:
            for job in self._jobs:
                s, sig, rec = job["start"], job["signal"], job["rec"]
                a, b = max(t0, s), min(t0 + frames, s + len(rec))
                if a >= b:
                    continue
                oi, si = a - t0, a - s
                n = b - a
                if si < len(sig):
                    m = min(n, len(sig) - si)
                    outdata[oi:oi + m, :] += (sig[si:si + m] * job["gain"])[:, None]
                rec[si:si + n] = indata[oi:oi + n]
                if b == s + len(rec):
                    job["done"].set()
        self._clock += frames

    def play_record(self, sig: np.ndarray, tail_s: float = 0.6, gain: float = 0.25) -> Tuple[np.ndarray, int]:
        start = self._clock + int(0.3 * self.fs)
        rec = np.zeros((len(sig) + int(tail_s * self.fs), self._stream.channels[0]), dtype=np.float32)
        job = {"start": start, "signal": sig.astype(np.float32), "rec": rec, "gain": gain,
               "done": threading.Event()}
        with self._lock:
            self._jobs.append(job)
        if not job["done"].wait(timeout=len(rec) / self.fs + 5):
            raise TimeoutError("audio device stopped delivering samples")
        with self._lock:
            self._jobs.remove(job)
        return rec, start

    def measure(self, duration: float = 3.0, label: str = "", mic_cal: Optional[MicCalibration] = None,
                level: float = 0.25) -> Measurement:
        sweep, inv = exp_sweep(self.fs, duration)
        rec, start = self.play_record(sweep, gain=level)
        ir = impulse_response(rec[:, self.mic_channel].astype(np.float64), inv, len(sweep))
        if self.ref_channel is not None:
            ref_ir = impulse_response(rec[:, self.ref_channel].astype(np.float64), inv, len(sweep))
            shift = arrival_index(ref_ir, self.fs)
            ir = np.roll(ir, -int(round(shift)))
        m = ir_to_measurement(ir, self.fs, label=label, mic_cal=mic_cal)
        # session clock: arrival is relative to the scheduled start, constant latency cancels between channels
        return m

    def measure_with_reference(self, switch, duration: float = 2.5, label: str = "",
                               mic_cal: Optional[MicCalibration] = None, level: float = 0.25,
                               gap_s: float = 1.4) -> Measurement:
        """Two sweeps in one recording: the first through the reference speaker,
        then switch() swaps to the speaker under test, then the second sweep.
        Arrival is measured relative to the reference sweep, so lag that changes
        between recordings (wireless mics such as an iPhone over Continuity,
        Bluetooth outputs) cancels out."""
        sweep, inv = exp_sweep(self.fs, duration)
        gap = int(gap_s * self.fs)
        sig = np.concatenate([sweep, np.zeros(gap), sweep])
        result = {}

        def runner():
            result["rec"], result["start"] = self.play_record(sig, gain=level)

        t = threading.Thread(target=runner, daemon=True)
        t.start()
        # switch speakers in the middle of the silent gap
        while not self._jobs and t.is_alive():
            threading.Event().wait(0.005)
        job_start = self._jobs[0]["start"] if self._jobs else self._clock
        switch_at = job_start + len(sweep) + gap // 2
        while self._clock < switch_at and t.is_alive():
            threading.Event().wait(0.005)
        switch()
        t.join()
        return measurement_from_pair(result["rec"][:, self.mic_channel].astype(np.float64), sweep, inv, gap,
                                     self.fs, label, mic_cal)

    def close(self) -> None:
        self._stream.stop()
        self._stream.close()


def list_audio_devices() -> List[str]:
    try:
        import sounddevice as sd
        return [f"{i}: {d['name']} (in {d['max_input_channels']}, out {d['max_output_channels']})"
                for i, d in enumerate(sd.query_devices())]
    except Exception as exc:  # pragma: no cover
        return [f"audio unavailable: {exc}"]
