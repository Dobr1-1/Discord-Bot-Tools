@echo off
setlocal
cd /d "%~dp0"
echo ============================================
echo   Discord Bot Tools 1.3.0 - Windows build
echo ============================================
where py >nul 2>nul
if errorlevel 1 (
  echo Python Launcher was not found. Install Python 3.11+ from https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
py -3 -m pip install --upgrade pip
if errorlevel 1 goto failed
py -3 -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto failed
py -3 -m PyInstaller --noconfirm --clean --windowed --onefile --add-data "assets\winter_minecraft_background.png;assets" --name DiscordBotTools main.py
if errorlevel 1 goto failed
set ISCC=
where ISCC.exe >nul 2>nul
if not errorlevel 1 set ISCC=ISCC.exe
if "%ISCC%"=="" if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if "%ISCC%"=="" if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if "%ISCC%"=="" (
  echo.
  echo PyInstaller build is ready in dist\DiscordBotTools.exe.
  echo To create Setup.exe, install Inno Setup 6 and run this file again.
  echo https://jrsoftware.org/isinfo.php
  pause
  exit /b 0
)
"%ISCC%" installer.iss
if errorlevel 1 goto failed
echo.
echo SUCCESS: dist\DiscordBotTools-Setup.exe
pause
exit /b 0
:failed
echo Build failed. See the error above.
pause
exit /b 1
