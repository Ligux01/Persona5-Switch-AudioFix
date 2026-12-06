"""Side-by-side comparison of two decodes of the same track (e.g. Switch vs PC)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from scipy import signal

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from . import analysis as A  # noqa: E402


def _resample(x: np.ndarray, sr_from: int, sr_to: int) -> np.ndarray:
    if sr_from == sr_to:
        return x
    g = np.gcd(sr_from, sr_to)
    return signal.resample_poly(x, sr_to // g, sr_from // g, axis=0)


def find_offset(a: np.ndarray, b: np.ndarray, sr: int, max_seconds: float = 60.0) -> int:
    """Lag (samples) such that a[n] ~ b[n - lag]. Coarse at 4 kHz, refined at full rate."""
    n = int(min(len(a), len(b), max_seconds * sr))
    am, bm = a[:n].mean(axis=1), b[:n].mean(axis=1)
    dec = max(1, sr // 4000)
    ac, bc = signal.decimate(am, dec, ftype="fir"), signal.decimate(bm, dec, ftype="fir")
    corr = signal.correlate(ac, bc, mode="full", method="fft")
    coarse = (int(np.argmax(np.abs(corr))) - (len(bc) - 1)) * dec
    # refine within +-2 coarse steps on a 10 s window
    w = int(min(10 * sr, n - abs(coarse) - 4 * dec))
    if w <= 0:
        return coarse
    best, best_v = coarse, -np.inf
    s0 = max(coarse, 0) + 2 * dec
    seg_a = am[s0:s0 + w]
    for lag in range(coarse - 2 * dec, coarse + 2 * dec + 1):
        st = s0 - lag
        if st < 0 or st + w > len(bm):
            continue
        v = abs(float(np.dot(seg_a, bm[st:st + w])))
        if v > best_v:
            best, best_v = lag, v
    return best


def align(a: np.ndarray, b: np.ndarray, lag: int) -> tuple[np.ndarray, np.ndarray]:
    if lag > 0:
        a = a[lag:]
    elif lag < 0:
        b = b[-lag:]
    n = min(len(a), len(b))
    return a[:n], b[:n]


def coherence(a: np.ndarray, b: np.ndarray, sr: int, nperseg: int = 2048):
    """Channel-averaged magnitude-squared coherence of two aligned signals."""
    vals = []
    for c in range(min(a.shape[1], b.shape[1])):
        f, cxy = signal.coherence(a[:, c], b[:, c], fs=sr, nperseg=nperseg)
        vals.append(cxy)
    return f, np.mean(vals, axis=0)


def band_mean(f, v, lo, hi):
    m = (f >= lo) & (f < hi)
    return float(v[m].mean()) if m.any() else None


def coherent_bandwidth(f: np.ndarray, coh: np.ndarray, thresh: float = 0.5, span_hz: float = 1000.0) -> float | None:
    """First frequency above 1 kHz where coherence falls below thresh and stays there for span_hz."""
    df = f[1] - f[0]
    w = max(1, int(span_hz / df))
    for i in np.nonzero(f >= 1000)[0]:
        if np.median(coh[i:i + w]) < thresh:
            return float(f[i])
    return None  # coherent all the way up


def compare(path_a: Path, path_b: Path, out_dir: Path, label_a="Switch", label_b="PC") -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    ma, (fa, La) = A.measure(path_a)
    mb, (fb, Lb) = A.measure(path_b)

    xa, sra = A.load(path_a)
    xb, srb = A.load(path_b)
    sr = max(sra, srb)  # compare at the higher rate so nothing is hidden
    xa, xb = _resample(xa, sra, sr), _resample(xb, srb, sr)
    ch = min(xa.shape[1], xb.shape[1])
    xa, xb = xa[:, :ch], xb[:, :ch]
    lag = find_offset(xa, xb, sr)
    ya, yb = align(xa, xb, lag)
    gain = float(np.dot(ya.ravel(), yb.ravel()) / max(np.dot(yb.ravel(), yb.ravel()), A.EPS))
    resid = ya - gain * yb
    null_db = float(A.pow_db(np.mean(resid ** 2)) - A.pow_db(np.mean(ya ** 2)))
    corr = float(np.corrcoef(ya.mean(axis=1), yb.mean(axis=1))[0, 1])

    f, Pa = A.ltas(ya, sr)
    _, Pb = A.ltas(yb * gain, sr)
    _, Pr = A.ltas(resid, sr)
    Sa, Sb = A.smooth_db(f, Pa), A.smooth_db(f, Pb)
    diff = Sa - Sb

    def band_diff(lo, hi):
        m = (f >= lo) & (f < hi)
        return float(A.pow_db((10 ** (Pa[m] / 10)).sum()) - A.pow_db((10 ** (Pb[m] / 10)).sum())) if m.any() else None

    bands = {f"{lo // 1000 if lo >= 1000 else lo}{'k' if lo >= 1000 else ''}-{hi // 1000}k":
             band_diff(lo, hi) for lo, hi in
             [(20, 1000), (1000, 4000), (4000, 8000), (8000, 12000), (12000, 16000), (16000, 20000), (20000, 24000)]}

    # Coherence: level plots can't tell real treble from codec-synthesised noise (HCA HFR
    # fills the top octave with shaped noise). Coherence drops where content stops matching.
    fc, coh = coherence(ya, yb, sr)
    coh_bw = coherent_bandwidth(fc, coh)

    # ---- figure
    fig = plt.figure(figsize=(14, 14), constrained_layout=True)
    gs = fig.add_gridspec(4, 2)
    ax = fig.add_subplot(gs[0, :])
    ax.semilogx(f[1:], Sa[1:], label=f"{label_a} ({sra} Hz)", lw=1.2)
    ax.semilogx(f[1:], Sb[1:], label=f"{label_b} ({srb} Hz), gain-matched", lw=1.2, alpha=0.85)
    ax.semilogx(f[1:], A.smooth_db(f, Pr)[1:], label="difference signal (residual)", lw=0.8, color="grey")
    ax.set(xlim=(20, sr / 2), ylim=(max(Sa.max(), Sb.max()) - 120, max(Sa.max(), Sb.max()) + 5),
           xlabel="Hz", ylabel="dB", title="Long-term average spectrum (1/6-octave smoothed)")
    ax.axvline(ma.bandwidth_hz, color="C0", ls=":", lw=1)
    ax.axvline(mb.bandwidth_hz, color="C1", ls=":", lw=1)
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(loc="lower left")

    ax = fig.add_subplot(gs[1, :])
    ax.semilogx(f[1:], diff[1:], color="C3")
    ax.axhline(0, color="k", lw=0.6)
    ax.set(xlim=(20, sr / 2), ylim=(-40, 20), xlabel="Hz",
           ylabel=f"dB ({label_a} - {label_b})", title="Spectral difference (negative = quieter on " + label_a + ")")
    ax.grid(True, which="both", alpha=0.3)

    ax = fig.add_subplot(gs[2, :])
    ax.semilogx(fc[1:], coh[1:], color="C2")
    if coh_bw:
        ax.axvline(coh_bw, color="k", ls=":", lw=1, label=f"coherent up to ~{coh_bw / 1000:.1f} kHz")
        ax.legend(loc="lower left")
    ax.set(xlim=(20, sr / 2), ylim=(0, 1.05), xlabel="Hz", ylabel="coherence",
           title=f"Magnitude-squared coherence {label_a} vs {label_b} (1 = identical content, ~0 = unrelated/synthesised)")
    ax.grid(True, which="both", alpha=0.3)

    start = int(min(len(ya) * 0.25, len(ya) - 20 * sr)) if len(ya) > 20 * sr else 0
    seg = slice(start, start + int(20 * sr))
    for i, (y, lbl) in enumerate([(ya, label_a), (yb * gain, label_b)]):
        ax = fig.add_subplot(gs[3, i])
        ff, tt, Z = signal.spectrogram(y[seg].mean(axis=1), fs=sr, nperseg=2048, noverlap=1536)
        ax.pcolormesh(tt + start / sr, ff / 1000, A.pow_db(Z), vmin=-140, vmax=-30, shading="auto", cmap="magma")
        ax.set(title=f"Spectrogram: {lbl}", xlabel="s", ylabel="kHz", ylim=(0, sr / 2000))
    png = out_dir / "comparison.png"
    fig.savefig(png, dpi=110)
    plt.close(fig)

    result = {
        "a": {"label": label_a, **ma.as_dict()},
        "b": {"label": label_b, **mb.as_dict()},
        "alignment_lag_samples": lag,
        "gain_b_to_a_db": float(A.db(gain)),
        "correlation": corr,
        "null_depth_db": null_db,
        "band_level_diff_db": bands,
        "coherent_bandwidth_hz": coh_bw,
        "band_coherence": {k: band_mean(fc, coh, lo, hi) for k, (lo, hi) in
                           {"1-4k": (1000, 4000), "4-8k": (4000, 8000), "8-12k": (8000, 12000),
                            "12-16k": (12000, 16000), "16-20k": (16000, 20000)}.items()},
        "plot": str(png),
    }
    (out_dir / "comparison.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (out_dir / "comparison.md").write_text(render_md(result), encoding="utf-8")
    return result


def _fmt(v, nd=1):
    return "n/a" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:.{nd}f}"


def render_md(r: dict) -> str:
    a, b = r["a"], r["b"]
    rows = [
        ("Sample rate (Hz)", a["sample_rate"], b["sample_rate"]),
        ("Channels", a["channels"], b["channels"]),
        ("Duration (s)", _fmt(a["duration_s"], 2), _fmt(b["duration_s"], 2)),
        ("Peak (dBFS)", _fmt(a["peak_dbfs"]), _fmt(b["peak_dbfs"])),
        ("Integrated loudness (LUFS)", _fmt(a["lufs"]), _fmt(b["lufs"])),
        ("DR (approx.)", _fmt(a["dr"]), _fmt(b["dr"])),
        ("Crest factor (dB)", _fmt(a["crest_db"]), _fmt(b["crest_db"])),
        ("Measured bandwidth (Hz, -60 dB)", _fmt(a["bandwidth_hz"], 0), _fmt(b["bandwidth_hz"], 0)),
        ("Energy above 12 kHz (dB re total)", _fmt(a["energy_above_12k_db"]), _fmt(b["energy_above_12k_db"])),
        ("Energy above 16 kHz (dB re total)", _fmt(a["energy_above_16k_db"]), _fmt(b["energy_above_16k_db"])),
        ("Frames with >16 kHz content", _fmt(a["hf16k_active_frac"] * 100, 0) + "%",
         _fmt(b["hf16k_active_frac"] * 100, 0) + "%"),
        ("Side/Mid ratio (dB, stereo width)", _fmt(a["stereo_side_to_mid_db"]), _fmt(b["stereo_side_to_mid_db"])),
    ]
    lines = [f"# {a['label']} vs {b['label']}", "",
             f"- A: `{a['file']}`", f"- B: `{b['file']}`", "",
             f"| Metric | {a['label']} | {b['label']} |", "|---|---|---|"]
    lines += [f"| {k} | {va} | {vb} |" for k, va, vb in rows]
    lines += ["", "## After alignment", "",
              f"- Offset: {r['alignment_lag_samples']} samples; gain applied to B: {_fmt(r['gain_b_to_a_db'], 2)} dB",
              f"- Correlation: {_fmt(r['correlation'], 4)} (≈1.0 means same master)",
              f"- Null depth: {_fmt(r['null_depth_db'])} dB (more negative = more similar)", "",
              f"| Band | {a['label']} − {b['label']} (dB) |", "|---|---|"]
    lines += [f"| {k} Hz | {_fmt(v)} |" for k, v in r["band_level_diff_db"].items()]
    cb = r.get("coherent_bandwidth_hz")
    lines += ["", "## Coherence (does the treble actually match, or is it synthesised?)", "",
              f"- Coherent up to: **{'full band' if cb is None else f'{cb:.0f} Hz'}**", "",
              "| Band | Coherence (0-1) |", "|---|---|"]
    lines += [f"| {k} Hz | {_fmt(v, 2)} |" for k, v in r.get("band_coherence", {}).items()]
    lines += ["", f"![comparison]({Path(r['plot']).name})", ""]
    return "\n".join(lines)
