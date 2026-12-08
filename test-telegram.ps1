Set-Location $PSScriptRoot
& .\.venv-telegram\Scripts\python.exe -m unittest -v test_telegram_evidence
exit $LASTEXITCODE
