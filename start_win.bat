@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m sdi_monitor %*
) else (
  python -m sdi_monitor %*
)
if errorlevel 1 pause
