@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set MONITOR_COUNTRY=CL
set MONITOR_DATA_DIR=%~dp0data-cl
title Monitor de Precios CL
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] No se encontro .venv\Scripts\python.exe.
    pause
    exit /b 1
)

if not exist "data-cl" mkdir "data-cl"
echo Iniciando Monitor de Precios CL en http://127.0.0.1:8767 ...
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8767
pause
