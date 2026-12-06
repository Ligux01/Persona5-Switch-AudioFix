# Fetches pinned third-party tools into .\tools and builds a local Python env.
# Everything lands inside the project folder; nothing is installed system-wide.
# Re-running is safe: anything already present is skipped.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is very slow with the progress bar on

$Root  = Split-Path -Parent $PSScriptRoot
$Tools = Join-Path $Root 'tools'
$Dl    = Join-Path $Tools '_downloads'
New-Item -ItemType Directory -Force $Tools, $Dl | Out-Null

# name, url, kind (exe | zip | 7z), target folder
$Pins = @(
  @('uv',         'https://github.com/astral-sh/uv/releases/download/0.13.13/uv-x86_64-pc-windows-msvc.zip', 'zip', 'uv'),
  @('vgmstream',  'https://github.com/vgmstream/vgmstream/releases/download/r2168/vgmstream-win64.zip',     'zip', 'vgmstream'),
  @('VGAudioCli', 'https://github.com/Thealexbarney/VGAudio/releases/download/v2.2.1/VGAudioCli.exe',       'exe', 'vgaudio'),
  @('SonicAudioTools', 'https://github.com/blueskythlikesclouds/SonicAudioTools/releases/download/v1.0.1/SonicAudioTools.7z', '7z', 'sonicaudiotools'),
  @('hactool',    'https://github.com/SciresM/hactool/releases/download/1.4.0/hactool-1.4.0-win.zip', 'zip', 'hactool'),
  @('ffmpeg',    'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-8.1.zip', 'zip', 'ffmpeg')
)

$script:Pending7z = @()
foreach ($p in $Pins) {
  $name, $url, $kind, $dir = $p
  $dest = Join-Path $Tools $dir
  if (Test-Path $dest) { Write-Host "[skip] $name"; continue }
  $file = Join-Path $Dl ([IO.Path]::GetFileName($url))
  Write-Host "[get ] $name  <- $url"
  Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing
  New-Item -ItemType Directory -Force $dest | Out-Null
  switch ($kind) {
    'exe' { Copy-Item $file $dest }
    'zip' { Expand-Archive -Path $file -DestinationPath $dest -Force }
    '7z'  { $script:Pending7z += ,@($file, $dest) }
  }
}

# Python env (Python itself is installed into tools\python, not system-wide)
$uv = Get-ChildItem -Recurse -Filter uv.exe (Join-Path $Tools 'uv') | Select-Object -First 1 -ExpandProperty FullName
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools 'python'
$env:UV_CACHE_DIR          = Join-Path $Tools '_uvcache'
$Venv = Join-Path $Tools 'venv'
if (-not (Test-Path $Venv)) {
  & $uv venv --python 3.12 --managed-python $Venv
}
& $uv pip install --python (Join-Path $Venv 'Scripts\python.exe') -r (Join-Path $Root 'requirements.txt')

# SonicAudioTools ships as .7z with a BCJ2 filter (py7zr can't read it);
# Windows' built-in bsdtar (libarchive) can.
foreach ($pair in $script:Pending7z) {
  & "$env:SystemRoot\System32\tar.exe" -xf $pair[0] -C $pair[1]
  if ($LASTEXITCODE -ne 0) { throw "tar failed on $($pair[0])" }
}

Write-Host "`nTools ready. Run: .\scripts\check_tools.ps1"
