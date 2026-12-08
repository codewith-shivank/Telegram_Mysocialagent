$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))"
if ($LASTEXITCODE) { throw 'Python 3.11 or newer is required.' }
if (!(Test-Path .venv-telegram/Scripts/python.exe)) {
    py -3 -m venv .venv-telegram
    if ($LASTEXITCODE) { throw 'Virtual environment creation failed.' }
}
$python = '.\.venv-telegram\Scripts\python.exe'
& $python -m pip install -r requirements-telegram.txt
if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
if (!(Test-Path .env.telegram)) { Copy-Item .env.telegram.example .env.telegram }
& $python telegram_evidence.py --init
if ($LASTEXITCODE) { throw 'Database initialization failed.' }
& $python -m pip check
exit $LASTEXITCODE
