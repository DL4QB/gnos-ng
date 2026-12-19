#requires -Version 5.1
<#
    Entfernt gnos-ng, Mercury und alle zugehoerigen Daten unter Windows.

    Entfernt wird:
      - das gesamte Projektverzeichnis (Programm, etc, var, mercury)
      - %APPDATA%\gnos-ng und %LOCALAPPDATA%\gnos-ng (alte Layouts)
      - Desktop-/Startmenue-Verknuepfungen
      - laufende gnos-ng- und Mercury-Prozesse
    Optional:
      - Textual (Python-Paket)
      - Python (nur auf ausdrueckliche Bestaetigung)

    Aufruf: remove.cmd
            remove.cmd -Yes    (Python wird dabei nie automatisch entfernt)
#>
[CmdletBinding()]
param(
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
trap {
    Write-Host ""
    Write-Host "ERROR: $_" -ForegroundColor Red
    exit 1
}

$Root = Split-Path -Parent $PSScriptRoot
$CfgDir = Join-Path $Root "etc"
$DataDir = Join-Path $Root "var"
$OldCfg = Join-Path $env:APPDATA "gnos-ng"
$OldData = Join-Path $env:LOCALAPPDATA "gnos-ng"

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
function Ask-No($question) {
    if ($Yes) { return $false }
    $answer = Read-Host "$question [y/N]"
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

Say "Removing gnos-ng and Mercury"
Write-Host "Project folder: $Root"
Write-Host ""
Write-Host "To be removed:"
Write-Host "  - program, configuration, data and Mercury in $Root"
Write-Host "  - $OldCfg"
Write-Host "  - $OldData"
Write-Host "  - desktop/start menu shortcut"
Write-Host ""
if (-not (Ask "Really remove EVERYTHING of gnos-ng and Mercury?")) {
    Write-Host "Aborted."
    exit 1
}

# Python-Pfad fuer optionale Pakete merken
$python = ""
foreach ($candidate in @(
    (Join-Path $CfgDir "windows.json"),
    (Join-Path $OldCfg "windows.json")
)) {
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

# ---------------------------------------------------------------- Prozesse
Say "Stopping running programs"
$pythonProcs = @(Get-CimInstance Win32_Process |
    Where-Object { $_.Name -match '^python' -and $_.CommandLine -match 'gnos_ng' })
foreach ($proc in $pythonProcs) {
    Write-Host "  gnos-ng PID $($proc.ProcessId)"
    Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
}
$mercuryProcs = @(Get-Process -Name mercury, mercury-ui -ErrorAction SilentlyContinue)
foreach ($proc in $mercuryProcs) {
    Write-Host "  Mercury PID $($proc.Id)"
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
}
# only the Direwolf of this folder
$direwolfProcs = @(Get-Process -Name direwolf -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($Root + '\', [StringComparison]::OrdinalIgnoreCase) })
foreach ($proc in $direwolfProcs) {
    Write-Host "  Direwolf PID $($proc.Id)"
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
}
if ($pythonProcs.Count -or $mercuryProcs.Count -or $direwolfProcs.Count) { Start-Sleep -Seconds 2 }

# ---------------------------------------------------------------- Verknuepfungen
Say "Removing shortcuts"
$shortcuts = @(
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "gnos-ng.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Programs")) "gnos-ng.lnk")
)
foreach ($shortcut in $shortcuts) {
    if (Test-Path $shortcut) {
        Remove-Item -LiteralPath $shortcut -Force -ErrorAction SilentlyContinue
        Write-Host "  $shortcut"
    }
}

# ---------------------------------------------------------------- Alte Daten
Say "Removing old AppData folders"
foreach ($path in @($OldCfg, $OldData)) {
    if (Test-Path $path) {
        Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "  $path"
    }
}

# ---------------------------------------------------------------- Textual
if ($python) {
    if (Ask "Remove Textual (Python package) too?") {
        $result = Run-Native $python @("-m", "pip", "uninstall", "-y", "textual")
        if ($result.Code -eq 0) {
            Write-Host "  Textual removed."
        } else {
            Warn "Textual could not be removed."
        }
    }
}

# ---------------------------------------------------------------- Python
Write-Host ""
Write-Host "Python is a separate program and is NOT removed automatically." -ForegroundColor Yellow
Write-Host "Other projects on this computer may use Python too." -ForegroundColor Yellow
Write-Host ""
$removePython = $false
$portablePython = Join-Path $Root "python\python.exe"
if (Test-Path $portablePython) {
    Write-Host "The bundled Python is removed with the folder; no system uninstall." -ForegroundColor Green
} elseif (-not $Yes) {
    $answer = Read-Host "Do you really want to uninstall Python 3.12? [y/N]"
    if ($answer -match '^(y|j)$') {
        Write-Host ""
        Write-Host "LAST WARNING: Python is removed system-wide." -ForegroundColor White -BackgroundColor DarkRed
        Write-Host "Other Python projects will no longer work." -ForegroundColor Red
        $again = Read-Host "Enter 'Y' again to confirm"
        if ($again -match '^(y|j)$') {
            $removePython = $true
        } else {
            Write-Host "Python stays installed." -ForegroundColor Green
        }
    } else {
        Write-Host "Python stays installed." -ForegroundColor Green
    }
} else {
    Write-Host "Python stays installed (-Yes never removes Python automatically)." -ForegroundColor Green
}

if ($removePython) {
    $success = $false
    if ($python) {
        $winget = Get-Command winget -ErrorAction SilentlyContinue
        if ($winget) {
            Write-Host "  Trying: winget uninstall Python.Python.3.12" -ForegroundColor Cyan
            $result = Run-Native "winget" @(
                "uninstall", "--id", "Python.Python.3.12", "--exact",
                "--silent", "--disable-interactivity",
                "--accept-source-agreements"
            )
            foreach ($line in $result.Output) { Write-Host "    $line" }
            if ($result.Code -eq 0) { $success = $true }
        }

        if (-not $success) {
            $roots = @(
                "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
                "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
                "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
            )
            $entry = $null
            foreach ($root in $roots) {
                Get-ChildItem -Path $root -ErrorAction SilentlyContinue | ForEach-Object {
                    if (-not $entry) {
                        $props = Get-ItemProperty -Path $_.PSPath -ErrorAction SilentlyContinue
                        if ($props.DisplayName -match '^Python 3\.12') {
                            $entry = $props
                        }
                    }
                }
            }
            if ($entry) {
                $cmd = $entry.QuietUninstallString
                if (-not $cmd) { $cmd = $entry.UninstallString }
                if ($cmd) {
                    $cmd = $cmd -replace '(?i)/I\{', '/X{'
                    if ($cmd -notmatch '(?i)(/q|/quiet|/qn)') { $cmd += ' /quiet' }
                    Write-Host "  Registry uninstall: $($entry.DisplayName)" -ForegroundColor Cyan
                    Write-Host "    $cmd"
                    $proc = Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", $cmd) -Wait -PassThru
                    if ($proc.ExitCode -eq 0) { $success = $true }
                }
            }
        }

        if ($success) {
            Start-Sleep -Seconds 2
            if (Test-Path $python) {
                Warn "Uninstall reported, but $python still exists. Please check manually."
                $success = $false
            }
        }
    }

    if ($success) {
        Write-Host "  Python was uninstalled." -ForegroundColor Green
    } else {
        Warn "Python could not be removed automatically."
        Write-Host "Please remove it manually: Settings > Apps > Python 3.12." -ForegroundColor Yellow
        Write-Host "Or in an admin command prompt:" -ForegroundColor Yellow
        Write-Host "  winget uninstall --id Python.Python.3.12 --exact" -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- Projektordner
Say "Removing program files"
$keep = @(
    ([IO.Path]::GetFullPath((Join-Path $Root "remove.cmd"))).ToLowerInvariant(),
    ([IO.Path]::GetFullPath((Join-Path $Root "windows\remove.ps1"))).ToLowerInvariant()
)
function Remove-Tree([string]$Path) {
    foreach ($item in @(Get-ChildItem -LiteralPath $Path -Force -ErrorAction SilentlyContinue)) {
        $full = ([IO.Path]::GetFullPath($item.FullName)).ToLowerInvariant()
        if ($keep -contains $full) { continue }
        if ($item.PSIsContainer) {
            Remove-Tree $item.FullName
            Remove-Item -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue
        } else {
            Remove-Item -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue
        }
    }
}
Remove-Tree $Root

$remaining = @(Get-ChildItem -LiteralPath $Root -Force -ErrorAction SilentlyContinue)
if ($remaining.Count -gt 0) {
    Write-Host "  Remaining:"
    foreach ($item in $remaining) { Write-Host "    $($item.Name)" }
    Write-Host ""
    Write-Host "Please delete the folder in Explorer now:" -ForegroundColor Yellow
    Write-Host "  $Root" -ForegroundColor Yellow
} else {
    Write-Host "  Program folder completely removed."
}
Write-Host ""
Write-Host "gnos-ng and Mercury were removed." -ForegroundColor Green
exit 0
