@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"

if exist "Monitor de Precios.exe" (
    "%~dp0Monitor de Precios.exe" --status
    if %errorlevel% neq 0 (
        start "" "%~dp0Monitor de Precios.exe" --start
        exit /b 0
    )
)

start "" http://127.0.0.1:8765
