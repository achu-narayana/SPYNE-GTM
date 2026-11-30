# Starts the whole platform on one address: http://127.0.0.1:8000
# Builds the frontend first when it has never been built or its source changed.
param([int]$Port = 8000)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..").Path
$frontend = Join-Path $root "frontend"
$dist = Join-Path $frontend "dist\index.html"
$newest = Get-ChildItem (Join-Path $frontend "src"), (Join-Path $frontend "index.html") -Recurse -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not (Test-Path $dist) -or (Get-Item $dist).LastWriteTime -lt $newest.LastWriteTime) {
    Write-Host "Building the frontend..."
    Push-Location $frontend
    if (-not (Test-Path "node_modules")) { npm install --no-audit --no-fund }
    npm run build
    Pop-Location
}
& (Join-Path $root ".venv\Scripts\gtm.exe") serve --port $Port --open
