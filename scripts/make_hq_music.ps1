# One command: builds the volume fix + HQ music SD card folder from YOUR OWN game files.
#   .\scripts\make_hq_music.ps1 -Base "<P5R base>.nsp" -Update "<P5R update>.nsp"
# Needs: prod.keys from your own Switch at %USERPROFILE%\.switch\prod.keys, and P5R on Steam (PC).
# Result: out\release\sd_card  -> copy everything inside it to the root of your SD card.
param(
  [Parameter(Mandatory)] [string]$Base,
  [string]$Update,
  [string]$PcCpk = "C:\Program Files (x86)\Steam\steamapps\common\P5R\CPK",
  [string]$Out = "out\release"
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
if (-not (Test-Path (Join-Path $PcCpk 'BASE.CPK'))) { throw "PC game not found: $PcCpk\BASE.CPK (pass -PcCpk <your P5R\CPK folder>)" }

Write-Host "== 1/4 tools"
& "$PSScriptRoot\setup_tools.ps1"

Write-Host "== 2/4 Switch game files"
if (-not (Test-Path 'data\switch\romfs\CPK\ALL_USEU.CPK')) {
  $a = @{ Base = $Base }; if ($Update) { $a.Update = $Update }
  & "$PSScriptRoot\extract_switch.ps1" @a
}

Write-Host "== 3/4 converting music (takes a while)"
& "$Root\p5ra.ps1" make-mod --switch-romfs data\switch\romfs --pc-cpk $PcCpk -o $Out
if ($LASTEXITCODE) { throw "make-mod failed" }

Write-Host "== 4/4 p5rcbt (volume fix plugin by Raytwo, downloaded from its GitHub release)"
$zip = Join-Path $Root 'tools\_downloads\p5rcbt-v0.1.0.zip'
if (-not (Test-Path $zip)) {
  Invoke-WebRequest 'https://github.com/Raytwo/p5rcbt/releases/download/v0.1.0/release.zip' -OutFile $zip -UseBasicParsing
}
$sd = Join-Path $Out 'sd_card'
$tmp = Join-Path $Root 'tools\_p5rcbt_unpack'
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Expand-Archive $zip $tmp
Copy-Item -Recurse -Force (Join-Path $tmp '*') $sd
Remove-Item -Recurse -Force $tmp
Copy-Item -Force (Join-Path $Root 'sd_card\p5r\cfg\cbt.toml') (Join-Path $sd 'p5r\cfg\cbt.toml')

Write-Host "`nDone. Copy everything inside $(Resolve-Path $sd) to the root of your SD card."
