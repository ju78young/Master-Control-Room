@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10 이상을 먼저 설치하세요: https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
if not exist ".venv" python -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo 패키지 설치에 실패했습니다. 네트워크와 Python 버전을 확인하세요.
  pause
  exit /b 1
)
echo.
echo 설치 완료. start_win.bat 으로 실행하세요.
pause
