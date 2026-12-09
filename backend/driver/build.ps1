# Baut den Infliction-Kernel-Treiber. Erfordert Visual Studio Build Tools
# und das Windows Driver Kit (WDK) fuer die passende Windows-Version.
#
#   powershell -ExecutionPolicy Bypass -File .\build.ps1
#
# Ohne WDK bricht das Skript mit einer klaren Meldung ab. Der Python-Lab-Mode
# funktioniert auch ohne Treiber; Kernel-Aktionen bleiben dann deaktiviert.

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$sdkRoot = "C:\Program Files (x86)\Windows Kits\10"
$wdkInclude = Join-Path $sdkRoot "Include\10.0.26100.0\km"
if (-not (Test-Path $wdkInclude)) {
    $candidates = Get-ChildItem (Join-Path $sdkRoot "Include") -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path (Join-Path $_.FullName "km\ntddk.h") } |
        Sort-Object Name -Descending
    if (-not $candidates) {
        throw "WDK-km-Header nicht gefunden. Installiere das Windows Driver Kit (WDK) fuer Visual Studio 2022."
    }
    $wdkVersion = $candidates[0].Name
} else {
    $wdkVersion = "10.0.26100.0"
}
$wdkInclude = Join-Path $sdkRoot "Include\$wdkVersion\km"
$wdkLib = Join-Path $sdkRoot "Lib\$wdkVersion\km\x64"

$vcvars = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if (-not (Test-Path $vcvars)) {
    $vcvars = "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
}
if (-not (Test-Path $vcvars)) {
    throw "vcvars64.bat nicht gefunden. Installiere die Visual Studio Build Tools mit C++."
}

$out = Join-Path $here "InflictionKernel.sys"
$obj = Join-Path $here "InflictionKernel.obj"

$command = @"
call "$vcvars"
cl.exe /nologo /kernel /GS- /Gs9999999 /W4 /O2 /c /Fo"$obj" /I"$wdkInclude" /I"$(Join-Path $sdkRoot 'Include\$wdkVersion\shared')" /I"$(Join-Path $sdkRoot 'Include\$wdkVersion\ucrt')" "$here\InflictionKernel.c"
if errorlevel 1 exit /b 1
link.exe /nologo /DRIVER /SUBSYSTEM:NATIVE /ENTRY:DriverEntry /OUT:"$out" /LIBPATH:"$wdkLib" "$obj" ntoskrnl.lib wdmsec.lib BufferOverflowK.lib
if errorlevel 1 exit /b 1
"@

$temp = Join-Path $env:TEMP "infliction-build-$PID.cmd"
Set-Content -Path $temp -Value $command -Encoding ASCII
try {
    cmd.exe /c $temp
    if ($LASTEXITCODE -ne 0) { throw "Treiber-Build fehlgeschlagen (Exit $LASTEXITCODE)." }
} finally {
    Remove-Item $temp -ErrorAction SilentlyContinue
}

Write-Host "Gebaut: $out"
Write-Host "Laden (Administrator, Test-Signing oder signiert):"
Write-Host "  python -c \"import kernel_bridge; print(kernel_bridge.load_driver())\""
