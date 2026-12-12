@echo off
setlocal

cd /d "%~dp0"
title EMG Cycling Website Server

echo.
echo ================================================
echo   EMG Cycling Website
echo   Log will remain visible in this window.
echo   Close this window or press Ctrl+C to stop.
echo ================================================
echo.

where uv >nul 2>nul
if errorlevel 1 (
    echo [ERROR] uv was not found. Please install uv, then run this file again.
    pause
    exit /b 1
)

rem Open the local address, respecting WEB_PORT from the environment or .env.
start "Open EMG Cycling Website" /b powershell -NoProfile -WindowStyle Hidden -Command "$websitePort = $env:WEB_PORT; if (-not $websitePort -and (Test-Path '.env')) { $portLine = Get-Content '.env' | Where-Object { $_ -match '^WEB_PORT=\d+$' } | Select-Object -Last 1; if ($portLine) { $websitePort = ($portLine -split '=', 2)[1] } }; if (-not $websitePort) { $websitePort = '5000' }; Start-Sleep -Seconds 2; Start-Process ('http://127.0.0.1:' + $websitePort)"

echo Starting Waitress ...
echo.
uv run app.py

echo.
echo The website server has stopped. Press any key to close this window.
pause >nul
