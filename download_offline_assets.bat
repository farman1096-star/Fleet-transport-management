@echo off
cd /d "%~dp0"
py -3 download_offline_assets.py 2>nul || python download_offline_assets.py
pause
