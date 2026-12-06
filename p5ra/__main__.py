"""Command line: python -m p5ra <command> ...   (run .\\p5ra.ps1 <command> for the bundled venv)"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from . import tools as T

AUDIO_EXT = {".acb", ".awb", ".hca"}


def cmd_headers(a):
    """Codec settings of every stream, read straight from HCA headers (no key needed)."""
    from .criformats import streams_in_file
    rows = []
    root = Path(a.path)
    files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.suffix.lower() in AUDIO_EXT)
    for f in files:
        try:
            streams = streams_in_file(f)
        except Exception as e:  # keep going over a large dump
            print(f"! {f}: {e}", file=sys.stderr)
            continue
        for s in streams:
            row = {"file": str(f.relative_to(root) if root.is_dir() else f.name), "container": s.container,
                   "index": s.index, "wave_id": s.wave_id, "codec": s.codec, "bytes": s.size,
                   "awb_subkey": s.awb_subkey}
            if s.hca:
                row.update(s.hca.summary())
            rows.append(row)
    if not rows:
        print("no streams found")
        return
    if a.csv:
        keys = list(dict.fromkeys(k for r in rows for k in r))
        with open(a.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, keys)
            w.writeheader()
            w.writerows(rows)
        print(f"wrote {len(rows)} rows -> {a.csv}")
    cols = ["file", "index", "wave_id", "channels", "sample_rate", "bitrate", "coded_bandwidth_hz",
            "discrete_stereo_bandwidth_hz", "max_bandwidth_hz", "cipher_type", "volume", "loop_start_sample",
            "loop_end_sample"]
    shown = rows if a.all or len(rows) <= 40 else rows[:40]
    print("\t".join(cols))
    for r in shown:
        print("\t".join(str(r.get(c, "")) for c in cols))
    if len(shown) < len(rows):
        print(f"... {len(rows) - len(shown)} more (use --csv or --all)")
    _summarise(rows)


def _summarise(rows):
    from collections import Counter
    hca = [r for r in rows if r.get("codec") == "hca"]
    if not hca:
        return
    print(f"\n{len(hca)} HCA streams")
    for key in ("sample_rate", "channels", "cipher_type"):
        print(f"  {key}: {dict(Counter(r[key] for r in hca))}")
    br = sorted(r["bitrate"] for r in hca)
    bw = sorted(r["coded_bandwidth_hz"] for r in hca)
    print(f"  bitrate kbps: min {br[0] / 1000:.0f}, median {br[len(br) // 2] / 1000:.0f}, max {br[-1] / 1000:.0f}")
    print(f"  coded bandwidth Hz: min {bw[0]}, median {bw[len(bw) // 2]}, max {bw[-1]}")


def cmd_cpk(a):
    """List a CPK, or extract only matching entries (default: audio) with their folder paths."""
    import re
    listing = T.run_json([T.cricodecs(), a.cpk, "--list", "--json"])
    pat = re.compile(a.match, re.I)
    hits = [it for it in listing["items"] if pat.search(it.get("path") or it.get("name", ""))]
    print(f"{len(hits)} of {listing['item_count']} entries match /{a.match}/")
    if not a.out:
        for it in hits[:a.limit]:
            print(f"{it['index']:6d}  {it['path']}")
        if len(hits) > a.limit:
            print(f"... {len(hits) - a.limit} more")
        return
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(hits), 100):  # keep command lines short
        idx = [x for it in hits[i:i + 100] for x in ("--index", it["index"])]
        T.run([T.cricodecs(), a.cpk, *idx, "-q", "-o", out])
    print(f"extracted {len(hits)} files -> {out}")


def cmd_list(a):
    """Subsongs with cue names, via vgmstream (reads the companion .acb for names)."""
    first = T.run_json([T.vgmstream(), "-m", "-I", a.file])
    total = first["streamInfo"]["total"] or 1
    print(f"{total} subsong(s) in {a.file}")
    for i in range(1, total + 1):
        if a.grep is None and i > a.limit:
            print(f"... ({total - a.limit} more, use --limit)")
            break
        info = first if i == 1 and total == 1 else T.run_json([T.vgmstream(), "-m", "-I", "-s", i, a.file])
        name = info["streamInfo"].get("name") or ""
        if a.grep and a.grep.lower() not in name.lower():
            continue
        lp = info.get("loopingInfo") or {}
        print(f"{i:5d}  {name:40s} {info['channels']}ch {info['sampleRate']}Hz "
              f"{info['numberOfSamples'] / info['sampleRate']:7.1f}s {info.get('bitrate', 0) / 1000:5.0f}kbps "
              f"loop {lp.get('start', '-')}-{lp.get('end', '-')}  [index {i - 1}]")


def cmd_decode(a):
    from .build import vgm_decode
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    vgm_decode(Path(a.file), out, subsong=a.subsong)
    print(f"decoded -> {out}")


def cmd_analyze(a):
    from .analysis import measure
    for f in a.wav:
        m, _ = measure(Path(f))
        print(json.dumps(m.as_dict(), indent=2))


def cmd_compare(a):
    from .compare import compare
    r = compare(Path(a.a), Path(a.b), Path(a.out), a.label_a, a.label_b)
    print((Path(a.out) / "comparison.md").read_text(encoding="utf-8"))
    print(f"plot: {r['plot']}")


def cmd_build(a):
    from .build import BuildOptions, build_replacement
    loop = tuple(int(v) for v in a.loop.split("-")) if a.loop else None
    opts = BuildOptions(bitrate=a.bitrate, quality=a.quality, sample_rate=a.rate, loop=loop,
                        align=not a.no_align, encrypt=a.encrypt, key=a.key, gain_db=a.gain)
    r = build_replacement(Path(a.source), Path(a.container), a.index, Path(a.out), opts,
                          acb=Path(a.acb) if a.acb else None)
    print("\nOutputs:", json.dumps(r.outputs, indent=2))
    if r.warnings:
        print(f"{len(r.warnings)} warning(s), see build_report.json")


def cmd_make_mod(a):
    from .batch import make_mod
    from .build import BuildOptions
    make_mod(Path(a.switch_romfs), Path(a.pc_cpk), Path(a.out), BuildOptions(bitrate=a.bitrate),
             a.workers, a.only)


def cmd_acf_volume(a):
    from .acf import category_commands, get_category_volume, set_category_volume
    data = Path(a.acf).read_bytes()
    if a.set is None:
        for name in category_commands(data):
            v = get_category_volume(data, name)
            if v is not None:
                print(f"{name:12s} {v}")
        return
    out = set_category_volume(data, a.category, a.set)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_bytes(out)
    print(f"{a.category}: {get_category_volume(data, a.category)} -> {a.set}  (verified, 1 value changed) -> {a.out}")


def cmd_package(a):
    from .package import package_p5rcbt
    files = []
    for spec in a.file:
        src, _, cpk_path = spec.partition("=")
        if not cpk_path:
            sys.exit(f"--file expects BUILT=PATH_IN_CPK, got {spec}")
        files.append((Path(src), cpk_path))
    out = package_p5rcbt(a.name, files, Path(a.out))
    print(f"mod laid out in {out}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="p5ra", description="Persona 5 Royal audio restoration toolkit")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("headers", help="HCA codec settings for a file or a whole extracted folder")
    s.add_argument("path")
    s.add_argument("--csv")
    s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_headers)

    s = sub.add_parser("cpk", help="list a CPK or extract matching entries (default: audio files)")
    s.add_argument("cpk")
    s.add_argument("-o", "--out", help="extract into this folder (omit to just list)")
    s.add_argument("--match", default=r"\.(acb|awb|hca|adx)$", help="regex on the entry path")
    s.add_argument("--limit", type=int, default=200)
    s.set_defaults(fn=cmd_cpk)

    s = sub.add_parser("list", help="list subsongs and cue names (vgmstream)")
    s.add_argument("file")
    s.add_argument("--grep", help="only names containing this text")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("decode", help="decode one stream to float WAV (once, no loop)")
    s.add_argument("file")
    s.add_argument("-s", "--subsong", type=int, help="1-based subsong number")
    s.add_argument("-o", "--out", required=True)
    s.set_defaults(fn=cmd_decode)

    s = sub.add_parser("analyze", help="loudness / DR / bandwidth of WAV files")
    s.add_argument("wav", nargs="+")
    s.set_defaults(fn=cmd_analyze)

    s = sub.add_parser("compare", help="compare two decodes of the same track")
    s.add_argument("a")
    s.add_argument("b")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--label-a", default="Switch")
    s.add_argument("--label-b", default="PC")
    s.set_defaults(fn=cmd_compare)

    s = sub.add_parser("build", help="encode a replacement and splice it into a copy of the archive")
    s.add_argument("--source", required=True, help="high-quality WAV/FLAC of the same track")
    s.add_argument("--container", required=True, help="original .awb (or .hca)")
    s.add_argument("--index", type=int, required=True, help="0-based entry index in the AWB")
    s.add_argument("--acb", help="matching .acb, to patch its mirrored AWB header (copy)")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--bitrate", type=int, help="bps, e.g. 256000")
    s.add_argument("--quality", default="highest", choices=["highest", "high", "middle", "low", "lowest"])
    s.add_argument("--rate", type=int, help="output sample rate (default: same as original)")
    s.add_argument("--loop", help="override loop as START-END samples")
    s.add_argument("--no-align", action="store_true")
    s.add_argument("--encrypt", default="auto", choices=["auto", "yes", "no"])
    s.add_argument("--key", type=int, default=T.P5R_SWITCH_HCA_KEY)
    s.add_argument("--gain", type=float, default=0.0, help="dB applied to the source")
    s.set_defaults(fn=cmd_build)

    from .batch import default_workers
    s = sub.add_parser("make-mod", help="rebuild ALL music from the PC version into an SD card folder")
    s.add_argument("--switch-romfs", default="data/switch/romfs")
    s.add_argument("--pc-cpk", default=r"C:\Program Files (x86)\Steam\steamapps\common\P5R\CPK")
    s.add_argument("-o", "--out", default="out/release")
    s.add_argument("--bitrate", type=int, default=256000)
    s.add_argument("--workers", type=int, default=default_workers())
    s.add_argument("--only", nargs="*", help="archive names, e.g. BGM_01 (default: all)")
    s.set_defaults(fn=cmd_make_mod)

    s = sub.add_parser("acf-volume",help="show or set a sound category's volume in a copy of the .acf")
    s.add_argument("acf")
    s.add_argument("--category", default="bgm")
    s.add_argument("--set", type=int, help="new value (P5R: bgm 24, se/voice 30)")
    s.add_argument("-o", "--out", help="output .acf (required with --set)")
    s.set_defaults(fn=cmd_acf_volume)

    s = sub.add_parser("package", help="lay out built files as a removable p5rcbt mod")
    s.add_argument("--name", required=True)
    s.add_argument("--file", action="append", required=True, help="BUILT_FILE=PATH_IN_CPK (repeatable)")
    s.add_argument("-o", "--out", default="out/mods")
    s.set_defaults(fn=cmd_package)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
