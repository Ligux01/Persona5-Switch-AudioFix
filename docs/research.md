# Technical research notes

Status: tooling built and self-tested on synthetic audio. **No game files analysed yet.**
Everything below marked *to verify* needs the real dumps.

## Audio format (both platforms)

P5R uses CRI ADX2 audio:

| Piece | What it is | Notes |
|---|---|---|
| `.cpk` | CRI archive the game reads from | Switch: `romfs/CPK/ALL_USEU.CPK`, `romfs/CPK/PATCH1.CPK`. Entries are under top folders such as `BASE/`, `SOUND/`, `MOVIE/`. |
| `.acb` | Cue sheet (@UTF table): cue IDs/names, waveform table, loop flags, sample counts, DSP/AISAC parameters | Streaming ACBs keep a **copy of their AWB's header** (`StreamAwbAfs2Header`) and may keep a hash. |
| `.awb` | AFS2 waveform bank: IDs + offset table + raw HCA streams | Header has a 16-bit **subkey** mixed into the HCA key. |
| `.hca` | CRI's MDCT codec, 1024-sample frames, CBR | Header is never encrypted; frames use cipher type 56 when keyed. |

**Switch HCA key:** `9923540143823782` (`0x002341683D2FDBA6`), listed by vgmstream under
"Persona 5 Royal (Switch)". ShrineFox's docs say the Switch keys differ from earlier releases.
vgmstream tries every known key on its own, so decoding needs no setup. The key only matters for
*encrypting* replacements (`--key`, default already set).

## Why HCA can sound muffled: the header shows it

An HCA frame codes 128 bands, each covering `(sample_rate / 2) / 128` Hz. The `comp` header chunk records:

- `base_band_count`: bands coded independently on every channel.
- `stereo_band_count`: further bands where the second channel is intensity stereo (derived from the first).
- `total_band_count`, `bands_per_hfr_group`: everything above base+stereo is **HFR**, which is
  *synthesised* noise shaped from lower bands, not real content.

So `coded_bandwidth = (base + stereo) × sr/256` is the real treble limit of an asset, and it falls as
bitrate falls. For example, VGAudio at 96 kbps / 48 kHz stereo gives 12.0 kHz coded (6 kHz fully
discrete stereo), with HFR noise filling 12 to 24 kHz. At 320 kbps it codes the full 24 kHz.
`p5ra headers` reads this for every stream in a dump without decoding.

A level-only spectrum misses this, because HFR noise fills the top octave with energy. `p5ra compare` therefore
also computes **coherence** against a reference decode. Real content stays coherent and synthesised
treble drops to ~0. In the self-test the coherence cliff landed at 11.5 kHz for the 12.0 kHz header.

## Hypotheses and how each is tested

| # | Hypothesis | Evidence that confirms it | Command |
|---|---|---|---|
| H1 | Lower HCA bitrate on Switch | Lower `bitrate` and `coded_bandwidth_hz` than PC for the same cue | `headers` on both dumps |
| H2 | Reduced sample rate | `sample_rate` 32000/44100 vs 48000 | `headers` |
| H3 | Different master or mix (EQ, limiting) | Spectral difference *below* the coded bandwidth; LUFS/DR differences; correlation < ~0.99 | `compare` |
| H4 | Runtime processing (ACB cue filters/AISAC, bus DSP, volume categories, output resampling) | Assets match (H1-H3 false) yet the console still sounds dull. ACB parameter tables differ between platforms | diff ACB tables; capture-card recording vs asset decode |

H4 is the only one an asset swap can't fix. The proof-of-concept tests it directly: put a full-bandwidth
encode into the Switch build. If the console output (captured over HDMI) is still band-limited, the cause is at runtime.

## Mod delivery on Switch (title ID `01005CA01580E000`)

1. **p5rcbt** (Raytwo, Skyline plugin) reads loose files from `sd:/p5r/bind/<Mod>/`. Bind folders
   drop the CPK top folder (`SOUND/BGM.AWB` becomes `bind/<Mod>/BGM.AWB`, *to verify against the real layout*).
   **Works only with game version 1.0.2.** To remove the mod, delete the folder. This is the easiest route for the PoC.
2. **Plain LayeredFS:** `sd:/atmosphere/contents/01005CA01580E000/romfs/CPK/PATCH1.CPK`. This must be a
   rebuilt PATCH1 holding the original PATCH1 contents plus our files (the job Aemulus does). To remove it,
   delete the file. *Not built yet; needs the real PATCH1.CPK.*

The original game files are never modified in either case: LayeredFS overlays files at runtime.

## Toolchain (pinned in `scripts/setup_tools.ps1`)

| Tool | Version | Role |
|---|---|---|
| vgmstream-cli | r2168 | Reference decoder (knows the keys); independent check of every output |
| VGAudio | 2.2.1 | HCA encoder (loop points, bitrate/quality). Note: exits 0 on error, and drops audio after the loop end |
| cricodecs | 1.2.0 | CPK list/extract, HCA type-56 encryption with subkey, AWB entry replacement. Partly AI-written upstream, so every output it makes is re-verified with vgmstream |
| SonicAudioTools AcbEditor | 1.0.1 | Community-standard ACB/AWB repacker; manual fallback |
| FFmpeg (soxr) | 8.1 | High-quality resampling |
| PersonaVoiceClipEditor | not installed | Same VGAudio/AcbEditor stack with a GUI; useful later for voice batches |

## Risks and open questions

- **Game version.** Need the user's update version for p5rcbt (1.0.2 only).
- **ACB metadata.** If a replacement changes the sample count (VGAudio trims after the loop end), the ACB
  `Waveform.NumSamples` may need updating. The build warns when this happens. *Check against real ACBs.*
- **ACB hash.** The build patches a mirrored AWB header and an MD5 of the AWB if it finds them. Whether P5R's ACBs
  carry other hashes is *to verify*.
- **File size.** A higher bitrate makes the AWB bigger. Streaming should cope, but this is untested on hardware.
- **PC asset quality is unknown.** If PC is *also* low bitrate, the "high-quality source" has to come from the
  user's own lossless soundtrack purchase instead (`build --source` takes any WAV/FLAC and aligns it automatically).
