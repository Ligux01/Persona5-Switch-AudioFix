"""Build replacement HCAs and splice them into copies of their archives.

Per stream (encode_entry), each step verified:
  1. original stream's HCA header gives rate, channels, loop, cipher, AWB subkey
  2. decode the original with vgmstream (reference for alignment)
  3. resample/align the high-quality source to the original timeline so loop points carry over
  4. encode HCA with VGAudio (loop points, chosen bitrate/quality)
  5. encrypt with cricodecs if the original was encrypted (key + AWB subkey)
  6. verify header fields; encrypted decode == plain decode (bit-exact)
Per archive (splice_awb / patch_acb):
  7. replace entries in a *copy* of the AWB, verify every other entry is byte-identical
  8. patch the ACB copy's mirrored AWB header and AWB MD5
Input files are never written to.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

from . import analysis as A
from . import tools as T
from .compare import find_offset
from .criformats import StreamInfo, parse_awb, parse_hca_header, streams_in_file


class BuildError(RuntimeError):
    pass


@dataclass
class BuildOptions:
    bitrate: int | None = None            # bps; overrides quality
    quality: str = "highest"              # VGAudio --hcaquality
    sample_rate: int | None = None        # default: keep the original's rate
    loop: tuple[int, int] | None = None   # override, in output-rate samples
    align: bool = True
    min_correlation: float = 0.5
    encrypt: str = "auto"                 # auto | yes | no
    key: int = T.P5R_SWITCH_HCA_KEY
    gain_db: float = 0.0


@dataclass
class BuildResult:
    steps: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    outputs: dict = field(default_factory=dict)
    info: dict = field(default_factory=dict)
    quiet: bool = False

    def log(self, msg):
        if not self.quiet:
            print("  -", msg)
        self.steps.append(msg)

    def warn(self, msg):
        if not self.quiet:
            print("  ! WARNING:", msg)
        self.warnings.append(msg)


def vgm_decode(src: Path, out_wav: Path, subsong: int | None = None, float_out=True) -> Path:
    args = [T.vgmstream(), "-i", "-o", out_wav]
    if float_out:
        args += ["-W", "4"]
    if subsong is not None:
        args += ["-s", subsong]
    T.run(args + [src])
    return out_wav


def ffmpeg_resample(src: Path, dst: Path, rate: int):
    T.run([T.ffmpeg(), "-v", "error", "-y", "-i", src,
           "-af", f"aresample={rate}:resampler=soxr:precision=28", "-c:a", "pcm_f32le", dst])


def _same_audio(w1: Path, w2: Path) -> bool:
    a, _ = A.load(w1, "float32")
    b, _ = A.load(w2, "float32")
    return a.shape == b.shape and np.array_equal(a, b)


def encode_entry(source: Path, container: Path, st: StreamInfo, work: Path, opts: BuildOptions,
                 R: BuildResult) -> tuple[Path, Path]:
    """Steps 1-6 for one stream. Returns (final encoded/encrypted HCA, plain HCA)."""
    if st.codec != "hca" or st.hca is None:
        raise BuildError(f"Stream {st.index} is {st.codec}, only HCA is supported")
    if st.container == "acb-embedded":
        raise BuildError("Memory-resident (ACB-embedded) streams are not handled yet")
    work.mkdir(parents=True, exist_ok=True)
    h = st.hca
    R.info["original"] = {**h.summary(), "container": st.container, "wave_id": st.wave_id,
                          "awb_subkey": st.awb_subkey, "bytes": st.size}
    R.log(f"original #{st.index} (wave id {st.wave_id}): {h.channels}ch {h.sample_rate} Hz, "
          f"{h.bitrate / 1000:.0f} kbps, coded to {h.coded_bandwidth_hz:.0f} Hz, "
          f"loop {h.loop_start_sample}-{h.loop_end_sample}, cipher {h.cipher_type}, subkey {st.awb_subkey}")

    # 2. reference decode (vgmstream subsongs are 1-based; a bare .hca has none)
    ref_wav = vgm_decode(container, work / "original_decoded.wav",
                         subsong=None if st.container == "hca" else st.index + 1)

    # 3. prepare source on the target timeline
    rate = opts.sample_rate or h.sample_rate
    src_wav = work / "source_resampled.wav"
    info = sf.info(str(source))
    if info.samplerate != rate:
        ffmpeg_resample(source, src_wav, rate)
        R.log(f"resampled source {info.samplerate} -> {rate} Hz (soxr, precision 28)")
    else:
        shutil.copyfile(source, src_wav)
    x, _ = A.load(src_wav, "float32")
    ref, ref_rate = A.load(ref_wav, "float32")
    if ref_rate != rate:
        ffmpeg_resample(ref_wav, work / "original_decoded_rs.wav", rate)
        ref, _ = A.load(work / "original_decoded_rs.wav", "float32")
    if x.shape[1] != h.channels:
        raise BuildError(f"Source has {x.shape[1]} channels, original has {h.channels}")

    scale = rate / h.sample_rate
    target_len = int(round(h.num_samples * scale))
    if opts.align:
        lag = find_offset(ref, x, rate)
        n = min(len(ref), len(x))
        a_seg = ref[max(lag, 0):n].mean(axis=1)
        b_seg = x[max(-lag, 0):n].mean(axis=1)
        m = min(len(a_seg), len(b_seg))
        corr = float(np.corrcoef(a_seg[:m], b_seg[:m])[0, 1]) if m > rate else float("nan")
        R.info["alignment"] = {"lag_samples": lag, "correlation": corr}
        if not (corr >= opts.min_correlation):
            raise BuildError(f"Source does not line up with the original (correlation {corr:.3f}). "
                             "Is it the same arrangement? Use --no-align with an explicit --loop.")
        # shift so that x[n] lines up with ref[n]
        x = np.concatenate([np.zeros((lag, x.shape[1]), x.dtype), x]) if lag > 0 else x[-lag:]
        R.log(f"aligned source: lag {lag} samples, correlation {corr:.4f}")
    del ref
    if len(x) < target_len:
        x = np.concatenate([x, np.zeros((target_len - len(x), x.shape[1]), x.dtype)])
    x = x[:target_len]
    if opts.gain_db:
        x = x * np.float32(10 ** (opts.gain_db / 20))
    clipped = int((np.abs(x) > 1.0).sum())
    if clipped:
        R.warn(f"{clipped} samples exceed full scale after resampling/gain; they will clip. Consider --gain -1")

    if opts.loop:
        ls, le = opts.loop
    elif h.loop_start_sample is not None:
        ls = int(round(h.loop_start_sample * scale))
        le = int(round(h.loop_end_sample * scale))
    else:
        ls = le = None
    prep = work / "prepared_pcm16.wav"
    sf.write(str(prep), np.clip(x, -1, 1), rate, subtype="PCM_16")
    del x

    # 4. encode
    plain = work / "replacement_plain.hca"
    args = [T.vgaudio(), "-c", prep, plain]
    args += ["-l", f"{ls}-{le}"] if ls is not None else ["--no-loop"]
    args += ["--bitrate", opts.bitrate] if opts.bitrate else ["--hcaquality", opts.quality]
    plain.unlink(missing_ok=True)
    proc = T.run(args)
    if not plain.exists():  # VGAudio exits 0 even on errors
        raise BuildError(f"VGAudio failed:\n{proc.stdout}{proc.stderr}")
    nh = parse_hca_header(plain.read_bytes()[:4096])
    R.log(f"encoded HCA: {nh.bitrate / 1000:.0f} kbps, coded to {nh.coded_bandwidth_hz:.0f} Hz "
          f"(stereo-discrete to {nh.discrete_stereo_bandwidth_hz:.0f} Hz), {plain.stat().st_size} bytes")

    # 5. encrypt
    want_enc = opts.encrypt == "yes" or (opts.encrypt == "auto" and h.cipher_type == 56)
    final = work / f"replacement_{st.index:05d}.hca"
    if want_enc:
        args = [T.cricodecs(), plain, "--encrypt", "--key", opts.key, "-f", "hca", "-q", "-o", final]
        if st.awb_subkey:
            args += ["--subkey", st.awb_subkey]
        T.run(args)
        R.log(f"encrypted (type 56, key {opts.key}{', subkey %d' % st.awb_subkey if st.awb_subkey else ''})")
    else:
        shutil.copyfile(plain, final)
        if h.cipher_type:
            R.warn(f"original uses cipher {h.cipher_type} but output is unencrypted")
    fh = parse_hca_header(final.read_bytes()[:4096])

    # 6. verify the HCA on its own
    problems = []
    if fh.channels != h.channels:
        problems.append("channel count changed")
    if fh.sample_rate != rate:
        problems.append("sample rate mismatch")
    if ls is not None and (fh.loop_start_sample, fh.loop_end_sample) != (ls, le):
        problems.append(f"loop {fh.loop_start_sample}-{fh.loop_end_sample} != requested {ls}-{le}")
    if want_enc and fh.cipher_type != 56:
        problems.append("output not encrypted")
    if problems:
        raise BuildError("HCA verification failed: " + "; ".join(problems))
    if fh.num_samples != int(round(h.num_samples * scale)):
        R.warn(f"sample count {fh.num_samples} differs from original {h.num_samples} "
               "(VGAudio drops audio after the loop end; harmless for looping BGM)")
    if want_enc and not st.awb_subkey:
        # without a subkey the encrypted HCA decodes standalone
        if not _same_audio(vgm_decode(plain, work / "chk_plain.wav"), vgm_decode(final, work / "chk_final.wav")):
            raise BuildError("Encrypted HCA does not decode identically to the plain one")
        R.log("verified: encrypted HCA decodes bit-identical to the plain encode")
    R.info["replacement"] = fh.summary()
    return final, plain


def splice_awb(container: Path, replacements: dict[int, Path], new_awb: Path, R: BuildResult):
    """Replace several entries of a copy of an AWB in one pass, then verify the result."""
    args = [T.cricodecs(), container]
    for idx, hca in sorted(replacements.items()):
        args += ["--replace", f"{idx}={hca}"]
    T.run(args + ["-f", "awb", "-q", "-o", new_awb])
    verify_awb_splice(container, new_awb, {i: p.read_bytes() for i, p in replacements.items()}, R)


def build_replacement(source: Path, container: Path, index: int, out_dir: Path,
                      opts: BuildOptions, acb: Path | None = None) -> BuildResult:
    R = BuildResult()
    out_dir.mkdir(parents=True, exist_ok=True)
    streams = streams_in_file(container)
    if not 0 <= index < len(streams):
        raise BuildError(f"Index {index} out of range (0..{len(streams) - 1})")
    st = streams[index]
    tmp = out_dir / "_intermediate"
    final, plain = encode_entry(source, container, st, tmp, opts, R)
    out_hca = out_dir / final.name
    shutil.copyfile(final, out_hca)
    R.outputs["hca"] = str(out_hca)

    if st.container == "awb":
        new_awb = out_dir / container.name
        splice_awb(container, {index: final}, new_awb, R)
        if not _same_audio(vgm_decode(plain, tmp / "chk_plain.wav"),
                           vgm_decode(new_awb, tmp / "chk_awb.wav", subsong=index + 1)):
            raise BuildError("Stream decoded from the new AWB differs from the plain encode (wrong key/subkey?)")
        R.log("verified: stream inside the new AWB decodes bit-identical to the plain encode")
        R.outputs["awb"] = str(new_awb)
        if acb:
            R.outputs["acb"] = str(patch_acb(acb, container, new_awb, out_dir, R))

    (out_dir / "build_report.json").write_text(json.dumps(
        {"steps": R.steps, "warnings": R.warnings, "outputs": R.outputs, "info": R.info},
        indent=2, default=str), encoding="utf-8")
    return R


def verify_awb_splice(old: Path, new: Path, payloads: dict[int, bytes], R: BuildResult):
    ob, nb = old.read_bytes(), new.read_bytes()
    oa, na = parse_awb(ob), parse_awb(nb)
    checks = {
        "entry count": (len(oa.entries), len(na.entries)),
        "wave ids": ([e.wave_id for e in oa.entries], [e.wave_id for e in na.entries]),
        "alignment": (oa.alignment, na.alignment),
        "subkey": (oa.subkey, na.subkey),
        "version": (oa.version, na.version),
        "offset size": (oa.offset_size, na.offset_size),
    }
    bad = [k for k, (a, b) in checks.items() if a != b]
    if bad:
        raise BuildError("AWB structure changed: " + ", ".join(bad))
    for eo, en in zip(oa.entries, na.entries):
        new_bytes = nb[en.offset:en.offset + en.size]
        if eo.index in payloads:
            p = payloads[eo.index]
            if new_bytes[:len(p)] != p or en.size - len(p) >= max(na.alignment, 1):
                raise BuildError(f"Replaced entry {eo.index} does not contain the new HCA")
        elif new_bytes != ob[eo.offset:eo.offset + eo.size]:
            raise BuildError(f"Entry {eo.index} changed unexpectedly")
    R.log(f"verified AWB: {len(na.entries)} entries, ids/alignment/subkey kept, {len(payloads)} replaced, "
          f"{len(na.entries) - len(payloads)} others byte-identical ({len(ob)} -> {len(nb)} bytes)")


def patch_acb(acb: Path, old_awb: Path, new_awb: Path, out_dir: Path, R: BuildResult) -> Path:
    """Streaming ACBs keep a copy of their AWB's header (offset table) and an MD5 of the AWB.
    Both are fixed-size, so a byte-for-byte substitution in a copy keeps the @UTF table valid."""
    data = bytearray(acb.read_bytes())
    ob, nb = old_awb.read_bytes(), new_awb.read_bytes()
    oh_len = parse_awb(ob).header_size
    nh_len = parse_awb(nb).header_size
    if oh_len != nh_len:
        raise BuildError("AWB header size changed; ACB cannot be patched in place")
    old_hdr, new_hdr = ob[:oh_len], nb[:nh_len]
    found_hdr = data.count(old_hdr)
    if found_hdr:
        data[:] = data.replace(old_hdr, new_hdr)
    R.log(f"ACB: mirrored AWB header found {found_hdr}x" + (" -> updated" if found_hdr else ""))
    if not found_hdr:
        R.warn("ACB does not contain a copy of the AWB header; check it with CriAtomViewer / cricodecs")
    oh = hashlib.md5(ob).digest()
    n = data.count(oh)
    if n:
        data[:] = data.replace(oh, hashlib.md5(nb).digest())
        R.log(f"ACB: md5 of the AWB found {n}x -> updated")
    out = out_dir / acb.name
    out.write_bytes(bytes(data))
    return out
