# Persona 5 Royal (Switch) audio fix

Fixes two things on a modded Switch (Atmosphère):

1. **Music and sound effects too quiet compared with dialogue.**
2. **Muffled music.** The Switch music is ~128 kbps and cut off around 16 kHz. This rebuilds every music track from the PC version at 256 kbps, full range.

## Volume fix only

1. Download [p5rcbt](https://github.com/Raytwo/p5rcbt/releases/download/v0.1.0/release.zip) and copy its contents to the root of your SD card.
2. Copy this repo's `sd_card` folder contents to the root of your SD card (adds `p5r/cfg/cbt.toml`).

## Volume fix + HQ music

You need P5R on Steam, your own Switch dump of P5R (base + update `.nsp`) and `prod.keys` from your own Switch at `%USERPROFILE%\.switch\prod.keys`. No game files are included here.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\make_hq_music.ps1 -Base "<P5R base>.nsp" -Update "<P5R update>.nsp"
```

Copy everything inside `out\release\sd_card` to the root of your SD card.

To uninstall, delete `atmosphere/contents/01005CA01580E000` and `p5r` from the SD card.
