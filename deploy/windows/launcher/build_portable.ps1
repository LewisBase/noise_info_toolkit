param(
  [string]$SourceDir = "D:\src\noise_info_toolkit",
  [string]$PythonEmbedZip = "D:\build\python-3.11.9-embed-amd64.zip",
  [string]$OutputDir = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path "dist\portable"),
  # Python 3.11 used to build the launcher (PyInstaller). Empty => "py -3.11".
  [string]$PythonExe = "",
  # Path to uv.exe. Empty => look up "uv" on PATH.
  [string]$UvExe = "",
  [switch]$SkipLauncherBuild,
  [switch]$SkipSmoke
)
$ErrorActionPreference = "Stop"
Write-Host "Building portable Noise Toolkit"
Write-Host "Source: $SourceDir"
Write-Host "Python: $PythonEmbedZip"
Write-Host "Output: $OutputDir"

$pyExe = if ($PythonExe) { $PythonExe } else { "py" }
$pyArgs = if ($PythonExe) { @() } else { @("-3.11") }
$uv = $UvExe
if (-not $uv) {
  $uvCommand = Get-Command uv -ErrorAction SilentlyContinue
  if ($uvCommand) { $uv = $uvCommand.Source }
}

if (-not (Test-Path "$SourceDir\pyproject.toml")) {
  throw "SourceDir does not contain pyproject.toml: $SourceDir"
}
if (-not (Test-Path "$SourceDir\uv.lock")) {
  throw "SourceDir does not contain uv.lock: $SourceDir"
}
if (-not (Test-Path $PythonEmbedZip)) {
  throw "Windows embeddable Python zip not found: $PythonEmbedZip"
}
if (-not $uv) {
  throw "uv is required on the BUILD machine (pass -UvExe or put uv on PATH)."
}

if (Test-Path $OutputDir) {
  try {
    Remove-Item $OutputDir -Recurse -Force -ErrorAction Stop
  }
  catch {
    # Antivirus / indexers can hold handles on thousands of files for a while.
    # Rename instead of failing the build; the stale copy can be deleted later.
    $stale = Join-Path (Split-Path $OutputDir -Parent) (
      (Split-Path $OutputDir -Leaf) + ".stale-" +
      [guid]::NewGuid().ToString("N").Substring(0, 8))
    Rename-Item -Path $OutputDir -NewName (Split-Path $stale -Leaf)
    Write-Warning "Output dir was locked by another process; renamed to $stale"
  }
}
New-Item -ItemType Directory -Force $OutputDir | Out-Null
New-Item -ItemType Directory -Force "$OutputDir\runtime" | Out-Null
New-Item -ItemType Directory -Force "$OutputDir\config" | Out-Null
New-Item -ItemType Directory -Force "$OutputDir\log" | Out-Null

# Application source only; never ship .git, test data or local databases.
foreach ($item in @("app", "deploy", "doc", "tools")) {
  if (Test-Path (Join-Path $SourceDir $item)) {
    Copy-Item (Join-Path $SourceDir $item) $OutputDir -Recurse -Force
  }
}
foreach ($file in @("LICENSE", "NOTICE", "pyproject.toml", "uv.lock", "RELEASE_NOTES.md", "RELEASING.md", ".env.example", "README.md")) {
  if (Test-Path (Join-Path $SourceDir $file)) {
    Copy-Item (Join-Path $SourceDir $file) $OutputDir -Force
  }
}
foreach ($dir in @("Database", "audio_events", "exports", "temp", "trash")) {
  New-Item -ItemType Directory -Force (Join-Path $OutputDir $dir) | Out-Null
}

# Portable embedded CPython.
Expand-Archive -Path $PythonEmbedZip -DestinationPath "$OutputDir\runtime" -Force
$pth = Get-ChildItem "$OutputDir\runtime" -Filter "python*._pth" | Select-Object -First 1
if (-not $pth) { throw "python*._pth not found in embedded Python" }
$pthLines = Get-Content $pth.FullName
$pthLines = $pthLines | Where-Object { $_ -notmatch '^\s*#\s*import site\s*$' }
$pthLines += "Lib\site-packages"
$pthLines += "import site"
Set-Content -Path $pth.FullName -Value $pthLines -Encoding ascii

# The embeddable interpreter ignores PYTHONPATH (python311._pth => isolated
# mode).  Streamlit executes app\web\streamlit_app.py with sys.path[0] set to
# app\web, so "import app" would fail; append the install root at start-up.
$sitecustomize = @'
# -*- coding: utf-8 -*-
"""Append the portable install root to sys.path (embedded CPython ignores PYTHONPATH)."""
import sys
from pathlib import Path

_root = Path(sys.prefix).resolve().parent
if _root.is_dir() and str(_root) not in sys.path:
    sys.path.append(str(_root))
'@
Set-Content -Path "$OutputDir\runtime\sitecustomize.py" -Value $sitecustomize -Encoding ascii

$site = "$OutputDir\runtime\Lib\site-packages"
New-Item -ItemType Directory -Force $site | Out-Null
Write-Host "Installing runtime packages into $site"
& $uv export --project $SourceDir --locked --no-dev --no-emit-project `
  --format requirements-txt --output-file "$OutputDir\requirements-field.txt" --no-header > $null
if ($LASTEXITCODE -ne 0) { throw "uv.lock is missing or out of date" }
# --python pins resolution to the embedded 3.11 interpreter, so cp311 wheels
# are selected even when the build machine also has other Python versions.
& $uv pip install --target $site --python "$OutputDir\runtime\python.exe" `
  --link-mode copy --only-binary :all: --require-hashes -r "$OutputDir\requirements-field.txt"
if ($LASTEXITCODE -ne 0) { throw "uv pip install failed" }

if (-not $SkipSmoke) {
  Write-Host "Smoke-testing the portable runtime"
  & "$OutputDir\runtime\python.exe" -c "from app import __version__; print(__version__); import fastapi, uvicorn, streamlit, nptdms, soundfile, numpy, scipy, pandas, sqlalchemy; print('runtime imports ok')"
  if ($LASTEXITCODE -ne 0) { throw "portable runtime import smoke test failed" }
}

if (-not $SkipLauncherBuild) {
  Write-Host "Building NoiseToolkit.exe (launcher only; Streamlit stays external)"
  & $pyExe @pyArgs -m pip install pyinstaller==6.16.0
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller installation failed" }
  $work = Join-Path $env:TEMP ("nit-pyinstaller-" + [guid]::NewGuid().ToString("N"))
  & $pyExe @pyArgs -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name NoiseToolkit --distpath $OutputDir --workpath $work `
    --specpath $work "$PSScriptRoot\noise_toolkit_launcher.py"
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
  Remove-Item $work -Recurse -Force
  if (-not (Test-Path "$OutputDir\NoiseToolkit.exe")) {
    throw "NoiseToolkit.exe was not produced in $OutputDir"
  }
}

$sizeMb = [math]::Round((Get-ChildItem $OutputDir -Recurse -File |
  Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "Portable build complete: $OutputDir ($sizeMb MB)"
Write-Host "Run $OutputDir\NoiseToolkit.exe on a Windows target; no Python/GitHub needed."
