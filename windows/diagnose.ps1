#requires -Version 5.1
<#
    Diagnose fuer gnos-ng unter Windows.
    Aendert nichts; zeigt nur Geraete, Python, Textual, Mercury und Logs.
#>
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $Root "var"
$CfgDir = Join-Path $Root "etc"
if (-not (Test-Path $CfgDir)) {
    $CfgDir = Join-Path $env:APPDATA "gnos-ng"
}
if (-not (Test-Path $DataDir)) {
    $DataDir = Join-Path $env:LOCALAPPDATA "gnos-ng"
}

function Section($text) {
    Write-Host ""
    Write-Host "== $text ==" -ForegroundColor Cyan
}

function Run-Native([string]$Exe, [string[]]$Arguments) {
    try {
        $out = & $Exe @Arguments 2>&1
        return @{ Code = $LASTEXITCODE; Output = @($out | ForEach-Object { "$_" }) }
    } catch {
        return @{ Code = -1; Output = @("$($_.Exception.Message)") }
    }
}

Section "System"
Write-Host ([Environment]::OSVersion.VersionString)
Write-Host ("64 Bit: " + [Environment]::Is64BitOperatingSystem)
Write-Host ("PowerShell: " + $PSVersionTable.PSVersion.ToString())

Section "Radio (PnP)"
$pattern = 'IC-7100|IC-7610|IC-9700|CP210|Silicon Labs|USB Audio CODEC|SignaLink|FTDI|Prolific'
$pnp = @()
try {
    $pnp = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
        Where-Object { $_.FriendlyName -match $pattern })
} catch { }
if ($pnp.Count -eq 0) {
    Write-Host "NO USB radio detected." -ForegroundColor Red
} else {
    $pnp | Select-Object FriendlyName, Class, Status, InstanceId | Format-Table -AutoSize
}

Section "COM ports"
try {
    $ports = @([System.IO.Ports.SerialPort]::GetPortNames())
    if ($ports.Count -eq 0) { Write-Host "none" }
    foreach ($port in $ports) {
        $name = ""
        try {
            $dev = Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match "\($port\)" } |
                Select-Object -First 1
            if ($dev) { $name = $dev.Name }
        } catch { }
        Write-Host ("  {0}  {1}" -f $port, $name)
    }
} catch {
    Write-Host "COM ports not readable: $($_.Exception.Message)"
}

Section "Audio"
Get-CimInstance Win32_SoundDevice -ErrorAction SilentlyContinue |
    Select-Object Name, Manufacturer, Status | Format-Table -AutoSize
try {
    Get-PnpDevice -Class AudioEndpoint -PresentOnly -ErrorAction SilentlyContinue |
        Select-Object FriendlyName, Status | Format-Table -AutoSize
} catch { }

Section "Python"
foreach ($name in @("py", "python", "python3")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { Write-Host ("  {0} -> {1}" -f $name, $cmd.Source) }
}
if (Get-Command py -ErrorAction SilentlyContinue) {
    $v = Run-Native "py" @("-3", "--version")
    Write-Host ("  py -3: " + ($v.Output -join " "))
    $t = Run-Native "py" @("-3", "-c", "import textual; print(textual.__version__)")
    if ($t.Code -eq 0) {
        Write-Host ("  Textual: " + ($t.Output -join " "))
    } else {
        Write-Host "  Textual: NOT installed" -ForegroundColor Yellow
    }
}

Section "Mercury"
$mercury = $null
$mercuryRoot = Join-Path $Root "mercury"
if (Test-Path $mercuryRoot) {
    $mercury = Get-ChildItem $mercuryRoot -Recurse -Filter mercury.exe -ErrorAction SilentlyContinue |
        Select-Object -First 1
}
if (-not $mercury -and (Test-Path (Join-Path $env:LOCALAPPDATA "gnos-ng"))) {
    $mercury = Get-ChildItem (Join-Path $env:LOCALAPPDATA "gnos-ng") -Recurse -Filter mercury.exe -ErrorAction SilentlyContinue |
        Select-Object -First 1
}
if ($mercury) {
    Write-Host ("  exe: " + $mercury.FullName)
} else {
    Write-Host "  mercury.exe not found" -ForegroundColor Yellow
}
$procs = @(Get-Process -Name mercury, mercury-ui -ErrorAction SilentlyContinue)
if ($procs.Count -gt 0) {
    $procs | Select-Object Id, ProcessName, Path | Format-Table -AutoSize
} else {
    Write-Host "  no Mercury process"
}
$client = New-Object System.Net.Sockets.TcpClient
$open = $false
try {
    $iar = $client.BeginConnect("127.0.0.1", 8300, $null, $null)
    if ($iar.AsyncWaitHandle.WaitOne(500)) { $client.EndConnect($iar); $open = $true }
} catch { }
finally { $client.Close() }
Write-Host ("  Port 8300: " + $(if ($open) { "open" } else { "closed" }))

if ($mercury) {
    Section "Mercury -z"
    $z = Run-Native $mercury.FullName @("-z")
    $z.Output | ForEach-Object { Write-Host "  $_" }
}

Section "Configuration"
$mercuryIni = Join-Path $DataDir "mercury.ini"
if (Test-Path $mercuryIni) {
    Write-Host "  $mercuryIni"
    Get-Content $mercuryIni | ForEach-Object { Write-Host "    $_" }
} else {
    Write-Host "  no mercury.ini"
}
$gnosIni = Join-Path $CfgDir "gnos.ini"
if (Test-Path $gnosIni) {
    Write-Host "  $gnosIni"
    Get-Content $gnosIni | Select-Object -First 40 | ForEach-Object { Write-Host "    $_" }
} else {
    Write-Host "  no gnos.ini"
}

Section "Last logs"
foreach ($name in @("mercury.err.log", "mercury.out.log", "gnos.log")) {
    $path = Join-Path $DataDir $name
    if (Test-Path $path) {
        Write-Host "  --- $name"
        Get-Content $path -Tail 15 | ForEach-Object { Write-Host "    $_" }
    }
}

Write-Host ""
Write-Host "Diagnosis finished. Nothing was changed." -ForegroundColor Green
