Set-Location $PSScriptRoot
& .\.venv-telegram\Scripts\python.exe -B -m unittest discover -s tests -v
exit $LASTEXITCODE
