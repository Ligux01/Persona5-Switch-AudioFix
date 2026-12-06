# Extracts the P5R Switch RomFS (base + update applied) from your own NSP dumps.
# Needs prod.keys dumped from your own console (Lockpick_RCM) at %USERPROFILE%\.switch\prod.keys
#   .\scripts\extract_switch.ps1 -Base "Switch Rom\...[v0].nsp" -Update "Switch Rom\...v65536.nsp"
# hactool's stderr is discarded on purpose: its "Failed to match key" warnings echo key VALUES.
param(
  [Parameter(Mandatory)] [string]$Base,
  [string]$Update,
  [string]$Out = "data\switch",
  [string]$Keys = "$env:USERPROFILE\.switch\prod.keys"
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$hac = Join-Path $Root 'tools\hactool\hactool.exe'
if (-not (Test-Path $Keys)) { throw "prod.keys not found at $Keys (dump it from your Switch with Lockpick_RCM)" }

function Invoke-Hac([string[]]$HacArgs) {
  # stdout only; stderr (key warnings) is discarded by cmd before PowerShell sees it
  $quoted = (@($hac, '-k', $Keys) + $HacArgs | ForEach-Object { '"' + $_ + '"' }) -join ' '
  $out = cmd /c "$quoted 2>nul" | Out-String
  return @{ Out = $out; Code = $LASTEXITCODE }
}

function Expand-Nsp([string]$nsp, [string]$dir) {
  if ((Test-Path $dir) -and (Get-ChildItem $dir -Filter *.nca)) { Write-Host "[skip] $dir already unpacked"; return }
  New-Item -ItemType Directory -Force $dir | Out-Null
  $r = Invoke-Hac @('-t', 'pfs0', "--outdir=$dir", $nsp)
  if ($r.Code) { throw "hactool could not unpack $nsp" }
}

# Encrypted title key from the NSP's ticket (titlekey crypto); $null when the NCA uses standard crypto
function Get-TitleKey([string]$dir) {
  $t = Get-ChildItem $dir -Filter *.tik | Select-Object -First 1
  if (-not $t) { return $null }
  $b = [IO.File]::ReadAllBytes($t.FullName)
  return -join ($b[0x180..0x18F] | ForEach-Object { $_.ToString('x2') })
}

function Find-ProgramNca([string]$dir, $titleKey) {
  foreach ($n in Get-ChildItem $dir -Filter *.nca | Where-Object Name -notlike '*.cnmt.nca' | Sort-Object Length -Descending) {
    $a = @($n.FullName); if ($titleKey) { $a = @("--titlekey=$titleKey") + $a }
    if ((Invoke-Hac $a).Out -match 'Content Type:\s+Program') { return $n.FullName }
  }
  throw "no Program NCA found in $dir (keys too old for this title?)"
}

$tmp = Join-Path $Out '_nsp'
$romfs = Join-Path $Out 'romfs'
Expand-Nsp $Base (Join-Path $tmp 'base')
$baseNca = Find-ProgramNca (Join-Path $tmp 'base') (Get-TitleKey (Join-Path $tmp 'base'))
Write-Host "base program NCA: $([IO.Path]::GetFileName($baseNca))"

$a = @("--romfsdir=$romfs")
if ($Update) {
  Expand-Nsp $Update (Join-Path $tmp 'update')
  $tk = Get-TitleKey (Join-Path $tmp 'update')
  $updNca = Find-ProgramNca (Join-Path $tmp 'update') $tk
  Write-Host "update program NCA: $([IO.Path]::GetFileName($updNca)) (title key from ticket: $([bool]$tk))"
  $a += @("--basenca=$baseNca")
  if ($tk) { $a += @("--titlekey=$tk") }
  $a += @($updNca)
} else {
  $a += @($baseNca)
}
Write-Host "extracting RomFS -> $romfs (several minutes)"
$r = Invoke-Hac $a
if ($r.Code -or -not (Test-Path $romfs)) { throw "RomFS extraction failed" }
Get-ChildItem -Recurse $romfs -Filter *.CPK | Select-Object FullName, Length | Format-Table -AutoSize | Out-String -Width 200
