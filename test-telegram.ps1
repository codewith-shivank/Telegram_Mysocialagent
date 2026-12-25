Set-Location $PSScriptRoot
# Tests use isolated mongomock databases (requirements-dev.txt) or a dedicated
# throwaway database on the MongoDB named by MONGODB_URI. Never a production DB.
& .\.venv-telegram\Scripts\python.exe -m pip install -q -r requirements-dev.txt
& .\.venv-telegram\Scripts\python.exe -B -m unittest discover -s tests -v
exit $LASTEXITCODE
