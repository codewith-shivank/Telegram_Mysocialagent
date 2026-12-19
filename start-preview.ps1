param([int]$Port = 8765)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
Write-Host "Northstar preview: http://127.0.0.1:$Port (Ctrl+C to stop)"
& .\.venv-telegram\Scripts\python.exe -m http.server $Port --bind 127.0.0.1 --directory ui
