@echo off
setlocal
cd /d "%~dp0"
echo ================================================
echo Fleet & Transport Management - Setup
echo ================================================
where py >nul 2>nul
if %errorlevel%==0 (
  py -3.8 -m pip install --upgrade pip
  if %errorlevel%==0 py -3.8 -m pip install -r requirements-windows.txt
  if %errorlevel%==0 goto success
  py -3.10 -m pip install -r requirements-windows.txt
  if %errorlevel%==0 goto success
)
python -m pip install --upgrade pip
if %errorlevel%==0 python -m pip install -r requirements-windows.txt
if errorlevel 1 goto failed
:success
echo Downloading design files for offline use...
py -3.8 download_offline_assets.py 2>nul || python download_offline_assets.py
echo.
echo Setup completed. Now double-click start_windows.bat
pause
exit /b 0
:failed
echo.
echo Setup failed. Check that Python 3.8 or newer is installed and internet is available.
echo On original Windows 8, Python 3.8 is the safer compatibility choice.
pause
exit /b 1
