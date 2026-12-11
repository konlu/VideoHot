$ErrorActionPreference = 'Stop'
$projectDir = Split-Path $PSScriptRoot -Parent
$runtimeDir = Join-Path $projectDir '.venv-accounts'
py -3.11 -m venv $runtimeDir
if ($LASTEXITCODE -ne 0) { throw 'Unable to create Python environment' }
& (Join-Path $runtimeDir 'Scripts/python.exe') -m pip install 'f2==0.0.1.7' 'playwright'
if ($LASTEXITCODE -ne 0) { throw 'Unable to install f2 and playwright' }
