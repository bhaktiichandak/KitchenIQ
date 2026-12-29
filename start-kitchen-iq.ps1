param(
    [switch]$NoBrowser,
    [switch]$Lan,
    [string]$LanIp = "",
    [string]$OutletId = "OUT01",
    [switch]$ConfirmWeakLanPasswords
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$BackendUrl = "http://127.0.0.1:8000"
$FrontendUrl = "http://127.0.0.1:5173"
$PhoneBaseUrl = ""

if ($Lan) {
    if (-not $LanIp) {
        $detected = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object {
                $_.IPAddress -notlike "127.*" -and
                $_.IPAddress -notlike "169.254.*" -and
                $_.InterfaceAlias -notlike "*Loopback*" -and
                $_.InterfaceAlias -notlike "*vEthernet*"
            } |
            Sort-Object InterfaceMetric |
            Select-Object -First 1 -ExpandProperty IPAddress
        $LanIp = if ($detected) { [string]$detected } else { "" }
    }
    if (-not $LanIp) {
        Write-Host "  ERROR: Could not detect a Wi-Fi/LAN IPv4 address. Pass -LanIp <ip> explicitly." -ForegroundColor Red
        exit 1
    }
    $PhoneBaseUrl = "http://${LanIp}:5173"
    Write-Host ""
    Write-Host "  !!! LAN MODE SECURITY WARNING !!!" -ForegroundColor Yellow
    Write-Host "  LAN mode exposes the ENTIRE Vite app — INCLUDING the staff login page —" -ForegroundColor Yellow
    Write-Host "  to everyone on this Wi-Fi network, NOT only the customer menu." -ForegroundColor Yellow
    Write-Host "  Use a phone hotspot or trusted private network for demos." -ForegroundColor Yellow
    Write-Host "  NEVER use LAN mode on public Wi-Fi." -ForegroundColor Red
    Write-Host "  Firewall: Allow TCP port 5173 on your Private/Wi-Fi profile only if prompted." -ForegroundColor Yellow
    Write-Host "  LAN mode refuses to start while default/common demo passwords are in use unless -ConfirmWeakLanPasswords is passed." -ForegroundColor Yellow
    Write-Host ""
}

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

# 2b. In LAN mode, refuse to start while default/common demo passwords are still in use
if ($Lan) {
    & $PythonExe -m src.auth.cli check-default-passwords
    if ($LASTEXITCODE -ne 0) {
        if (-not $ConfirmWeakLanPasswords) {
            Write-Host "  ERROR: Refusing LAN mode while default/common demo password(s) are in use." -ForegroundColor Red
            Write-Host "  Reset them with: .\$PythonExe -m src.auth.cli reset-password --username <name>" -ForegroundColor Yellow
            Write-Host "  Or re-run with -ConfirmWeakLanPasswords to confirm explicitly." -ForegroundColor Yellow
            exit 1
        }
        Write-Host "  WARNING: Proceeding in LAN mode with -ConfirmWeakLanPasswords override." -ForegroundColor Yellow
    }
}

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
    $envPrefix = ""
    if ($Lan -and $PhoneBaseUrl) {
        $envPrefix = "`$env:KITCHENIQ_ALLOWED_ORIGINS='$PhoneBaseUrl'; `$env:KITCHENIQ_PUBLIC_BASE_URL='$PhoneBaseUrl'; "
    }
    $backendArgs = "-NoExit -Command `"Set-Location '$Root'; $envPrefix& '$PythonExe' -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000`""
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
    $viteCmd = if ($Lan) { "& '$($NpmCmd.Source)' run dev -- --host 0.0.0.0 --port 5173" } else { "& '$($NpmCmd.Source)' run dev" }
    $frontendArgs = "-NoExit -Command `"Set-Location '$FrontendDir'; $viteCmd`""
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
if ($Lan -and $PhoneBaseUrl) {
    Write-Host "  Phone URL : $PhoneBaseUrl/menu/$OutletId/table-1  (LAN mode — HTTP only)" -ForegroundColor Cyan
    Write-Host "  QR Base   : $PhoneBaseUrl  (Open Menu -> Table QR codes to print)" -ForegroundColor Cyan
} else {
    Write-Host "  Mode      : Localhost only (pass -Lan to expose for phone testing on a hotspot/trusted Wi-Fi)"
}
Write-Host "  Tip       : Sign in as owner and click 'Load demo data' if stock is empty."
Write-Host "  Add users : .\$PythonExe -m src.auth.cli create-user --username <name> --role manager --outlets OUT01"
Write-Host "  To stop   : close the two minimized PowerShell server windows."
Write-Host ""
