@echo off
cd /d "%~dp0"
python -m portbridge watch
if errorlevel 1 pause
