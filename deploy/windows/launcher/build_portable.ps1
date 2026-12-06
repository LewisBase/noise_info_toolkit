param(
  [string]$SourceDir = "D:\src\noise_info_toolkit",
  [string]$PythonEmbedZip = "D:\build\python-3.11.9-embed-amd64.zip",
  [string]$OutputDir = (Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path "dist\portable"),
  [switch]$SkipLauncherBuild
)
$ErrorActionPreference = "Stop"
Write-Host "Building portable Noise Toolkit"
Write-Host "Source: $SourceDir"
Write-Host "Python: $PythonEmbedZip"
Write-Host "Output: $OutputDir"

if (-not (Test-Path "$SourceDir\pyproject.toml")) {
  throw "SourceDir does not contain pyproject.toml: $SourceDir"
}
if (-not (Test-Path $PythonEmbedZip)) {
  throw "Windows embeddable Python zip not found: $PythonEmbedZip"
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  throw "uv is required on the BUILD machine (not the target)."
}

if (Test-Path $OutputDir) { Remove-Item $OutputDir -Recurse -Force }
New-Item -ItemType Directory -Force $OutputDir | Out-Null
New-Item -ItemType Directory -Force "$OutputDir\runtime" | Out-Null
New-Item -ItemType Directory -Force "$OutputDir\config" | Out-Null
New-Item -ItemType Directory -Force "$OutputDir\logs" | Out-Null

# Application source only; never ship .git, test data or local databases.
foreach ($item in @("app", "deploy", "doc", "tools")) {
  if (Test-Path (Join-Path $SourceDir $item)) {
    Copy-Item (Join-Path $SourceDir $item) $OutputDir -Recurse -Force
  }
}
foreach ($file in @("pyproject.toml", "uv.lock", "requirements-field.txt", ".env.example", "README.md")) {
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

$site = "$OutputDir\runtime\Lib\site-packages"
New-Item -ItemType Directory -Force $site | Out-Null
Write-Host "Installing runtime packages into $site"
& uv pip install --target $site -r "$SourceDir\requirements-field.txt"
if ($LASTEXITCODE -ne 0) { throw "uv pip install failed" }

if (-not $SkipLauncherBuild) {
  Write-Host "Building NoiseToolkit.exe (launcher only; Streamlit stays external)"
  & py -3.11 -m pip install --upgrade pyinstaller
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller installation failed" }
  $work = Join-Path $env:TEMP ("nit-pyinstaller-" + [guid]::NewGuid().ToString("N"))
  & py -3.11 -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name NoiseToolkit --distpath $OutputDir --workpath $work `
    --specpath $work "$PSScriptRoot\noise_toolkit_launcher.py"
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
  Remove-Item $work -Recurse -Force
}

Write-Host "Portable build complete: $OutputDir"
Write-Host "Run $OutputDir\NoiseToolkit.exe on a Windows target; no Python/GitHub needed."
