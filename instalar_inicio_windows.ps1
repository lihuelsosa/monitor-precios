param(
    [switch]$Desinstalar
)

$TaskName = "MonitorDePreciosLocal"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LauncherExe = Join-Path $ProjectDir "Monitor de Precios.exe"

if ($Desinstalar) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Inicio automatico eliminado ($TaskName)." -ForegroundColor Yellow
    exit 0
}

if (-not (Test-Path $LauncherExe)) {
    Write-Error "No se encontro $LauncherExe. Ejecuta launcher\build_exe.ps1 primero."
    exit 1
}

$Action = New-ScheduledTaskAction `
    -Execute $LauncherExe `
    -Argument "--start --no-browser" `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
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
