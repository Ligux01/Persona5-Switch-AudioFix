"""End-to-end self-test on synthetic audio (no game files needed).

Builds a fake "Switch" archive (low-bitrate, encrypted HCA in an AWB with a subkey,
plus a fake ACB that mirrors the AWB header and MD5) and a fake "PC" asset (high
bitrate HCA), then runs headers -> decode -> compare -> build -> package and asserts
on the results.  Run:  tools\\venv\\Scripts\\python.exe -I scripts\\selftest.py
"""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from p5ra import tools as T  # noqa: E402
from p5ra.build import BuildOptions, build_replacement, vgm_decode  # noqa: E402
from p5ra.compare import compare  # noqa: E402
from p5ra.criformats import parse_awb, streams_in_file  # noqa: E402
from p5ra.package import package_p5rcbt  # noqa: E402

W = ROOT / "work" / "selftest_e2e"
SR = 48000
KEY = T.P5R_SWITCH_HCA_KEY
SUBKEY = 0x1234
LOOP = (SR * 4, SR * 36)


def synth_music(seconds=40, seed=1) -> np.ndarray:
    """Chords + bass + bright hi-hats/cymbal noise, so there is real content up to 20 kHz."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    out = np.zeros((len(t), 2))
    beat = 60 / 120
    for k, root in enumerate([220.0, 174.61, 196.0, 164.81] * 5):
        s, e = int(k * 4 * beat * SR), int((k + 1) * 4 * beat * SR)
        if s >= len(t):
            break
        tt = t[s:e] - t[s]
        env = np.exp(-tt * 0.6)
        for i, ratio in enumerate([1, 1.25, 1.5, 2]):
            for h in range(1, 12):
                tone = np.sin(2 * np.pi * root * ratio * h * tt) / h ** 1.2 * env * 0.05
                out[s:e, i % 2] += tone
                out[s:e, (i + 1) % 2] += tone * 0.6
        out[s:e] += (np.sin(2 * np.pi * root / 2 * tt) * env * 0.15)[:, None]
    hat = np.zeros(len(t))
    for k in range(int(seconds / (beat / 2))):
        s = int(k * beat / 2 * SR)
        n = min(int(0.08 * SR), len(t) - s)
        hat[s:s + n] += rng.standard_normal(n) * np.exp(-np.arange(n) / (0.015 * SR)) * 0.25
    hat = np.diff(hat, prepend=0) * 0.3  # crude high-pass: bright, energy up to Nyquist
    out[:, 0] += hat
    out[:, 1] += np.roll(hat, 37) * 0.8
    return out / np.abs(out).max() * 0.89


def encode(wav: Path, hca: Path, bitrate: int, loop=LOOP):
    proc = T.run([T.vgaudio(), "-c", wav, hca, "-l", f"{loop[0]}-{loop[1]}", "--bitrate", bitrate])
    if not hca.exists():
        raise SystemExit(proc.stdout)


def check(cond, msg):
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def main():
    if W.exists():
        shutil.rmtree(W)
    (W / "switch").mkdir(parents=True)
    (W / "pc").mkdir()
    master = W / "master.wav"
    sf.write(master, synth_music(), SR, subtype="PCM_16")
    other = W / "other.wav"
    sf.write(other, synth_music(20, seed=7) * 0.5, SR, subtype="PCM_16")

    print("[1] fixtures")
    # "Switch": 3-entry AWB, entry 1 is our track at 96 kbps, encrypted with key+subkey
    awbsrc = W / "awbsrc"
    awbsrc.mkdir()
    for i, (src, br) in enumerate([(other, 96000), (master, 96000), (other, 112000)]):
        plain = W / f"sw_plain_{i}.hca"
        encode(src, plain, br, LOOP if src == master else (SR * 2, SR * 18))
        T.run([T.cricodecs(), plain, "--encrypt", "--key", KEY, "--subkey", SUBKEY, "-f", "hca", "-q",
               "-o", awbsrc / f"{i}.hca"])
    sw_awb = W / "switch" / "BGM.AWB"
    T.run([T.cricodecs(), awbsrc, "--build", "-f", "awb", "--subkey", SUBKEY, "-q", "-o", sw_awb])
    awb_bytes = sw_awb.read_bytes()
    hdr = awb_bytes[:parse_awb(awb_bytes).header_size]
    fake_acb = W / "switch" / "BGM.ACB"
    fake_acb.write_bytes(b"@UTF" + b"\0" * 60 + hdr + b"\0" * 16 + hashlib.md5(awb_bytes).digest() + b"\0" * 32)
    # "PC": same track at high bitrate, unencrypted, loose HCA
    pc_hca = W / "pc" / "bgm_track.hca"
    encode(master, pc_hca, 320000)

    print("[2] headers")
    s = streams_in_file(sw_awb)
    check(len(s) == 3 and s[1].awb_subkey == SUBKEY and s[1].hca.cipher_type == 56, "AWB parsed, subkey + cipher seen")
    sw_h, pc_h = s[1].hca, streams_in_file(pc_hca)[0].hca
    print(f"       switch: {sw_h.bitrate} bps, coded to {sw_h.coded_bandwidth_hz:.0f} Hz | "
          f"pc: {pc_h.bitrate} bps, coded to {pc_h.coded_bandwidth_hz:.0f} Hz")
    check(sw_h.coded_bandwidth_hz < pc_h.coded_bandwidth_hz, "low-bitrate asset has narrower coded bandwidth")
    check((sw_h.loop_start_sample, sw_h.loop_end_sample) == LOOP, "loop points read from header")

    print("[3] decode (vgmstream must find key+subkey on its own)")
    sw_wav = vgm_decode(sw_awb, W / "switch_decoded.wav", subsong=2)
    pc_wav = vgm_decode(pc_hca, W / "pc_decoded.wav")
    x, _ = sf.read(sw_wav)
    check(np.abs(x).max() > 0.1, "encrypted stream decoded to real audio")

    print("[4] compare")
    r = compare(sw_wav, pc_wav, W / "compare")
    print(f"       lag {r['alignment_lag_samples']}; corr {r['correlation']:.4f}; "
          f"coherent to {r['coherent_bandwidth_hz']} Hz; band coherence {r['band_coherence']}")
    check(r["alignment_lag_samples"] == 0, "decodes aligned")
    check(r["correlation"] > 0.95, "same master detected")
    cb = r["coherent_bandwidth_hz"]
    check(cb is not None and 9000 < cb < 15000,
          "coherence pinpoints the codec's real bandwidth (header says 12 kHz)")

    print("[5] build replacement (source offset by 1234 samples to exercise alignment)")
    m, _ = sf.read(master)
    shifted = W / "source_hq.wav"
    sf.write(shifted, np.concatenate([np.zeros((1234, 2)), m]), SR, subtype="FLOAT")
    res = build_replacement(shifted, sw_awb, 1, W / "build", BuildOptions(bitrate=320000), acb=fake_acb)
    check(res.info["alignment"]["lag_samples"] == -1234, "alignment offset recovered exactly")
    new_awb = Path(res.outputs["awb"])
    ns = streams_in_file(new_awb)[1].hca
    check((ns.loop_start_sample, ns.loop_end_sample) == LOOP, "loop points preserved")
    check(ns.cipher_type == 56 and ns.bitrate > sw_h.bitrate, "re-encrypted at higher bitrate")
    new_acb = Path(res.outputs["acb"]).read_bytes()
    nb = new_awb.read_bytes()
    check(nb[:parse_awb(nb).header_size] in new_acb and hdr not in new_acb, "ACB header mirror updated")
    check(hashlib.md5(nb).digest() in new_acb, "ACB MD5 updated")
    check(fake_acb.read_bytes()[:4] == b"@UTF" and sw_awb.read_bytes() == awb_bytes, "originals untouched")

    print("[6] package")
    mod = package_p5rcbt("SelfTestMod", [(new_awb, "SOUND/BGM.AWB"), (Path(res.outputs["acb"]), "SOUND/BGM.ACB")],
                         W / "mods")
    check((mod / "sdcard/p5r/bind/SelfTestMod/BGM.AWB").exists(), "bind layout (SOUND/ prefix stripped)")
    print("\nALL PASSED")


if __name__ == "__main__":
    main()
