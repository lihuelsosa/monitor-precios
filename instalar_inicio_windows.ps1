param(
    [switch]$Desinstalar
)

$TaskName = "MonitorDePreciosLocal"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonW = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"

if ($Desinstalar) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Inicio automatico eliminado ($TaskName)." -ForegroundColor Yellow
    exit 0
}

if (-not (Test-Path $PythonW)) {
    Write-Error "No se encontro $PythonW. Verifica que el entorno virtual exista."
    exit 1
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonW `
    -Argument "-m uvicorn app.main:app --host 127.0.0.1 --port 8765" `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 2)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Monitoreo continuo de precios de electronica en tiendas argentinas" `
    -Force | Out-Null

Write-Host "Listo: el monitor arrancara solo en segundo plano al iniciar sesion en Windows." -ForegroundColor Green
Write-Host "Panel web disponible en: http://127.0.0.1:8765" -ForegroundColor Cyan
Write-Host "Para desinstalarlo: .\instalar_inicio_windows.ps1 -Desinstalar" -ForegroundColor Gray
