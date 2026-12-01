@echo off
title XIKS AI Studio - 1-Click Auto Installer
powershell -NoProfile -ExecutionPolicy Bypass -Command "$u='https://raw.githubusercontent.com/khairun4000-code/xiks-ai-hub/main/docs/setup.ps1?v='+(Get-Random); irm $u | iex"
pause
