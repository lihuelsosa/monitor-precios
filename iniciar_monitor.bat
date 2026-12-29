@echo off
chcp 65001 >nul
set PYTHONUTF8=1
title Monitor de Precios
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] No se encontro .venv\Scripts\python.exe en "%~dp0".
    pause
    exit /b 1
)

if exist "Monitor de Precios.exe" (
    echo Iniciando Monitor de Precios...
    start "" "%~dp0Monitor de Precios.exe" --start
    exit /b 0
)

echo Iniciando Monitor de Precios en http://127.0.0.1:8765 ...
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8765
pause
