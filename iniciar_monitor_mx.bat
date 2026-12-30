@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set MONITOR_COUNTRY=MX
set MONITOR_DATA_DIR=%~dp0data-mx
title Monitor de Precios MX
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] No se encontro .venv\Scripts\python.exe en "%~dp0".
    pause
    exit /b 1
)

if not exist "data-mx" mkdir "data-mx"
echo Iniciando Monitor de Precios MX en http://127.0.0.1:8766 ...
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8766
pause
