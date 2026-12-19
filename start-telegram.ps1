$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$mutex = New-Object System.Threading.Mutex($false, 'Local\PrivateTelegramEvidenceBot')
try {
    try { $acquired = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $acquired = $true }
    if (!$acquired) { throw 'A Telegram evidence bot is already running.' }
    Write-Host 'Starting private Telegram polling. Press Ctrl+C to stop.'
    & .\.venv-telegram\Scripts\python.exe -B telegram_evidence.py
    exit $LASTEXITCODE
} finally { if ($acquired) { $mutex.ReleaseMutex() }; $mutex.Dispose() }
