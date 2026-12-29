$ErrorActionPreference = "Stop"

$LauncherDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectDir = Split-Path -Parent $LauncherDir
$IconScript = Join-Path $LauncherDir "generate_icon.ps1"
$IconPath = Join-Path $LauncherDir "app.ico"
$SourcePath = Join-Path $LauncherDir "MonitorLauncher.cs"
$ProjectExe = Join-Path $ProjectDir "Monitor de Precios.exe"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$DesktopExe = Join-Path $DesktopDir "Monitor de Precios.exe"
$CscPath = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"

if (-not (Test-Path $CscPath)) {
    throw "No se encontro el compilador csc.exe en $CscPath"
}

# Stop any running launcher cleanly so overwriting the EXE does not fail
$RunningProcs = Get-Process -Name "Monitor de Precios" -ErrorAction SilentlyContinue
if ($RunningProcs) {
    if (Test-Path $ProjectExe) {
        & $ProjectExe --stop | Out-Null
    } elseif (Test-Path $DesktopExe) {
        & $DesktopExe --stop | Out-Null
    }
    $Deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $Deadline) {
        $Still = Get-Process -Name "Monitor de Precios" -ErrorAction SilentlyContinue
        if (-not $Still) { break }
        Start-Sleep -Milliseconds 250
    }
}

& powershell -NoProfile -ExecutionPolicy Bypass -File $IconScript -OutputPath $IconPath
if ($LASTEXITCODE -ne 0) {
    throw "Fallo la generacion del icono (codigo $LASTEXITCODE)"
}

& $CscPath `
    /nologo /target:winexe /platform:x64 /optimize+ `
    /win32icon:"$IconPath" `
    /r:System.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Management.dll `
    /out:"$ProjectExe" `
    "$SourcePath"

if ($LASTEXITCODE -ne 0) {
    throw "Fallo la compilacion de MonitorLauncher.cs (codigo $LASTEXITCODE)"
}

Copy-Item -Path $ProjectExe -Destination $DesktopExe -Force

$HashProject = (Get-FileHash -Path $ProjectExe -Algorithm SHA256).Hash
$HashDesktop = (Get-FileHash -Path $DesktopExe -Algorithm SHA256).Hash
if ($HashProject -ne $HashDesktop) {
    throw "SHA256 mismatch entre $ProjectExe ($HashProject) y $DesktopExe ($HashDesktop)"
}

Write-Host "Compilado: $ProjectExe"
Write-Host "Desplegado en escritorio: $DesktopExe"
Write-Host "SHA256 verificado: $HashProject"
