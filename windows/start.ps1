#requires -Version 5.1
<#
    Diagnose-Start im Terminalfenster: startet Mercury (falls noetig) und
    danach gnos-ng mit der Textual-UI (--terminal).
    Liest die von setup.ps1 erzeugte windows.json.
#>
$ErrorActionPreference = "Stop"
trap {
    Write-Host ""
    Write-Host "ERROR: $_" -ForegroundColor Red
    exit 1
}

$root = Split-Path -Parent $PSScriptRoot
$infoPath = Join-Path $root "etc\windows.json"
if (-not (Test-Path $infoPath)) {
    # Fallback fuer Installationen vor dem portablen Layout
    $oldInfo = Join-Path $env:APPDATA "gnos-ng\windows.json"
    if (Test-Path $oldInfo) {
        $infoPath = $oldInfo
    } else {
        throw "Please run windows\setup.cmd first."
    }
}
$info = Get-Content -Path $infoPath -Raw | ConvertFrom-Json

function Test-Port([int]$Port) {
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(800)) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        if ($client) { $client.Close() }
    }
}

Set-Location $info.Root
$env:PYTHONUTF8 = "1"

$mercuryProcess = $null
if (-not (Test-Port 8300)) {
    if ($info.MercuryExe) {
        Write-Host "Starting Mercury ..."
        $mercuryArgs = @()
        if ($info.MercuryConfig) { $mercuryArgs = @("-C", $info.MercuryConfig) }
        $mercuryProcess = Start-Process -FilePath $info.MercuryExe `
            -ArgumentList $mercuryArgs -WindowStyle Hidden -PassThru
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 500
            if (Test-Port 8300) { break }
        }
        if (-not (Test-Port 8300)) {
            Write-Host "WARNING: Mercury is not reachable on port 8300." -ForegroundColor Yellow
            Write-Host "Please set up audio/PTT in Mercury." -ForegroundColor Yellow
        }
    } else {
        Write-Host "WARNING: no Mercury path configured; starting gnos-ng without Mercury." -ForegroundColor Yellow
    }
}

$oldEap = $ErrorActionPreference
try {
    $ErrorActionPreference = "Continue"
    & $info.PythonExe -m gnos_ng --config $info.Config --ui textual --terminal @args
} finally {
    $ErrorActionPreference = $oldEap
    if ($mercuryProcess -and -not $mercuryProcess.HasExited) {
        Write-Host "Stopping Mercury ..."
        Stop-Process -Id $mercuryProcess.Id -Force
    }
}
