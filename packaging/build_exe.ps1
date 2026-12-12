<#
.SYNOPSIS
  Build VideoHot native Windows desktop client (.exe + Portable ZIP + Inno Setup installer).

.DESCRIPTION
  Produces a completely clean, self-contained Windows desktop client with zero personal data:
  1. Runs privacy & secret audit (aborts if any personal keys/paths/DBs are present).
  2. Runs Python & Node unit tests.
  3. Generates packaging/icon.ico.
  4. Builds PyInstaller --onedir desktop client (`dist\VideoHot\VideoHot.exe`).
  5. Bundles portable runtime tools into `dist\VideoHot\runtime\`:
     - node.exe (from local Node.js or official Node.js zip)
     - ffmpeg.exe (from local FFmpeg or official essentials build)
     - local-asr (`npm ci --omit=dev`)
     - Optional: `-IncludeModels` bundles ~/.coli/models (SenseVoice INT8 + Silero VAD, ~230 MB)
     - Optional: `-WxChannelZip <path>` extracts clean wx_channel.exe into runtime\wx_channel\
  6. Creates `release\VideoHot-v<ver>-Portable-win64.zip` and
     (if Inno Setup ISCC.exe is installed) `release\VideoHot-v<ver>-Setup.exe`.
#>
param(
    [string]$Python = "python",
    [switch]$SkipTests,
    [switch]$IncludeModels,
    [string]$WxChannelZip = "",
    [string]$WxChannelLicense = "",
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Write-Step([string]$msg) {
    Write-Host "`n==> $msg" -ForegroundColor Cyan
}

# Resolve Python 3.11+ executable
$PyCmd = $Python
if ($Python -eq "python" -and (Get-Command py -ErrorAction SilentlyContinue)) {
    & py -3.11 --version *> $null
    if ($LASTEXITCODE -eq 0) { $PyCmd = "py"; $PyPrefix = @("-3.11") } else { $PyPrefix = @() }
} else {
    $PyPrefix = @()
}

function Invoke-Py([string[]]$PyArgs) {
    & $PyCmd @PyPrefix @PyArgs
    if ($LASTEXITCODE -ne 0) { throw "Python command failed: $($PyArgs -join ' ')" }
}

if (-not $Version) {
    $Version = (& $PyCmd @PyPrefix -c "import sys; sys.path.insert(0, 'webapp'); from app_meta import APP_VERSION; print(APP_VERSION)").Trim()
}
Write-Host "Building VideoHot v$Version (Repo: $RepoRoot)" -ForegroundColor Green

Write-Step "1. Running privacy & cleanliness audit"
Invoke-Py @("packaging\audit_clean.py")

if (-not $SkipTests) {
    Write-Step "2. Running unit tests"
    Invoke-Py @("webapp\test_accounts.py")
    Invoke-Py @("webapp\test_phase2_crud_smart.py")
    Invoke-Py @("webapp\test_intel_and_mcp.py")
    Invoke-Py @("webapp\test_collector_asr.py")
    Invoke-Py @("webapp\test_updater.py")
    if (Get-Command node -ErrorAction SilentlyContinue) {
        & node --test webapp\test_submission.cjs
        if ($LASTEXITCODE -ne 0) { throw "Node tests failed" }
    }
}

Write-Step "3. Generating multi-resolution Windows icon"
Invoke-Py @("packaging\make_icon.py")

Write-Step "4. Building PyInstaller desktop client (--onedir)"
$DistDir = Join-Path $RepoRoot "dist\VideoHot"
$BuildDir = Join-Path $RepoRoot "build"
if (Test-Path $DistDir) { Remove-Item $DistDir -Recurse -Force }
if (Test-Path $BuildDir) { Remove-Item $BuildDir -Recurse -Force }
Invoke-Py @("-m", "PyInstaller", "--noconfirm", "--clean", "packaging\videohot.spec")

if (-not (Test-Path (Join-Path $DistDir "VideoHot.exe"))) {
    throw "PyInstaller build did not produce VideoHot.exe"
}

Write-Step "5. Bundling portable runtimes (node, ffmpeg, local-asr)"
$RuntimeDir = Join-Path $DistDir "runtime"
$NodeDir = Join-Path $RuntimeDir "node"
$FfmpegDir = Join-Path $RuntimeDir "ffmpeg"
$AsrDir = Join-Path $RuntimeDir "local-asr"
New-Item -ItemType Directory -Path $NodeDir, $FfmpegDir, $AsrDir -Force | Out-Null

# 5a. Bundle portable node.exe
$NodeExe = (Get-Command node -ErrorAction SilentlyContinue).Source
if ($NodeExe -and (Test-Path $NodeExe)) {
    Copy-Item $NodeExe (Join-Path $NodeDir "node.exe") -Force
    Write-Host "  Bundled node.exe from $NodeExe"
} else {
    Write-Warning "  node.exe not found on PATH; offline ASR will require Node.js."
}

# 5b. Bundle portable ffmpeg.exe & ffprobe.exe
$FfmpegExe = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $FfmpegExe) {
    $FfmpegExe = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
}
if ($FfmpegExe -and (Test-Path $FfmpegExe)) {
    $FfBin = Split-Path -Parent $FfmpegExe
    Copy-Item $FfmpegExe (Join-Path $FfmpegDir "ffmpeg.exe") -Force
    $Ffprobe = Join-Path $FfBin "ffprobe.exe"
    if (Test-Path $Ffprobe) { Copy-Item $Ffprobe (Join-Path $FfmpegDir "ffprobe.exe") -Force }
    Write-Host "  Bundled ffmpeg.exe from $FfBin"
} else {
    Write-Warning "  ffmpeg.exe not found; audio extraction will require FFmpeg on PATH."
}

# 5c. Bundle clean tools/local-asr dependencies
Copy-Item "tools\local-asr\package.json" $AsrDir -Force
if (Test-Path "tools\local-asr\package-lock.json") {
    Copy-Item "tools\local-asr\package-lock.json" $AsrDir -Force
}
if (Get-Command npm -ErrorAction SilentlyContinue) {
    Push-Location $AsrDir
    try {
        & npm ci --omit=dev --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { & npm install --omit=dev --no-audit --no-fund }
    } finally {
        Pop-Location
    }
    Write-Host "  Installed clean local-asr production dependencies"
}

# 5d. Optional: bundle SenseVoice + Silero VAD models (~230 MB)
if ($IncludeModels) {
    $SrcModels = Join-Path $env:USERPROFILE ".coli\models"
    if (-not (Test-Path $SrcModels)) {
        throw "-IncludeModels requested, but $SrcModels was not found."
    }
    $DstModels = Join-Path $RuntimeDir "models"
    Copy-Item $SrcModels $DstModels -Recurse -Force
    $HasSv = Get-ChildItem $DstModels -Recurse -Filter "model.int8.onnx" -ErrorAction SilentlyContinue | Select-Object -First 1
    $HasVad = Test-Path (Join-Path $DstModels "silero_vad.onnx")
    if (-not $HasSv -or -not $HasVad) {
        throw "-IncludeModels bundle is incomplete in $DstModels (missing model.int8.onnx or silero_vad.onnx)."
    }
    Write-Host "  Bundled offline SenseVoice/VAD models from $SrcModels"
}

# 5e. Optional: bundle clean wx_channel.exe from release zip
if ($WxChannelZip -and (Test-Path $WxChannelZip)) {
    $WxDst = Join-Path $RuntimeDir "wx_channel"
    New-Item -ItemType Directory -Path $WxDst -Force | Out-Null
    Invoke-Py @("-c", "import zipfile, sys; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])", $WxChannelZip, $WxDst)
    if ($WxChannelLicense -and (Test-Path $WxChannelLicense)) {
        Copy-Item $WxChannelLicense (Join-Path $WxDst "LICENSE") -Force
    }
    Write-Host "  Bundled wx_channel from $WxChannelZip"
}

Write-Step "6. Packaging Portable ZIP and Inno Setup Installer"
$ReleaseDir = Join-Path $RepoRoot "release"
New-Item -ItemType Directory -Path $ReleaseDir -Force | Out-Null

# Build Portable ZIP (with portable.flag so data lives in ./data)
$PortableStage = Join-Path $RepoRoot "packaging\staging\VideoHot-v$Version-Portable"
if (Test-Path $PortableStage) { Remove-Item $PortableStage -Recurse -Force }
Copy-Item $DistDir $PortableStage -Recurse -Force
Set-Content -Path (Join-Path $PortableStage "portable.flag") -Value "portable=1`n" -Encoding UTF8
$PortableZip = Join-Path $ReleaseDir "VideoHot-v$Version-Portable-win64.zip"
if (Test-Path $PortableZip) { Remove-Item $PortableZip -Force }
Invoke-Py @("-c", "import os, sys, zipfile; src, dst = sys.argv[1], sys.argv[2]; zf = zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED, compresslevel=6); [zf.write(os.path.join(r, f), os.path.relpath(os.path.join(r, f), src)) for r, _, fs in os.walk(src) for f in fs]; zf.close()", $PortableStage, $PortableZip)
Remove-Item (Join-Path $RepoRoot "packaging\staging") -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "  Created: $PortableZip" -ForegroundColor Green

# Build Inno Setup installer if ISCC.exe is installed
$Iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $Iscc) {
    foreach ($cand in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )) {
        if (Test-Path $cand) { $Iscc = $cand; break }
    }
}
if ($Iscc) {
    & $Iscc "/DAppVersion=$Version" "packaging\installer.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed" }
    Write-Host "  Created: $(Join-Path $ReleaseDir "VideoHot-v$Version-Setup.exe")" -ForegroundColor Green
} else {
    Write-Warning "  Inno Setup 6 (ISCC.exe) not installed locally; skipped Setup.exe (GitHub Actions will build it automatically)."
}

Write-Host "`nDone! Test the native desktop client directly at:" -ForegroundColor Green
Write-Host "  $(Join-Path $DistDir 'VideoHot.exe')" -ForegroundColor Yellow
