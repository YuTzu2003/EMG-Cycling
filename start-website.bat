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

rem Open the browser after Flask has had a moment to start; keep this window for logs.
start "Open EMG Cycling Website" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:5000'"

echo Starting server at http://127.0.0.1:5000 ...
echo.
uv run app.py

echo.
echo The website server has stopped. Press any key to close this window.
pause >nul
