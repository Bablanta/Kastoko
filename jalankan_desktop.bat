@echo off
title KasToko - Desktop
cd /d "%~dp0"

echo ======================================================================
echo                      KASTOKO - DESKTOP APP
echo ======================================================================
echo  Mode: Client-only (GUI Windows, server tetap web/backend)
echo  URL  : dibaca dari desktop_config.json
echo.
echo  Contoh desktop_config.json:
echo    {"url":"http://localhost:8080/index.html"}
echo    {"url":"http://192.168.1.8:8080/index.html"}
echo ======================================================================
echo.

python desktop_app.py %*
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Gagal menjalankan KasToko Desktop.
    echo Pastikan dependency terpasang: python -m pip install pywebview
    pause
)
