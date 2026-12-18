$ErrorActionPreference = 'Stop'
$projectDir = Split-Path $PSScriptRoot -Parent
$runtimeDir = Join-Path $projectDir '.venv-accounts'
$pythonCmd = $null
$candidates = @(
    @{ Exe = 'py'; Args = @('-3.11') },
    @{ Exe = 'py'; Args = @('-3') },
    @{ Exe = 'python'; Args = @() }
)
foreach ($cand in $candidates) {
    if (-not (Get-Command $cand.Exe -ErrorAction SilentlyContinue)) { continue }
    $prevPref = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $probe = & $cand.Exe @($cand.Args) -c 'import sys; print(1 if sys.version_info >= (3, 11) else 0)' 2>$null
        if ($LASTEXITCODE -eq 0 -and ("$($probe | Select-Object -Last 1)").Trim() -eq '1') {
            $pythonCmd = $cand
            break
        }
    } catch {
    } finally {
        $ErrorActionPreference = $prevPref
    }
}
if (-not $pythonCmd) {
    throw 'Python 3.11 or newer is required (tried: py -3.11, py -3, python). Please install Python 3.11+ and retry.'
}
& $pythonCmd.Exe @($pythonCmd.Args) -m venv $runtimeDir
if ($LASTEXITCODE -ne 0) { throw 'Unable to create Python environment' }
& (Join-Path $runtimeDir 'Scripts/python.exe') -m pip install 'f2==0.0.1.7' 'playwright'
if ($LASTEXITCODE -ne 0) { throw 'Unable to install f2 and playwright' }
