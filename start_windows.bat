@echo off
setlocal
cd /d "%~dp0"
set HOST=127.0.0.1
set PORT=5000
set FLASK_DEBUG=0
where py >nul 2>nul
if %errorlevel%==0 (
  py -3.8 --version >nul 2>nul
  if %errorlevel%==0 goto use38
  py -3.10 --version >nul 2>nul
  if %errorlevel%==0 goto use310
)
python --version >nul 2>nul
if %errorlevel%==0 goto usepython
echo Python not found. Install Python 3.8 or newer, then run install_windows.bat.
pause
exit /b 1
:use38
py -3.8 app.py
goto ended
:use310
py -3.10 app.py
goto ended
:usepython
python app.py
:ended
if errorlevel 1 (
  echo.
  echo Could not start. Run install_windows.bat first.
  pause
)
