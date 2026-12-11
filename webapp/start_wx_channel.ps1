param(
    [string]$HelperExe = '',
    [string]$ConfigFile = ''
)
$ErrorActionPreference = 'Stop'
if ($HelperExe -and (Test-Path -LiteralPath $HelperExe)) {
    $helperExe = (Resolve-Path -LiteralPath $HelperExe).Path
    $helperDir = Split-Path -Parent $helperExe
} else {
    $helperDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'tools\wx_channel-v5.7.9\app'
    $helperExe = Join-Path $helperDir 'wx_channel.exe'
}
$configFile = if ($ConfigFile -and (Test-Path -LiteralPath $ConfigFile)) {
    (Resolve-Path -LiteralPath $ConfigFile).Path
} else {
    Join-Path $helperDir 'config.yaml'
}

if (-not (Test-Path -LiteralPath $helperExe)) {
    Write-Host 'WeChat Channels helper is not installed.'
    exit 0
}

$listening = Get-NetTCPConnection -LocalPort 2026 -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    $status = Invoke-RestMethod 'http://127.0.0.1:2026/api/channels/status' -TimeoutSec 5
    if ($status.data.runtime.injection.started) { exit 0 }
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $argStr = '-NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '" -HelperExe "' + $helperExe + '"'
    if ($ConfigFile -and (Test-Path -LiteralPath $ConfigFile)) {
        $argStr += ' -ConfigFile "' + $configFile + '"'
    }
    Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -ArgumentList $argStr -Wait
    exit $LASTEXITCODE
}
if ($listening) {
    $process = Get-Process -Id $listening.OwningProcess
    if ([IO.Path]::GetFullPath($process.Path) -ne [IO.Path]::GetFullPath($helperExe)) {
        throw 'Helper port is owned by another program; no process was stopped.'
    }
    Stop-Process -Id $process.Id
    Start-Sleep -Seconds 1
}
$procArgs = if (Test-Path -LiteralPath $configFile) { '--config "' + $configFile + '"' } else { '' }
if ($procArgs) {
    Start-Process -FilePath $helperExe -ArgumentList $procArgs -WorkingDirectory $helperDir -WindowStyle Hidden
} else {
    Start-Process -FilePath $helperExe -WorkingDirectory $helperDir -WindowStyle Hidden
}
Write-Host 'Helper started. Open Channels in desktop WeChat to connect automatically.'
