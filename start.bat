@echo off
REM Porneste House Harmony. Dublu-click pe acest fisier SAU scrie "start" in terminal.
REM %~dp0 = folderul in care se afla acest .bat, deci merge din orice locatie.
cd /d "%~dp0"
py app.py
pause
