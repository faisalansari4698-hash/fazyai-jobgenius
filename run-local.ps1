$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendRoot = Join-Path $projectRoot "backend"
$python = Get-Command python -ErrorAction SilentlyContinue
if ($python -and $python.Source -like "*\WindowsApps\*") {
    $python = $null
}

if (-not $python) {
    $pythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    if (-not $pythonLauncher) {
        throw "Python 3 is required. Install Python and run this script again."
    }
}

$venvPython = Join-Path $backendRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    if ($python) {
        & $python.Source -m venv (Join-Path $backendRoot ".venv")
    } else {
        & $pythonLauncher.Source -3 -m venv (Join-Path $backendRoot ".venv")
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create the local Python environment."
    }
}

$localData = Join-Path $backendRoot ".local"
New-Item -ItemType Directory -Force -Path $localData | Out-Null
$secretFile = Join-Path $localData "session-secret"
if (-not (Test-Path -LiteralPath $secretFile)) {
    $secret = & $venvPython -c "import secrets; print(secrets.token_urlsafe(48))"
    if ($LASTEXITCODE -ne 0 -or -not $secret) {
        throw "Failed to create the local session secret."
    }
    Set-Content -LiteralPath $secretFile -Value $secret -NoNewline
}
$env:JOBGENIUS_SESSION_SECRET = (Get-Content -LiteralPath $secretFile -Raw).Trim()
$env:JOBGENIUS_DB_PATH = Join-Path $localData "jobgenius.db"
$env:APP_ENV = "development"

& $venvPython -m pip install -r (Join-Path $backendRoot "requirements-local.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install local backend dependencies."
}

Push-Location $backendRoot
try {
    & $venvPython -m uvicorn app.main:app --host 127.0.0.1 --port 8080
    if ($LASTEXITCODE -ne 0) {
        throw "JobGenius stopped with an error."
    }
}
finally {
    Pop-Location
}
