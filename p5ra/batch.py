"""Whole-game music conversion: every Switch BGM*.AWB rebuilt from the PC version's
higher-quality streams, packed into one PATCH1.CPK, laid out as an SD card folder."""
from __future__ import annotations

import json
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from . import tools as T
from .build import (BuildError, BuildOptions, BuildResult, encode_entry, patch_acb, splice_awb,
                    vgm_decode)
from .criformats import parse_awb, streams_in_file

CBT_TOML = "logging = false\nuncap_framerate = false\npc_settings = true\n"


def _job(pc_awb: str, sw_awb: str, idx: int, wave_id: int, work: str, hca_dir: str, opts: BuildOptions) -> dict:
    """Runs in a worker process: decode the PC stream, encode it onto the Switch stream's timeline."""
    work_p = Path(work)
    R = BuildResult(quiet=True)
    try:
        work_p.mkdir(parents=True, exist_ok=True)  # vgmstream won't create it
        st =next(s for s in streams_in_file_cached(sw_awb) if s.index == idx)
        src = vgm_decode(Path(pc_awb), work_p / "pc_source.wav", subsong=idx + 1)
        import soundfile as sf
        import numpy as np
        if float(np.abs(sf.read(str(src), dtype="float32")[0]).max(initial=0.0)) < 1e-5:
            return {"index": idx, "wave_id": wave_id, "ok": False, "silent": True,
                    "error": "silent stream, nothing to upgrade"}
        final, _ = encode_entry(src, Path(sw_awb), st, work_p, opts, R)
        dst = Path(hca_dir) / final.name
        shutil.move(str(final), dst)
        return {"index": idx, "wave_id": wave_id, "ok": True, "hca": str(dst),
                "correlation": R.info.get("alignment", {}).get("correlation"), "warnings": R.warnings}
    except Exception as e:  # keep the original stream for anything that fails
        return {"index": idx, "wave_id": wave_id, "ok": False, "error": str(e).splitlines()[0][:300]}
    finally:
        shutil.rmtree(work_p, ignore_errors=True)


_STREAM_CACHE: dict = {}


def streams_in_file_cached(path: str):
    if path not in _STREAM_CACHE:
        _STREAM_CACHE[path] = streams_in_file(Path(path))
    return _STREAM_CACHE[path]


def convert_archive(sw_awb: Path, sw_acb: Path, pc_awb: Path, out_dir: Path, opts: BuildOptions,
                    workers: int) -> dict:
    name = sw_awb.stem
    sw, pc = parse_awb(sw_awb.read_bytes()), parse_awb(pc_awb.read_bytes())
    if [e.wave_id for e in sw.entries] != [e.wave_id for e in pc.entries]:
        raise BuildError(f"{name}: Switch and PC wave IDs differ; refusing to map by index")
    scratch = out_dir / "_work" / name
    hca_dir = out_dir / "_hca" / name
    hca_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(str(pc_awb), str(sw_awb), e.index, e.wave_id, str(scratch / f"{e.index:05d}"), str(hca_dir), opts)
            for e in sw.entries]
    results = []
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_job, *j) for j in jobs]
        for n, f in enumerate(as_completed(futs), 1):
            r = f.result()
            results.append(r)
            tag = (f"ok  corr {r['correlation']:.4f}" if r["ok"] else
                   "silent, kept original" if r.get("silent") else f"KEPT ORIGINAL: {r['error']}")
            print(f"  [{name} {n}/{len(jobs)} {time.time() - t0:5.0f}s] #{r['index']:3d} {tag}", flush=True)
    results.sort(key=lambda r: r["index"])
    ok = {r["index"]: Path(r["hca"]) for r in results if r["ok"]}
    R = BuildResult()
    report = {"archive": name, "converted": len(ok), "total": len(jobs), "results": results}
    if ok:
        new_awb = out_dir / sw_awb.name
        splice_awb(sw_awb, ok, new_awb, R)
        if sw.subkey:  # standalone check was impossible; verify inside the archive
            chk = scratch / "_chk"
            chk.mkdir(parents=True, exist_ok=True)
            for idx in ok:
                vgm_decode(new_awb, chk / "x.wav", subsong=idx + 1)
        patch_acb(sw_acb, sw_awb, new_awb, out_dir, R)
        report["awb"], report["acb"] = str(new_awb), str(out_dir / sw_acb.name)
    report["log"] = R.steps
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.rmtree(hca_dir, ignore_errors=True)
    return report


def _extract(cpk: Path, regex: str, dest: Path):
    from .__main__ import main as cli
    cli(["cpk", str(cpk), "--match", regex, "-o", str(dest)])


def make_mod(switch_romfs: Path, pc_cpk_dir: Path, out: Path, opts: BuildOptions, workers: int,
             only: list[str] | None = None) -> Path:
    cpk_dir = switch_romfs / "CPK"
    src = out / "_source"
    sw_dir, pc_dir = src / "switch", src / "pc"
    if not (sw_dir / "BASE" / "SOUND" / "BGM.AWB").exists():
        print("extracting Switch music archives ...")
        _extract(cpk_dir / "ALL_USEU.CPK", r"^BASE/SOUND/BGM(_\d+)?\.(ACB|AWB)$", sw_dir)
    if not (pc_dir / "SOUND" / "BGM.AWB").exists():
        print("extracting PC music archives ...")
        _extract(pc_cpk_dir / "BASE.CPK", r"^SOUND/BGM(_\d+)?\.(ACB|AWB)$", pc_dir)

    built = out / "_built"
    built.mkdir(parents=True, exist_ok=True)
    reports = []
    for sw_awb in sorted((sw_dir / "BASE" / "SOUND").glob("BGM*.AWB")):
        if only and sw_awb.stem.upper() not in {o.upper() for o in only}:
            continue
        pc_awb = pc_dir / "SOUND" / sw_awb.name
        if not pc_awb.exists():
            print(f"skip {sw_awb.name}: no PC counterpart")
            continue
        print(f"converting {sw_awb.name} ({len(parse_awb(sw_awb.read_bytes()).entries)} streams) ...")
        reports.append(convert_archive(sw_awb, sw_awb.with_suffix(".ACB"), pc_awb, built, opts, workers))
    (out / "report.json").write_text(json.dumps(reports, indent=2, default=str), encoding="utf-8")

    # one PATCH1.CPK: the game's own PATCH1 contents + every rebuilt ACB/AWB
    sd = out / "sd_card"
    cpk_out = sd / "atmosphere" / "contents" / T.TITLE_ID_SWITCH / "romfs" / "CPK" / "PATCH1.CPK"
    cpk_out.parent.mkdir(parents=True, exist_ok=True)
    args = [T.cricodecs(), cpk_dir / "PATCH1.CPK"]
    for r in reports:
        if r.get("awb"):
            for f in (Path(r["acb"]), Path(r["awb"])):
                args += ["--add", f"{f}=PATCH1/SOUND/{f.name}"]
    T.run(args + ["-f", "cpk", "-q", "-o", cpk_out])
    cfg = sd / "p5r" / "cfg" / "cbt.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(CBT_TOML, encoding="ascii")

    # verify the CPK holds exactly what was built
    listing = T.run_json([T.cricodecs(), cpk_out, "--list", "--json"])
    paths = {it["path"] for it in listing["items"]}
    for r in reports:
        if r.get("awb"):
            for f in (r["acb"], r["awb"]):
                if f"PATCH1/SOUND/{Path(f).name}" not in paths:
                    raise BuildError(f"{Path(f).name} missing from PATCH1.CPK")
    total = sum(r["total"] for r in reports)
    done = sum(r["converted"] for r in reports)
    silent = sum(1 for r in reports for x in r["results"] if x.get("silent"))
    print(f"\n{done}/{total} music streams upgraded ({silent} silent placeholders left as-is); "
          f"{len(paths)} files in PATCH1.CPK "
          f"({cpk_out.stat().st_size / 2**20:.0f} MiB)\nSD card folder: {sd}")
    return sd


def default_workers() -> int:
    return max(1, min((os.cpu_count() or 2) - 2, 6))
