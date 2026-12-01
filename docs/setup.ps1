$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "   XIKS AI Studio - 1-Click Engine Setup & Sync     " -ForegroundColor Cyan
Write-Host "====================================================" -ForegroundColor Cyan

# Refresh PATH so newly installed Python & Git are detected immediately!
$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")

# Find real python.exe (skipping Microsoft Store WindowsApps stub!)
$pyExe = $null
$candidates = @()
$cmdPy = Get-Command python -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notmatch "WindowsApps" }
if ($cmdPy) { $candidates += $cmdPy.Source }
$candidates += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
$candidates += Get-ChildItem "C:\Python*\python.exe","C:\Program Files\Python*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }
foreach ($c in $candidates) {
    if ($c -and (Test-Path $c)) { $pyExe = $c; break }
}
if (-not $pyExe) {
    Write-Host "[!] Python not found! Make sure Python is installed, then re-run." -ForegroundColor Red
    exit 1
}
$pywExe = Join-Path (Split-Path $pyExe -Parent) "pythonw.exe"
if (-not (Test-Path $pywExe)) { $pywExe = $pyExe }
Write-Host "[*] Using Python: $pyExe" -ForegroundColor Green

$baseDir = Join-Path $env:LOCALAPPDATA "XiksAI"
$repoDir = Join-Path $baseDir "repo"
$cfgPath = Join-Path $baseDir "config.json"
$portalUrl = "https://khairun4000-code.github.io/xiks-ai-hub/"

New-Item -ItemType Directory -Force -Path $baseDir | Out-Null

Write-Host "[1/3] Downloading latest XIKS AI Hub & Encrypted Vault..." -ForegroundColor Green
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

Write-Host "[2/3] Checking Python packages..." -ForegroundColor Green
& $pyExe -m pip install --quiet --upgrade fastapi uvicorn websockets cryptography pydantic

$existingPin = ""
if (Test-Path $cfgPath) {
    try {
        $rawCfg = [System.IO.File]::ReadAllText($cfgPath).TrimStart([char]0xFEFF)
        $oldCfg = $rawCfg | ConvertFrom-Json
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
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($cfgPath, ($cfgObj | ConvertTo-Json), $utf8NoBom)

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
    [System.IO.File]::WriteAllText($checkScript, $pyCheck, $utf8NoBom)
    $testOut = (& $pyExe $checkScript 2>&1) -join " "
    Remove-Item $checkScript -Force -ErrorAction SilentlyContinue

    if ($testOut -match "UNLOCK_OK") {
        Write-Host "[+] Vault unlocked! Accounts synced & ready." -ForegroundColor Green
        break
    } else {
        Write-Host "[!] Incorrect Vault PIN ($testOut). Please try again." -ForegroundColor Red
        $existingPin = ""
    }
}

Write-Host "[3/3] Creating Auto-Start & Desktop Shortcuts..." -ForegroundColor Green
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

$urlFile = "[InternetShortcut]`r`nURL=$portalUrl`r`n"
[System.IO.File]::WriteAllText((Join-Path $desktop "XIKS AI Portal.url"), $urlFile, (New-Object System.Text.ASCIIEncoding))

wscript.exe "$vbsPath"
Start-Sleep -Seconds 3
Start-Process $portalUrl
Write-Host "[+] ALL DONE! XIKS AI Studio is live!" -ForegroundColor Green
