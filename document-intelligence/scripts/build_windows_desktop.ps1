# Build script for Document Intelligence Windows Desktop (PyInstaller Backend + Electron Installer)
$ErrorActionPreference = "Stop"

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    throw "Backend virtualenv python not found at $VenvPython"
}

Write-Host "==> Step 1: Build PyInstaller backend sidecar (docintel-backend.exe)..."
Push-Location $BackendDir
try {
    & $VenvPython -m PyInstaller `
        --noconfirm `
        --clean `
        --onedir `
        --name docintel-backend `
        --add-data "alembic.ini;." `
        --add-data "migrations;migrations" `
        --collect-submodules app `
        --collect-submodules ai_providers `
        --collect-submodules uvicorn `
        --collect-submodules keyring.backends `
        --collect-submodules aiosqlite `
        --collect-submodules greenlet `
        --hidden-import sqlalchemy.dialects.sqlite `
        --hidden-import sqlalchemy.sql.default_comparator `
        --hidden-import httpx `
        run_desktop_backend.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller backend build failed with exit code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}

Write-Host "==> Step 2: Build React + Electron Windows installer / portable executable..."
Push-Location $FrontendDir
try {
    & npm run electron:build
    if ($LASTEXITCODE -ne 0) {
        throw "Electron Windows build failed with exit code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}

Write-Host "==> Windows desktop build completed. Artifacts under frontend/release/:"
Get-ChildItem (Join-Path $FrontendDir "release") -File | Select-Object Name, Length
