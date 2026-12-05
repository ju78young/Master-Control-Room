@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo PyInstaller로 Windows 실행 파일을 만듭니다.
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% -m pip install pyinstaller
%PY% -m PyInstaller --noconfirm --clean --name SDI_Monitor ^
  --add-data "static;static" --add-data "samples;samples" ^
  --collect-all av --hidden-import uvicorn.logging ^
  sdi_monitor\__main__.py
echo dist\SDI_Monitor\SDI_Monitor.exe
pause
