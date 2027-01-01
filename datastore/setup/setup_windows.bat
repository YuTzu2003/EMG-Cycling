@echo off
rem One-time setup on Windows 11. PostgreSQL + TimescaleDB and Redis (Memurai) must already be installed.
rem Run from the project folder:  setup\setup_windows.bat
cd /d "%~dp0.."
echo === 1. Python packages ===
python -m pip install -r requirements.txt || goto :fail
echo.
echo === 2. Database, roles and TimescaleDB extension (asks for the postgres password) ===
psql -U postgres -h localhost -f setup\create_database.sql || goto :fail
echo.
echo === 3. Tables ===
python setup\init_db.py || goto :fail
echo.
echo === 4. Check ===
python setup\check_install.py
echo.
echo Done. Start the platform with start.bat
goto :eof
:fail
echo.
echo Setup stopped: see the message above.
exit /b 1
