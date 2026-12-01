$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Write-Host "=========================================================" -ForegroundColor Cyan
Write-Host "   XIKS AI Studio — Zero-Dependency Auto Installer       " -ForegroundColor Cyan
Write-Host "   (No Python or Git installation required!)             " -ForegroundColor Cyan
Write-Host "=========================================================" -ForegroundColor Cyan

$baseDir = Join-Path $env:LOCALAPPDATA "XiksAI"
$pyDir   = Join-Path $baseDir "python"
$pyExe   = Join-Path $pyDir "python.exe"
$pywExe  = Join-Path $pyDir "pythonw.exe"
$repoDir = Join-Path $baseDir "repo"
$cfgPath = Join-Path $baseDir "config.json"
$portalUrl = "https://khairun4000-code.github.io/xiks-ai-hub/"

New-Item -ItemType Directory -Force -Path $baseDir | Out-Null

# 1. Portable Python 3.12 (11 MB standalone — works on ANY Windows PC without Python installed!)
if (-not (Test-Path $pyExe)) {
    Write-Host "[1/4] Downloading Standalone Portable Python (11 MB)..." -ForegroundColor Yellow
    New-Item -ItemType Directory -Force -Path $pyDir | Out-Null
    $pyZip = Join-Path $baseDir "python_embed.zip"
    Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip" -OutFile $pyZip
    Expand-Archive -Path $pyZip -DestinationPath $pyDir -Force
    Remove-Item $pyZip -Force -ErrorAction SilentlyContinue

    $pthFile = Join-Path $pyDir "python312._pth"
    Set-Content -Path $pthFile -Value "python312.zip`r`n.`r`nLib\site-packages`r`nimport site`r`n" -Encoding ASCII

    Write-Host "[2/4] Setting up Portable Pip & Engine Libraries..." -ForegroundColor Yellow
    $getPip = Join-Path $baseDir "get-pip.py"
    Invoke-WebRequest -UseBasicParsing -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPip
    & $pyExe $getPip --no-warn-script-location | Out-Null
    Remove-Item $getPip -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "[1/4] Portable Python already ready." -ForegroundColor Green
}

& $pyExe -m pip install --quiet --no-warn-script-location fastapi uvicorn websockets cryptography pydantic

# 2. Download XIKS AI Hub code & encrypted vault directly via HTTPS ZIP (No Git required!)
Write-Host "[3/4] Downloading latest XIKS AI Hub & Encrypted Vault from GitHub..." -ForegroundColor Green
$repoZip = Join-Path $baseDir "hub_main.zip"
$extractTmp = Join-Path $baseDir "hub_extract_tmp"
Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/khairun4000-code/xiks-ai-hub/archive/refs/heads/main.zip" -OutFile $repoZip
if (Test-Path $extractTmp) { Remove-Item $extractTmp -Recurse -Force }
Expand-Archive -Path $repoZip -DestinationPath $extractTmp -Force
Remove-Item $repoZip -Force -ErrorAction SilentlyContinue

$innerFolder = Get-ChildItem -Path $extractTmp -Directory | Select-Object -First 1
New-Item -ItemType Directory -Force -Path $repoDir | Out-Null
Copy-Item -Path (Join-Path $innerFolder.FullName "*") -Destination $repoDir -Recurse -Force
Remove-Item $extractTmp -Recurse -Force -ErrorAction SilentlyContinue

# 3. Unlock Encrypted Vault with XIKS Vault PIN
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

    $pyCheck = @"
import sys
sys.path.insert(0, r'$repoDir\google_flow_hub')
import vault_sync
r1 = vault_sync.git_pull_and_import('flow', r'$repoDir\google_flow_hub\accounts.json')
r2 = vault_sync.git_pull_and_import('vids', r'$repoDir\google_vids_hub\accounts.json')
print('UNLOCK_OK' if (r1.get('ok') or r2.get('ok')) else 'UNLOCK_FAIL')
"@
    $testOut = $pyCheck | & $pyExe - 2>$null
    if ($testOut -match "UNLOCK_OK") {
        Write-Host "[+] Vault unlocked! All accounts synced & decrypted." -ForegroundColor Green
        break
    } else {
        Write-Host "[!] Incorrect Vault PIN. Please enter the exact PIN." -ForegroundColor Red
        $existingPin = ""
    }
}

# 4. Silent Auto-Startup (using windowless pythonw.exe!) + Desktop Shortcuts
Write-Host "[4/4] Creating Auto-Start Service & Desktop Launchers..." -ForegroundColor Green
$startupDir = [Environment]::GetFolderPath("Startup")
$vbsPath = Join-Path $startupDir "XIKS_AI_Engine.vbs"
$vbsContent = @"
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "$repoDir\google_vids_hub"
sh.Run """$pywExe"" server.py", 0, False
sh.CurrentDirectory = "$repoDir\google_flow_hub"
sh.Run """$pywExe"" server.py", 0, False
"@
Set-Content -Path $vbsPath -Value $vbsContent -Encoding ASCII

$desktop = [Environment]::GetFolderPath("Desktop")

$flowBat = @"
@echo off
title Google Flow Hub — XIKS AI
set "APP_DIR=$repoDir\google_flow_hub"
set "PROFILE_DIR=%APP_DIR%\hub_chrome_profile"
set "DASHBOARD_URL=http://127.0.0.1:5010"
set "BLOCK_RULES=MAP mail.google.com 127.0.0.1, MAP inbox.google.com 127.0.0.1, MAP myaccount.google.com 127.0.0.1, MAP passwords.google.com 127.0.0.1, MAP contacts.google.com 127.0.0.1, MAP takeout.google.com 127.0.0.1"
"$pyExe" -c "import sys; sys.path.insert(0, r'%APP_DIR%'); import chrome_cdp, vault_sync; chrome_cdp.ensure_unsigned_profile_prefs(); vault_sync.git_pull_and_import('flow', r'%APP_DIR%\accounts.json')" >nul 2>&1
netstat -ano | findstr "127.0.0.1:5010 " | findstr "LISTENING" >nul 2>&1
if %errorlevel% neq 0 (
    pushd "%APP_DIR%"
    start "" "$pywExe" server.py
    popd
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
"$pyExe" -c "import sys; sys.path.insert(0, r'%APP_DIR%'); import chrome_cdp, vault_sync; chrome_cdp.ensure_unsigned_profile_prefs(); vault_sync.git_pull_and_import('vids', r'%APP_DIR%\accounts.json')" >nul 2>&1
netstat -ano | findstr "127.0.0.1:5009 " | findstr "LISTENING" >nul 2>&1
if %errorlevel% neq 0 (
    pushd "%APP_DIR%"
    start "" "$pywExe" server.py
    popd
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

# Stop any older instance on 5009/5010 and launch fresh via VBS
wscript.exe "$vbsPath"
Start-Sleep -Seconds 3
Start-Process $portalUrl
Write-Host "[+] ALL DONE! XIKS AI Studio is live!" -ForegroundColor Green
