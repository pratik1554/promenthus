# Build everything, then start the Promenthus API server.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

& "$PSScriptRoot\build.ps1"

Write-Host "Starting Promenthus API on http://127.0.0.1:8300 ..."
Push-Location "$root\routing"
try {
    python -m promenthus.api
}
finally {
    Pop-Location
}
