# Runs the toolkit with the project's own Python env:  .\p5ra.ps1 headers <path>
$env:PYTHONPATH = $PSScriptRoot
& "$PSScriptRoot\tools\venv\Scripts\python.exe" -m p5ra @args
exit $LASTEXITCODE
