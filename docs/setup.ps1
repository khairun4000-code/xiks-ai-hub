$ErrorActionPreference = "Stop"
Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "   XIKS AI Studio — 1-Click Engine Setup & Sync     " -ForegroundColor Cyan
Write-Host "====================================================" -ForegroundColor Cyan

$baseDir = Join-Path $env:LOCALAPPDATA "XiksAI"
$repoDir = Join-Path $baseDir "repo"
$cfgPath = Join-Path $baseDir "config.json"
$repoUrl = "https://github.com/khairun4000-code/xiks-ai-hub.git"
$portalUrl = "https://khairun4000-code.github.io/xiks-ai-hub/"

New-Item -ItemType Directory -Force -Path $baseDir | Out-Null

function Refresh-Path {
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "[*] Installing Git via winget..." -ForegroundColor Yellow
    winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
    Refresh-Path
}

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "[*] Installing Python 3.12 via winget..." -ForegroundColor Yellow
    winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
    Refresh-Path
}

if (Test-Path (Join-Path $repoDir ".git")) {
    Write-Host "[*] Pulling latest encrypted vault from GitHub..." -ForegroundColor Green
    git -C $repoDir pull --ff-only origin main
} else {
    Write-Host "[*] Cloning XIKS AI Hub repository..." -ForegroundColor Green
    git clone $repoUrl $repoDir
}

Write-Host "[*] Checking Python packages..." -ForegroundColor Green
python -m pip install --quiet --upgrade fastapi uvicorn websockets cryptography pydantic

$existingPin = ""
if (Test-Path $cfgPath) {
    try {
        $oldCfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
        if ($oldCfg.vault_passcode) { $existingPin = $oldCfg.vault_passcode }
    } catch {}
}

while ($true) {
    if (-not $existingPin) {
        $existingPin = Read-Host "Enter your XIKS Vault PIN"
    }
    $cfgObj = @{
        mode = "client"
        vault_passcode = $existingPin.Trim()
        repo_dir = $repoDir
        vids_accounts_path = (Join-Path $repoDir "google_vids_hub\accounts.json")
        flow_accounts_path = (Join-Path $repoDir "google_flow_hub\accounts.json")
    }
    $cfgObj | ConvertTo-Json | Set-Content -Path $cfgPath -Encoding UTF8

    $testOut = python -c "import sys; sys.path.insert(0, r'$repoDir\google_flow_hub'); import vault_sync; r1 = vault_sync.import_encrypted_vault('flow', r'$repoDir\google_flow_hub\accounts.json'); r2 = vault_sync.import_encrypted_vault('vids', r'$repoDir\google_vids_hub\accounts.json'); print('OK' if (r1.get('ok') or r2.get('ok')) else 'FAIL')" 2>$null
    if ($testOut -match "OK") {
        Write-Host "[+] Vault unlocked successfully! Accounts synced." -ForegroundColor Green
        break
    } else {
        Write-Host "[!] Incorrect Vault PIN. Please try again." -ForegroundColor Red
        $existingPin = ""
    }
}

# Create silent background startup script so every reboot auto-starts the local XIKS Engine
$startupDir = [Environment]::GetFolderPath("Startup")
$vbsPath = Join-Path $startupDir "XIKS_AI_Engine.vbs"
$vbsContent = @"
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd /c cd /d ""$repoDir\google_vids_hub"" && python server.py", 0, False
sh.Run "cmd /c cd /d ""$repoDir\google_flow_hub"" && python server.py", 0, False
"@
Set-Content -Path $vbsPath -Value $vbsContent -Encoding ASCII

# Desktop Launchers
$desktop = [Environment]::GetFolderPath("Desktop")

$flowBat = @"
@echo off
title Google Flow Hub — XIKS AI
set "APP_DIR=$repoDir\google_flow_hub"
set "PROFILE_DIR=%APP_DIR%\hub_chrome_profile"
set "DASHBOARD_URL=http://127.0.0.1:5010"
set "BLOCK_RULES=MAP mail.google.com 127.0.0.1, MAP inbox.google.com 127.0.0.1, MAP myaccount.google.com 127.0.0.1, MAP passwords.google.com 127.0.0.1, MAP contacts.google.com 127.0.0.1, MAP takeout.google.com 127.0.0.1"
git -C "$repoDir" pull --ff-only origin main >nul 2>&1
python -c "import sys; sys.path.insert(0, r'%APP_DIR%'); import chrome_cdp, vault_sync; chrome_cdp.ensure_unsigned_profile_prefs(); vault_sync.import_encrypted_vault('flow', r'%APP_DIR%\accounts.json')" >nul 2>&1
netstat -ano | findstr "127.0.0.1:5010 " | findstr "LISTENING" >nul 2>&1
if %errorlevel% neq 0 (
    start /min "Google Flow Hub Server" cmd /c "cd /d "%APP_DIR%" && python server.py"
    timeout /t 2 /nobreak >nul
)
set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
start "" "%CHROME_EXE%" --remote-debugging-port=19237 --remote-allow-origins=* --user-data-dir="%PROFILE_DIR%" --host-resolver-rules="%BLOCK_RULES%" --no-first-run --no-default-browser-check "%DASHBOARD_URL%"
"@
Set-Content -Path (Join-Path $desktop "Google_Flow_Hub.bat") -Value $flowBat -Encoding ASCII

$vidsBat = @"
@echo off
title Google Vids Hub — XIKS AI
set "APP_DIR=$repoDir\google_vids_hub"
set "PROFILE_DIR=%APP_DIR%\hub_chrome_profile"
set "DASHBOARD_URL=http://127.0.0.1:5009"
set "BLOCK_RULES=MAP mail.google.com 127.0.0.1, MAP inbox.google.com 127.0.0.1, MAP myaccount.google.com 127.0.0.1, MAP passwords.google.com 127.0.0.1, MAP contacts.google.com 127.0.0.1, MAP takeout.google.com 127.0.0.1"
git -C "$repoDir" pull --ff-only origin main >nul 2>&1
python -c "import sys; sys.path.insert(0, r'%APP_DIR%'); import chrome_cdp, vault_sync; chrome_cdp.ensure_unsigned_profile_prefs(); vault_sync.import_encrypted_vault('vids', r'%APP_DIR%\accounts.json')" >nul 2>&1
netstat -ano | findstr "127.0.0.1:5009 " | findstr "LISTENING" >nul 2>&1
if %errorlevel% neq 0 (
    start /min "Google Vids Hub Server" cmd /c "cd /d "%APP_DIR%" && python server.py"
    timeout /t 2 /nobreak >nul
)
set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
start "" "%CHROME_EXE%" --remote-debugging-port=19236 --remote-allow-origins=* --user-data-dir="%PROFILE_DIR%" --host-resolver-rules="%BLOCK_RULES%" --no-first-run --no-default-browser-check "%DASHBOARD_URL%"
"@
Set-Content -Path (Join-Path $desktop "Google_Vids_Hub.bat") -Value $vidsBat -Encoding ASCII

$urlFile = @"
[InternetShortcut]
URL=$portalUrl
"@
Set-Content -Path (Join-Path $desktop "XIKS AI Portal.url") -Value $urlFile -Encoding ASCII

Write-Host "[*] Starting XIKS AI local engines (:5009 and :5010)..." -ForegroundColor Green
wscript.exe "$vbsPath"
Start-Sleep -Seconds 3
Start-Process $portalUrl
Write-Host "[+] Setup Complete! XIKS AI Hub is live and auto-syncing with GitHub!" -ForegroundColor Green
