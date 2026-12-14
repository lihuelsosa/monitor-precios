@echo off
echo Deteniendo procesos del Monitor de Precios en puerto 8765...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }; Write-Host 'Monitor detenido.' -ForegroundColor Yellow"
pause
