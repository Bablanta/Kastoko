@echo off
setlocal EnableExtensions

cd /d "%~dp0\.."

echo [1/2] Build EXE dengan PyInstaller...
python -m PyInstaller --noconfirm --clean --onefile --noconsole --name KasToko-Desktop --icon default_logo.ico --add-data "default_logo.ico;." --add-data "logo.ico;." desktop_app.py
if %ERRORLEVEL% NEQ 0 (
  echo [ERROR] PyInstaller gagal.
  exit /b 1
)

echo.
echo [2/2] Build installer dengan Inno Setup...
set "ISCC="
if exist "C:\Users\%USERNAME%\AppData\Local\Programs\Inno Setup 6\ISCC.exe" set "ISCC=C:\Users\%USERNAME%\AppData\Local\Programs\Inno Setup 6\ISCC.exe"
if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
  echo [ERROR] ISCC.exe tidak ditemukan. Install Inno Setup 6 terlebih dahulu.
  exit /b 1
)

"%ISCC%" "tools\build_desktop_installer.iss"
if %ERRORLEVEL% NEQ 0 (
  echo [ERROR] Compile Inno Setup gagal.
  exit /b 1
)

echo.
echo Selesai. Installer: dist\KasToko-Desktop-Setup.exe
