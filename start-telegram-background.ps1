$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$privateData = Join-Path $project 'private-data'
$null = New-Item -ItemType Directory -Force -Path $privateData
$log = Join-Path $project 'private-data\telegram-service.log'
$err = Join-Path $project 'private-data\telegram-service.err.log'
$arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $project 'start-telegram.ps1') + '"'
$process = Start-Process -FilePath 'powershell.exe' -ArgumentList $arguments -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err -PassThru
$null = $process.WaitForExit(5000)
if ($process.HasExited) {
    throw "Bot launcher exited during startup (exit $($process.ExitCode)). Check private-data\telegram-service.err.log locally."
}
Write-Host 'Launcher is running. Telegram readiness is unconfirmed. Verify /status in private chat. Logs: private-data\telegram-service.log'
