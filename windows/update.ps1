#requires -Version 5.1
<#
    Update fuer gnos-ng unter Windows.

    Voraussetzung: neue ZIP entpackt, daraus windows\update.cmd starten.
    Die Konfiguration und Daten liegen ausserhalb des Programmordners
    (%APPDATA%\gnos-ng, %LOCALAPPDATA%\gnos-ng) und bleiben erhalten.

    Aufruf:
      windows\update.cmd
      windows\update.cmd -Yes
      windows\update.cmd -InstallDir "C:\gnos\gnos-ng" -Yes
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [switch]$Yes,
    [switch]$SkipMercury
)

$ErrorActionPreference = "Stop"
trap {
    Write-Host ""
    Write-Host "ERROR: $_" -ForegroundColor Red
    exit 1
}

$NewRoot = Split-Path -Parent $PSScriptRoot
$Root = $NewRoot
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$CfgDir = Join-Path $NewRoot "etc"
$InfoPath = Join-Path $CfgDir "windows.json"

function Say($text) {
    Write-Host ""
    Write-Host "==> $text" -ForegroundColor Green
}
function Warn($text) {
    Write-Host "WARNING: $text" -ForegroundColor Yellow
}
function Ask($question) {
    if ($Yes) { return $true }
    $answer = Read-Host "$question [Y/N]"
    return ($answer -match '^(j|ja|y|yes)$')
}
function Run-Native([string]$Exe, [string[]]$Arguments) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $Exe @Arguments 2>&1
        return [pscustomobject]@{ Code = $LASTEXITCODE; Output = @($out | ForEach-Object { "$_" }) }
    } finally {
        $ErrorActionPreference = $old
    }
}

if (-not (Test-Path (Join-Path $NewRoot "gnos_ng\__main__.py"))) {
    throw "New program files not found. Run update.cmd in the windows folder of the new ZIP."
}

$Target = $InstallDir
if (-not $Target) {
    $candidates = @(
        $InfoPath,
        (Join-Path $env:APPDATA "gnos-ng\windows.json")
    )
    foreach ($candidate in $candidates) {
        if ($Target) { break }
        if (Test-Path $candidate) {
            try {
                $info = Get-Content $candidate -Raw | ConvertFrom-Json
                $Target = $info.Root
            } catch { }
        }
    }
}
if (-not $Target) {
    $Target = Read-Host "Path to the existing gnos-ng installation (e.g. C:\gnos\gnos-ng)"
}
if (-not $Target -or -not (Test-Path (Join-Path $Target "gnos_ng\__main__.py"))) {
    throw "Existing installation not found. Please run windows\setup.cmd first."
}
$Target = (Resolve-Path $Target).Path
Write-Host "New files:    $NewRoot"
Write-Host "Installation: $Target"

# ---------------------------------------------------------------- Prozesse
Say "Checking that the target installation is stopped"
. (Join-Path $PSScriptRoot "setup-common.ps1")
$running = @(Get-CimInstance Win32_Process | Where-Object { Test-GnosInstallProcess $_ $Target })
if ($running.Count -gt 0) {
    throw "The target installation is running. Close GNOS after the current transmission has finished, then run this update again. No processes were stopped."
}
# Ein gemeinsames/externes Mercury bleibt unangetastet. Programmdateien
# dieser Installation sind erst nach deren eigenem Ende kopierbar.

# ---------------------------------------------------------------- Kopieren
Say "Updating program files"
if ($Target -eq $NewRoot) {
    Write-Host "  The new files are already in the installation folder."
} else {
    $result = Invoke-GnosUpgrade -SourceRoot $NewRoot -TargetRoot $Target
    Write-Host "  Backup: $($result.BackupPath)"
    Write-Host "  Files copied and validated."
}

# ---------------------------------------------------------------- Python/Textual
Say "Updating Textual"
$python = Join-Path $Target "python\python.exe"
if (-not (Test-Path -LiteralPath $python)) { $python = "" }
$infoCandidates = @(
    (Join-Path $Target "etc\windows.json"),
    (Join-Path $env:APPDATA "gnos-ng\windows.json")
)
foreach ($candidate in $infoCandidates) {
    if ($python) { break }
    if (Test-Path $candidate) {
        try {
            $info = Get-Content $candidate -Raw | ConvertFrom-Json
            if ($info.PythonExe -and (Test-Path $info.PythonExe)) {
                $python = $info.PythonExe
            }
        } catch { }
    }
}
if (-not $python) {
    foreach ($name in @("python", "py")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $python = $cmd.Source; break }
    }
}
if (-not $python) {
    Warn "Python not found; Textual was not updated."
} else {
    $pip = Run-Native $python @("-m", "pip", "install", "--upgrade", "textual")
    if ($pip.Code -ne 0) {
        Warn "Textual update reported an error (code $($pip.Code))."
    } else {
        Write-Host "  Textual updated."
    }
}

# ---------------------------------------------------------------- Mercury
if (-not $SkipMercury) {
    Say "Mercury"
    $managed = Join-Path $env:LOCALAPPDATA "gnos-ng\mercury"
    if (Test-Path $managed) {
        Write-Host "  Mercury stays unchanged."
        Write-Host "  For a Mercury update: run windows\setup.cmd again."
    }
}

# ---------------------------------------------------------------- Pruefen
Say "Checking the installation"
if (-not $python) {
    throw "Python not found; update incomplete."
}
Push-Location $Target
try {
    $ver = Run-Native $python @("-m", "gnos_ng", "--version")
    $ver.Output | ForEach-Object { Write-Host "  $_" }
    if ($ver.Code -ne 0) { throw "gnos-ng could not be started." }
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Update finished. Configuration and data were kept." -ForegroundColor Green
Write-Host "Start: $(Join-Path $Target 'windows\start.cmd')"
exit 0
