@echo off
rem Starts the worker and the web application, each in its own window, then opens the browser.
cd /d "%~dp0"
start "EMG DataStore - worker" cmd /k python worker.py
start "EMG DataStore - web" cmd /k python web.py
timeout /t 3 /nobreak >nul
start "" http://127.0.0.1:5050
