param(
    [switch]$NoBrowser,
    [string]$OutletId = "OUT01"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$BackendUrl = "http://127.0.0.1:8000"
$FrontendUrl = "http://127.0.0.1:5173"

function Test-UrlOk([string]$Url) {
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch {
        return $false
    }
}

Write-Host ""
Write-Host "KitchenIQ — Starting local dashboard..." -ForegroundColor Cyan

# 1. Check Python / venv
$VenvPython = Join-Path $Root "venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    $PythonExe = $VenvPython
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonExe = (Get-Command python).Source
    Write-Host "  Note: Using system Python ($PythonExe). Recommended: create .\venv." -ForegroundColor Yellow
} else {
    Write-Host "  ERROR: Python was not found." -ForegroundColor Red
    Write-Host "  Install Python 3.11+ and run:" -ForegroundColor Yellow
    Write-Host "    python -m venv venv"
    Write-Host "    .\venv\Scripts\python.exe -m pip install -r requirements-stage6.txt"
    exit 1
}
Write-Host "  [OK] Python: $PythonExe" -ForegroundColor Green

# 2. First-run check: ensure an owner account exists (no default passwords!)
& $PythonExe -m src.auth.cli has-owner
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "  No owner account found yet. Please create one now:" -ForegroundColor Yellow
    & $PythonExe -m src.auth.cli create-owner
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  ERROR: Owner setup was not completed. Exiting." -ForegroundColor Red
        exit 1
    }
}
Write-Host "  [OK] Owner account configured" -ForegroundColor Green

# 3. Check Node.js & npm
$NodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $NodeCmd) {
    Write-Host "  ERROR: Node.js was not found on PATH." -ForegroundColor Red
    Write-Host "  Install Node.js LTS (or add your portable Node folder to PATH) and re-run." -ForegroundColor Yellow
    exit 1
}
$NpmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $NpmCmd) {
    $NpmCmd = Get-Command npm -ErrorAction SilentlyContinue
}
if (-not $NpmCmd) {
    Write-Host "  ERROR: npm was not found on PATH." -ForegroundColor Red
    exit 1
}
Write-Host "  [OK] Node.js: $($NodeCmd.Source)" -ForegroundColor Green

$FrontendDir = Join-Path $Root "frontend"
$NodeModules = Join-Path $FrontendDir "node_modules"
if (-not (Test-Path $NodeModules)) {
    Write-Host "  Installing frontend dependencies (npm ci)..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    & $NpmCmd.Source ci
    $npmExit = $LASTEXITCODE
    Pop-Location
    if ($npmExit -ne 0) {
        Write-Host "  ERROR: Frontend dependency install failed." -ForegroundColor Red
        exit 1
    }
}

# 4. Start backend if not already running
if (Test-UrlOk "$BackendUrl/api/health") {
    Write-Host "  [OK] Backend already running at $BackendUrl" -ForegroundColor Green
} else {
    Write-Host "  Starting backend server at $BackendUrl ..." -ForegroundColor Cyan
    $backendArgs = "-NoExit -Command `"Set-Location '$Root'; & '$PythonExe' -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000`""
    Start-Process -FilePath "powershell.exe" -ArgumentList $backendArgs -WindowStyle Minimized | Out-Null

    $ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Seconds 1
        if (Test-UrlOk "$BackendUrl/api/health") {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        Write-Host "  ERROR: Backend did not respond at $BackendUrl/api/health within 25 seconds." -ForegroundColor Red
        exit 1
    }
    Write-Host "  [OK] Backend is ready" -ForegroundColor Green
}

# 5. Start frontend if not already running
if (Test-UrlOk "$FrontendUrl/") {
    Write-Host "  [OK] Frontend already running at $FrontendUrl" -ForegroundColor Green
} else {
    Write-Host "  Starting frontend server at $FrontendUrl ..." -ForegroundColor Cyan
    $frontendArgs = "-NoExit -Command `"Set-Location '$FrontendDir'; & '$($NpmCmd.Source)' run dev`""
    Start-Process -FilePath "powershell.exe" -ArgumentList $frontendArgs -WindowStyle Minimized | Out-Null

    $frontReady = $false
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Seconds 1
        if (Test-UrlOk "$FrontendUrl/") {
            $frontReady = $true
            break
        }
    }
    if (-not $frontReady) {
        Write-Host "  ERROR: Frontend did not respond at $FrontendUrl within 25 seconds." -ForegroundColor Red
        exit 1
    }
    Write-Host "  [OK] Frontend is ready" -ForegroundColor Green
}

# 6. Open browser
if (-not $NoBrowser) {
    Start-Process "$FrontendUrl/"
}

Write-Host ""
Write-Host "KitchenIQ is running!" -ForegroundColor Green
Write-Host "  Dashboard : $FrontendUrl"
Write-Host "  API       : $BackendUrl"
Write-Host "  Tip       : Sign in as owner and click 'Load demo data' if stock is empty."
Write-Host "  Add users : .\$PythonExe -m src.auth.cli create-user --username <name> --role manager --outlets OUT01"
Write-Host "  To stop   : close the two minimized PowerShell server windows."
Write-Host ""
