"""Signal measurements for decoded WAVs: loudness, dynamic range, spectrum, bandwidth.

Everything works on float audio shaped (samples, channels).
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

EPS = 1e-12


def load(path: Path, dtype: str = "float64") -> tuple[np.ndarray, int]:
    data, sr = sf.read(str(path), dtype=dtype, always_2d=True)
    return data, sr


def db(x):
    return 20 * np.log10(np.maximum(np.abs(x), EPS))


def pow_db(p):
    return 10 * np.log10(np.maximum(p, EPS))


# ---------------------------------------------------------------- loudness (ITU-R BS.1770-4)
def _k_weighting(sr: int):
    """K-weighting filters re-derived for any sample rate (parameters from libebur128).
    At 48 kHz these reproduce the coefficient tables printed in BS.1770."""
    # stage 1: high shelf (+4 dB, head acoustics)
    G, Q, fc = 3.999843853973347, 0.7071752369554196, 1681.974450955533
    K = np.tan(np.pi * fc / sr)
    Vh = 10 ** (G / 20)
    Vb = Vh ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    b1 = np.array([Vh + Vb * K / Q + K * K, 2 * (K * K - Vh), Vh - Vb * K / Q + K * K]) / a0
    a1 = np.array([1.0, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0])
    # stage 2: RLB high-pass (~38 Hz)
    Q, fc = 0.5003270373238773, 38.13547087602444
    K = np.tan(np.pi * fc / sr)
    a0 = 1 + K / Q + K * K
    b2 = np.array([1.0, -2.0, 1.0])
    a2 = np.array([1.0, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0])
    return (b1, a1), (b2, a2)


def integrated_loudness(x: np.ndarray, sr: int) -> float:
    (b1, a1), (b2, a2) = _k_weighting(sr)
    y = signal.lfilter(b2, a2, signal.lfilter(b1, a1, x, axis=0), axis=0)
    block, hop = int(0.4 * sr), int(0.1 * sr)
    if len(y) < block:
        return float("nan")
    n = 1 + (len(y) - block) // hop
    ms = np.array([np.mean(y[i * hop:i * hop + block] ** 2, axis=0).sum() for i in range(n)])
    lk = -0.691 + pow_db(ms)
    g = ms[lk > -70]
    if not len(g):
        return float("-inf")
    rel = -0.691 + pow_db(g.mean()) - 10
    g = ms[(lk > -70) & (lk > rel)]
    return float(-0.691 + pow_db(g.mean()))


# ---------------------------------------------------------------- dynamic range
def dr_score(x: np.ndarray, sr: int) -> float:
    """Approximation of the TT/foobar 'DR' meter (3 s blocks, top-20% RMS vs 2nd peak)."""
    blk = 3 * sr
    n = len(x) // blk
    if n < 2:
        return float("nan")
    vals = []
    for c in range(x.shape[1]):
        ch = x[:n * blk, c].reshape(n, blk)
        rms = np.sqrt(2 * np.mean(ch ** 2, axis=1))
        peaks = np.sort(np.abs(ch).max(axis=1))
        top = np.sort(rms)[-max(1, int(round(n * 0.2))):]
        vals.append(db(peaks[-2]) - db(np.sqrt(np.mean(top ** 2))))
    return float(np.mean(vals))


# ---------------------------------------------------------------- spectrum
def ltas(x: np.ndarray, sr: int, nperseg: int = 8192) -> tuple[np.ndarray, np.ndarray]:
    """Long-term average spectrum (power, averaged over channels) in dB re full scale."""
    f, p = signal.welch(x, fs=sr, window="hann", nperseg=min(nperseg, len(x)), axis=0, scaling="spectrum")
    return f, pow_db(p.mean(axis=1))


def smooth_db(f: np.ndarray, level_db: np.ndarray, octave_frac: float = 1 / 6) -> np.ndarray:
    """Fractional-octave smoothing (in the power domain)."""
    p = 10 ** (level_db / 10)
    out = np.empty_like(p)
    k = 2 ** (octave_frac / 2)
    for i, fc in enumerate(f):
        if fc <= 0:
            out[i] = p[i]
            continue
        m = (f >= fc / k) & (f <= fc * k)
        out[i] = p[m].mean()
    return pow_db(out)


def bandwidth_hz(f: np.ndarray, level_db: np.ndarray, drop_db: float = 60.0) -> float:
    """Highest frequency whose smoothed level is within drop_db of the mid-band reference.

    A codec low-pass shows up as a cliff: everything above it sits far below the music.
    """
    s = smooth_db(f, level_db, 1 / 12)
    ref_band = (f >= 200) & (f <= 5000)
    ref = np.percentile(s[ref_band], 90)
    above = np.nonzero(s >= ref - drop_db)[0]
    return float(f[above[-1]]) if len(above) else 0.0


def band_energy_db(f: np.ndarray, level_db: np.ndarray, lo: float, hi: float) -> float:
    """Energy in [lo, hi) relative to the total, in dB."""
    p = 10 ** (level_db / 10)
    m = (f >= lo) & (f < hi)
    return float(pow_db(p[m].sum() / max(p.sum(), EPS)))


OCTAVE_CENTRES = [31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]


def octave_levels(f, level_db):
    return {f"{int(c) if c >= 1 else c}Hz": band_energy_db(f, level_db, c / np.sqrt(2), c * np.sqrt(2))
            for c in OCTAVE_CENTRES}


def hf_activity(x: np.ndarray, sr: int, cut_hz: float = 16000.0, thresh_db: float = -50.0) -> float:
    """Fraction of 50 ms frames where energy above cut_hz is within thresh_db of the frame total.
    HCA can switch high bands on/off frame by frame; a low value means the top end is
    mostly absent rather than just quiet."""
    if sr / 2 <= cut_hz:
        return 0.0
    mono = x.mean(axis=1)
    f, _, Z = signal.stft(mono, fs=sr, nperseg=int(0.05 * sr))
    P = np.abs(Z) ** 2
    tot = P.sum(axis=0) + EPS
    hf = P[f >= cut_hz].sum(axis=0)
    active = pow_db(hf / tot) > thresh_db
    loud = pow_db(tot) > pow_db(tot.max()) - 40  # ignore silent frames
    return float(active[loud].mean()) if loud.any() else 0.0


# ---------------------------------------------------------------- report
@dataclass
class Metrics:
    file: str
    sample_rate: int
    channels: int
    duration_s: float
    peak_dbfs: float
    rms_dbfs: float
    crest_db: float
    lufs: float
    dr: float
    bandwidth_hz: float
    energy_above_12k_db: float
    energy_above_16k_db: float
    hf16k_active_frac: float
    stereo_side_to_mid_db: float
    octaves: dict

    def as_dict(self):
        return asdict(self)


def measure(path: Path) -> tuple[Metrics, tuple[np.ndarray, np.ndarray]]:
    x, sr = load(path)
    peak = float(db(np.abs(x).max()))
    rms = float(pow_db(np.mean(x ** 2)))
    f, L = ltas(x, sr)
    if x.shape[1] >= 2:
        mid, side = (x[:, 0] + x[:, 1]) / 2, (x[:, 0] - x[:, 1]) / 2
        s2m = float(pow_db(np.mean(side ** 2)) - pow_db(np.mean(mid ** 2)))
    else:
        s2m = float("nan")
    m = Metrics(
        file=str(path), sample_rate=sr, channels=x.shape[1], duration_s=len(x) / sr,
        peak_dbfs=peak, rms_dbfs=rms, crest_db=peak - rms,
        lufs=integrated_loudness(x, sr), dr=dr_score(x, sr),
        bandwidth_hz=bandwidth_hz(f, L),
        energy_above_12k_db=band_energy_db(f, L, 12000, sr / 2 + 1),
        energy_above_16k_db=band_energy_db(f, L, 16000, sr / 2 + 1),
        hf16k_active_frac=hf_activity(x, sr),
        stereo_side_to_mid_db=s2m,
        octaves=octave_levels(f, L),
    )
    return m, (f, L)
