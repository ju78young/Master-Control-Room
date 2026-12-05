@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/2] PyInstaller로 Windows 실행 파일을 만듭니다.
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% -m pip install pyinstaller >nul
%PY% -m PyInstaller SDI_Monitor.spec --noconfirm --clean || goto :err
echo.
echo [2/2] 설치형(EXE)을 만듭니다. (Inno Setup 6 필요)
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" (
  "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" packaging\windows\SDI_Monitor.iss || goto :err
) else (
  echo Inno Setup이 없어 설치형은 건너뜁니다. dist\SDI_Monitor\ 폴더를 그대로 쓰거나
  echo https://jrsoftware.org/isdl.php 에서 설치 후 다시 실행하세요.
)
echo.
echo 결과: dist\SDI_Monitor\SDI_Monitor.exe  ·  dist\SDI_Monitor-Setup-v1.0.3.exe
pause
exit /b 0
:err
echo 빌드에 실패했습니다. 위 로그를 확인하세요.
pause
exit /b 1
