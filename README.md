# P5R Switch audio restoration

Tools to measure why Persona 5 Royal's Switch audio sounds muffled, then rebuild individual tracks at higher
quality as a removable Atmosphère mod. No game audio is stored in this repo. Everything runs on files you dump
from copies you own.

See [docs/research.md](docs/research.md) for the format notes, hypotheses and risks.

## Setup (once)

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_tools.ps1
.\tools\venv\Scripts\python.exe -I .\scripts\selftest.py     # should end with ALL PASSED
```

Everything is installed inside `tools\` (git-ignored), including Python, and nothing system-wide.

> Keep game dumps **outside OneDrive** (e.g. `C:\P5R-Audio-Data\`). They are many GB, and copyrighted
> files shouldn't sync to the cloud. All commands take explicit paths.

## Workflow

```powershell
# 1. Pull only the audio out of each version's CPKs (keeps folder paths)
.\p5ra.ps1 cpk C:\P5R-Audio-Data\switch\romfs\CPK\ALL_USEU.CPK              # list
.\p5ra.ps1 cpk C:\P5R-Audio-Data\switch\romfs\CPK\ALL_USEU.CPK -o C:\P5R-Audio-Data\switch_audio
.\p5ra.ps1 cpk C:\P5R-Audio-Data\switch\romfs\CPK\PATCH1.CPK   -o C:\P5R-Audio-Data\switch_audio_patch

# 2. Codec settings for every stream (bitrate, real coded bandwidth, HFR, cipher, loops)
.\p5ra.ps1 headers C:\P5R-Audio-Data\switch_audio --csv out\switch_headers.csv
.\p5ra.ps1 headers C:\P5R-Audio-Data\pc_audio     --csv out\pc_headers.csv

# 3. Find Beneath the Mask (cue names come from the .acb next to the .awb)
.\p5ra.ps1 list C:\P5R-Audio-Data\switch_audio\SOUND\BGM.AWB --grep mask

# 4. Decode the same cue from both versions and compare
.\p5ra.ps1 decode <switch .awb> -s <N> -o out\btm_switch.wav
.\p5ra.ps1 decode <pc file>     -s <M> -o out\btm_pc.wav
.\p5ra.ps1 compare out\btm_switch.wav out\btm_pc.wav -o out\compare_btm

# 5. Build the replacement into COPIES of the AWB/ACB (aligns, keeps loops, re-encrypts, verifies)
.\p5ra.ps1 build --source out\btm_pc.wav --container <switch .awb> --index <N-1> --acb <switch .acb> `
                 --bitrate 256000 -o out\build_btm

# 6. Lay it out as a removable p5rcbt mod
.\p5ra.ps1 package --name BeneathTheMaskHQ --file out\build_btm\BGM.AWB=SOUND/BGM.AWB `
                   --file out\build_btm\BGM.ACB=SOUND/BGM.ACB
```

`list`/`decode` subsong numbers are 1-based. `build --index` is the 0-based AWB entry (`list` prints both).

## What `build` checks before writing anything

- The source lines up with the original (cross-correlation; refuses if correlation < 0.5).
- The replacement's loop points, channel count and sample rate match the original.
- It is encrypted with the right key + AWB subkey: vgmstream decodes the stream from the new AWB bit-identical to the plain encode.
- Every other AWB entry is byte-identical, and IDs, alignment and subkey are unchanged.
- The ACB copy's mirrored AWB header (and MD5, if present) are updated.
- The input files are never written to.

## Layout

```
p5ra/            toolkit (python -m p5ra)
  criformats.py  HCA header + AFS2 parsers (read-only)
  analysis.py    loudness (BS.1770), DR, spectrum, bandwidth
  compare.py     alignment, spectral diff, coherence, plots + markdown report
  build.py       encode / encrypt / splice / verify
  package.py     p5rcbt mod layout + INSTALL.md
scripts/         setup_tools.ps1, selftest.py
docs/            research notes
tools/ work/ out/   (git-ignored)
```
