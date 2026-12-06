"""Locations of the third-party tools fetched by scripts/setup_tools.ps1, and small run helpers."""
from __future__ import annotations

import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"

# Persona 5 Royal (Switch) HCA keycode, as published in vgmstream's src/meta/hca_keys.h.
# vgmstream tries every known key automatically when decoding; this constant is only
# needed when *encrypting* replacement audio.
P5R_SWITCH_HCA_KEY = 9923540143823782

TITLE_ID_SWITCH = "01005CA01580E000"


class ToolError(RuntimeError):
    pass


def _find(rel_glob: str) -> Path:
    hits = sorted(TOOLS.glob(rel_glob))
    if not hits:
        raise ToolError(f"Tool not found: tools/{rel_glob}. Run scripts\\setup_tools.ps1 first.")
    return hits[0]


@lru_cache(None)
def vgmstream() -> Path:
    return _find("vgmstream/vgmstream-cli.exe")


@lru_cache(None)
def vgaudio() -> Path:
    return _find("vgaudio/VGAudioCli.exe")


@lru_cache(None)
def acbeditor() -> Path:
    return _find("sonicaudiotools/AcbEditor.exe")


@lru_cache(None)
def ffmpeg() -> Path:
    return _find("ffmpeg/*/bin/ffmpeg.exe")


@lru_cache(None)
def cricodecs() -> Path:
    exe = Path(sys.executable).parent / "cricodecs.exe"
    if not exe.exists():
        raise ToolError("cricodecs.exe not found next to the Python interpreter; run from tools\\venv.")
    return exe


def run(args: list, *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    args = [str(a) for a in args]
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise ToolError(f"Command failed ({proc.returncode}): {' '.join(args)}\n{proc.stdout}\n{proc.stderr}")
    return proc


def run_json(args: list) -> dict:
    out = run(args).stdout.strip()
    # tools print progress lines before the JSON on some versions; take the last JSON object
    start = out.rfind("\n{")
    return json.loads(out[start + 1:] if start >= 0 else out)
