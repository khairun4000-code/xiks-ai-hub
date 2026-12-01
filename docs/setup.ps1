$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Write-Host "=========================================================" -ForegroundColor Cyan
Write-Host "   XIKS AI Studio - Zero-Dependency Auto Installer       " -ForegroundColor Cyan
Write-Host "   (Auto-downloads Portable Python 3.12 - No Setup!)     " -ForegroundColor Cyan
Write-Host "=========================================================" -ForegroundColor Cyan

$baseDir = Join-Path $env:LOCALAPPDATA "XiksAI"
$pyDir   = Join-Path $baseDir "python"
$pyExe   = Join-Path $pyDir "python.exe"
$pywExe  = Join-Path $pyDir "pythonw.exe"
$repoDir = Join-Path $baseDir "repo"
$cfgPath = Join-Path $baseDir "config.json"
$portalUrl = "https://khairun4000-code.github.io/xiks-ai-hub/"

New-Item -ItemType Directory -Force -Path $baseDir | Out-Null

# 1. Portable Python 3.12 (11 MB standalone - works on ANY Windows PC without Python installed!)
if (-not (Test-Path $pyExe)) {
    Write-Host "[1/4] Downloading Standalone Portable Python (11 MB)..." -ForegroundColor Yellow
    New-Item -ItemType Directory -Force -Path $pyDir | Out-Null
    $pyZip = Join-Path $baseDir "python_embed.zip"
    curl.exe -sSL "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip" -o "$pyZip"
    Expand-Archive -Path $pyZip -DestinationPath $pyDir -Force
    Remove-Item $pyZip -Force -ErrorAction SilentlyContinue

    $pthFile = Join-Path $pyDir "python312._pth"
    [System.IO.File]::WriteAllText($pthFile, "python312.zip`r`n.`r`nLib\site-packages`r`nimport site`r`n", (New-Object System.Text.ASCIIEncoding))

    Write-Host "[2/4] Installing Portable Pip & Engine Packages..." -ForegroundColor Yellow
    $getPip = Join-Path $baseDir "get-pip.py"
    curl.exe -sSL "https://bootstrap.pypa.io/get-pip.py" -o "$getPip"
    & $pyExe $getPip --no-warn-script-location | Out-Null
    Remove-Item $getPip -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "[1/4] Portable Python already ready." -ForegroundColor Green
}

& $pyExe -m pip install --quiet --no-warn-script-location fastapi uvicorn websockets cryptography pydantic

# 2. Download XIKS AI Hub code & encrypted vault directly via HTTPS ZIP
Write-Host "[3/4] Downloading latest XIKS AI Hub & Encrypted Vault..." -ForegroundColor Green
$repoZip = Join-Path $baseDir "hub_main.zip"
$extractTmp = Join-Path $baseDir "hub_extract_tmp"
curl.exe -sSL "https://github.com/khairun4000-code/xiks-ai-hub/archive/refs/heads/main.zip" -o "$repoZip"
if (Test-Path $extractTmp) { Remove-Item $extractTmp -Recurse -Force }
Expand-Archive -Path $repoZip -DestinationPath $extractTmp -Force
Remove-Item $repoZip -Force -ErrorAction SilentlyContinue

$innerFolder = Get-ChildItem -Path $extractTmp -Directory | Select-Object -First 1
New-Item -ItemType Directory -Force -Path $repoDir | Out-Null
Copy-Item -Path (Join-Path $innerFolder.FullName "*") -Destination $repoDir -Recurse -Force
Remove-Item $extractTmp -Recurse -Force -ErrorAction SilentlyContinue

# 3. Unlock Encrypted Vault with XIKS Vault PIN (UTF-8 WITHOUT BOM!)
$existingPin = ""
if (Test-Path $cfgPath) {
    try {
        $rawCfg = [System.IO.File]::ReadAllText($cfgPath)
        $oldCfg = $rawCfg.TrimStart([char]0xFEFF) | ConvertFrom-Json
        if ($oldCfg.vault_passcode) { $existingPin = [string]$oldCfg.vault_passcode }
    } catch {}
}

while ($true) {
    if (-not $existingPin) {
        $existingPin = Read-Host "Enter your XIKS Vault PIN"
    }
    $normPin = $existingPin.Trim().ToUpper()
    if ($normPin.Length -eq 12 -and (-not $normPin.StartsWith("XIKS-"))) {
        $normPin = "XIKS-" + $normPin
    }

    $cfgObj = @{
        mode = "client"
        vault_passcode = $normPin
        repo_dir = $repoDir
        vids_accounts_path = (Join-Path $repoDir "google_vids_hub\accounts.json")
        flow_accounts_path = (Join-Path $repoDir "google_flow_hub\accounts.json")
    }
    $jsonNoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($cfgPath, ($cfgObj | ConvertTo-Json), $jsonNoBom)

    $checkScript = Join-Path $baseDir "verify_pin.py"
    $pyCheck = @"
import sys
sys.path.insert(0, r'$repoDir\google_flow_hub')
import vault_sync
r1 = vault_sync.git_pull_and_import('flow', r'$repoDir\google_flow_hub\accounts.json')
r2 = vault_sync.git_pull_and_import('vids', r'$repoDir\google_vids_hub\accounts.json')
if r1.get('ok') or r2.get('ok'):
    print('UNLOCK_OK', r1.get('accounts', 0), r2.get('accounts', 0))
else:
    print('UNLOCK_FAIL', r1.get('error'), r2.get('error'))
"@
    [System.IO.File]::WriteAllText($checkScript, $pyCheck, $jsonNoBom)
    $testOut = (& $pyExe $checkScript 2>&1) -join " "
    Remove-Item $checkScript -Force -ErrorAction SilentlyContinue

    if ($testOut -match "UNLOCK_OK") {
        Write-Host "[+] Vault unlocked! Accounts synced & decrypted ($testOut)." -ForegroundColor Green
        break
    } else {
        Write-Host "[!] Incorrect Vault PIN ($testOut). Please try again." -ForegroundColor Red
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
[System.IO.File]::WriteAllText($vbsPath, $vbsContent, (New-Object System.Text.ASCIIEncoding))

$desktop = [Environment]::GetFolderPath("Desktop")

$flowBat = @"
@echo off
title Google Flow Hub - XIKS AI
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
[System.IO.File]::WriteAllText((Join-Path $desktop "Google_Flow_Hub.bat"), $flowBat, (New-Object System.Text.ASCIIEncoding))

$vidsBat = @"
@echo off
title Google Vids Hub - XIKS AI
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
[System.IO.File]::WriteAllText((Join-Path $desktop "Google_Vids_Hub.bat"), $vidsBat, (New-Object System.Text.ASCIIEncoding))

$urlFile = @"
[InternetShortcut]
URL=$portalUrl
"@
[System.IO.File]::WriteAllText((Join-Path $desktop "XIKS AI Portal.url"), $urlFile, (New-Object System.Text.ASCIIEncoding))

wscript.exe "$vbsPath"
Start-Sleep -Seconds 3
Start-Process $portalUrl
Write-Host "[+] ALL DONE! XIKS AI Studio is live!" -ForegroundColor Green
