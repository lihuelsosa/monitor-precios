@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"

if not exist "Monitor de Precios.exe" (
    echo [AVISO] No se encontro "Monitor de Precios.exe". Usa el icono de bandeja o compila con launcher\build_exe.ps1.
    pause
    exit /b 1
)

echo Deteniendo Monitor de Precios...
"%~dp0Monitor de Precios.exe" --stop
timeout /t 2 /nobreak >nul
"%~dp0Monitor de Precios.exe" --status
if %errorlevel% equ 0 (
    echo [AVISO] El monitor sigue respondiendo en el puerto 8765.
) else (
    echo Monitor detenido correctamente.
)
pause
