# gnos-ng setup for Windows - shared functions
#
# Wird von setup.ps1 (Konsole, Diagnose/unbeaufsichtigt) und setup-gui.ps1
# (grafischer Assistent, Standard ueber Setup.exe) per Dot-Sourcing geladen.
# Erwartet im aufrufenden Skript: $Root, $CfgDir, $DataDir, $MercuryDir,
# $Utf8NoBom.  Nur ASCII in dieser Datei (PowerShell 5.1 liest Dateien ohne
# BOM als ANSI).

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

function Test-Callsign([string]$Value, [int]$MaxBase = 6) {
    # Amateur radio callsign: base must contain at least one letter and one
    # digit (rejects accidental y/n/j answers; Befund V2).
    if (-not $Value) { return $false }
    $c = $Value.Trim().ToUpper()
    if ($c -notmatch '^[A-Z0-9]{2,7}(-[0-9]{1,2})?$') { return $false }
    $parts = $c -split "-", 2
    $base = $parts[0]
    if ($base.Length -gt $MaxBase) { return $false }
    if ($base -notmatch '[A-Z]' -or $base -notmatch '[0-9]') { return $false }
    if ($MaxBase -le 6 -and $parts.Count -gt 1) {
        $ssid = [int]$parts[1]
        if ($ssid -lt 0 -or $ssid -gt 15) { return $false }
    }
    return $true
}

function Test-StationCallsign([string]$Value) {
    # SSID 7 is reserved for mail and cannot be the station SSID.
    if (-not (Test-Callsign $Value 6)) { return $false }
    $parts = $Value.Trim().ToUpper() -split "-", 2
    if ($parts.Count -lt 2 -or [int]$parts[1] -eq 7) { return $false }
    return $true
}

function Read-ValidCallsign([string]$Prompt, [string]$Default = "",
                            [int]$MaxBase = 6, [bool]$AllowEmpty = $false) {
    while ($true) {
        $label = if ($Default) { "$Prompt [$Default]" } else { $Prompt }
        $ans = (Read-Host $label).Trim()
        if (-not $ans) { $ans = $Default.Trim() }
        $ans = $ans.ToUpper()
        if (-not $ans -and $AllowEmpty) { return "" }
        if (Test-Callsign $ans $MaxBase) { return $ans }
        Warn "Invalid callsign '$ans' (must contain letters and a digit, e.g. DL1ABC-1)."
    }
}

function Invoke-Native {
    param([string]$FilePath, [string[]]$Arguments)
    # PowerShell 5.1 macht aus stderr sonst einen terminating error,
    # sobald ErrorActionPreference auf Stop steht.
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & $FilePath @Arguments 2>&1
        return [pscustomobject]@{ Code = $LASTEXITCODE; Output = @($output) }
    } finally {
        $ErrorActionPreference = $old
    }
}

function Invoke-GnosElevatedHidden([string]$ScriptText) {
    # PowerShell erhoeht und ohne sichtbares Konsolenfenster ausfuehren.
    # Sichtbar bleibt nur die Windows-UAC-Abfrage.
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($ScriptText))
    $exe = Join-Path $PSHOME "powershell.exe"
    $argList = @("-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                 "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded)
    $proc = Start-Process -FilePath $exe -ArgumentList $argList -Verb RunAs -Wait -PassThru -WindowStyle Hidden
    if ($proc) { return $proc.ExitCode }
    throw "administrator process not started"
}

function Invoke-GnosFirewallCommands([string[]]$Parts) {
    # netsh-Befehle ausfuehren; ohne Adminrechte in einem erhoehten, aber
    # unsichtbaren PowerShell-Fenster (nur UAC ist sichtbar).
    if (-not $Parts -or $Parts.Count -eq 0) { return }
    $cmd = $Parts -join " & "
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
               ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        cmd.exe /c $cmd | Out-Null
        return
    }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("gnos-fw-" + [guid]::NewGuid().ToString("N") + ".cmd")
    try {
        $text = "@echo off`r`n" + (($Parts -join "`r`n") + "`r`n")
        [IO.File]::WriteAllText($tmp, $text, [Text.Encoding]::ASCII)
        $q = $tmp.Replace("'", "''")
        $script = "& cmd.exe /c '{0}'; exit `$LASTEXITCODE" -f $q
        $null = Invoke-GnosElevatedHidden $script
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

function Test-PythonCandidate([string]$Exe, [string[]]$Arguments) {
    try {
        $argList = @($Arguments) + @("-c", "import sys; print('%d.%d' % sys.version_info[:2])")
        $result = Invoke-Native $Exe $argList
        if ($result.Code -eq 0 -and $result.Output) {
            $version = ($result.Output | Select-Object -Last 1).ToString().Trim()
            if ([version]$version -ge [version]"3.9") {
                return @{ Exe = $Exe; Args = @($Arguments); Version = $version }
            }
        }
    } catch {
        return $null
    }
    return $null
}

function Find-Python {
    # 0. Mitgelieferte portable Python-Distribution bevorzugen.
    $portable = Join-Path $Root "python\python.exe"
    if (Test-Path $portable) {
        $found = Test-PythonCandidate $portable @()
        if ($found) { return $found }
    }

    # 1. Explizite Installationspfade (winget/python.org), auch wenn der
    #    aktuelle cmd-Prozess noch eine veraltete PATH-Umgebung hat.
    $explicit = @()
    $patterns = @()
    if ($env:LOCALAPPDATA) {
        $patterns += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe")
        $patterns += (Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe")
    }
    if ($env:ProgramFiles) {
        $patterns += (Join-Path $env:ProgramFiles "Python3*\python.exe")
    }
    if (${env:ProgramFiles(x86)}) {
        $patterns += (Join-Path ${env:ProgramFiles(x86)} "Python3*\python.exe")
    }
    $patterns += "C:\Python3*\python.exe"
    $patterns += "C:\Windows\py.exe"
    foreach ($pattern in $patterns) {
        Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue | ForEach-Object {
            if ($_.Name -ieq "py.exe") {
                $explicit += @{ Exe = $_.FullName; Args = @("-3") }
            } else {
                $explicit += @{ Exe = $_.FullName; Args = @() }
            }
        }
    }

    # 2. Registry (python.org und aeltere Installationen)
    foreach ($root in @("HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore")) {
        Get-ChildItem -Path $root -ErrorAction SilentlyContinue | ForEach-Object {
            $install = Get-ItemProperty -Path (Join-Path $_.PSPath "InstallPath") -ErrorAction SilentlyContinue
            if ($install) {
                $exe = $install.ExecutablePath
                if (-not $exe -and $install.'(default)') {
                    $exe = Join-Path $install.'(default)' "python.exe"
                }
                if ($exe -and (Test-Path $exe)) {
                    $explicit += @{ Exe = $exe; Args = @() }
                }
            }
        }
    }

    # 3. PATH
    foreach ($name in @("py", "python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            if ($name -eq "py") {
                $explicit += @{ Exe = $cmd.Source; Args = @("-3") }
            } else {
                $explicit += @{ Exe = $cmd.Source; Args = @() }
            }
        }
    }

    $seen = @{}
    foreach ($candidate in $explicit) {
        $key = "$($candidate.Exe)|$($candidate.Args -join ' ')"
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $found = Test-PythonCandidate $candidate.Exe $candidate.Args
        if ($found) { return $found }
    }
    return $null
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Test-Port([int]$Port) {
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(800)) {
            return $false
        }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        if ($client) { $client.Close() }
    }
}

function Find-MercuryInstalled([string]$Explicit) {
    $paths = @()
    if ($Explicit) { $paths += $Explicit }
    foreach ($name in @("mercury.exe", "mercury-ui.exe")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $paths += $cmd.Source }
    }
    if ($env:ProgramFiles) {
        $paths += (Join-Path $env:ProgramFiles "Mercury\mercury.exe")
        $paths += (Join-Path $env:ProgramFiles "Mercury\mercury-ui.exe")
    }
    if (${env:ProgramFiles(x86)}) {
        $paths += (Join-Path ${env:ProgramFiles(x86)} "Mercury\mercury.exe")
        $paths += (Join-Path ${env:ProgramFiles(x86)} "Mercury\mercury-ui.exe")
    }
    if ($env:LOCALAPPDATA) {
        $paths += (Join-Path $env:LOCALAPPDATA "Programs\Mercury\mercury.exe")
        $paths += (Join-Path $env:LOCALAPPDATA "Programs\Mercury\mercury-ui.exe")
        $paths += (Join-Path $env:LOCALAPPDATA "Mercury\mercury.exe")
        $paths += (Join-Path $env:LOCALAPPDATA "Mercury\mercury-ui.exe")
    }
    if (Test-Path $MercuryDir) {
        $managed = Get-ChildItem -Path $MercuryDir -Recurse -Filter "mercury.exe" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($managed) { $paths += $managed.FullName }
    }
    foreach ($path in $paths) {
        if ($path -and (Test-Path $path) -and (Split-Path $path -Leaf) -eq "mercury.exe") {
            return $path
        }
    }
    return ""
}

function Get-MercuryZip {
    $release = Invoke-RestMethod -Uri "https://api.github.com/repos/Rhizomatica/mercury/releases/latest" -Headers @{ "User-Agent" = "gnos-ng-setup" }
    $asset = $release.assets | Where-Object { $_.name -match '(?i)w64.*\.zip$' } | Select-Object -First 1
    if (-not $asset) {
        throw "No Windows ZIP found in the current Mercury release."
    }
    $zip = Join-Path $env:TEMP $asset.name
    Write-Host "  Downloading $($asset.name) ..."
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $zip -UseBasicParsing
    if ($asset.digest -and $asset.digest -match '^sha256:(.+)$') {
        $expected = $matches[1].ToLower()
        $actual = (Get-FileHash -Algorithm SHA256 -Path $zip).Hash.ToLower()
        if ($actual -ne $expected) {
            throw "SHA-256 of the Mercury ZIP does not match."
        }
        Write-Host "  SHA-256 OK"
    }
    New-Item -ItemType Directory -Force -Path $MercuryDir | Out-Null
    Get-ChildItem -Path $MercuryDir -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Expand-Archive -Path $zip -DestinationPath $MercuryDir -Force
    Get-ChildItem -Path $MercuryDir -Recurse -File -ErrorAction SilentlyContinue |
        Unblock-File -ErrorAction SilentlyContinue
    $exe = Get-ChildItem -Path $MercuryDir -Recurse -Filter "mercury.exe" |
        Select-Object -First 1
    if (-not $exe) {
        throw "mercury.exe not found in the ZIP."
    }
    return $exe.FullName
}

function Get-TempInstallText([string]$Folder) {
    # Setup.exe started directly inside the ZIP (Explorer or a ZIP program):
    # Windows unpacks it into a temporary folder that is cleaned up later, so
    # files vanish during the setup (e.g. direwolf.exe).  "" = folder is fine.
    $full = [IO.Path]::GetFullPath($Folder).TrimEnd('\') + '\'
    $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
    $isTemp = $full.StartsWith($temp, [StringComparison]::OrdinalIgnoreCase) -or
              $full -match '\\AppData\\Local\\Temp\\' -or $full -match '\.zip\\'
    if (-not $isTemp) { return "" }
    return ("The setup was started directly from the ZIP file, so Windows runs it from a temporary folder:`r`n" +
            "$Folder`r`n`r`nFiles there are removed again (e.g. direwolf.exe is then missing).`r`n`r`n" +
            "Please extract the ZIP completely first (right-click > Extract All, e.g. to C:\gnos), " +
            "then start Setup.exe in the extracted gnos-ng folder.")
}

function Find-Direwolf {
    # Only the Direwolf inside the gnos folder (<Root>\direwolf); nothing
    # outside the program folder is used or installed.
    $exe = Join-Path $Root "direwolf\direwolf.exe"
    if (Test-Path $exe) { return $exe }
    return ""
}

function Get-DirewolfZip {
    # The portable package already contains Direwolf; this is for the other
    # installations.  Same version as windows/portable/build_portable.sh.
    $name = "direwolf-1.8.1-a231971_x86_64.zip"
    $url = "https://github.com/wb2osz/direwolf/releases/download/1.8.1/$name"
    $expected = "5389257646882f8c86cf598c1d403fd3400fa915ca70b1843cd61cc43656a1fa"
    $dir = Join-Path $Root "direwolf"
    $tmp = Join-Path $Root "var\direwolf-download"
    New-Item -ItemType Directory -Force -Path $tmp, $dir | Out-Null
    $zip = Join-Path $tmp $name
    Write-Host "  Downloading $name ..."
    Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
    $actual = (Get-FileHash -Algorithm SHA256 -Path $zip).Hash.ToLower()
    if ($actual -ne $expected) {
        throw "SHA-256 of the Direwolf ZIP does not match."
    }
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    $exe = Get-ChildItem -Path $tmp -Recurse -Filter "direwolf.exe" | Select-Object -First 1
    if (-not $exe) { throw "direwolf.exe not found in the ZIP." }
    Copy-Item -Path (Join-Path $exe.DirectoryName "*") -Destination $dir -Recurse -Force
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem -Path $dir -Recurse -File | Unblock-File -ErrorAction SilentlyContinue
    return (Find-Direwolf)
}

function Parse-MercuryDevices([string]$Exe) {
    $probe = Invoke-Native $Exe @("-z")
    if ($probe.Code -ne 0) {
        Warn "mercury -z reported an error (code $($probe.Code)); evaluating the output anyway."
    }
    return (ConvertFrom-MercuryDevices $probe.Output)
}

function ConvertFrom-MercuryDevices($raw) {
    $section = ""
    $result = @{ playback = @(); capture = @() }
    foreach ($line in @($raw)) {
        $text = "$line"
        if ($text -match '^\s*playback devices:') { $section = "playback"; continue }
        if ($text -match '^\s*capture devices:') { $section = "capture"; continue }
        if ($section -and $text -match 'device:\s*name:\s*[''"](.*?)[''"]\s+id:\s*[''"](.*?)[''"]') {
            $result[$section] += [pscustomobject]@{
                Name = $matches[1]
                Id = $matches[2]
            }
        }
    }
    $rawLines = @($raw | ForEach-Object { "$_" })
    return @{ Devices = $result; Raw = $rawLines }
}

function Select-AudioDevice($Devices, [string]$Label, [string]$Preferred) {
    $list = @($Devices)
    if ($list.Count -eq 0) {
        return $null
    }
    $preferredDevices = @($list | Where-Object { $_.Name -match $Preferred })
    if ($preferredDevices.Count -eq 1) {
        Write-Host "  $Label`: $($preferredDevices[0].Name)"
        return $preferredDevices[0]
    }
    Write-Host "  $Label`:"
    for ($i = 0; $i -lt $list.Count; $i++) {
        Write-Host ("    {0}) {1}  [{2}]" -f ($i + 1), $list[$i].Name, $list[$i].Id)
    }
    $choice = Read-Host "  Choice [1]"
    if (-not $choice) { $choice = "1" }
    $index = 0
    if (-not [int]::TryParse($choice, [ref]$index)) { $index = 1 }
    $index = [Math]::Max(1, [Math]::Min($list.Count, $index))
    return $list[$index - 1]
}

function Get-IcomModels {
    return @(
        [pscustomobject]@{ Name = "IC-7100"; Hamlib = 3070; Baud = 19200; Match = "IC-7100" },
        [pscustomobject]@{ Name = "IC-7300"; Hamlib = 3073; Baud = 115200; Match = "IC-7300" },
        [pscustomobject]@{ Name = "IC-7610"; Hamlib = 3078; Baud = 115200; Match = "IC-7610" },
        [pscustomobject]@{ Name = "IC-705"; Hamlib = 3085; Baud = 115200; Match = "IC-705" },
        [pscustomobject]@{ Name = "IC-9700"; Hamlib = 3081; Baud = 19200; Match = "IC-9700" }
    )
}

function Get-YaesuModels {
    # Yaesu CAT (ASCII); Ids = answers to "ID;".  Default baud = factory CAT RATE.
    return @(
        [pscustomobject]@{ Name = "FT-991 / FT-991A"; Hamlib = 1035; Baud = 4800; Match = ""; Ids = @("0570", "0670") },
        [pscustomobject]@{ Name = "FT-891"; Hamlib = 1036; Baud = 4800; Match = ""; Ids = @("0650") },
        [pscustomobject]@{ Name = "FT-710"; Hamlib = 1049; Baud = 38400; Match = ""; Ids = @("0800") },
        [pscustomobject]@{ Name = "FTDX10"; Hamlib = 1042; Baud = 38400; Match = ""; Ids = @("0761") },
        [pscustomobject]@{ Name = "FTDX101D"; Hamlib = 1040; Baud = 38400; Match = ""; Ids = @("0681") },
        [pscustomobject]@{ Name = "FTDX101MP"; Hamlib = 1044; Baud = 38400; Match = ""; Ids = @("0682") }
    )
}

function Get-RadioModels {
    # list for the choice: Icom first (unchanged order), then Yaesu, then CM108
    return @(
        @(Get-IcomModels) +
        @(Get-YaesuModels) +
        @([pscustomobject]@{ Name = "Digirig Lite (USB interface, no CAT)"; Hamlib = 0; Baud = 0; Match = "Digirig"; Cm108 = $true })
    )
}

function Test-IsCm108Model($Model) {
    return ($null -ne $Model -and [bool]$Model.Cm108)
}

function Find-DetectedModels($Devices, $Models) {
    $found = @()
    foreach ($device in @($Devices)) {
        $text = ""
        if ($device.FriendlyName) { $text += " $($device.FriendlyName)" }
        if ($device.InstanceId) { $text += " $($device.InstanceId)" }
        foreach ($model in $Models) {
            if (-not $model.Match) { continue }
            if ($text -match $model.Match) {
                if (-not ($found | Where-Object { $_.Name -eq $model.Name })) {
                    $found += $model
                }
            }
        }
    }
    return $found
}

function ConvertFrom-CivIdReply([byte[]]$Data) {
    # Reply to "read transceiver ID" (19 00): FE FE E0 <from> 19 00 <id> FD.
    # <id> is the default CI-V address of the model.  Our own echoed request
    # (FE FE <addr> E0 19 00 FD) does not match.  Returns the model or $null.
    $ids = @{ 0x88 = 3070; 0x94 = 3073; 0x98 = 3078; 0xA4 = 3085; 0xA2 = 3081 }
    if (-not $Data) { return $null }
    for ($i = 0; $i + 7 -lt $Data.Length; $i++) {
        if ($Data[$i] -eq 0xFE -and $Data[$i + 1] -eq 0xFE -and $Data[$i + 2] -eq 0xE0 -and
            $Data[$i + 4] -eq 0x19 -and $Data[$i + 5] -eq 0x00 -and $Data[$i + 7] -eq 0xFD) {
            $id = [int]$Data[$i + 6]
            if ($ids.ContainsKey($id)) { return (Get-ModelByHamlib $ids[$id]) }
        }
    }
    return $null
}

function ConvertFrom-CivFreqReply([byte[]]$Data, [byte]$Address) {
    # FE FE E0 <addr> 03 <5 bytes BCD, low first> FD -> Hz (0 = unknown)
    if (-not $Data) { return 0 }
    for ($i = 0; $i + 10 -lt $Data.Length; $i++) {
        if ($Data[$i] -eq 0xFE -and $Data[$i + 1] -eq 0xFE -and $Data[$i + 2] -eq 0xE0 -and
            $Data[$i + 3] -eq $Address -and $Data[$i + 4] -eq 0x03 -and $Data[$i + 10] -eq 0xFD) {
            $hz = [long]0
            for ($k = 9; $k -ge 5; $k--) {
                $b = [int]$Data[$i + $k]
                $hz = $hz * 100 + (($b -shr 4) * 10) + ($b -band 0x0F)
            }
            return $hz
        }
    }
    return 0
}

function Get-CivFrequency($Port, [byte]$Address) {
    $query = [byte[]](0xFE, 0xFE, $Address, 0xE0, 0x03, 0xFD)
    $Port.DiscardInBuffer()
    $Port.Write($query, 0, $query.Length)
    Start-Sleep -Milliseconds 250
    $count = $Port.BytesToRead
    if ($count -le 0) { return 0 }
    $buffer = New-Object byte[] $count
    [void]$Port.Read($buffer, 0, $count)
    return (ConvertFrom-CivFreqReply $buffer $Address)
}

function Get-CivSetting($Civ) {
    # value of "civ =" in gnos.ini (Yaesu: COMx:<baud>:yaesu)
    if (-not $Civ) { return "" }
    if ($Civ.Vendor -eq "yaesu") { return ("{0}:{1}:yaesu" -f $Civ.Port, $Civ.Baud) }
    return ("{0}:{1}:{2:X2}" -f $Civ.Port, $Civ.Baud, [int]$Civ.Address)
}

# ---------------------------------------------------------- sound cards
# Direwolf for Windows numbers the sound cards like waveIn/waveOut.
function Get-WaveDevices {
    if (-not ("GnosWave" -as [type])) {
        Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public static class GnosWave {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct InCaps { public ushort Mid, Pid; public uint Version;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string Name;
        public uint Formats; public ushort Channels, Reserved; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct OutCaps { public ushort Mid, Pid; public uint Version;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string Name;
        public uint Formats; public ushort Channels, Reserved; public uint Support; }
    [DllImport("winmm.dll")] static extern uint waveInGetNumDevs();
    [DllImport("winmm.dll")] static extern uint waveOutGetNumDevs();
    [DllImport("winmm.dll", CharSet = CharSet.Unicode)] static extern uint waveInGetDevCapsW(UIntPtr id, ref InCaps c, uint size);
    [DllImport("winmm.dll", CharSet = CharSet.Unicode)] static extern uint waveOutGetDevCapsW(UIntPtr id, ref OutCaps c, uint size);
    public static string[] Inputs() { var r = new List<string>();
        for (uint i = 0; i < waveInGetNumDevs(); i++) { var c = new InCaps();
            waveInGetDevCapsW((UIntPtr)i, ref c, (uint)Marshal.SizeOf(c)); r.Add(c.Name); }
        return r.ToArray(); }
    public static string[] Outputs() { var r = new List<string>();
        for (uint i = 0; i < waveOutGetNumDevs(); i++) { var c = new OutCaps();
            waveOutGetDevCapsW((UIntPtr)i, ref c, (uint)Marshal.SizeOf(c)); r.Add(c.Name); }
        return r.ToArray(); }
}
"@
    }
    return [pscustomobject]@{ Inputs = @([GnosWave]::Inputs()); Outputs = @([GnosWave]::Outputs()) }
}

function Find-RadioAudio([string[]]$Names) {
    # index of the radio's USB sound card; a single card is taken; else -1
    $list = @($Names)
    for ($i = 0; $i -lt $list.Count; $i++) {
        if ($list[$i] -match 'USB Audio CODEC|USB.*CODEC|SignaLink|USB Audio') { return $i }
    }
    if ($list.Count -eq 1) { return 0 }
    return -1
}

function Find-Cm108Devices([string]$PythonExe = "") {
    # CM108-HID-Geraete (z. B. Digirig Lite) ueber Python hwdetect oder PnP-Fallback ermitteln.
    if (-not $PythonExe) {
        $cand = Join-Path $Root "python\python.exe"
        if (Test-Path -LiteralPath $cand) { $PythonExe = $cand }
    }
    $pyWorked = $false
    $devices = @()
    if ($PythonExe -and (Test-Path -LiteralPath $PythonExe)) {
        try {
            Push-Location $Root
            try {
                $res = Invoke-Native $PythonExe @("-m", "gnos_ng.hwdetect", "cm108")
            } finally {
                Pop-Location
            }
            if ($res.Code -eq 0) {
                $pyWorked = $true
                foreach ($line in @($res.Output)) {
                    $raw = "$line".Trim()
                    if (-not $raw) { continue }
                    $parts = @($raw -split "`t")
                    if ($parts.Count -lt 2 -or -not $parts[1].Trim()) { continue }
                    $gpio = 3
                    if ($parts.Count -ge 3) {
                        $parsedGpio = 0
                        if ([int]::TryParse($parts[2].Trim(), [ref]$parsedGpio) -and $parsedGpio -ge 1 -and $parsedGpio -le 8) {
                            $gpio = $parsedGpio
                        }
                    }
                    $vidPid = if ($parts.Count -ge 5) { $parts[4].Trim().ToLower() } else { "" }
                    $dev = [pscustomobject]@{
                        Name     = if ($parts[0].Trim()) { $parts[0].Trim() } else { "Digirig Lite" }
                        Hid      = $parts[1].Trim()
                        Gpio     = $gpio
                        Card     = if ($parts.Count -ge 4) { $parts[3].Trim() } else { "" }
                        VidPid   = $vidPid
                        Writable = if ($parts.Count -ge 6) { $parts[5].Trim() } else { "" }
                        IsDigirig = ($vidPid -eq "0d8c:0012")
                        Source   = "python"
                    }
                    $devices += $dev
                }
                Write-SetupDebug "cm108 detect (python): $($devices.Count) device(s)"
                foreach ($d in $devices) {
                    Write-SetupDebug "cm108: name='$($d.Name)' hid='$($d.Hid)' gpio=$($d.Gpio) card='$($d.Card)' writable='$($d.Writable)'"
                }
                return @(@($devices | Where-Object { $_.IsDigirig }) + @($devices | Where-Object { -not $_.IsDigirig }))
            } else {
                Write-SetupDebug "cm108 detect (python) exited with code $($res.Code)"
            }
        } catch {
            Write-SetupDebug "cm108 detect (python) failed: $_"
        }
    }
    if (-not $pyWorked) {
        try {
            $pnp = @(Get-PnpDevice -PresentOnly -Class HIDClass -ErrorAction SilentlyContinue |
                Where-Object { $_.InstanceId -match '^HID\\VID_0D8C' })
            foreach ($p in $pnp) {
                $inst = "$($p.InstanceId)".Trim()
                if (-not $inst) { continue }
                $hid = "\\?\" + ($inst.ToLower() -replace '\\', '#') + "#{4d1e55b2-f16f-11cf-88cb-001111000030}"
                $name = if ($p.FriendlyName) { "$($p.FriendlyName)".Trim() } else { "Digirig Lite" }
                $vidPid = ""
                if ($inst -match 'VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})') {
                    $vidPid = ("{0}:{1}" -f $matches[1], $matches[2]).ToLower()
                }
                $dev = [pscustomobject]@{
                    Name     = $name
                    Hid      = $hid
                    Gpio     = 3
                    Card     = ""
                    VidPid   = $vidPid
                    Writable = ""
                    IsDigirig = ($vidPid -eq "0d8c:0012")
                    Source   = "pnp"
                }
                $devices += $dev
            }
            Write-SetupDebug "cm108 detect (pnp fallback): $($devices.Count) device(s)"
            foreach ($d in $devices) {
                Write-SetupDebug "cm108 (pnp): name='$($d.Name)' hid='$($d.Hid)' gpio=$($d.Gpio)"
            }
        } catch {
            Write-SetupDebug "cm108 detect (pnp fallback) failed: $_"
        }
    }
    return @(@($devices | Where-Object { $_.IsDigirig }) + @($devices | Where-Object { -not $_.IsDigirig }))
}

# Nur das Digirig Lite (USB-Kennung 0d8c:0012) wird automatisch vorgeschlagen;
# andere CM108-Adapter teilen sich die Kennung nicht und bleiben der Handauswahl vorbehalten.
function Get-DigirigDevices($Devices) {
    return @(@($Devices) | Where-Object { $_ -and $_.IsDigirig })
}

function Get-Cm108AudioIndices($Device, [string[]]$Inputs, [string[]]$Outputs) {
    $inIdx = -1
    $outIdx = -1
    if ($Device -and $Device.Card -and ($Device.Card -match '^\s*(\d+)\s+(\d+)\s*$')) {
        $cIn = [int]$matches[1]
        $cOut = [int]$matches[2]
        if ($cIn -ge 0 -and $cIn -lt @($Inputs).Count) { $inIdx = $cIn }
        if ($cOut -ge 0 -and $cOut -lt @($Outputs).Count) { $outIdx = $cOut }
    }
    if ($inIdx -lt 0) { $inIdx = Find-RadioAudio $Inputs }
    if ($outIdx -lt 0) { $outIdx = Find-RadioAudio $Outputs }
    return [pscustomobject]@{ Input = $inIdx; Output = $outIdx }
}

function Test-DirewolfPtt([string]$Value) {
    $t = "$Value".Trim()
    if ($t -match '^(?i)(COM[0-9]+)\s+(RTS|DTR)$') { return $true }
    if ($t -match '^(?i)CM108\s+([1-8])\s+(\S+)$') { return $true }
    return $false
}

function Format-DirewolfPtt([string]$Value) {
    $t = "$Value".Trim()
    if ($t -match '^(?i)(COM[0-9]+)\s+(RTS|DTR)$') {
        return "$($matches[1].ToUpper()) $($matches[2].ToUpper())"
    }
    if ($t -match '^(?i)CM108\s+([1-8])\s+(.+)$') {
        # HID-Pfad nicht in Grossbuchstaben umwandeln
        return "CM108 $($matches[1]) $($matches[2].Trim())"
    }
    return $t
}

# ---------------------------------------------------------- debug log
function Write-SetupDebug([string]$Text) {
    # var\setup-debug.log: everything the setup saw and chose (send this file
    # when asking for help).
    try {
        $dir = Join-Path $Root "var"
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $line = "{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $Text
        [IO.File]::AppendAllText((Join-Path $dir "setup-debug.log"), "$line`r`n", (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
}

function Write-SetupSnapshot {
    Write-SetupDebug "---- system snapshot ----"
    try {
        $os = Get-CimInstance Win32_OperatingSystem
        Write-SetupDebug "Windows: $($os.Caption) $($os.Version); PowerShell $($PSVersionTable.PSVersion); folder $Root"
    } catch { Write-SetupDebug "Windows: ? $_" }
    try {
        Write-SetupDebug ("COM ports: " + (@([System.IO.Ports.SerialPort]::GetPortNames()) -join ", "))
        Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
            Where-Object { $_.Class -match 'Ports|MEDIA|AudioEndpoint' } |
            ForEach-Object { Write-SetupDebug "PnP $($_.Class): $($_.FriendlyName) [$($_.InstanceId)] $($_.Status)" }
    } catch { Write-SetupDebug "PnP: $_" }
    try {
        $w = Get-WaveDevices
        for ($i = 0; $i -lt $w.Inputs.Count; $i++) { Write-SetupDebug "audio in  $i : $($w.Inputs[$i])" }
        for ($i = 0; $i -lt $w.Outputs.Count; $i++) { Write-SetupDebug "audio out $i : $($w.Outputs[$i])" }
        if ($w.Inputs.Count -eq 0 -or $w.Outputs.Count -eq 0) { Write-SetupDebug "audio: no input or no output device" }
    } catch { Write-SetupDebug "audio: $_" }
}

function Write-SetupFile([string]$Path) {
    if (-not (Test-Path $Path)) { Write-SetupDebug "file $Path : missing"; return }
    Write-SetupDebug "---- $Path ----"
    Get-Content $Path | Where-Object { $_.Trim() -and $_ -notmatch '^\s*[;#]' } |
        ForEach-Object { Write-SetupDebug "  $_" }
}

function Get-SerialPortNames {
    # COM ports without Bluetooth ones: those can hang for a long time when
    # opened and never carry the radio.
    $all = @([System.IO.Ports.SerialPort]::GetPortNames())
    $bluetooth = @()
    try {
        $bluetooth = @(Get-PnpDevice -PresentOnly -Class Ports -ErrorAction SilentlyContinue |
            Where-Object { $_.InstanceId -match '^BTHENUM|^BTH' } |
            ForEach-Object { if ($_.FriendlyName -match '\((COM[0-9]+)\)') { $matches[1] } })
    } catch { }
    if ($bluetooth.Count -gt 0) { Write-SetupDebug "Bluetooth ports skipped: $($bluetooth -join ', ')" }
    return @($all | Where-Object { $bluetooth -notcontains $_ } | Select-Object -Unique |
        Sort-Object { [int]($_ -replace '\D', '') })
}

# ---------------------------------------------------------- radio menu (CI-V)
function Read-CivMenu($Port, [byte]$Address, [byte]$High, [byte]$Low) {
    # read set-mode item 1A 05 <High> <Low>; returns the value byte or -1
    $query = [byte[]](0xFE, 0xFE, $Address, 0xE0, 0x1A, 0x05, $High, $Low, 0xFD)
    $Port.DiscardInBuffer()
    $Port.Write($query, 0, $query.Length)
    Start-Sleep -Milliseconds 300
    $count = $Port.BytesToRead
    if ($count -le 0) { return -1 }
    $d = New-Object byte[] $count
    [void]$Port.Read($d, 0, $count)
    for ($i = 0; $i + 9 -lt $d.Length; $i++) {
        if ($d[$i] -eq 0xFE -and $d[$i + 1] -eq 0xFE -and $d[$i + 2] -eq 0xE0 -and $d[$i + 3] -eq $Address -and
            $d[$i + 4] -eq 0x1A -and $d[$i + 5] -eq 0x05 -and $d[$i + 6] -eq $High -and $d[$i + 7] -eq $Low -and
            $d[$i + 9] -eq 0xFD) { return [int]$d[$i + 8] }
    }
    return -1
}

function Write-CivMenu($Port, [byte]$Address, [byte]$High, [byte]$Low, [byte]$Value) {
    # write set-mode item 1A 05 <High> <Low> <Value> and read back
    $cmd = [byte[]](0xFE, 0xFE, $Address, 0xE0, 0x1A, 0x05, $High, $Low, $Value, 0xFD)
    $Port.DiscardInBuffer()
    $Port.Write($cmd, 0, $cmd.Length)
    Start-Sleep -Milliseconds 300
    $Port.DiscardInBuffer()
    return (Read-CivMenu $Port $Address $High $Low)
}

function Get-RadioMenuSpec([byte]$Address) {
    switch ($Address) {
        0xA4 { return [pscustomobject]@{ Model='IC-705'; DataMod=@(0x01,0x19); DataUsb=@(1,2); DataSet=1; UsbSend=@(0x01,0x25); SendStyle='ab' } }
        0xA2 { return [pscustomobject]@{ Model='IC-9700'; DataMod=@(0x01,0x16); DataUsb=@(3,4); DataSet=3; UsbSend=@(0x01,0x20); SendStyle='ab' } }
        0x88 { return [pscustomobject]@{ Model='IC-7100'; DataMod=@(0x00,0x91); DataUsb=@(3); DataSet=3; UsbSend=$null; SendStyle='none' } }
        0x94 { return [pscustomobject]@{ Model='IC-7300'; DataMod=@(0x00,0x67); DataUsb=@(3,4); DataSet=3; UsbSend=@(0x00,0x78); SendStyle='single' } }
        0x98 { return [pscustomobject]@{ Model='IC-7610'; DataMod=@(0x00,0x92); DataUsb=@(3,4); DataSet=3; UsbSend=@(0x00,0x95); SendStyle='ab' } }
    }
    return $null
}

function Get-RadioPttSettings($Civ) {
    # model-dependent CI-V menu items (1A 05): read only here
    if (-not $Civ) { return $null }
    $spec = Get-RadioMenuSpec ([byte]$Civ.Address)
    if (-not $spec) { return $null }
    $port = New-QuietSerialPort $Civ.Port $Civ.Baud
    try {
        $port.Open()
        $mod = Read-CivMenu $port $Civ.Address $spec.DataMod[0] $spec.DataMod[1]
        $send = -1
        if ($spec.UsbSend) { $send = Read-CivMenu $port $Civ.Address $spec.UsbSend[0] $spec.UsbSend[1] }
        Write-SetupDebug "radio menu $($spec.Model): DATA MOD=$mod (USB=$($spec.DataUsb -join '/')), USB SEND=$send"
        return [pscustomobject]@{ Model=$spec.Model; Spec=$spec; DataMod=$mod; UsbSend=$send; HasUsbSend=($null -ne $spec.UsbSend) }
    } catch {
        Write-SetupDebug "radio menu: cannot read on $($Civ.Port): $_"
        return $null
    } finally {
        if ($port.IsOpen) { $port.Close() }
        $port.Dispose()
    }
}

function Get-RadioPttText($Settings) {
    # plain text for the user; "" = settings are fine or unknown
    if (-not $Settings) { return "" }
    $problems = @()
    $m = $Settings.Model
    if ($Settings.UsbSend -eq 0 -and $Settings.HasUsbSend) {
        $menu = if ($m -eq 'IC-7300') { 'DTR or RTS' } elseif ($m -eq 'IC-705') { 'USB (B) RTS' } else { 'USB (B) DTR' }
        $problems += "USB SEND is OFF, so the computer cannot key the radio.`r`nSet it on the ${m}: MENU > SET > Connectors > USB SEND/Keying > USB SEND = $menu"
    }
    if ($Settings.DataMod -ge 0 -and $Settings.Spec.DataUsb -notcontains $Settings.DataMod) {
        $problems += "DATA MOD is not USB, so the radio transmits without the sound of the computer.`r`nSet it on the ${m}: MENU > SET > Connectors > MOD Input > DATA MOD = USB"
    }
    return ($problems -join "`r`n`r`n")
}

function Get-UsbSendValue($Settings, $Civ, [string]$PttText, [string[]]$Ports) {
    if (-not $Settings -or -not $Settings.HasUsbSend -or -not $PttText) { return -1 }
    if ($PttText -notmatch '^(?i)(COM[0-9]+)\s+(RTS|DTR)$') { return -1 }
    $port = $matches[1]; $line = $matches[2].ToUpper()
    if ($Settings.Spec.SendStyle -eq 'single') {
        if ($port -ine $Civ.Port) { return -1 }
        return $(if ($line -eq 'DTR') { 1 } else { 2 })
    }
    $isA = ($port -ieq $Civ.Port)
    if (-not $isA) {
        $other = @(Get-DirewolfPttPorts $Ports $Civ.Port | Where-Object { $_ -ne $Civ.Port })
        if ($other.Count -eq 0 -or $port -ine $other[0]) { return -1 }
    }
    if ($isA) { return $(if ($line -eq 'DTR') { 1 } else { 2 }) }
    return $(if ($line -eq 'DTR') { 3 } else { 4 })
}

function Get-UsbSendLabel([int]$Value) {
    switch ($Value) {
        0 { return 'OFF' }
        1 { return 'USB (A) DTR' }
        2 { return 'USB (A) RTS' }
        3 { return 'USB (B) DTR' }
        4 { return 'USB (B) RTS' }
    }
    return "value $Value"
}

function Get-RadioPttMismatch($Settings, $Civ, [string]$PttText, [string[]]$Ports) {
    if (-not $Settings -or -not $Settings.HasUsbSend -or $Settings.UsbSend -le 0) { return "" }
    $want = Get-UsbSendValue $Settings $Civ $PttText $Ports
    if ($want -le 0 -or $Settings.UsbSend -eq $want) { return "" }
    return "USB SEND is $(Get-UsbSendLabel $Settings.UsbSend), but $PttText needs $(Get-UsbSendLabel $want)."
}

function Set-RadioPttSettings($Civ, $Settings, [string]$PttText, [string[]]$Ports) {
    # set DATA MOD = USB and (if present) USB SEND matching the PTT line
    if (-not $Civ -or -not $Settings) { return $null }
    $spec = $Settings.Spec
    $want = -1
    if ($spec.UsbSend) {
        $want = Get-UsbSendValue $Settings $Civ $PttText $Ports
        if ($want -le 0) {
            Write-SetupDebug "radio menu: no matching PTT line for USB SEND ('$PttText') - USB SEND not changed"
        }
    }
    $port = New-QuietSerialPort $Civ.Port $Civ.Baud
    try {
        $port.Open()
        $mod = Write-CivMenu $port $Civ.Address $spec.DataMod[0] $spec.DataMod[1] ([byte]$spec.DataSet)
        $send = $Settings.UsbSend
        if ($spec.UsbSend -and $want -gt 0) {
            $send = Write-CivMenu $port $Civ.Address $spec.UsbSend[0] $spec.UsbSend[1] ([byte]$want)
        }
        $okMod = ($spec.DataUsb -contains $mod)
        $okSend = (-not $spec.UsbSend) -or ($want -le 0) -or ($send -eq $want)
        $msg = "DATA MOD=$mod"
        if ($spec.UsbSend) { $msg += ", USB SEND=$(Get-UsbSendLabel $send)" }
        if ($spec.UsbSend -and $want -le 0) { $msg += " (USB SEND unchanged: no matching PTT line)" }
        Write-SetupDebug "radio menu written $($spec.Model): $msg, PTT=$PttText"
        return [pscustomobject]@{ Model=$spec.Model; DataMod=$mod; UsbSend=$send; Ok=($okMod -and $okSend); Message=$msg }
    } catch {
        Write-SetupDebug "radio menu write failed: $_"
        return [pscustomobject]@{ Model=$spec.Model; DataMod=-1; UsbSend=-1; Ok=$false; Message="$_" }
    } finally {
        if ($port.IsOpen) { $port.Close() }
        $port.Dispose()
    }
}

function Get-PttFromSettings($Settings, $Civ, [string[]]$Ports) {
    # the port and line the radio is set to; A = CI-V port, B = the other one
    if (-not $Settings -or $Settings.UsbSend -le 0) { return "" }
    $line = if ($Settings.UsbSend -eq 1 -or $Settings.UsbSend -eq 3) { "DTR" } else { "RTS" }
    if ($Settings.UsbSend -le 2) { return "$($Civ.Port) $line" }
    $other = @(Get-DirewolfPttPorts $Ports $Civ.Port)[0]
    return "$other $line"
}

function Find-CivRadio {
    # Ask the COM ports for an Icom radio (needed where Windows shows no model
    # name, e.g. a serial port passed into a VM).  Read-only CI-V query, RTS
    # and DTR stay off; stops at the first answer.  Busy ports are skipped.
    # Each model is asked at its default address: radios do not answer a
    # broadcast (address 00) query.
    $addresses = @(0xA2, 0x88, 0x94, 0x98, 0xA4)
    $script:CivBusyPorts = @()
    $names = @(Get-SerialPortNames)
    Write-SetupDebug "CI-V search on: $($names -join ', ')"
    foreach ($name in $names) {
        foreach ($baud in @(19200, 115200, 9600)) {
            $port = New-Object System.IO.Ports.SerialPort($name, $baud)
            $port.DtrEnable = $false
            $port.RtsEnable = $false
            $port.WriteTimeout = 300
            try {
                $port.Open()
                foreach ($address in $addresses) {
                    $query = [byte[]](0xFE, 0xFE, $address, 0xE0, 0x19, 0x00, 0xFD)
                    $port.DiscardInBuffer()
                    $port.Write($query, 0, $query.Length)
                    Start-Sleep -Milliseconds 150
                    $count = $port.BytesToRead
                    if ($count -gt 0) {
                        $buffer = New-Object byte[] $count
                        [void]$port.Read($buffer, 0, $count)
                        $model = ConvertFrom-CivIdReply $buffer
                        if ($model) {
                            $freq = Get-CivFrequency $port ([byte]$address)
                            return [pscustomobject]@{ Model = $model; Port = $name; Baud = $baud; Address = [byte]$address; Frequency = $freq }
                        }
                    }
                }
            } catch {
                Write-SetupDebug "CI-V $name at $baud : $_"
                # held by another program (CAT/logging software): never closed
                if ("$_" -match 'denied|in use|verweigert|zugriff') { $script:CivBusyPorts += $name }
                break
            } finally {
                if ($port.IsOpen) { $port.Close() }
                $port.Dispose()
            }
        }
    }
    # no Icom answered: ask for a Yaesu (Icom search above is unchanged)
    return (Find-YaesuRadio)
}

function Read-YaesuReply($Port, [string]$Command) {
    # Yaesu CAT: "<cmd>;" -> text between the command and ";" ("" = no answer)
    $Port.DiscardInBuffer()
    $bytes = [Text.Encoding]::ASCII.GetBytes("$Command;")
    $Port.Write($bytes, 0, $bytes.Length)
    Start-Sleep -Milliseconds 200
    $count = $Port.BytesToRead
    if ($count -le 0) { return "" }
    $buffer = New-Object byte[] $count
    [void]$Port.Read($buffer, 0, $count)
    $text = [Text.Encoding]::ASCII.GetString($buffer)
    if ($text -match ([regex]::Escape($Command) + '([0-9A-Z]*);')) { return $matches[1] }
    return ""
}

function Find-YaesuRadio {
    # Ask the COM ports for a Yaesu (read only: ID; and FA;), RTS/DTR off.
    # Busy ports (already listed by Find-CivRadio) are skipped.
    $names = @(Get-SerialPortNames | Where-Object { $script:CivBusyPorts -notcontains $_ })
    Write-SetupDebug "Yaesu search on: $($names -join ', ')"
    foreach ($name in $names) {
        foreach ($baud in @(38400, 19200, 9600, 4800)) {
            $port = New-QuietSerialPort $name $baud
            try {
                $port.Open()
                $id = Read-YaesuReply $port "ID"
                if ($id -notmatch '^[0-9]{4}$') { continue }
                $freqText = Read-YaesuReply $port "FA"
                $freq = 0
                [void][long]::TryParse($freqText, [ref]$freq)
                $model = Get-YaesuModels | Where-Object { $_.Ids -contains $id } | Select-Object -First 1
                if (-not $model) {
                    $model = [pscustomobject]@{ Name = "Yaesu (ID $id)"; Hamlib = 0; Baud = $baud; Match = ""; Ids = @($id) }
                }
                Write-SetupDebug "Yaesu: ID $id ($($model.Name)) on $name at $baud baud, $freq Hz"
                return [pscustomobject]@{ Model = $model; Port = $name; Baud = $baud; Address = [byte]0; Frequency = $freq; Vendor = "yaesu" }
            } catch {
                Write-SetupDebug "Yaesu $name at $baud : $_"
                break
            } finally {
                if ($port.IsOpen) { $port.Close() }
                $port.Dispose()
            }
        }
    }
    return $null
}

function Get-CivBusyText {
    # Ports another program holds (Windows opens COM ports exclusively).
    # gnos never closes that program; the user decides.  "" = none busy.
    $busy = @($script:CivBusyPorts | Where-Object { $_ })
    if ($busy.Count -eq 0) { return "" }
    return "$($busy -join ', ') is in use by another program (e.g. CAT or logging software), " +
        "so the radio could not be asked there. gnos does not close it. Close that program for the setup " +
        "(gnos uses the CAT port only at its start to set FM-D), or choose the radio by hand."
}

function ConvertFrom-CivTxReply([byte[]]$Data, [byte]$Address) {
    # Reply to "read transmit state" (1C 00): FE FE E0 <addr> 1C 00 <state> FD.
    # Returns 1 (transmitting), 0 (receiving) or -1 (no reply).
    if (-not $Data) { return -1 }
    for ($i = 0; $i + 7 -lt $Data.Length; $i++) {
        if ($Data[$i] -eq 0xFE -and $Data[$i + 1] -eq 0xFE -and $Data[$i + 2] -eq 0xE0 -and
            $Data[$i + 3] -eq $Address -and $Data[$i + 4] -eq 0x1C -and $Data[$i + 5] -eq 0x00 -and
            $Data[$i + 7] -eq 0xFD) {
            return [int]$Data[$i + 6]
        }
    }
    return -1
}

function Get-CivTxState($Port, [byte]$Address) {
    $query = [byte[]](0xFE, 0xFE, $Address, 0xE0, 0x1C, 0x00, 0xFD)
    $Port.DiscardInBuffer()
    $Port.Write($query, 0, $query.Length)
    Start-Sleep -Milliseconds 150
    $count = $Port.BytesToRead
    if ($count -le 0) { return -1 }
    $buffer = New-Object byte[] $count
    [void]$Port.Read($buffer, 0, $count)
    return (ConvertFrom-CivTxReply $buffer $Address)
}

function New-QuietSerialPort([string]$Name, [int]$Baud = 19200) {
    $port = New-Object System.IO.Ports.SerialPort($Name, $Baud)
    $port.DtrEnable = $false
    $port.RtsEnable = $false
    $port.WriteTimeout = 300
    return $port
}

function Get-DirewolfPttPorts([string[]]$Ports, [string]$CatPort) {
    # Candidate PTT ports, most likely first.  Icom USB radios offer a second
    # port next to the CAT port; radios with only one port key on the CAT port.
    $sorted = @($Ports | Where-Object { $_ } | Sort-Object { [int]($_ -replace '\D', '') })
    if (-not $CatPort) { return $sorted }
    $cat = [int]($CatPort -replace '\D', '')
    $higher = @($sorted | Where-Object { [int]($_ -replace '\D', '') -gt $cat })
    $lower = @($sorted | Where-Object { [int]($_ -replace '\D', '') -lt $cat })
    return @($higher + $lower + @($CatPort))
}

function Get-DirewolfPttSuggestion($Civ, [string[]]$Ports) {
    # Default without transmitting: only when the radio answered on a CAT
    # port; otherwise empty (the user has to choose).
    if (-not $Civ) { return "" }
    # Yaesu (CP210x pair): PTT via RTS on the "Standard" port next to the CAT port
    if ($Civ.Vendor -eq "yaesu") { return ("{0} RTS" -f @(Get-DirewolfPttPorts $Ports $Civ.Port)[0]) }
    return ("{0} DTR" -f @(Get-DirewolfPttPorts $Ports $Civ.Port)[0])
}

function Find-DirewolfPtt($Civ, [string[]]$Ports) {
    # TRANSMITS briefly: raise DTR / RTS port by port and ask the radio over
    # CI-V whether it is on air.  Returns "COMx DTR|RTS" or "".
    $cat = New-QuietSerialPort $Civ.Port $Civ.Baud
    $cat.Open()
    try {
        if ((Get-CivTxState $cat $Civ.Address) -ne 0) {
            throw "The radio does not report 'receiving' on $($Civ.Port); PTT test not started."
        }
        foreach ($name in @(Get-DirewolfPttPorts $Ports $Civ.Port)) {
            $line = $cat
            if ($name -ne $Civ.Port) {
                $line = New-QuietSerialPort $name
                try { $line.Open() } catch { Write-SetupDebug "PTT test: $name is busy: $_"; $line.Dispose(); continue }
            }
            # a freshly opened port needs a moment before the radio accepts the
            # line (Direwolf opens it long before it keys)
            Start-Sleep -Milliseconds 1500
            try {
                foreach ($signal in @("DTR", "RTS")) {
                    $state = -1
                    try {
                        if ($signal -eq "DTR") { $line.DtrEnable = $true } else { $line.RtsEnable = $true }
                        # ask several times, stop as soon as the radio is on air
                        for ($try = 0; $try -lt 4; $try++) {
                            Start-Sleep -Milliseconds 200
                            $state = Get-CivTxState $cat $Civ.Address
                            if ($state -eq 1) { break }
                        }
                    } finally {
                        $line.DtrEnable = $false
                        $line.RtsEnable = $false
                    }
                    Write-SetupDebug "PTT test: $name $signal -> radio state $state (1=transmitting, 0=receiving, -1=no answer)"
                    Start-Sleep -Milliseconds 300
                    if ((Get-CivTxState $cat $Civ.Address) -eq 1) {
                        throw "The radio is still transmitting after releasing $name $signal - check the radio!"
                    }
                    if ($state -eq 1) { return "$name $signal" }
                }
            } finally {
                if ($name -ne $Civ.Port) { $line.Close(); $line.Dispose() }
            }
        }
        return ""
    } finally {
        $cat.Close()
        $cat.Dispose()
    }
}

function Send-SerialPtt([string]$Name, [string]$Signal, [int]$Milliseconds = 700) {
    # TRANSMITS: key one serial line (radios without CI-V).
    $port = New-QuietSerialPort $Name
    $port.Open()
    Start-Sleep -Milliseconds 1500
    try {
        if ($Signal -eq "DTR") { $port.DtrEnable = $true } else { $port.RtsEnable = $true }
        Start-Sleep -Milliseconds $Milliseconds
    } finally {
        $port.DtrEnable = $false
        $port.RtsEnable = $false
        $port.Close()
        $port.Dispose()
    }
}

function Send-Cm108Ptt([string]$Hid, [int]$Gpio = 3, [int]$Milliseconds = 1000) {
    # SENDET: CM108-PTT ueber HID-Output-Report schalten (GPIO 1..8)
    if (-not $Hid) { throw "Missing CM108 HID device path." }
    if ($Gpio -lt 1 -or $Gpio -gt 8) { throw "CM108 GPIO must be between 1 and 8 (got $Gpio)." }
    if (-not ("GnosCm108" -as [type])) {
        Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class GnosCm108 {
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern SafeFileHandle CreateFileW(
        string lpFileName,
        uint dwDesiredAccess,
        uint dwShareMode,
        IntPtr lpSecurityAttributes,
        uint dwCreationDisposition,
        uint dwFlagsAndAttributes,
        IntPtr hTemplateFile);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool WriteFile(
        SafeFileHandle hFile,
        byte[] lpBuffer,
        uint nNumberOfBytesToWrite,
        out uint lpNumberOfBytesWritten,
        IntPtr lpOverlapped);
}
"@
    }
    [uint32]$access = [uint32]3221225472
    [uint32]$share = 3
    [uint32]$openExisting = 3
    $handle = [GnosCm108]::CreateFileW($Hid, $access, $share, [IntPtr]::Zero, $openExisting, 0, [IntPtr]::Zero)
    if ($handle.IsInvalid) {
        $err = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
        throw "Cannot open CM108 HID device '$Hid' (Win32 error $err)."
    }
    [byte]$mask = [byte](1 -shl ($Gpio - 1))
    [byte[]]$reportOn = [byte[]](0, 0, $mask, $mask, 0)
    [byte[]]$reportOff = [byte[]](0, 0, 0, $mask, 0)
    [uint32]$written = 0
    Write-SetupDebug "CM108 PTT: key HID='$Hid' GPIO=$Gpio ms=$Milliseconds"
    try {
        $ok = [GnosCm108]::WriteFile($handle, $reportOn, [uint32]5, [ref]$written, [IntPtr]::Zero)
        if (-not $ok) {
            $err = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
            throw "CM108 PTT write failed (Win32 error $err)."
        }
        Start-Sleep -Milliseconds $Milliseconds
    } finally {
        try {
            if (-not $handle.IsClosed -and -not $handle.IsInvalid) {
                [void][GnosCm108]::WriteFile($handle, $reportOff, [uint32]5, [ref]$written, [IntPtr]::Zero)
            }
        } catch {}
        $handle.Dispose()
    }
}

function Get-ModelByHamlib([int]$Number) {
    if ($Number -le 0) { return $null }
    foreach ($model in (Get-RadioModels)) {
        if ($model.Hamlib -eq $Number) { return $model }
    }
    return $null
}

function Select-RadioModelInteractive($Models) {
    Write-Host "  Please choose the radio:"
    for ($i = 0; $i -lt $Models.Count; $i++) {
        if ($Models[$i].Cm108) {
            Write-Host ("    {0}) {1}" -f ($i + 1), $Models[$i].Name)
        } else {
            Write-Host ("    {0}) {1}  (Hamlib {2})" -f ($i + 1), $Models[$i].Name, $Models[$i].Hamlib)
        }
    }
    Write-Host ("    {0}) other Icom or Yaesu model" -f ($Models.Count + 1))
    Write-Host ("    {0}) other radio (Hamlib number)" -f ($Models.Count + 2))
    $choice = Read-Host "  Choice [1]"
    $index = 0
    if (-not [int]::TryParse($choice, [ref]$index)) { $index = 1 }
    if ($index -ge 1 -and $index -le $Models.Count) {
        return $Models[$index - 1]
    }
    $numberText = Read-Host "  Hamlib model number (e.g. 3073)"
    $number = 0
    while (-not [int]::TryParse($numberText, [ref]$number) -or $number -le 0) {
        $numberText = Read-Host "  Please enter a valid Hamlib model number"
    }
    $known = Get-ModelByHamlib $number
    if ($known) { return $known }
    $baudText = Read-Host "  Baud rate [19200]"
    if (-not $baudText) { $baudText = "19200" }
    return [pscustomobject]@{
        Name = "Hamlib $number"; Hamlib = $number; Baud = [int]$baudText; Match = ""
    }
}

function Get-ComChoices {
    $ports = @()
    try {
        $ports = @([System.IO.Ports.SerialPort]::GetPortNames())
    } catch {
        return @()
    }
    $names = @{}
    try {
        Get-CimInstance Win32_PnPEntity |
            Where-Object { $_.Name -match '\(COM\d+\)' } |
            ForEach-Object {
                if ($_.Name -match '\((COM\d+)\)') {
                    $names[$matches[1]] = $_.Name
                }
            }
    } catch {
    }
    $choices = @()
    foreach ($port in $ports) {
        $name = ""
        if ($names.ContainsKey($port)) { $name = $names[$port] }
        $usb = $false
        if ($name -match 'CP210|USB|Silicon|FTDI|Prolific|IC-7|IC-9') { $usb = $true }
        $choices += [pscustomobject]@{ Port = $port; Name = $name; Usb = $usb }
    }
    return @($choices | Sort-Object Port)
}

function Get-RadioPnpDevices {
    $items = @()
    try {
        $items = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
            Where-Object {
                $_.FriendlyName -match 'IC-7100|IC-7610|IC-9700|CP210|Silicon Labs|USB Audio CODEC|SignaLink|FTDI|Prolific'
            })
    } catch {
        $items = @()
    }
    if ($items.Count -eq 0) {
        try {
            $items = @(Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
                Where-Object {
                    $_.Name -match 'IC-7100|IC-7610|IC-9700|CP210|Silicon Labs|USB Audio CODEC|SignaLink|FTDI|Prolific'
                } |
                ForEach-Object {
                    [pscustomobject]@{ FriendlyName = $_.Name }
                })
        } catch {
            $items = @()
        }
    }
    return $items
}

function Stop-MercuryForSetup {
    $processes = @(Get-Process -Name mercury, mercury-ui -ErrorAction SilentlyContinue)
    if ($processes.Count -gt 0) {
        Warn "Mercury is already running: $($processes | ForEach-Object { $_.ProcessName } | Select-Object -Unique)"
        if (-not (Ask "Stop Mercury now to test PTT and restart it?")) {
            throw "The new configuration cannot be checked without restarting Mercury."
        }
        $processes | Stop-Process -Force -ErrorAction SilentlyContinue
        for ($i = 0; $i -lt 20; $i++) {
            if (-not (Test-Port 8300)) { break }
            Start-Sleep -Milliseconds 250
        }
    }
    if (Test-Port 8300) {
        throw "Port 8300 is in use, but Mercury was not detected. Please stop that process."
    }
}

function Write-MercuryIni([string]$Path, $Capture, $Playback, [string]$PttPort,
                          [string]$PttLine, [string]$PttMethod = "serial",
                          [string]$PttModel = "3070", [string]$PttSpeed = "19200") {
    New-Item -ItemType Directory -Force -Path (Split-Path $Path -Parent) | Out-Null
    $pttBlock = "method = none"
    if ($PttPort -and $PttMethod -eq "hamlib") {
        $pttBlock = @"
method = hamlib
device = $PttPort
hamlib_model = $PttModel
hamlib_serial_speed = $PttSpeed
"@
    } elseif ($PttPort) {
        $pttBlock = @"
method = serial
device = $PttPort
line = $PttLine
"@
    }
    $text = @"
; Automatisch erzeugt von windows\setup.ps1
[main]
sound_system = wasapi
input_device = $($Capture.Id)
output_device = $($Playback.Id)
input_device_name = $($Capture.Name)
output_device_name = $($Playback.Name)
capture_channel = left
arq_tcp_base_port = 8300
broadcast_tcp_port = 8100
verbose = true

[ptt]
$pttBlock

[audio]
tx_gain_db = -6.0

[arq]
call_max_s = 300
"@
    [IO.File]::WriteAllText($Path, $text, $Utf8NoBom)
}

function Select-ComPort($Choices, [string]$Label, [string]$Preferred) {
    $list = @($Choices)
    if ($list.Count -eq 0) {
        return $null
    }
    $preferredChoices = @($list | Where-Object {
        ($_.Name -match $Preferred) -or ($_.Port -match $Preferred)
    })
    if ($preferredChoices.Count -eq 1) {
        Write-Host "  $Label`: $($preferredChoices[0].Port)  $($preferredChoices[0].Name)"
        return $preferredChoices[0].Port
    }
    Write-Host "  $Label`:"
    for ($i = 0; $i -lt $list.Count; $i++) {
        Write-Host ("    {0}) {1}  {2}" -f ($i + 1), $list[$i].Port, $list[$i].Name)
    }
    $choice = Read-Host "  Choice [1]"
    if (-not $choice) { $choice = "1" }
    $index = 0
    if (-not [int]::TryParse($choice, [ref]$index)) { $index = 1 }
    $index = [Math]::Max(1, [Math]::Min($list.Count, $index))
    return $list[$index - 1].Port
}

function Install-Python {
    $version = "3.12.10"
    $url = "https://www.python.org/ftp/python/$version/python-$version-amd64.exe"
    $installer = Join-Path $env:TEMP "python-$version-amd64.exe"
    Write-Host "  Downloading Python $version from python.org ..."
    Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
    Unblock-File -Path $installer -ErrorAction SilentlyContinue
    $log = Join-Path $env:TEMP "python-install.log"
    $arguments = @(
        "/quiet", "InstallAllUsers=0", "PrependPath=1",
        "Include_launcher=1", "Include_test=0", "/log", $log
    )
    $process = Start-Process -FilePath $installer -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -notin @(0, 3010)) {
        throw "Python installer ended with code $($process.ExitCode). Log: $log"
    }
    Refresh-Path
    return (Find-Python)
}

function Select-PortMode([string]$Default = "vhf") {
    # Console question for the radio ports (same choices as setup.sh/GUI).
    Write-Host "Radio ports:"
    Write-Host "  1) HF only (Mercury)"
    Write-Host "  2) VHF/UHF only (Direwolf, AX.25 1200 Bd) [default]"
    Write-Host "  3) HF and VHF on two radios (Mercury + Direwolf)"
    Write-Host "  4) One radio for HF and VHF (e.g. IC-7100, modem = auto via rigctld)"
    $answer = Read-Host "Choice [1/2/3/4, default 2]"
    switch -Regex ($answer) {
        '^\s*1' { return "hf" }
        '^\s*h' { return "hf" }
        '^\s*2' { return "vhf" }
        '^\s*v' { return "vhf" }
        '^\s*3' { return "both" }
        '^\s*b' { return "both" }
        '^\s*4' { return "auto" }
        '^\s*a' { return "auto" }
        default { return $Default }
    }
}

function Select-Ax25Baud([string]$Default = "2400") {
    # Console setup: AX.25 speed of Direwolf (same choice as setup.sh).
    Write-Host "AX.25 speed (Direwolf, always with FX.25):"
    Write-Host "  1) 1200 Bd AFSK - classic packet stations"
    Write-Host "  2) 2400 Bd QPSK - standard for gnos; the other station needs the same"
    $answer = Read-Host "Choice [default 2]"
    if ($answer -match '^\s*(1|1200)\s*$') { return "1200" }
    return "2400"
}

function Write-DirewolfConf([string]$Path, [string]$Callsign, [string]$Audio = "0",
                           [string]$Ptt = "COM1 RTS", [bool]$IsVm = $false,
                           [string]$Baud = "2400") {
    # AX.25 speed: 2400 Bd QPSK (standard) or 1200 Bd AFSK; both stations
    # need the same speed, always with FX.25 (same as setup.sh).
    if ($Baud -notin @("1200", "2400")) { $Baud = "2400" }
    # Direwolf for Windows: ADEVICE is a device number (chosen in the setup),
    # PTT is a serial line (COMx RTS or COMx DTR; Direwolf for Windows has no Hamlib/CAT).
    # In a VM the host audio is routed through VirtualBox/PipeWire and is
    # delayed by several hundred ms, while PTT (DTR/RTS) is immediate.  A
    # short TXDELAY then starts the audio before the transmitter is ready and
    # the receiver hears nothing; use 60/50 there and 60/10 on real hardware.
    New-Item -ItemType Directory -Force -Path (Split-Path $Path -Parent) | Out-Null
    if (-not $Audio) { $Audio = "0" }
    if (-not $Ptt) { $Ptt = "COM1 RTS" }
    if ($IsVm) {
        $txTiming = @"
# virtual machine: host audio is delayed, PTT is not - longer lead/tail
TXDELAY 60
TXTAIL 50
"@
    } else {
        $txTiming = @"
# lead time (10 ms units) and release delay
TXDELAY 60
TXTAIL 10
"@
    }
    $text = @"
# created by the gnos-ng setup
ADEVICE $Audio
ACHANNELS 1
MYCALL $Callsign
CHANNEL 0
# $Baud Bd (1200 = AFSK, 2400 = QPSK); both stations need the same speed
MODEM $Baud
# FX.25 forward error correction (plain AX.25 stations still decode it)
FX25TX 16
PTT $Ptt
KISSPORT 8001
AGWPORT 0
$txTiming
SLOTTIME 20
PERSIST 35
# wait 450 ms after carrier drops so slow TX->RX stations are ready
DWAIT 45
"@
    [IO.File]::WriteAllText($Path, $text, $Utf8NoBom)
}

function Write-GnosIni {
    param(
        [string]$Path,
        [string]$Callsign,
        [string]$DataDir,
        [string]$Gateway = "DB0SEP-2",
        [string]$Forwarder = "DB0SEP-2",
        [string]$ForwarderHf = "DL4QB-2",
        [string]$ForwarderNode = "DB0SEP-12",
        [bool]$MeshEnabled = $true,
        [bool]$MeshOnly = $false,
        [string]$MeshNodeIp = "",
        [string]$MeshNodeCall = "",
        [string]$MeshNodePort = "1799",
        [string]$Ports = "hf",
        [string]$MercuryCommand = "",
        [string]$DirewolfCommand = "",
        [string]$Rig = "127.0.0.1:4532",
        [string]$Civ = "",
        [string]$Ax25Baud = "2400",
        [bool]$HamnetOnly = $false,
        [string]$HamnetHost = "",
        [string]$HamnetPort = "8093",
        [string]$HamnetKey = "",
        [string]$PasswordChangeRequired = "no"
    )
    if ($Ax25Baud -notin @("1200", "2400")) { $Ax25Baud = "2400" }
    $Callsign = $Callsign.Trim().ToUpper()
    $base = ($Callsign -split "-")[0]
    $ssid = "0"
    if ($Callsign -match "-([0-9]{1,2})$") { $ssid = $matches[1] }
    if ($MeshOnly -and -not $HamnetOnly) { $MeshEnabled = $true }
    # Hamnet only: kein Funk wie bei "MeshCom only", MeshCom aber freiwillig
    if ($HamnetOnly) { $MeshOnly = $true; $Ports = "none" }
    $meshOn = if ($MeshEnabled) { "yes" } else { "no" }
    # Nur MeshCom: kein Funkgeraet, kein Mercury (gnos wartet nicht darauf).
    $transport = if ($MeshOnly) { "none" } else { "vara-arq" }
    # Nur UKW (Direwolf): kein Mercury; der Port [port:vhf] traegt die Verbindung.
    if ($Ports -eq "vhf") { $transport = "none" }
    $beaconOn = if ($MeshOnly) { "no" } else { "yes" }
    # Immer die volle Ansicht (Vorgabe Betreiber), auch ohne Funk.
    $uiProfile = "advanced"
    $uiMonitor = "yes"
    if (-not $MeshNodePort -or $MeshNodePort -notmatch '^[0-9]+$') { $MeshNodePort = "1799" }
    # Analyse-Mitschnitt nur fuer den Standardknoten (Testsender DF4QB-1).
    $monitor = if ($MeshNodeIp -eq "192.168.1.50") { "192.168.1.51" } else { "" }

    # Radio ports: only the selected variant is active.
    $portsActive = ""
    $portsDefault = "hf"
    $portSections = ""
    # --- radio port sections ---
    switch ($Ports) {
        "vhf" {
            $portsActive = "vhf"
            $portsDefault = "vhf"
            $portSections = @"
[port:vhf]
; Direwolf/AX.25 for VHF/UHF (1200 Bd)
modem = direwolf
; modem host (loopback for a local Direwolf)
host = 127.0.0.1
; Direwolf KISS-TCP port (0 = Direwolf default 8001)
kiss_port = 8001
; start Direwolf together with gnos
autostart = yes
; Direwolf start command
command = $DirewolfCommand
; at start set the radio to FM-D/FM on VHF/UHF (Icom CI-V, empty = off)
civ = $Civ
; 1200 Bd: wait 8000 ms for an acknowledgement
t1_ms = 8000
; keepalive: poll a silent connection after 180 s (finds dead links)
t3_ms = 180000
t2_ms = 1500
; polls without an answer before the link is given up (about 45 s)
retry = 5
; channel bit rate for the transmit-time estimate
baud = $Ax25Baud
; lead time per transmission in ms (TXDELAY + modem latency)
tx_overhead_ms = 1000
"@
        }
        "both" {
            $portsActive = "hf, vhf"
            $portsDefault = "hf"
            $portSections = @"
[port:hf]
; HF via Mercury from [mercury], same as before
modem = mercury
host = 127.0.0.1
port = 8300
broadcast_port = 8100
autostart = no
command =

[port:vhf]
; Direwolf/AX.25 for VHF/UHF on the second radio (1200 Bd)
modem = direwolf
host = 127.0.0.1
kiss_port = 8001
autostart = yes
command = $DirewolfCommand
t1_ms = 8000
; keepalive: poll a silent connection after 180 s (finds dead links)
t3_ms = 180000
t2_ms = 1500
; polls without an answer before the link is given up (about 45 s)
retry = 5
baud = $Ax25Baud
tx_overhead_ms = 1000
"@
        }
        "auto" {
            $portsActive = "trx"
            $portsDefault = "trx"
            $portSections = @"
[port:trx]
; one radio for HF and VHF: CAT chooses the modem
modem = auto
host = 127.0.0.1
port = 8300
broadcast_port = 8100
kiss_port = 8001
; start the selected modem together with gnos
autostart = yes
; rigctld address for frequency and mode (required)
rig = $Rig
cat_poll = 5
cat_settle = 10
; modem start commands for auto (command does not apply)
mercury_command = $MercuryCommand
direwolf_command = $DirewolfCommand
; 1200 Bd: wait 8000 ms for an acknowledgement
t1_ms = 8000
; keepalive: poll a silent connection after 180 s (finds dead links)
t3_ms = 180000
t2_ms = 1500
; polls without an answer before the link is given up (about 45 s)
retry = 5
baud = $Ax25Baud
tx_overhead_ms = 1000
"@
        }
    }
    # --- end radio port sections ---
    if ($HamnetHost) {
        # HAMNET port: AX.25 over KISS/TCP to the central station (no modem)
        # Funk "hf" ohne [ports] active (Altmodus) muss bleiben: dann mitnennen
        $portsActive = if ($portsActive) { "$portsActive, hamnet" } elseif (-not $MeshOnly) { "hf, hamnet" } else { "hamnet" }
        if ($HamnetOnly) { $portsDefault = "hamnet" }
        $secretLine = if ($HamnetKey) { "`r`nsecret = $HamnetKey" } else { "" }
        $portSections += @"

[port:hamnet]
; HAMNET: AX.25 over TCP to the central station, as if by radio
modem = hamnet
host = $HamnetHost
kiss_port = $HamnetPort$secretLine
beacon_enabled = no
"@
    }

    New-Item -ItemType Directory -Force -Path (Split-Path $Path -Parent) | Out-Null
    $ini = @"
; created by the gnos-ng setup
[station]
callsign = $base
ssid = $ssid
; mail by radio always uses <callsign>-7 (SSID 7 is reserved)
hostname = $($base.ToLower())
sysopname = $base
motd = $Callsign gnos-ng
; disconnect a radio chat after this many seconds without data (0 = never)
chat_timeout = 3600

[mercury]
host = 127.0.0.1
port = 8300
; vara-arq = Mercury/radio, none = MeshCom only (no radio/Mercury)
transport = $transport
vara_bandwidth = 2300
reconnect_delay = 5
coalesce_ms = 200
; KISS/TCP broadcast port (Mercury broadcast_tcp_port)
broadcast_port = 8100
shutdown_process = no
; stop the matching Mercury process on exit (empty = no match)
shutdown_match =
; start Mercury automatically with the command below (yes/no)
autostart = no
; command line to start Mercury; empty = start it yourself
command =

[ports]
; comma-separated active radio ports; empty = one port "hf" from [mercury]/[ax25]
active = $portsActive
; port for connections without a port name (empty = first port)
default = $portsDefault
; Example (nothing is activated, active stays empty): a second port "vhf"
; with Direwolf as the modem; every key is shown with its default value.
; [port:vhf]
; modem of this port: mercury | direwolf | ax25 | none | auto (CAT)
; modem = direwolf
; modem host (loopback for a local Direwolf)
; host = 127.0.0.1
; Mercury/VARA ARQ base port (not used by Direwolf)
; port = 8100
; KISS broadcast port for Mercury beacons (0 = port - 200)
; broadcast_port = 0
; Direwolf KISS-TCP port (0 = Direwolf default 8001)
; kiss_port = 0
; start the modem automatically (yes/no)
; autostart = no
; modem start command, e.g. C:\direwolf\direwolf.exe -c C:\direwolf\direwolf.conf
; command =
; rigctld address for CAT (empty = no CAT); modem = auto needs it
; rig =
; Icom CI-V or Yaesu CAT without rigctld, e.g. COM1:19200:A2 or COM5:38400:yaesu (empty = none)
; civ =
; at start: VHF/UHF -> FM-D/FM (never during operation)
; cat_set_mode = yes
; CAT poll interval in s (fractions allowed, e.g. 0.05)
; cat_poll = 5
; new frequency/mode must stay stable this many s before switching
; cat_settle = 10
; Mercury start command for modem = auto (command does not apply there)
; mercury_command =
; Direwolf start command for modem = auto (command does not apply there)
; direwolf_command =
; AX.25 packet length, window, retries and timers for this port
; paclen = 200
; maxframe = 4
; retry = 8
; 1200 Bd: 8000, 9600 Bd: 4000
; t1_ms = 8000
; t3_ms = 180000
; t2_ms = 1500
; simultaneous AX.25 connections on this port (1-8; Mercury: always 1)
; max_links = 3
; channel bit rate for the transmit-time estimate (0 = unknown, no extra time)
; baud = 0
; lead time per transmission in ms, e.g. TXDELAY + modem latency
; tx_overhead_ms = 0
; DCD: wait this many s for a free channel before calling or beaconing (0 = no wait)
; dcd_max_wait = 30
; optional KISS parameters for Direwolf (empty = keep direwolf.conf, send nothing)
; TXDELAY in ms (command 0x01, sent in 10-ms units)
; kiss_txdelay =
; PERSIST 0-255 (command 0x02)
; kiss_persist =
; SLOTTIME in ms (command 0x03, sent in 10-ms units)
; kiss_slottime =
; beacon for this port (empty = the [beacon] values above)
; beacon_enabled = no
; beacon_interval = 900
; beacon_text =
; HAMNET (modem = hamnet: host = server, kiss_port = 8093; modem = hamnet-server:
; central station, host = 0.0.0.0) - allowed callsigns, any SSID (empty = nobody)
; allow =
; modem = hamnet-server: keys per callsign "CALL:key, CALL:key" (python3 -m gnos_ng.hamnet newkey)
; secrets =
; modem = hamnet-server: require_key = no (default; open for every valid callsign, valid keys still accepted)
; or require_key = yes for the old allow/key requirement
; require_key = no
; modem = hamnet: own key from the sysop of the central station
; secret =

$portSections
[ukw]
; fair scheduling for concurrent UKW links; only active on an authorized CSL
dynamic = no

[routes]
; static route: CALL = port name (a key without SSID matches all SSIDs)
; DB0XYZ = vhf

[ax25]
; relay 1:1 connections via this station (c CALL via YOURCALL); broadcasts are not repeated
digipeat = yes
paclen = 200
maxframe = 4
retry = 20
t1_ms = 15000
t3_ms = 0
t2_ms = 1500
maxheard = 20
; remove stations not heard for n days from MHeard (0 = never)
mheard_keep_days = 7
beacon_interval = 0
beacon_text = $Callsign gnos-ng QRV
accept_incoming = yes
; simultaneous AX.25 connections per port (1-8; Mercury ignores this)
max_links = 3
; accept the base callsign (SSID 0) as 1:1 chat address even if the station uses an own SSID
chat_base_alias = yes

[beacon]
enabled = $beaconOn
interval = 900
text = $Callsign gnos-ng QRV - mail possible
; time broadcast with the local time every 6 hours (0, 6, 12, 18) (yes/no;
; the CSL enables this later); radio/HAMNET only, never Mercury
time_broadcast = no
; every 4 hours (0/4/8/12/16/20, 2 min after the time broadcast) a fun line
; about gnos-ng as a broadcast (yes/no)
fun_broadcast = no

[convers]
require_consent = yes
invite_timeout = 120
auto_accept = no
telnet_can_invite = yes
; cross-convers: bytes of backlog on a participant's link before forwarded
; lines are dropped for it (0 = off); then one "text shortened" notice
max_backlog = 1024
; convers room under its own callsign (radio): whoever connects is in the
; channel at once; callsign empty = base callsign with -11
room_enabled = no
room_callsign =
room_channel = #gnos
room_max_sessions = 5
; disconnect after n minutes without own input (0 = never)
room_timeout_min = 60
; history in KB kept across restarts; lines per /up page; file (empty = next to gnos.ini)
room_history_kb = 50
room_page_lines = 15
room_history =
; Ping-Pong convers server (conversd, e.g. in HAMNET), empty = off; room members switch with /join <number>;
; pingpong_backup = backup node (host:port, empty = none)
; pingpong_channel = channel linked with the room channel (empty = none, e.g. 262)
; pingpong_topic = channel topic set on connect (empty = none)
pingpong_host =
pingpong_port = 3600
pingpong_backup =
pingpong_channel =
pingpong_topic =

[ip]
address = 44.130.17.200
netmask = 255.255.255.0
ttl = 16

[smtp]
; mail server for stations not heard directly here (HF/MeshCom); replies
; also use the return path of the original mail (via).
gateway = $Gateway
; Mailforwarder (BBS): set -> ALL mail goes to this mail server (e.g.
; DB0SEP-2), which delivers it. Empty = deliver yourself.
mailforwarder = $Forwarder
; HF callsign of the BBS / mailforwarder (e.g. DL4QB-2), empty = same as mailforwarder
mailforwarder_hf = $ForwarderHf
; MeshCom node through which the BBS is reached in the mesh (e.g. DB0SEP-12)
mailforwarder_node = $ForwarderNode
; station with the internet mail gateway (mi); internet mail goes there
internet_gateway = DL4QB-2
relay = yes
fallback_timeout = 90
; drop relayed mail after this many hours (0 = never)
relay_max_age = 72
connect_jitter = 30
timer = 3600
send_timeout = 180
connect_timeout = 300
retry_interval = 300
require_mheard = yes
mheard_max_age = 960
; no radio answer and not heard for this long: only then ask via MeshCom
mesh_poll_after = 1800
; largest accepted mail in bytes
max_mail_size = 65536

[bbs]
; own mailbox with its own callsign, radio only (VHF/HF); no access from
; MeshCom, convers or telnet.  Sysop at the keyboard: ':c bbs'
enabled = no
; empty = your base callsign with -10
callsign =
max_sessions = 5
timeout_min = 10
user_create_bulletin = yes
max_bulletins = 50
max_text_kb_vhf = 16
max_text_kb_hf = 4
max_attach_kb_vhf = 256
max_attach_kb_hf = 32
; upload limit for 7PLUS (7+) attachments in KB
sevenplus_max_kb = 500
; keep mailbox messages this many days, older ones are deleted (0 = keep forever)
keep_days = 90
; relative = next to gnos.ini
data_dir = bbs
; OpenBCM-compatible telnet port for users and store-and-forward (4719, 0 = off)
telnet_port = 0
; listening address for BBS telnet (0.0.0.0 = all interfaces incl. HAMNET)
telnet_host = 0.0.0.0
; hierarchical address for R: lines in store-and-forward (e.g. DL4QB.#NW.DEU.EU)
haddress =
; callsign for BBS telnet / HAMNET S&F (empty = callsign; never used on VHF/UHF)
telnet_callsign =

[bbs_sync]
; virtual Mailbox window for local posts and rubric sync (bbs_sync.ini)
local_window = yes
; target BBS callsign for automatic radio sync (e.g. DL4QB-10, empty = off)
target = DL4QB-10
; daily start time HH:MM (e.g. 23:00, 00:00 = every 2 hours at a random minute, empty = manual via :mb now)
time = 00:00
; max attachment size in KB for local upload and sync
max_attach_kb = 30
; max age in days for initial sync of subscribed rubrics (0 = all)
max_age_days = 14

[files]
receive_dir = $DataDir\received
max_size = 1048576
chunk_size = 200
buffer_threshold = 800
auto_accept = yes
; seconds to wait for the file header / first acknowledgement
start_timeout = 120
; seconds without progress before a transfer is aborted
receive_timeout = 120
timeout = 180

[telnet]
enabled = yes
host = 127.0.0.1
port = 2323
default_channel = #gnos
motd = $Callsign gnos-ng Convers-Gateway
; shared telnet password (empty = the password is the callsign)
password =

[web]
; web interface in the browser
enabled = no
; 0.0.0.0 = LAN (default); 127.0.0.1 = only this computer
host = 0.0.0.0
; TCP port (not 8300/8301/8100/8001/2323/1799)
port = 8780
; empty = default password admin; own one with 'web passwd' in gnos, in the browser or 'python3 -m gnos_ng --web-passwd' (stored as PBKDF2 hash)
password_hash =
; force password change on first web access for fresh installations (yes/no)
password_change_required = $PasswordChangeRequired
; minutes without activity until a new login is needed
session_minutes = 120
; HTTPS with self-signed certificate (yes/no)
https = yes
; both set = your own certificate (takes precedence over self-signed)
cert_file =
key_file =
; open the browser when gnos starts (only for a local address)
open_browser = no
; colour scheme default: auto (follows the system), light, dark
theme = auto
; show Store & Forward admin page in web interface (yes/no, default no)
bbs_admin = no

[ui]
; screen: advanced = all windows (the setup always writes this);
; meshcom = reduced screen (2 mesh chats + mail)
profile = $uiProfile
monitor_height = 10
monitor = $uiMonitor
fake_traffic = no
fake_interval = 7
fake_calls = DL4QB,DG6DBN,DL4DI,DH4DAN
color = yes
history_size = 200
; show the "Mail Monitor" window (delivery, pickup); no = see the monitor
mail_monitor = no
; show the "Mail Review" window with recent mails (yes/no)
mail_review = no
chat_spacing = yes
; clear the workspace of the active window before a command (yes/no);
; an open HF chat, an open mesh chat and the BBS/mail dialog keep their text
clear_on_command = yes
; notify tones on chat connect and new mail (yes/no, ':notify on|off|test');
; notify_sound: auto = a sound card that is not the radio (via SSH or
; without such a card: terminal bell), bell, or a device name
notify = yes
notify_sound = auto
; more name parts of radio sound cards that never get a tone (comma list)
notify_exclude =

[meshcom]
; MeshCom via EXTUDP (UDP 1799). node_ip/node_call = YOUR own MeshCom
; node; its EXTUDP must point to THIS computer (a node delivers to one IP
; only). Switch off with enabled = no (no mesh windows).
enabled = $meshOn
; callsign in the mesh; empty = [station] callsign
mesh_call =
; words that trigger the old BBS answers (empty = off)
legacy_bbs =
; answer text for legacy BBS words (empty = built-in)
legacy_text =
; help text for legacy BBS words (empty = built-in)
legacy_help =
node_ip = $MeshNodeIp
node_call = $MeshNodeCall
port = $MeshNodePort
; local address for the EXTUDP socket
bind = 0.0.0.0
accept_ips = $MeshNodeIp
; log messages from these IPs without using them (analysis only)
monitor_ips = $monitor
; DM prefix that opens the channel
prefix = hf:
max_chats = 4
timeout = 300
; close an open mesh channel after n s without traffic (0 = never)
client_timeout = 0
; warn when opening a channel not heard for n s (0 = off)
open_warn_age = 3600
tx_delay = 10
; seconds to wait for a delivery acknowledgement
ack_timeout = 120
; automatic retries (0 = never)
retries = 0
max_bytes = 110
reply_prefix = yes
; prefix for test phases (empty = off)
test_prefix =
; message when all mesh chats are busy
busy_text = all chats busy, please try later
open_text = Hf channel open
close_text = Hf channel timeout
; DM without tag (e.g. from the phone app): ask before accepting the chat
; (yes | no). no = keep the old short hold without asking.
dm_ask = yes
; how long (s) to hold DMs of a sender while the question is open
dm_ask_hold = 600
; after "no" do not ask the same sender again for this many seconds
dm_ask_block = 1800
convers = yes
mail_via_mesh = yes
; seconds a station counts as heard in the mesh stream
mail_heard_window = 600
; maximum lines for mail delivered as mesh DMs
mail_max_lines = 6
; seconds to wait for the delivery acknowledgement
mail_ack_wait = 900
; keep the raw mesh stream for n s
stream_keep = 1800
; hide matching lines from Mesh Live (window 5), comma-separated globs
stream_ignore = test*, tst*, wetter*, wx*, *temp=*, *hum=*, *luftdruck*, meshcomwebdesk*
; prefix for own lines in Mesh Live (e.g. DL4QB-2, empty = none)
live_prefix =
; raw stream file (empty = next to the mailbox)
stream_file =
; mail via mesh: the addressed SSID first, otherwise any SSID of the call
mail_any_ssid = yes
; mail to mesh users: pickup notice first, mail after "m?" (at most every 12 h
; after an acknowledged notice; discarded after 7 days without pickup or if the
; target stays unreachable, without notifying the sender)
mail_pickup = yes
pickup_notice_interval = 43200
pickup_hold = 168
; retries per pickup notice without acknowledgement
pickup_notice_retries = 1
; seconds before repeating an unacknowledged pickup notice
pickup_notice_retry_delay = 1800
; ignore duplicate mail within n s (0 = off)
mail_dup_window = 7200
; poll a remote gnos station for mail every n s (0 = off)
pickup_poll_interval = 7200
; with a radio port: ask via MeshCom at most every n s
pickup_mesh_interval = 21600
; first poll after n s
pickup_poll_delay = 120
; random extra delay for the first poll
pickup_poll_jitter = 90
; restart a silent pickup after n s (0 = off)
pickup_restart = 300
; lines per pickup step with m?
pickup_lines = 2
; at most this many lines per mail with m?, then 'mail too long for MeshCom' (0 = all)
pickup_max_lines = 6
; m? requests without mail before the lock hint
pickup_nomail_max = 3
; seconds of the no-mail lock per base callsign
pickup_nomail_lock = 900
; MeshCom mail submissions (m:, mi:, gm:) per base callsign before refusal
mail_submit_max = 3
; seconds of the MeshCom submission window (HAMNET/UKW are not limited)
mail_submit_window = 900
; output in the mesh in blocks (w = more, del = delete)
page_lines = 3
forward_timeout = 900
; MeshCom server lists (nodes.json, older servers nodes.html): a remote
; station heard neither on HF nor in the stream gets its mail via DM if a
; list shows it active within presence_max_age s. Fetched every
; presence_interval s only by the mail server hub. Addresses comma separated
; (a base address is completed to .../nodes.json). Default 3600 s = beacon
; interval of the nodes (30 min) + fetch interval (1800 s).
presence = yes
presence_urls = https://meshcom.oevsv.at/nodes.json | http://meshcom.oevsv.at/nodes.json, http://meshcom.hamnet.network/nodes.json | http://192.68.17.26/nodes.json
presence_interval = 1800
presence_max_age = 3600
; seconds for one server-list request
presence_timeout = 20

[mesh_route]
; mesh routing (RIP/DSR hybrid over VHF), see docs/mesh-routing-plan.md
enabled = yes
; seconds between two HELLO frames per port, +/- jitter
hello_interval = 200
hello_jitter = 30
; adaptive HELLO: slower when the neighbourhood is quiet (max. seconds per medium)
hello_adaptive = yes
hello_max_ukw = 900
hello_max_hamnet = 1200
; VHF neighbours from which the minimum interval grows (0 = off)
hello_density = 10
; extra HELLO for a new neighbour
fast_hello = yes
; switch to another route at once when the first hop fails
fast_failover = yes
; seconds until a silent neighbour is dropped
neighbor_valid = 700
max_hops = 16
; seconds a route stays valid
route_ttl = 700
; routes kept per destination
max_alternatives = 3
; ukw | ukw,hamnet
media = ukw
; also use HAMNET ports (HELLO and route search over HAMNET, gateways between HAMNET and VHF)
hamnet = yes
; expanding ring search: hop limits per step
ring = 1,3,6,12,16
; seconds to wait per step (plus rreq_wait_hop * 2 * hops)
rreq_wait_base = 4
rreq_wait_hop = 1.5
; random delay before forwarding or answering a route request
rreq_jitter_min = 0.5
rreq_jitter_max = 3
; own route requests per minute
search_rate = 6
; forwarded route requests per minute
forward_rate = 30
; seconds before a failed search is repeated, doubled per failure
backoff_min = 60
backoff_max = 900
; stations may answer from their route cache (yes/no)
cache_reply = yes
; seconds a failed link stays blocked
block_seconds = 300
; route mail through the mesh (needs enabled = yes; old stations keep working)
mail_routing = yes
; search the mesh for a mail target only if it is known as a GNOS mesh station
; (known = only known stations; all = search for every waiting mail, for tests)
mail_search = known
; longest mail path (stations); at least 5
mail_max_hops = 8
; seconds until a missing delivery receipt is reported
ack_timeout = 21600
; seconds without receipt before the mail is sent again via another first hop
resend_after = 1800
; how often at most
max_resends = 2
; 1:1 chat: set the digipeater path automatically from the mesh route and try
; other routes on timeout (yes/no; default on)
chat_routing = yes
; route each HAMNET port separately as HAMNET:<PORT>; ONLY needed for a
; cascade (several HAMNET ports on one node, e.g. client to a central station
; plus own HAMNET server) - NOT needed with one HAMNET port (star), leave off
hamnet_port_split = no
; 1:1 text chat over node chains (FlexNet-style; default on; fallback to via remains
; for old stations or if relay is not available)
chat_relay = yes

[images]
enabled = yes
retention_days = 7
max_bytes = 6144
ukw_offline_limit = 8
poll_minutes = 30
poll_jitter_minutes = 10
sync_target =
max_body_bytes = 32768
max_thumb_bytes = 4096

[paths]
mailbox = $DataDir\mailbox.db
; internal backup at start and daily (empty = folder 'backup' next to the mailbox), states kept (0 = off)
backup_dir =
backup_keep = 0
; folder for manual user backups (.gnosbackup); empty = visible default (Documents\GNOS-Backups)
backup_export_dir =
mheard = $DataDir\mheard.json
log = $DataDir\gnos.log
; rotate the log after this many bytes
log_max_bytes = 1000000
; number of rotated log files to keep
log_backups = 5

[aprs]
; optional APRS add-on (off by default; enable manually in the web settings)
enabled = no
; APRS callsign and APRS-IS passcode are entered by each user in the web settings
; (empty by default; no prefill)
callsign =
passcode =
; home coordinates for map centre and optional radius filter
home_lat =
home_lon =
; map: osm = OpenStreetMap tiles (browser needs internet), none = no tiles
map_tiles = osm
; local LoRa iGate via KISS/TCP (receive only; no LoRa transmit)
kiss_enabled = no
kiss_host =
kiss_port = 8001
; APRS-IS (port 14580, user-defined filter); manual TX only with is_tx_enabled = yes
is_enabled = no
is_host = euro.aprs2.net
is_port = 14580
is_filter =
is_tx_enabled = no
packet_retention_days = 7
station_retention_days = 30

[update]
; check the internet (GitHub, HiDrive) for new gnos-ng versions and offer them in the web interface
enabled = yes
; hours between checks (1-168)
check_hours = 6
; update source: auto = GitHub primary, HiDrive only as fallback (a root other than / = HiDrive only),
; github = GitHub only, hidrive = HiDrive only
source = auto
; GitHub repository (owner/name) with the signed release packages
github_repo = DL4QB/gnos-ng
; HiDrive share id of the release folder (fallback source)
share = 2nyxm4gfpg
; folder inside the share (/ = normal releases)
root = /
; older program folders kept after a successful update (1-5)
keep_versions = 2
"@
    [IO.File]::WriteAllText($Path, $ini, $Utf8NoBom)
}

function Read-IniValues([string]$Path) {
    # Einfacher INI-Leser: liefert @{ "abschnitt.schluessel" = "wert" }.
    $values = @{}
    if (-not (Test-Path -LiteralPath $Path)) { return $values }
    $section = ""
    foreach ($line in [IO.File]::ReadAllLines($Path)) {
        $t = $line.Trim().TrimStart([char]0xFEFF)
        if (-not $t -or $t.StartsWith(";") -or $t.StartsWith("#")) { continue }
        if ($t -match '^\[(.+)\]$') { $section = $matches[1].Trim().ToLower(); continue }
        $eq = $t.IndexOf("=")
        if ($eq -gt 0) {
            $values["$section.$($t.Substring(0, $eq).Trim().ToLower())"] = $t.Substring($eq + 1).Trim()
        }
    }
    return $values
}

function Get-IniCallsign($Values) {
    $call = "$($Values['station.callsign'])".Trim().ToUpper()
    if (-not $call) { return "" }
    $ssid = "$($Values['station.ssid'])".Trim()
    if ($call -notmatch "-" -and $ssid -and $ssid -ne "0") { $call = "$call-$ssid" }
    return $call
}

function Invoke-GnosRadioCat([string]$PythonExe, [string[]]$Spec) {
    # Einzelner CLI-Aufruf; $Spec z. B. @("--civ", "COM5:...") oder
    # @("--hf", "--rig", "host:port").  Fehler sind nie fatal.
    if (-not $Spec -or $Spec.Count -eq 0) { return }
    $cliArgs = @("-m", "gnos_ng.rigmode") + $Spec
    try {
        Push-Location $Root
        try {
            $res = Invoke-Native $PythonExe $cliArgs
        } finally {
            Pop-Location
        }
        foreach ($line in @($res.Output)) {
            $t = "$line".Trim()
            if ($t) { Write-Host "  $t" }
        }
        Write-SetupDebug ("radio CAT: " + ($cliArgs -join ' '))
    } catch {
        Write-SetupDebug "radio CAT failed: $_"
    }
}

function Get-GnosCatSpecFromIni([string]$IniPath, [string[]]$Modems) {
    # rig/civ des ersten aktiven Ports mit einem der $Modems; sonst @().
    if (-not $IniPath -or -not (Test-Path -LiteralPath $IniPath)) { return @() }
    $vals = Read-IniValues $IniPath
    $active = "$($vals['ports.active'])".Trim()
    foreach ($name in @($active -split ',')) {
        $name = $name.Trim().ToLower()
        if (-not $name) { continue }
        $modem = "$($vals["port:$name.modem"])".Trim().ToLower()
        if ($modem -notin $Modems) { continue }
        $c = "$($vals["port:$name.civ"])".Trim()
        $r = "$($vals["port:$name.rig"])".Trim()
        if ($c) { return @("--civ", $c) }
        if ($r) { return @("--rig", $r) }
    }
    return @()
}

function Set-GnosRadioPacketFm {
    # Funkgeraet per CAT umstellen (Betreiber 10.12.2026): UKW/UHF auf FM-D
    # mit dem breitesten Filter, Kurzwelle auf USB-D mit mind. 3 kHz.  Nur
    # vhf/auto fuer UKW bzw. hf/both/auto fuer KW; Fehler sind nie fatal.
    # Beim Upgrade ($IniPath) kommen rig/civ und modem aus der bestehenden
    # gnos.ini.
    param(
        [string]$PythonExe,
        [string]$Civ = "",
        [string]$Rig = "",
        [string]$Ports = "hf",
        [string]$IniPath = ""
    )
    if (-not $PythonExe) { return }
    $vhf = @()
    $hf = @()
    if ($IniPath -and (Test-Path -LiteralPath $IniPath)) {
        $vhf = Get-GnosCatSpecFromIni $IniPath @("direwolf", "ax25", "auto")
        $hf = Get-GnosCatSpecFromIni $IniPath @("mercury", "auto")
    } else {
        if ($Ports -in @("vhf", "auto")) {
            if ($Ports -eq "vhf" -and $Civ) { $vhf = @("--civ", $Civ) }
            elseif ($Ports -eq "auto" -and $Rig) { $vhf = @("--rig", $Rig) }
        }
        if ($Ports -in @("hf", "both", "auto")) {
            if ($Ports -eq "auto" -and $Rig) { $hf = @("--rig", $Rig) }
            elseif ($Civ) { $hf = @("--civ", $Civ) }
            elseif ($Rig) { $hf = @("--rig", $Rig) }
        }
    }
    Invoke-GnosRadioCat $PythonExe $vhf
    if ($hf.Count -gt 0) {
        Invoke-GnosRadioCat $PythonExe (@("--hf") + $hf)
    }
}

function Write-WindowsInfo([string]$PythonExe, [string]$MercuryExe) {
    $info = [ordered]@{
        Root = $Root
        Config = (Join-Path $CfgDir "gnos.ini")
        PythonExe = $PythonExe
        MercuryExe = $MercuryExe
        MercuryConfig = (Join-Path $CfgDir "mercury.ini")
    }
    $infoPath = Join-Path $CfgDir "windows.json"
    [IO.File]::WriteAllText($infoPath, ($info | ConvertTo-Json -Depth 5), $Utf8NoBom)
    return $infoPath
}

function Get-FirewallRulePrograms([string]$Name) {
    # Programmpfade aller Regeln mit diesem Namen.  Leere Liste = keine Regel.
    # Get-NetFirewallRule/Get-NetFirewallApplicationFilter liefern den Pfad;
    # ohne NetSecurity-Modul wird die netsh-Ausgabe gelesen.
    $programs = @()
    if (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue) {
        try {
            foreach ($rule in @(Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue)) {
                $app = $rule | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
                if ($app -and $app.Program) { $programs += [string]$app.Program }
            }
            if ($programs.Count -gt 0) { return @($programs | Select-Object -Unique) }
        } catch { }
    }
    # Rueckfall (kein NetSecurity-Modul oder keine Programmpfade gelesen).
    $out = @(netsh advfirewall firewall show rule name="$Name" verbose 2>$null)
    if ($LASTEXITCODE -eq 0) {
        foreach ($line in $out) {
            # Deutsch "Programm:", Englisch "Program:".
            if ($line -match '^\s*(Programm|Program):\s*(.+?)\s*$') {
                $programs += $matches[2]
            }
        }
    }
    return @($programs | Select-Object -Unique)
}

function Test-FirewallProgramInRoot([string]$Program, [string[]]$Roots) {
    # Gehoert der Programmpfad zu einer dieser Installationen?
    if (-not $Program) { return $false }
    foreach ($root in $Roots) {
        if (-not $root) { continue }
        $full = $root
        try { $full = [IO.Path]::GetFullPath($root) } catch { }
        $full = $full.TrimEnd('\')
        if (-not $full) { continue }
        # Eine Laufwerkswurzel (C:\) waere zu weit gefasst.
        if ($full -match '^[A-Za-z]:$') { continue }
        if ($Program -ieq $full) { return $true }
        if ($Program.StartsWith($full + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Set-GnosFirewallRules([string]$PythonExe, [string]$MercuryExe,
                               [bool]$Mesh = $true, [string]$PreviousRoot = "",
                               [string]$DirewolfExe = "", [string]$WebPort = "",
                               [string]$MeshPort = "1799") {
    # Regeln in EINEM Admin-Schritt (eine UAC-Abfrage):
    #  - "gnos-ng MeshCom UDP 1799": eingehendes UDP 1799 erlauben (nur mit
    #    MeshCom).  Portbasiert (ohne program), damit die Regel nach einem
    #    Update in einen neuen Programmordner weiter gilt.
    #  - "gnos-ng Mercury local only": eingehend fuer mercury.exe sperren.
    #    gnos-ng spricht Mercury nur ueber 127.0.0.1 an (Loopback filtert die
    #    Windows-Firewall nicht); ohne Regel fragt Windows beim ersten
    #    Mercury-Start mit einem Sicherheitshinweis nach.
    #  - "gnos-ng Web TCP <port>": nur mit $WebPort (Weboberflaeche im
    #    Heimnetz), eingehendes TCP erlauben, in allen Netzprofilen
    #    (profile=any), aber nur aus dem lokalen Subnetz (LocalSubnet).
    #    Ebenfalls portbasiert (ohne program).  Ohne $WebPort werden
    #    eigene Web-Regeln entfernt.
    # Ersetzt werden nur programmgebundene Regeln, deren Programmpfad zu
    # dieser Installation ($Root) oder zur uebernommenen Installation
    # ($PreviousRoot) gehoert.  Regeln anderer Installationen bleiben
    # unangetastet.  Vor dem Anlegen wird eine bestehende portbasierte Regel
    # gleichen Namens geloescht (keine Doppelten).  Rueckgabe:
    # @{ Mesh; Mercury; Web }.
    if (-not $MeshPort -or $MeshPort -notmatch '^[0-9]+$') { $MeshPort = "1799" }
    $meshName = "gnos-ng MeshCom UDP $MeshPort"
    $mercName = "gnos-ng Mercury local only"
    # Direwolf: KISS is used on 127.0.0.1 only, same reason as for Mercury.
    $dwName = "gnos-ng Direwolf local only"
    # Programmgebundene Regeln nur, damit Windows beim ersten Start kein
    # Firewall-Fenster ueber den Browser legt (Port-Regeln reichen dafuer nicht).
    $promptName = "gnos-ng Python"
    $roots = @($Root)
    if ($PreviousRoot) { $roots += $PreviousRoot }
    $parts = @()
    $webName = if ($WebPort) { "gnos-ng Web TCP $WebPort" } else { "" }
    # "gnos-ng Mercury nur lokal" ist der Regelname vor 0.22.0.
    foreach ($name in @(@($meshName, $mercName, "gnos-ng Mercury nur lokal", $dwName, $promptName) + @(Get-WebRuleNames $WebPort))) {
        foreach ($prog in @(Get-FirewallRulePrograms $name)) {
            if (Test-FirewallProgramInRoot $prog $roots) {
                $parts += ("netsh advfirewall firewall delete rule name=`"$name`" " +
                           "program=`"$prog`" >nul 2>&1")
            }
        }
    }
    $parts = @($parts | Select-Object -Unique)
    # Eine bestehende portbasierte Regel (ohne program) gleichen Namens vor
    # dem Anlegen loeschen, damit es keine Doppelten gibt.  Nur fuer die
    # beiden ERLAUBEN-Regeln; die Sperr-Regeln bleiben programmgebunden.
    $MeshWanted = $Mesh
    if ($Mesh) { Remove-GnosPortRule $meshName }
    # Ohne Adminrechte kann Remove-GnosPortRule nichts loeschen: eine noch
    # vorhandene portbasierte Regel wird dann nicht ein zweites Mal angelegt.
    if ($Mesh -and (Test-PortFirewallRule $meshName)) { $Mesh = $false }
    $addWebPortRule = $false
    if ($webName) {
        foreach ($name in @(Get-WebRuleNames $WebPort)) {
            if (($name -ne $webName) -or -not (Test-WebPortFirewallRule $webName)) {
                Remove-GnosPortRule $name
                if ((Test-PortFirewallRule $name) -and -not (Test-ForeignProgramRule $name $roots) -and ($name -match 'TCP (\d+)$')) {
                    $parts += ("netsh advfirewall firewall delete rule name=`"$name`" " +
                               "protocol=TCP localport=$($Matches[1]) >nul 2>&1")
                }
            }
        }
        if (-not (Test-WebPortFirewallRule $webName)) {
            $addWebPortRule = $true
        }
    }
    # MeshCom bzw. Weboberflaeche im Heimnetz abgewaehlt: eigene portbasierte
    # Freigabe wieder schliessen (im Admin-Schritt, nur Port + Protokoll).
    if (-not $MeshWanted -and (Test-PortFirewallRule $meshName) -and -not (Test-ForeignProgramRule $meshName $roots)) {
        $parts += ("netsh advfirewall firewall delete rule name=`"$meshName`" " +
                   "protocol=UDP localport=$MeshPort >nul 2>&1")
    }
    if (-not $WebPort) {
        foreach ($name in @(Get-WebRuleNames "")) {
            if ((Test-PortFirewallRule $name) -and -not (Test-ForeignProgramRule $name $roots) -and ($name -match 'TCP (\d+)$')) {
                $parts += ("netsh advfirewall firewall delete rule name=`"$name`" " +
                           "protocol=TCP localport=$($Matches[1]) >nul 2>&1")
            }
        }
    }
    if ($Mesh) {
        $parts += ("netsh advfirewall firewall add rule name=`"$meshName`" dir=in action=allow " +
                   "protocol=UDP localport=$MeshPort profile=any")
    }
    if ($MercuryExe) {
        $parts += ("netsh advfirewall firewall add rule name=`"$mercName`" dir=in action=block " +
                   "program=`"$MercuryExe`" profile=any")
    }
    if ($DirewolfExe) {
        $parts += ("netsh advfirewall firewall add rule name=`"$dwName`" dir=in action=block " +
                   "program=`"$DirewolfExe`" profile=any")
    }
    if ($addWebPortRule) {
        $parts += ("netsh advfirewall firewall add rule name=`"$webName`" dir=in action=allow " +
                   "protocol=TCP localport=$WebPort profile=any remoteip=LocalSubnet")
    }
    if ($PythonExe -and $MeshWanted) {
        $parts += ("netsh advfirewall firewall add rule name=`"$promptName`" dir=in " +
                   "action=allow program=`"$PythonExe`" protocol=UDP localport=$MeshPort profile=any")
    }
    if ($PythonExe -and $WebPort) {
        $parts += ("netsh advfirewall firewall add rule name=`"$promptName`" dir=in " +
                   "action=allow program=`"$PythonExe`" protocol=TCP localport=$WebPort profile=any remoteip=LocalSubnet")
    }
    if ($parts.Count -eq 0) {
        return @{ Mesh = $true; Mercury = $true; Web = $true }
    }
    try {
        Invoke-GnosFirewallCommands $parts
    } catch {
        return @{ Mesh = $false; Mercury = $false; Web = $false }
    }
    return @{
        Mesh = ((-not $Mesh) -or (Test-PortFirewallRule $meshName))
        Mercury = ((-not $MercuryExe) -or (Test-FirewallRule $mercName $MercuryExe))
        Web = ((-not $webName) -or (Test-WebPortFirewallRule $webName))
    }
}

function Convert-GnosFirewallToPortRules([string]$TargetRoot) {
    # Ab 0.42.0 (Selbst-Update installiert jede Version in einen eigenen
    # Ordner): die Freigaben "gnos-ng MeshCom UDP 1799" und "gnos-ng Web TCP
    # <port>" gelten portbasiert statt nur fuer python.exe eines Ordners.
    # Beim Upgrade werden alte, an diesen Ordner gebundene Regeln in EINEM
    # Admin-Schritt (eine UAC-Abfrage) durch portbasierte ersetzt.
    # Rueckgabe: $true = nichts zu tun oder umgestellt, $false = abgelehnt.
    $parts = @()
    $iniPath = Join-Path $TargetRoot "etc\gnos.ini"
    $web = if (Test-Path -LiteralPath $iniPath) { Get-WebSettings $iniPath }
    $webPort = if ($web -and $web.Mode -eq "lan" -and $web.Https) { $web.Port } else { "" }
    $meshName = "gnos-ng MeshCom UDP 1799"
    $bound = @(Get-FirewallRulePrograms $meshName | Where-Object { Test-FirewallProgramInRoot $_ @($TargetRoot) })
    foreach ($prog in $bound) {
        $parts += ("netsh advfirewall firewall delete rule name=`"$meshName`" " +
                   "program=`"$prog`" >nul 2>&1")
    }
    if ($bound -and -not (Test-PortFirewallRule $meshName)) {
        $parts += ("netsh advfirewall firewall add rule name=`"$meshName`" dir=in action=allow " +
                   "protocol=UDP localport=1799 profile=any")
    }
    if ($webPort) {
        $webHelper = Join-Path $TargetRoot "windows\web-firewall.ps1"
        $python = Join-Path $TargetRoot "python\python.exe"
        if (-not (Test-Path -LiteralPath $python)) {
            $found = Find-Python
            if ($found) { $python = $found.Exe }
        }
        & (Join-Path $PSHOME "powershell.exe") -NoProfile -NonInteractive -WindowStyle Hidden `
            -ExecutionPolicy Bypass -File $webHelper -Port $webPort -PythonExe $python -OfferElevation
        if ($LASTEXITCODE -ne 0) { return $false }
    }
    if ($parts.Count -eq 0) { return $true }
    try {
        Invoke-GnosFirewallCommands $parts
    } catch {
        return $false
    }
    return $true
}

function Get-WebRuleNames([string]$WebPort = "") {
    # Namen vorhandener Web-Regeln ("gnos-ng Web TCP <port>"); ohne
    # NetSecurity-Modul nur der Standard- und der aktuelle Port.
    $names = @("gnos-ng Web TCP 8780")
    if ($WebPort) { $names += "gnos-ng Web TCP $WebPort" }
    if (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue) {
        try {
            foreach ($rule in @(Get-NetFirewallRule -DisplayName "gnos-ng Web TCP *" -ErrorAction SilentlyContinue)) {
                $names += $rule.DisplayName
            }
        } catch { }
    }
    return @($names | Select-Object -Unique)
}

# ------------------------------------------------------------ Weboberflaeche
function Get-WebSettings([string]$IniPath) {
    # [web] einer gnos.ini: Mode off|local|lan, Port, Hash (nie das Passwort).
    # Ohne bisherige Wahl gilt "lan" (Betreibervorgabe 04.12.2026: im
    # Heimnetz erreichbar).
    $v = Read-IniValues $IniPath
    $mode = "off"
    if (-not "$($v['web.enabled'])".Trim()) { $mode = "lan" }
    elseif ("$($v['web.enabled'])".Trim().ToLower() -in @("yes", "on", "1", "true")) {
        $hostValue = "$($v['web.host'])".Trim()
        $mode = if ($hostValue -in @("", "0.0.0.0", "::")) { "lan" } else { "local" }
    }
    $port = "$($v['web.port'])".Trim()
    if ($port -notmatch '^[0-9]{2,5}$') { $port = "8780" }
    $httpsRaw = "$($v['web.https'])".Trim().ToLower()
    $hasCert = [bool]("$($v['web.cert_file'])".Trim() -and "$($v['web.key_file'])".Trim())
    $https = $hasCert -or ($httpsRaw -notin @("no", "off", "0", "false"))
    $pwReq = ("$($v['web.password_change_required'])".Trim().ToLower() -in @("yes", "on", "1", "true"))
    return @{ Mode = $mode; Port = $port; Hash = "$($v['web.password_hash'])".Trim(); Https = $https; PasswordChangeRequired = $pwReq }
}

function Set-GnosWebSettings([string]$IniPath, [string]$Mode, [string]$Hash = "", [string]$PasswordChangeRequired = "") {
    # enabled/host (und password_hash, wenn angegeben) im Abschnitt [web]
    # setzen; Kommentare und uebrige Schluessel bleiben.
    $enabled = if ($Mode -in @("local", "lan")) { "yes" } else { "no" }
    $hostValue = if ($Mode -eq "lan") { "0.0.0.0" } else { "127.0.0.1" }
    $want = [ordered]@{ "enabled" = $enabled; "host" = $hostValue; "open_browser" = $enabled }
    if ($Mode -eq "lan") { $want["https"] = "yes" }
    if ($Hash) {
        $want["password_hash"] = $Hash
        $want["password_change_required"] = "no"
    } elseif ($PasswordChangeRequired) {
        $want["password_change_required"] = $PasswordChangeRequired
    }
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($l in [IO.File]::ReadAllLines($IniPath)) { $lines.Add($l) }
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].Trim().ToLower() -eq "[web]") { $start = $i; break }
    }
    if ($start -lt 0) {
        $lines.Add("")
        $lines.Add("[web]")
        foreach ($k in $want.Keys) { $lines.Add("$k = $($want[$k])") }
    } else {
        $end = $lines.Count
        for ($i = $start + 1; $i -lt $lines.Count; $i++) {
            if ($lines[$i].TrimStart().StartsWith("[")) { $end = $i; break }
        }
        foreach ($k in $want.Keys) {
            $found = $false
            for ($i = $start + 1; $i -lt $end; $i++) {
                if ($lines[$i] -match ("^\s*" + [regex]::Escape($k) + "\s*=")) {
                    $lines[$i] = "$k = $($want[$k])"
                    $found = $true
                    break
                }
            }
            if (-not $found) {
                $lines.Insert($start + 1, "$k = $($want[$k])")
                $end++
            }
        }
    }
    [IO.File]::WriteAllText($IniPath, (($lines -join "`r`n") + "`r`n"),
                            (New-Object System.Text.UTF8Encoding($false)))
}

function Install-GnosWebCert([string]$PythonExe, [string]$CfgDir) {
    # Erzeugt lokale CA + Serverzertifikat (web-ca.pem, web-cert.pem, web-key.pem)
    # und traegt die CA fuer Edge/Chrome (Windows Root Store) und Firefox ein.
    $res = @{ Cert = $false; Store = $false; Firefox = 0 }
    if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe)) { return $res }
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $PythonExe
        $psi.Arguments = "-m gnos_ng.web.selfcert `"$CfgDir`""
        $psi.WorkingDirectory = $Root
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $p = [System.Diagnostics.Process]::Start($psi)
        [void]$p.StandardOutput.ReadToEnd()
        [void]$p.StandardError.ReadToEnd()
        $p.WaitForExit()
        $caPath = Join-Path $CfgDir "web-ca.pem"
        if ($p.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $caPath)) { return $res }
        $res.Cert = $true
        $tp = ""
        try {
            $x509 = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($caPath)
            $tp = $x509.Thumbprint
        } catch {}
        if ($tp -and ((Test-Path -LiteralPath "Cert:\LocalMachine\Root\$tp") -or (Test-Path -LiteralPath "Cert:\CurrentUser\Root\$tp"))) {
            $res.Store = $true
        }
        if (-not $res.Store) {
            $cuPsi = New-Object System.Diagnostics.ProcessStartInfo
            $cuPsi.FileName = "certutil.exe"
            $cuPsi.Arguments = "-addstore Root `"$caPath`""
            $cuPsi.UseShellExecute = $false
            $cuPsi.CreateNoWindow = $true
            $cuPsi.RedirectStandardOutput = $true
            $cuPsi.RedirectStandardError = $true
            $cp = [System.Diagnostics.Process]::Start($cuPsi)
            [void]$cp.StandardOutput.ReadToEnd()
            [void]$cp.StandardError.ReadToEnd()
            $cp.WaitForExit()
            if ($cp.ExitCode -eq 0) { $res.Store = $true }
        }
        if (-not $res.Store -and [Environment]::UserInteractive) {
            try {
                $ep = Start-Process -FilePath "certutil.exe" -ArgumentList @("-addstore", "Root", "`"$caPath`"") -Verb RunAs -WindowStyle Hidden -Wait -PassThru
                if ($ep -and $ep.ExitCode -eq 0) { $res.Store = $true }
            } catch {}
        }
        if (-not $res.Store) {
            $cuPsi = New-Object System.Diagnostics.ProcessStartInfo
            $cuPsi.FileName = "certutil.exe"
            $cuPsi.Arguments = "-user -addstore Root `"$caPath`""
            $cuPsi.UseShellExecute = $false
            $cuPsi.CreateNoWindow = $true
            $cuPsi.RedirectStandardOutput = $true
            $cuPsi.RedirectStandardError = $true
            $cp = [System.Diagnostics.Process]::Start($cuPsi)
            [void]$cp.StandardOutput.ReadToEnd()
            [void]$cp.StandardError.ReadToEnd()
            $cp.WaitForExit()
            if ($cp.ExitCode -eq 0) { $res.Store = $true }
        }
    } catch {
        return $res
    }
    $ffRoot = Join-Path $env:APPDATA "Mozilla\Firefox\Profiles"
    if (Test-Path -LiteralPath $ffRoot -PathType Container) {
        $pref = 'user_pref("security.enterprise_roots.enabled", true);'
        foreach ($prof in (Get-ChildItem -LiteralPath $ffRoot -Directory -ErrorAction SilentlyContinue)) {
            $ujs = Join-Path $prof.FullName "user.js"
            try {
                $cur = if (Test-Path -LiteralPath $ujs) { Get-Content -LiteralPath $ujs -Raw -ErrorAction SilentlyContinue } else { "" }
                if (-not $cur -or $cur -notmatch 'security\.enterprise_roots\.enabled') {
                    Add-Content -LiteralPath $ujs -Value $pref -Encoding ASCII
                }
                $res.Firefox++
            } catch {}
        }
    }
    return $res
}

function Get-WebPasswordHash([string]$PythonExe, [string]$Password) {
    # PBKDF2-Hash ueber gnos_ng.web.auth; das Passwort geht nur ueber stdin
    # (nie in Befehlszeile, Datei oder Log).  Leer = Fehler.
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $PythonExe
    $psi.Arguments = '-c "import sys; from gnos_ng.web.auth import hash_password; print(hash_password(sys.stdin.readline().rstrip(chr(13) + chr(10))))"'
    $psi.WorkingDirectory = $Root
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    try {
        $proc = [System.Diagnostics.Process]::Start($psi)
        $proc.StandardInput.WriteLine($Password)
        $proc.StandardInput.Close()
        $out = $proc.StandardOutput.ReadToEnd()
        [void]$proc.StandardError.ReadToEnd()
        $proc.WaitForExit()
        if ($proc.ExitCode -ne 0) { return "" }
        $hash = $out.Trim()
        if ($hash -match '^pbkdf2_sha256\$[0-9]+\$') { return $hash }
    } catch { }
    return ""
}

function Test-WebPassword([string]$Password) {
    # wie gnos (auth.web_password_problem): mind. 8 Zeichen und 2 Sonderzeichen
    return ($Password.Length -ge 8) -and (([regex]::Matches($Password, '[^\p{L}\p{N}\s]')).Count -ge 2)
}

function Test-FirewallRule([string]$Name, [string]$Program) {
    $check = @(netsh advfirewall firewall show rule name="$Name" verbose 2>$null)
    if ($LASTEXITCODE -ne 0) { return $false }
    return (($check -join "`n").IndexOf($Program, [StringComparison]::OrdinalIgnoreCase) -ge 0)
}

function Test-RuleHasProgram($app) {
    # Reine Port-Regeln meldet Windows mit dem Programm "Any".
    return [bool]($app -and $app.Program -and ($app.Program -ne "Any"))
}

function Test-ForeignProgramRule([string]$Name, $Roots) {
    # Gibt es unter diesem Namen eine programmgebundene Regel einer ANDEREN
    # Installation?  "netsh ... delete rule name= localport=" traefe sie mit.
    foreach ($prog in @(Get-FirewallRulePrograms $Name)) {
        if (($prog -ne "Any") -and -not (Test-FirewallProgramInRoot $prog $Roots)) { return $true }
    }
    return $false
}

function Test-PortFirewallRule([string]$Name) {
    # Portbasierte Regel (ohne program) mit diesem Namen vorhanden?
    if (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue) {
        try {
            foreach ($rule in @(Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue)) {
                $app = $rule | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
                if (Test-RuleHasProgram $app) { continue }
                return $true
            }
            return $false
        } catch { }
    }
    # Rueckfall (kein NetSecurity-Modul): Regel vorhanden und ohne Programmzeile.
    $check = @(netsh advfirewall firewall show rule name="$Name" verbose 2>$null)
    if ($LASTEXITCODE -ne 0) { return $false }
    $text = $check -join "`n"
    if ($text -notmatch '(?im)^\s*(Programm|Program):\s*\S') {
        return ($text -match '(?i)Regelname|Rule Name|RuleName')
    }
    return $false
}

function Test-WebPortFirewallRule([string]$Name) {
    # Portbasierte Web-Regel (ohne program) fuer alle Profile, aber nur LocalSubnet?
    if (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue) {
        try {
            foreach ($rule in @(Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue)) {
                $app = $rule | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
                if (Test-RuleHasProgram $app) { continue }
                if (("$($rule.Direction)" -ne "Inbound") -or
                    ("$($rule.Action)" -ne "Allow") -or
                    ("$($rule.Enabled)" -ne "True")) { continue }
                $prof = "$($rule.Profile)"
                $hasAllProfiles = ($prof -match '\bAny\b') -or (
                    ($prof -match '\bDomain\b') -and ($prof -match '\bPrivate\b') -and ($prof -match '\bPublic\b')
                )
                if (-not $hasAllProfiles) { continue }
                $addr = $rule | Get-NetFirewallAddressFilter -ErrorAction SilentlyContinue
                $remotes = @()
                if ($addr -and $addr.RemoteAddress) {
                    $remotes = @($addr.RemoteAddress | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
                }
                if (($remotes.Count -eq 1) -and ($remotes[0] -ieq "LocalSubnet")) {
                    return $true
                }
            }
            return $false
        } catch { }
    }
    # Rueckfall (kein NetSecurity-Modul): Regel vorhanden, ohne Programmzeile, alle Profile und LocalSubnet.
    $check = @(netsh advfirewall firewall show rule name="$Name" verbose 2>$null)
    if ($LASTEXITCODE -ne 0) { return $false }
    $text = $check -join "`n"
    if ($text -match '(?im)^\s*(Programm|Program):\s*\S') { return $false }
    if ($text -notmatch '(?i)Regelname|Rule Name|RuleName') { return $false }
    $hasProf = ($text -match '(?im)^\s*(Profile|Profiles):\s*.*\b(Any|Alle)\b') -or (
        ($text -match '(?im)^\s*(Profile|Profiles):\s*.*(Domain|Dom)') -and
        ($text -match '(?im)^\s*(Profile|Profiles):\s*.*(Private|Privat)') -and
        ($text -match '(?im)^\s*(Profile|Profiles):\s*.*(Public|.ffentlich)')
    )
    $hasLocal = ($text -match '(?im)^\s*(RemoteIP|Remote-IP):\s*(LocalSubnet|Lokales Subnetz)\s*$')
    return ($hasProf -and $hasLocal)
}

function Remove-GnosPortRule([string]$Name) {
    # Loescht eine bestehende portbasierte Regel (ohne program) mit diesem
    # Namen, damit das erneute Anlegen nach einem Update in einen neuen
    # Programmordner keine Doppelten erzeugt.  Programmgebundene Regeln
    # (auch anderer Installationen) werden nicht angefasst.
    if (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue) {
        try {
            foreach ($rule in @(Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue)) {
                $app = $rule | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
                if (Test-RuleHasProgram $app) { continue }
                $rule | Remove-NetFirewallRule -ErrorAction SilentlyContinue
            }
            return
        } catch { }
    }
    # Rueckfall (kein NetSecurity-Modul): nur nach Namen loeschen.
    netsh advfirewall firewall delete rule name="$Name" >nul 2>&1
}

function Set-MeshFirewallRule([string]$PythonExe) {
    # Kompatibilitaet (aeltere Aufrufer): nur die MeshCom-Regel.
    return (Set-GnosFirewallRules $PythonExe "" $true).Mesh
}

function Remove-OldGnosShortcuts {
    # Existing gnos icons on the desktop (and in the start menu) are removed
    # before the new one is created: "gnos-ng*.lnk" or any link that starts a
    # gnos-ng.exe.  Only links are deleted, never installations.  Returns a
    # list "name -> target" of the removed links.
    $removed = @()
    $shell = New-Object -ComObject WScript.Shell
    foreach ($folder in @([Environment]::GetFolderPath("Desktop"),
                          [Environment]::GetFolderPath("Programs"))) {
        if (-not $folder -or -not (Test-Path $folder)) { continue }
        foreach ($file in @(Get-ChildItem -LiteralPath $folder -Filter "*.lnk" -File -ErrorAction SilentlyContinue)) {
            $target = ""
            try { $target = [string]$shell.CreateShortcut($file.FullName).TargetPath } catch { }
            $isGnos = ($file.BaseName -match '^gnos-ng( \(.*\))?$') -or
                      ($target -match '(^|\\)gnos-ng\.exe$')
            if (-not $isGnos) { continue }
            try {
                Remove-Item -LiteralPath $file.FullName -Force -ErrorAction Stop
                $removed += ("{0} -> {1}" -f $file.Name, $target)
            } catch {
                Warn "could not delete $($file.FullName): $_"
            }
        }
    }
    return $removed
}

function New-GnosShortcut {
    # Desktop shortcut "gnos-ng": there is exactly one, old ones are deleted.
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shortcutPath = Join-Path $desktop "gnos-ng.lnk"
    $note = ""
    $old = @(Remove-OldGnosShortcuts)
    if ($old.Count -gt 0) {
        $note = "old shortcut removed: " + ($old -join "; ")
    }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $launcher = Join-Path $Root "gnos-ng.exe"
    # Eigenes Terminal-Symbol, sofern beim Paketbau erzeugt (sonst wie bisher
    # das Symbol des Launchers bzw. das Standard-Symbol).
    $icon = Join-Path $Root "windows\gnos-ng.ico"
    if (Test-Path $launcher) {
        $shortcut.TargetPath = $launcher
        if (Test-Path $icon) {
            $shortcut.IconLocation = "$icon,0"
        } else {
            $shortcut.IconLocation = "$launcher,0"
        }
    } else {
        $shortcut.TargetPath = Join-Path $Root "windows\start.cmd"
        if (Test-Path $icon) {
            $shortcut.IconLocation = "$icon,0"
        }
    }
    $shortcut.WorkingDirectory = $Root
    $shortcut.Description = "start gnos-ng"
    $shortcut.Save()
    return [pscustomobject]@{ Path = $shortcutPath; Note = $note }
}

function Find-PreviousInstalls {
    # Andere gnos-ng-Ordner neben diesem (typisch C:\gnos\gnos-ng-windows-
    # portable-<version>\gnos-ng) mit fertiger Konfiguration, neueste zuerst.
    $own = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $parent = Split-Path $own -Parent
    $grand = if ($parent) { Split-Path $parent -Parent } else { "" }
    $candidates = @()
    foreach ($dir in @($parent, $grand)) {
        if (-not $dir -or -not (Test-Path $dir)) { continue }
        foreach ($sub in @(Get-ChildItem -Path $dir -Directory -ErrorAction SilentlyContinue)) {
            foreach ($rootCand in @($sub.FullName, (Join-Path $sub.FullName "gnos-ng"))) {
                $ini = Join-Path $rootCand "etc\gnos.ini"
                if (-not (Test-Path $ini)) { continue }
                $full = [IO.Path]::GetFullPath($rootCand).TrimEnd('\')
                if ($full -ieq $own) { continue }
                if ($candidates | Where-Object { $_.Root -ieq $full }) { continue }
                $values = Read-IniValues $ini
                $candidates += [pscustomobject]@{
                    Root = $full
                    Callsign = (Get-IniCallsign $values)
                    Modified = (Get-Item $ini).LastWriteTime
                    # Installation "nur MeshCom" (seit 0.19.1): ohne mercury.ini
                    # "transport = none" with an active radio port is a
                    # VHF/UHF-only installation, not MeshCom only.
                    MeshOnly = (("$($values['mercury.transport'])".Trim().ToLower() -eq "none") -and
                                -not "$($values['ports.active'])".Trim())
                    NoMercury = ("$($values['mercury.transport'])".Trim().ToLower() -eq "none")
                    Ports = "$($values['ports.active'])".Trim()
                    NodeIp = "$($values['meshcom.node_ip'])".Trim()
                    NodeCall = "$($values['meshcom.node_call'])".Trim().ToUpper()
                    NodePort = $(if ("$($values['meshcom.port'])".Trim()) { "$($values['meshcom.port'])".Trim() } else { "1799" })
                }
            }
        }
    }
    return @($candidates | Sort-Object Modified -Descending)
}

function Add-MissingPortKeys([string]$Text) {
    # CAT automation (0.25.0): add the new keys to every existing
    # [port:<name>] section, so an imported gnos.ini stays complete.
    $nl = if ($Text -match "`r`n") { "`r`n" } else { "`n" }
    $portKeys = [ordered]@{
        "civ" = @("Icom CI-V or Yaesu CAT without rigctld, e.g. COM1:19200:A2 or COM5:38400:yaesu", "")
        "cat_set_mode" = @("at start: VHF/UHF to FM-D/FM", "yes")
        "rig" = @("rigctld address for CAT (empty = no CAT)", "")
        "cat_poll" = @("CAT poll interval in s", "5")
        "cat_settle" = @("stable seconds before a modem switch", "10")
        "mercury_command" = @("Mercury start command for modem = auto", "")
        "direwolf_command" = @("Direwolf start command for modem = auto", "")
        "dcd_max_wait" = @("seconds to wait for a free channel (0 = no wait)", "30")
        "kiss_txdelay" = @("optional KISS TXDELAY in ms (empty = Direwolf config)", "")
        "kiss_persist" = @("optional KISS PERSIST 0-255 (empty = Direwolf config)", "")
        "kiss_slottime" = @("optional KISS SLOTTIME in ms (empty = Direwolf config)", "")
        "max_links" = @("simultaneous AX.25 connections on this port (1-8; Mercury: always 1)", "3")
        "t2_ms" = @("AX.25 response delay in ms: ack rides in the reply frame (0 = ack at once)", "1500")
    }
    $evaluator = {
        param($match)
        $head = $match.Groups[1].Value
        $body = $match.Groups[2].Value
        $add = ""
        foreach ($key in $portKeys.Keys) {
            $pattern = "(?m)^\s*" + [regex]::Escape($key) + "\s*="
            if ($body -notmatch $pattern) {
                $add += "; " + $portKeys[$key][0] + $nl
                $add += $key + " = " + $portKeys[$key][1] + $nl
            }
        }
        return $head + $add + $body
    }.GetNewClosure()
    return [regex]::Replace($Text,
        "(?ms)^(\[port:[^\]]+\][^\r\n]*\r?\n)(.*?)(?=^\[|\z)", $evaluator)
}

function Add-MissingMeshKeys([string]$Text) {
    # Add every built-in parameter that is missing in an imported gnos.ini,
    # so all settings stay visible and editable.  Existing values and
    # comments are kept; missing sections are appended.  The general alias
    # Add-MissingConfigKeys is defined below.
    $Text = Add-MissingPortKeys $Text
    $nl = if ($Text -match "`r`n") { "`r`n" } else { "`n" }
    # Uebernommene Einstellungen: aus der kleinen Ansicht in die volle wechseln.
    if ($Text -match '(?m)^[ \t]*profile[ \t]*=[ \t]*meshcom[ \t]*(?=\r?$)') {
        $Text = [regex]::Replace($Text, '(?m)^([ \t]*profile[ \t]*=[ \t]*)meshcom[ \t]*(?=\r?$)', '${1}advanced')
        $Text = [regex]::Replace($Text, '(?m)^([ \t]*monitor[ \t]*=[ \t]*)no[ \t]*(?=\r?$)', '${1}yes')
    }
    # [ui] since 0.22.24: clear the workspace before a command
    if ($Text -match '(?m)^\[ui\]' -and $Text -notmatch '(?m)^\s*clear_on_command\s*=') {
        $Text = ([regex]'(?m)^\[ui\]\r?\n').Replace($Text,
            "[ui]$nl; clear the workspace of the active window before a command (yes/no)$nl" +
            "clear_on_command = yes$nl", 1)
    }
    # [routes] since 0.24.0: static CALL = port routes
    if ($Text -notmatch '(?m)^\[routes\]') {
        if ($Text.Length -gt 0 -and -not $Text.EndsWith($nl)) { $Text += $nl }
        $Text += "[routes]$nl" +
            "; static route: CALL = port name (a key without SSID matches all SSIDs)$nl"
    }
    $defaults = [ordered]@{
        "station" = [ordered]@{
            "callsign" = "DL1ABC"
            "ssid" = "0"
            "chat_timeout" = "3600"
            "hostname" = "gnos"
            "sysopname" = "Operator"
            "motd" = "Welcome to gnos-ng"
        }
        "mercury" = [ordered]@{
            "host" = "127.0.0.1"
            "port" = "8100"
            "reconnect_delay" = "5"
            "transport" = "kiss-tcp"
            "vara_bandwidth" = "2300"
            "broadcast_port" = "8100"
            "coalesce_ms" = "200"
            "shutdown_process" = "no"
            "shutdown_match" = ""
            "autostart" = "no"
            "command" = ""
        }
        "ports" = [ordered]@{
            "active" = ""
            "default" = "hf"
        }
        "ukw" = [ordered]@{
            "dynamic" = "no"
        }
        "routes" = [ordered]@{}
        "beacon" = [ordered]@{
            "enabled" = "no"
            "interval" = "900"
            "text" = ""
            "time_broadcast" = "no"
            "fun_broadcast" = "no"
        }
        "ax25" = [ordered]@{
            "digipeat" = "yes"
            "paclen" = "200"
            "maxframe" = "4"
            "retry" = "8"
            "t1_ms" = "4000"
            "t3_ms" = "180000"
            "t2_ms" = "1500"
            "maxheard" = "20"
            "mheard_keep_days" = "7"
            "beacon_interval" = "0"
            "beacon_text" = ""
            "accept_incoming" = "yes"
            "max_links" = "3"
            "chat_base_alias" = "yes"
        }
        "ip" = [ordered]@{
            "address" = "44.130.17.151"
            "netmask" = "255.255.255.0"
            "ttl" = "16"
        }
        "convers" = [ordered]@{
            "require_consent" = "yes"
            "invite_timeout" = "120"
            "auto_accept" = "no"
            "telnet_can_invite" = "yes"
            "max_backlog" = "1024"
            "room_enabled" = "no"
            "room_callsign" = ""
            "room_channel" = "#gnos"
            "room_max_sessions" = "5"
            "room_timeout_min" = "60"
            "room_history_kb" = "50"
            "room_page_lines" = "15"
            "room_history" = ""
            "pingpong_host" = ""
            "pingpong_port" = "3600"
            "pingpong_backup" = ""
            "pingpong_channel" = ""
            "pingpong_topic" = ""
        }
        "smtp" = [ordered]@{
            "gateway" = ""
            "mailforwarder" = ""
            "mailforwarder_hf" = ""
            "mailforwarder_node" = ""
            "internet_gateway" = "DL4QB-2"
            "timer" = "3600"
            "send_timeout" = "90"
            "connect_timeout" = "45"
            "retry_interval" = "300"
            "connect_jitter" = "30"
            "relay" = "yes"
            "fallback_timeout" = "90"
            "relay_max_age" = "72"
            "require_mheard" = "yes"
            "mheard_max_age" = "960"
            "mesh_poll_after" = "1800"
            "max_mail_size" = "65536"
        }
        "telnet" = [ordered]@{
            "enabled" = "yes"
            "host" = "127.0.0.1"
            "port" = "2323"
            "default_channel" = "#gnos"
            "motd" = "gnos-ng Convers-Gateway"
            "password" = ""
        }
        "web" = [ordered]@{
            "enabled" = "no"
            "host" = "0.0.0.0"
            "port" = "8780"
            "password_hash" = ""
            "password_change_required" = "no"
            "session_minutes" = "120"
            "https" = "yes"
            "cert_file" = ""
            "key_file" = ""
            "open_browser" = "yes"
            "theme" = "auto"
            "bbs_admin" = "no"
        }
        "ui" = [ordered]@{
            "profile" = "advanced"
            "monitor_height" = "10"
            "monitor" = "yes"
            "fake_traffic" = "no"
            "fake_interval" = "7"
            "fake_calls" = "DL4QB,DG6DBN,DL4DI,DH4DAN,DB0RES"
            "color" = "yes"
            "history_size" = "200"
            "mail_monitor" = "no"
            "mail_review" = "no"
            "chat_spacing" = "yes"
            "clear_on_command" = "yes"
            "notify" = "yes"
            "notify_sound" = "auto"
            "notify_exclude" = ""
        }
        "bbs" = [ordered]@{
            "enabled" = "no"
            "callsign" = ""
            "max_sessions" = "5"
            "timeout_min" = "10"
            "user_create_bulletin" = "yes"
            "max_bulletins" = "50"
            "max_text_kb_vhf" = "16"
            "max_text_kb_hf" = "4"
            "max_attach_kb_vhf" = "256"
            "max_attach_kb_hf" = "32"
            "sevenplus_max_kb" = "500"
            "keep_days" = "90"
            "data_dir" = "bbs"
            "telnet_port" = "0"
            "telnet_host" = "0.0.0.0"
            "haddress" = ""
            "telnet_callsign" = ""
        }
        "bbs_sync" = [ordered]@{
            "local_window" = "yes"
            "target" = ""
            "time" = ""
            "max_attach_kb" = "30"
            "max_age_days" = "14"
        }
        "files" = [ordered]@{
            "receive_dir" = "~/.local/share/gnos-ng/received"
            "max_size" = "1048576"
            "chunk_size" = "200"
            "auto_accept" = "yes"
            "start_timeout" = "120"
            "timeout" = "900"
            "buffer_threshold" = "800"
            "receive_timeout" = "120"
        }
        "meshcom" = [ordered]@{
            "enabled" = "no"
            "mesh_call" = ""
            "legacy_bbs" = ""
            "legacy_text" = ""
            "legacy_help" = ""
            "node_ip" = ""
            "node_call" = ""
            "port" = "1799"
            "bind" = "0.0.0.0"
            "accept_ips" = ""
            "monitor_ips" = ""
            "prefix" = "hf:"
            "max_chats" = "4"
            "timeout" = "300"
            "client_timeout" = "0"
            "open_warn_age" = "3600"
            "tx_delay" = "10"
            "ack_timeout" = "120"
            "retries" = "0"
            "max_bytes" = "110"
            "reply_prefix" = "yes"
            "test_prefix" = ""
            "busy_text" = "all chats busy, please try later"
            "open_text" = "Hf channel open"
            "close_text" = "Hf channel timeout"
            "dm_ask" = "yes"
            "dm_ask_hold" = "600"
            "dm_ask_block" = "1800"
            "convers" = "yes"
            "mail_via_mesh" = "yes"
            "mail_heard_window" = "600"
            "mail_max_lines" = "6"
            "mail_ack_wait" = "900"
            "stream_keep" = "1800"
            "stream_ignore" = "test*, tst*, wetter*, wx*, *temp=*, *hum=*, *luftdruck*, meshcomwebdesk*"
            "live_prefix" = ""
            "stream_file" = ""
            "mail_any_ssid" = "yes"
            "mail_pickup" = "yes"
            "pickup_notice_interval" = "43200"
            "pickup_hold" = "168"
            "pickup_notice_retries" = "1"
            "pickup_notice_retry_delay" = "1800"
            "mail_dup_window" = "7200"
            "pickup_poll_interval" = "7200"
            "pickup_mesh_interval" = "21600"
            "pickup_poll_delay" = "120"
            "pickup_poll_jitter" = "90"
            "pickup_restart" = "300"
            "pickup_lines" = "2"
            "pickup_max_lines" = "6"
            "pickup_nomail_max" = "3"
            "pickup_nomail_lock" = "900"
            "mail_submit_max" = "3"
            "mail_submit_window" = "900"
            "page_lines" = "3"
            "forward_timeout" = "900"
            "presence" = "yes"
            "presence_urls" = "https://meshcom.oevsv.at/nodes.json | http://meshcom.oevsv.at/nodes.json, http://meshcom.hamnet.network/nodes.json | http://192.68.17.26/nodes.json"
            "presence_interval" = "1800"
            "presence_max_age" = "3600"
            "presence_timeout" = "20"
        }
        "mesh_route" = [ordered]@{
            "enabled" = "yes"
            "hello_interval" = "200"
            "hello_jitter" = "30"
            "hello_adaptive" = "yes"
            "hello_max_ukw" = "900"
            "hello_max_hamnet" = "1200"
            "hello_density" = "10"
            "fast_hello" = "yes"
            "fast_failover" = "yes"
            "neighbor_valid" = "700"
            "max_hops" = "16"
            "route_ttl" = "700"
            "max_alternatives" = "3"
            "media" = "ukw"
            "hamnet" = "yes"
            "ring" = "1,3,6,12,16"
            "rreq_wait_base" = "4"
            "rreq_wait_hop" = "1.5"
            "rreq_jitter_min" = "0.5"
            "rreq_jitter_max" = "3"
            "search_rate" = "6"
            "forward_rate" = "30"
            "backoff_min" = "60"
            "backoff_max" = "900"
            "cache_reply" = "yes"
            "block_seconds" = "300"
            "mail_routing" = "yes"
            "mail_search" = "known"
            "mail_max_hops" = "8"
            "ack_timeout" = "21600"
            "resend_after" = "1800"
            "max_resends" = "2"
            "chat_routing" = "yes"
            "hamnet_port_split" = "no"
            "chat_relay" = "yes"
        }
        "images" = [ordered]@{
            "enabled" = "yes"
            "retention_days" = "7"
            "max_bytes" = "6144"
            "ukw_offline_limit" = "8"
            "poll_minutes" = "30"
            "poll_jitter_minutes" = "10"
            "sync_target" = ""
            "max_body_bytes" = "32768"
            "max_thumb_bytes" = "4096"
        }
        "aprs" = [ordered]@{
            "enabled" = "no"
            "callsign" = ""
            "passcode" = ""
            "home_lat" = ""
            "home_lon" = ""
            "map_tiles" = "osm"
            "kiss_enabled" = "no"
            "kiss_host" = ""
            "kiss_port" = "8001"
            "is_enabled" = "no"
            "is_host" = "euro.aprs2.net"
            "is_port" = "14580"
            "is_filter" = ""
            "is_tx_enabled" = "no"
            "packet_retention_days" = "7"
            "station_retention_days" = "30"
        }
        "paths" = [ordered]@{
            "mailbox" = "~/.local/share/gnos-ng/mailbox.db"
            "backup_dir" = ""
            "backup_keep" = "0"
            "backup_export_dir" = ""
            "mheard" = "~/.local/share/gnos-ng/mheard.json"
            "log" = "~/.local/state/gnos-ng/gnos.log"
            "log_max_bytes" = "1000000"
            "log_backups" = "5"
        }
        "update" = [ordered]@{
            "enabled" = "yes"
            "check_hours" = "6"
            "source" = "auto"
            "github_repo" = "DL4QB/gnos-ng"
            "share" = "2nyxm4gfpg"
            "root" = "/"
            "keep_versions" = "2"
        }
    }
    # Documented migration: the DB0SEP-2 BBS uses DL4QB-2 on HF.
    if ($Text -match '(?m)^\s*mailforwarder\s*=\s*DB0SEP-2\s*$') {
        $defaults["smtp"]["mailforwarder_hf"] = "DL4QB-2"
    }
    $lines = New-Object 'System.Collections.Generic.List[string]'
    foreach ($line in ($Text -split "\r?\n")) { [void]$lines.Add($line) }
    foreach ($section in $defaults.Keys) {
        $header = "[$section]"
        $start = -1
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($lines[$i].Trim().ToLower() -eq $header.ToLower()) { $start = $i; break }
        }
        if ($start -lt 0) {
            if ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim() -ne "") {
                [void]$lines.Add("")
            }
            [void]$lines.Add($header)
            foreach ($key in $defaults[$section].Keys) {
                [void]$lines.Add("$key = $($defaults[$section][$key])")
            }
            continue
        }
        $end = $lines.Count
        for ($i = $start + 1; $i -lt $lines.Count; $i++) {
            if ($lines[$i].TrimStart().StartsWith("[")) { $end = $i; break }
        }
        $present = @{}
        for ($i = $start + 1; $i -lt $end; $i++) {
            $t = $lines[$i].Trim()
            if (-not $t -or $t.StartsWith(";") -or $t.StartsWith("#")) { continue }
            $eq = $t.IndexOf("=")
            if ($eq -gt 0) { $present[$t.Substring(0, $eq).Trim().ToLower()] = $true }
        }
        $add = @()
        foreach ($key in $defaults[$section].Keys) {
            if (-not $present.ContainsKey($key.ToLower())) {
                $add += "$key = $($defaults[$section][$key])"
            }
        }
        if ($add.Count -gt 0) {
            $at = $end
            if ($at -gt $start + 1 -and $lines[$at - 1].Trim() -eq "") { $at-- }
            $lines.InsertRange($at, [string[]]$add)
        }
    }
    $result = $lines -join $nl
    if ($Text.EndsWith("`n") -and -not $result.EndsWith($nl)) { $result += $nl }
    return $result
}

function Get-GnosVersion([string]$Dir) {
    $initPy = Join-Path $Dir "gnos_ng\__init__.py"
    if (-not (Test-Path $initPy)) { return "" }
    $m = Select-String -Path $initPy -Pattern '__version__\s*=\s*"([^"]+)"'
    if ($m) { return $m.Matches[0].Groups[1].Value }
    return ""
}

function Compare-GnosVersion([string]$V1, [string]$V2) {
    $a = @([regex]::Matches($V1, '\d+') | ForEach-Object { [int]$_.Value })
    $b = @([regex]::Matches($V2, '\d+') | ForEach-Object { [int]$_.Value })
    $len = [Math]::Max($a.Count, $b.Count)
    for ($i = 0; $i -lt $len; $i++) {
        $va = if ($i -lt $a.Count) { $a[$i] } else { 0 }
        $vb = if ($i -lt $b.Count) { $b[$i] } else { 0 }
        if ($va -lt $vb) { return -1 }
        if ($va -gt $vb) { return 1 }
    }
    return 0
}

function Get-GnosSearchDirs([string[]]$SearchRoots = @()) {
    if ($SearchRoots.Count -gt 0) { return $SearchRoots }
    $own = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $cwd = (Get-Location).Path
    $parent = Split-Path $own -Parent
    $grand = if ($parent) { Split-Path $parent -Parent } else { "" }
    $dirs = @($cwd, $parent, $grand, "C:\gnos")
    if ($env:USERPROFILE) {
        $dirs += (Join-Path $env:USERPROFILE "Desktop")
        $dirs += (Join-Path $env:USERPROFILE "Downloads")
    }
    if ($env:LOCALAPPDATA) {
        $dirs += (Join-Path $env:LOCALAPPDATA "gnos-ng")
    }
    return $dirs
}

function Get-GnosNormPath([string]$Path) {
    # Pfad normalisieren (absolute Schreibweise, ohne abschliessenden
    # Backslash) fuer Vergleiche, die unter Windows nicht gross/klein
    # unterscheiden.
    if (-not $Path) { return "" }
    try { return [IO.Path]::GetFullPath($Path).TrimEnd('\') }
    catch { return $Path.TrimEnd('\') }
}

function Get-GnosUpdateJson([string]$CandRoot) {
    # install.json des Selbst-Updates neben einem Kandidaten lesen:
    # <Elternordner>\gnos-ng-updates\install.json mit "active", "launch",
    # "version".  Rueckgabe: Objekt oder $null.
    $parent = Split-Path (Get-GnosNormPath $CandRoot) -Parent
    if (-not $parent) { return $null }
    $json = Join-Path $parent "gnos-ng-updates\install.json"
    if (-not (Test-Path -LiteralPath $json)) { return $null }
    try {
        $data = Get-Content -LiteralPath $json -Raw | ConvertFrom-Json
        if ($data -and $data.active) { return $data }
    } catch { }
    return $null
}

function Get-GnosActiveInstalls([string[]]$Candidates) {
    # Aktive Installationen laut gnos-ng-updates\install.json.  Rueckgabe:
    # Hashtable parentLower -> aktiver Pfad (normalisiert), ein Eintrag je
    # Elternordner.
    $active = @{}
    $seenParents = @{}
    foreach ($cand in $Candidates) {
        if (-not $cand) { continue }
        $parent = Split-Path (Get-GnosNormPath $cand) -Parent
        if (-not $parent) { continue }
        $key = $parent.ToLower()
        if ($seenParents.ContainsKey($key)) { continue }
        $seenParents[$key] = $true
        $data = Get-GnosUpdateJson $cand
        if ($data -and $data.active) {
            $active[$key] = Get-GnosNormPath ([string]$data.active)
        }
    }
    return $active
}

function Test-GnosUpdateExcluded([string]$CandRoot) {
    # Ausschlussgrund eines Versionsordners oder "" (nicht ausgeschlossen).
    # Regeln wie updater/locate.py: nicht bestaetigte/zurueckgesprungene
    # Versuche und alte, vom Selbst-Update aufgehobene Versionen zaehlen nie.
    $full = Get-GnosNormPath $CandRoot
    if ((Split-Path $full -Leaf) -like ".gnos-previous-*" -or
        (Split-Path $full -Leaf) -like ".gnos-stage-*") {
        return "manual upgrade staging or backup"
    }
    if (Test-Path -LiteralPath (Join-Path $full ".gnos-update-incomplete")) {
        return "unfinished or rolled back self-update"
    }
    if ((Split-Path $full -Leaf) -like "*.failed-*") {
        return "failed self-update attempt"
    }
    $activeByParent = Get-GnosActiveInstalls @($full)
    if ($activeByParent.Count -gt 0) {
        $parentKey = (Split-Path $full -Parent).ToLower()
        $isActive = $false
        foreach ($a in $activeByParent.Values) {
            if ($a.ToLower() -eq $full.ToLower()) { $isActive = $true; break }
        }
        if (-not $isActive) {
            if (Test-Path -LiteralPath (Join-Path $full ".gnos-update-dir")) {
                return "older version kept by the self-update"
            }
            if ($activeByParent.ContainsKey($parentKey)) {
                return "not the active version of this station"
            }
        }
    }
    return ""
}

function Invoke-GnosLocate([string[]]$Candidates) {
    # Bevorzugt entscheidet updater/locate.py aus dem neuen Paket (portables
    # Python).  Rueckgabe: Objekt der JSON-Ausgabe oder $null (Python fehlt
    # oder Aufruf fehlgeschlagen - dann entscheidet PowerShell).
    $python = Join-Path $Root "python\python.exe"
    $script = Join-Path $Root "gnos_ng\updater\locate.py"
    if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath $script)) {
        return $null
    }
    $locArgs = @("-I", $script, "--here", $Root, "--")
    $locArgs += @($Candidates | Where-Object { $_ })
    $res = Invoke-Native $python $locArgs
    if ($res.Code -lt 0 -or $res.Code -gt 2) { return $null }
    $out = @($res.Output) -join "`n"
    try {
        $json = $out | ConvertFrom-Json
        if (-not $json -or $json.error) { return $null }
        return $json
    } catch {
        return $null
    }
}

function New-GnosInstallEntry([string]$RootPath, [string]$Version) {
    $ini = Join-Path $RootPath "etc\gnos.ini"
    $vals = Read-IniValues $ini
    $modified = $null
    try { $modified = (Get-Item -LiteralPath $ini).LastWriteTime }
    catch { $modified = [datetime]::MinValue }
    return [pscustomobject]@{
        Root = (Get-GnosNormPath $RootPath)
        Version = $Version
        Callsign = (Get-IniCallsign $vals)
        Modified = $modified
        Configured = $true
    }
}

function Write-GnosInstallExcluded([string]$RootPath, [string]$Why) {
    # Ausgeschlossenen Ordner mit Grund zeigen (Setup-Log der GUI, Konsole,
    # Debug-Log) - nie stillschweigend ueberspringen.
    if (-not $script:GnosExcluded) { $script:GnosExcluded = @() }
    $script:GnosExcluded += "$RootPath : $Why"
    Write-SetupDebug "install excluded: $RootPath ($Why)"
    if (Get-Command Write-Log -ErrorAction SilentlyContinue) {
        Write-Log "install excluded: $RootPath ($Why)"
    }
    Write-Host "  Skipped $RootPath : $Why"
}

function Find-GnosInstall([string[]]$SearchRoots = @()) {
    # Bestehende Installationen erkennen: Aufrufordner, Eltern-/Geschwisterordner,
    # Desktop/Downloads und C:\gnos\* mit etc\gnos.ini und gnos-ng.exe oder
    # gnos_ng\__main__.py.  Seit dem Selbst-Update (0.42.0) liegen mehrere
    # Versionen nebeneinander; es zaehlt nur die aktive (gnos-ng-updates\
    # install.json).  Fehlgeschlagene/aufgehobene Versionen werden
    # ausgeschlossen und gemeldet, die aktive steht zuerst.
    $script:GnosExcluded = @()
    $own = Get-GnosNormPath $Root
    $dirs = Get-GnosSearchDirs $SearchRoots
    $rawCands = @()
    foreach ($d in $dirs) {
        if (-not $d -or -not (Test-Path $d)) { continue }
        $rawCands += $d
        foreach ($sub in @(Get-ChildItem -Path $d -Directory -ErrorAction SilentlyContinue)) {
            $rawCands += $sub.FullName
            $rawCands += (Join-Path $sub.FullName "gnos-ng")
        }
    }

    # Bevorzugt entscheidet updater/locate.py aus dem neuen Paket.
    $locate = Invoke-GnosLocate $rawCands
    if ($locate) {
        $active = @()
        $rest = @()
        foreach ($i in @($locate.installs)) {
            if (-not $i.root) { continue }
            $entry = New-GnosInstallEntry ([string]$i.root) ([string]$i.version)
            if ("$($i.reason)" -like "active*") { $active += $entry } else { $rest += $entry }
        }
        foreach ($e in @($locate.excluded)) {
            Write-GnosInstallExcluded ([string]$e.root) ([string]$e.why)
        }
        return @($active + @($rest | Sort-Object Modified -Descending))
    }

    # Rueckfall: dieselben Regeln in PowerShell.
    $activeByParent = Get-GnosActiveInstalls $rawCands
    $activeSet = @{}
    foreach ($v in $activeByParent.Values) { $activeSet[$v.ToLower()] = $v }
    $active = @()
    $rest = @()
    foreach ($cand in $rawCands) {
        $ini = Join-Path $cand "etc\gnos.ini"
        $exe = Join-Path $cand "gnos-ng.exe"
        $pyMain = Join-Path $cand "gnos_ng\__main__.py"
        if (-not (Test-Path $ini) -or (-not (Test-Path $exe) -and -not (Test-Path $pyMain))) { continue }
        $full = Get-GnosNormPath $cand
        if ($full -ieq $own) { continue }
        if (($active + $rest) | Where-Object { $_.Root -ieq $full }) { continue }
        $ver = Get-GnosVersion $full
        if (-not $ver) { continue }
        $why = Test-GnosUpdateExcluded $full
        if ($why) {
            Write-GnosInstallExcluded $full $why
            continue
        }
        $vals = Read-IniValues $ini
        $entry = [pscustomobject]@{
            Root = $full
            Version = $ver
            Callsign = (Get-IniCallsign $vals)
            Modified = (Get-Item $ini).LastWriteTime
            Configured = $true
        }
        if ($activeSet.ContainsKey($full.ToLower())) { $active += $entry } else { $rest += $entry }
    }
    return @($active + @($rest | Sort-Object Modified -Descending))
}

function Find-UnconfiguredGnosInstall([string[]]$SearchRoots = @()) {
    $own = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $dirs = Get-GnosSearchDirs $SearchRoots
    $found = @()
    foreach ($d in $dirs) {
        if (-not $d -or -not (Test-Path $d)) { continue }
        foreach ($sub in @(Get-ChildItem -Path $d -Directory -ErrorAction SilentlyContinue)) {
            foreach ($cand in @($sub.FullName, (Join-Path $sub.FullName "gnos-ng"))) {
                $ini = Join-Path $cand "etc\gnos.ini"
                $exe = Join-Path $cand "gnos-ng.exe"
                $pyMain = Join-Path $cand "gnos_ng\__main__.py"
                if ((Test-Path $ini) -or (-not (Test-Path $exe) -and -not (Test-Path $pyMain))) { continue }
                $full = [IO.Path]::GetFullPath($cand).TrimEnd('\')
                if ($full -ieq $own) { continue }
                if ($found | Where-Object { $_.Root -ieq $full }) { continue }
                $ver = Get-GnosVersion $full
                if (-not $ver) { continue }
                $found += [pscustomobject]@{ Root = $full; Version = $ver; Configured = $false }
            }
        }
    }
    return @($found)
}

function Get-GnosUnpackError([string]$Folder) {
    # Fehlbedienung "neues Paket in die bestehende Installation entpackt":
    # Das Setup laeuft aus einem Ordner, der schon zu einer Installation
    # gehoert (etc\gnos.ini, Marker des Selbst-Updates), aber nicht der
    # aktive Ordner ist.  Dann nicht als Neuinstallation weiterarbeiten.
    $own = Get-GnosNormPath $Folder
    $hasIni = Test-Path -LiteralPath (Join-Path $own "etc\gnos.ini")
    $incomplete = Test-Path -LiteralPath (Join-Path $own ".gnos-update-incomplete")
    $updateDir = Test-Path -LiteralPath (Join-Path $own ".gnos-update-dir")
    $record = Get-GnosUpdateJson $own
    $active = if ($record) { Get-GnosNormPath ([string]$record.active) } else { "" }
    $isActive = ($active -and ($active -ieq $own))
    $notActive = ($active -and -not $isActive)
    if (-not $incomplete -and -not ($notActive -and ($hasIni -or $updateDir))) {
        return ""
    }
    $reason = ""
    if ($incomplete) {
        $reason = "It was left behind by a self-update that was not confirmed (rolled back)."
    } elseif ($updateDir) {
        $reason = "It is an old program folder kept by the self-update and is not the active installation."
    } else {
        $reason = "It already contains etc\gnos.ini but is not the active installation of this station."
    }
    $activeText = if ($active -and -not $isActive) { "`r`nThe active installation is: $active`r`n" } else { "`r`n" }
    return ("This setup was started inside a folder that is not a place for a new installation:`r`n" +
            "$own`r`n" + $reason + $activeText +
            "The new package must not be unpacked over an existing installation.`r`n`r`n" +
            "Please extract the ZIP into its own, empty folder and start Setup.exe from there.")
}

function Get-GnosTargetReject([string]$ChosenPath) {
    # Ausdruecklich gewaehlter Ordner (Browse, -Target): einen
    # ausgeschlossenen Ordner ablehnen und die aktive Installation nennen.
    if (-not $ChosenPath) { return "" }
    $own = Get-GnosNormPath $Root
    foreach ($cand in @($ChosenPath, (Join-Path $ChosenPath "gnos-ng"))) {
        if (-not (Test-Path -LiteralPath $cand)) { continue }
        $full = Get-GnosNormPath $cand
        if ($full -ieq $own) { continue }
        $why = Test-GnosUpdateExcluded $full
        if (-not $why) { continue }
        $record = Get-GnosUpdateJson $full
        $active = if ($record) { Get-GnosNormPath ([string]$record.active) } else { "" }
        $activeText = if ($active -and ($active -ine $full)) { "`r`nThe active installation is: $active" } else { "" }
        return ("The selected folder is not a usable gnos-ng installation:`r`n" +
                "$full`r`n$why.$activeText")
    }
    return ""
}

function Resolve-GnosInstallDir([string]$ChosenPath) {
    if (-not $ChosenPath -or -not (Test-Path $ChosenPath)) { return $null }
    $own = Get-GnosNormPath $Root
    foreach ($cand in @($ChosenPath, (Join-Path $ChosenPath "gnos-ng"))) {
        $ini = Join-Path $cand "etc\gnos.ini"
        $exe = Join-Path $cand "gnos-ng.exe"
        $pyMain = Join-Path $cand "gnos_ng\__main__.py"
        if (-not (Test-Path $exe) -and -not (Test-Path $pyMain)) { continue }
        $full = Get-GnosNormPath $cand
        if ($full -ieq $own) { continue }
        $why = Test-GnosUpdateExcluded $full
        if ($why) {
            $record = Get-GnosUpdateJson $full
            $active = if ($record) { Get-GnosNormPath ([string]$record.active) } else { "" }
            return [pscustomobject]@{
                Root = $full
                Rejected = $true
                Reason = $why
                Active = $active
            }
        }
        $ver = Get-GnosVersion $full
        if (-not $ver) { $ver = "0.0.0" }
        if (-not (Test-Path $ini)) {
            return [pscustomobject]@{
                Root = $full
                Version = $ver
                Callsign = ""
                Modified = (Get-Item $full).LastWriteTime
                MeshOnly = $false
                Configured = $false
            }
        }
        $vals = Read-IniValues $ini
        return [pscustomobject]@{
            Root = $full
            Version = $ver
            Callsign = (Get-IniCallsign $vals)
            Modified = (Get-Item $ini).LastWriteTime
            MeshOnly = (("$($vals['mercury.transport'])".Trim().ToLower() -eq "none") -and
                        -not "$($vals['ports.active'])".Trim())
            Configured = $true
        }
    }
    return $null
}

function Add-MissingHamnetPort([string]$Text) {
    $nl = if ($Text -match "`r`n") { "`r`n" } else { "`n" }
    $hasHamnet = ($Text -match '(?im)^\[port:hamnet\]')
    if ($hasHamnet) { return $Text }
    $transport = ""
    if ($Text -match '(?im)^transport\s*=\s*(.+)$') { $transport = $matches[1].Trim().ToLower() }
    $active = ""
    if ($Text -match '(?im)^active\s*=\s*(.*)$') { $active = $matches[1].Trim() }
    $hasRadio = ($transport -ne "none") -or [bool]$active
    if (-not $hasRadio) { return $Text }
    $newActive = if ($active) {
        $parts = @($active -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($parts -notcontains "hamnet") { $parts += "hamnet" }
        $parts -join ", "
    } else {
        "hf, hamnet"
    }
    if ($Text -match '(?im)^active\s*=.*$') {
        $Text = [regex]::Replace($Text, '(?im)^active\s*=.*$', "active = $newActive", 1)
    } elseif ($Text -match '(?im)^\[ports\]\s*$') {
        $Text = [regex]::Replace($Text, '(?im)^(\[ports\]\s*)$', "`$1$nl" + "active = $newActive", 1)
    }
    if (-not $Text.EndsWith($nl)) { $Text += $nl }
    $Text += "${nl}[port:hamnet]${nl}; HAMNET: AX.25 over TCP to the central station, as if by radio${nl}modem = hamnet${nl}host = dl4qb.ikev2.hamnet.cloud${nl}kiss_port = 8093${nl}beacon_enabled = no${nl}"
    return $Text
}

function Test-GnosInstallProcess($Process, [string]$InstallRoot) {
    if ($Process.Name -notmatch '^(python(w)?|gnos-ng|mercury(-ui)?|direwolf)\.exe$') { return $false }
    $prefix = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\') + '\'
    if ($Process.ExecutablePath -and $Process.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    # Global installiertes Python/Mercury: exakte Pfadargumente, keine
    # Teilstrings (station2 darf nicht zu station gehoeren).
    foreach ($match in [regex]::Matches([string]$Process.CommandLine, '"([^"]*)"|(\S+)')) {
        $arg = if ($match.Groups[1].Success) { $match.Groups[1].Value } else { $match.Groups[2].Value }
        if ([IO.Path]::IsPathRooted($arg)) {
            try {
                if ([IO.Path]::GetFullPath($arg).StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { return $true }
            } catch { }
        }
    }
    return $false
}

function Invoke-GnosUpgrade {
    param(
        [string]$SourceRoot,
        [string]$TargetRoot,
        [switch]$StopRunning,
        [switch]$WebLan
    )
    $oldVer = Get-GnosVersion $TargetRoot
    if (-not $oldVer) { $oldVer = "0.0.0" }
    $newVer = Get-GnosVersion $SourceRoot
    if (-not $newVer) { throw "Cannot determine source version." }
    $TargetRoot = Get-GnosNormPath $TargetRoot
    $running = @(Get-CimInstance Win32_Process | Where-Object { Test-GnosInstallProcess $_ $TargetRoot })
    if ($running.Count -gt 0) {
        throw "GNOS is running in the target installation. Close it after transmission has finished, then retry the upgrade."
    }

    $stamp = (Get-Date -Format "yyyyMMdd-HHmmss") + "-" + [guid]::NewGuid().ToString("N")
    $parentDir = Split-Path $TargetRoot -Parent
    $stage = Join-Path $parentDir ".gnos-stage-$stamp"
    $backupPath = Join-Path $parentDir ".gnos-previous-$oldVer-$stamp"
    try {
        Copy-Item -LiteralPath $TargetRoot -Destination $stage -Recurse -Force -ErrorAction Stop
        $result = Update-GnosStagedFiles $SourceRoot $stage $oldVer $newVer -WebLan:$WebLan
        if (-not $result.MigrationOk) { throw "Settings migration failed: $($result.MigrationError)" }
        $python = Join-Path $stage "python\python.exe"
        if (-not (Test-Path -LiteralPath $python)) {
            $installedPython = Find-Python
            if ($installedPython) { $python = $installedPython.Exe }
        }
        if (-not (Test-Path -LiteralPath $python)) { throw "Python not found for staged validation." }
        Push-Location $stage
        try {
            $version = Invoke-Native $python @("-m", "gnos_ng", "--version")
            if ($version.Code -ne 0) { throw "The staged GNOS program failed validation." }
        } finally { Pop-Location }

        $running = @(Get-CimInstance Win32_Process | Where-Object { Test-GnosInstallProcess $_ $TargetRoot })
        if ($running.Count -gt 0) { throw "GNOS started while the upgrade was prepared." }
        [IO.Directory]::Move($TargetRoot, $backupPath)
        try {
            [IO.Directory]::Move($stage, $TargetRoot)
        } catch {
            [IO.Directory]::Move($backupPath, $TargetRoot)
            throw
        }
        $result.BackupPath = $backupPath
        $result.IniPath = Join-Path $TargetRoot "etc\gnos.ini"
        return $result
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    }
}

function Update-GnosStagedFiles([string]$SourceRoot, [string]$TargetRoot,
                                [string]$oldVer, [string]$newVer, [switch]$WebLan) {
    # Programmdateien kopieren ohne etc\, instances\, var\, Top-Level-*.ini, Datenbanken und Logs
    Get-ChildItem -Path $SourceRoot -Force | Where-Object {
        $_.Name -notin @("etc", "instances", "var", ".git", "__pycache__")
    } | ForEach-Object {
        $dst = Join-Path $TargetRoot $_.Name
        if ($_.PSIsContainer) {
            # Vorhandener Zielordner: Inhalt hineinkopieren (sonst legt
            # Copy-Item den Ordner verschachtelt an, z. B. gnos_ng\gnos_ng)
            if (Test-Path $dst) {
                Copy-Item -Path (Join-Path $_.FullName '*') -Destination $dst -Recurse -Force
            } else {
                Copy-Item -Path $_.FullName -Destination $dst -Recurse -Force
            }
        } elseif ($_.Name -notmatch '\.(db|db-wal|db-shm|log|ini)$' -and $_.Name -ne "setup-debug.log") {
            Copy-Item -Path $_.FullName -Destination $dst -Force
        }
    }

    $iniPath = Join-Path $TargetRoot "etc\gnos.ini"
    $hadWebEnabled = $false
    $hamnetNoKey = $false
    if (Test-Path $iniPath) {
        $preVals = Read-IniValues $iniPath
        $hadWebEnabled = $preVals.ContainsKey("web.enabled")
        $text = [IO.File]::ReadAllText($iniPath).TrimStart([char]0xFEFF)
        $text = Add-MissingHamnetPort $text
        [IO.File]::WriteAllText($iniPath, $text, $Utf8NoBom)
        # setup_questions: Weboberflaeche (ab 0.38.0), falls [web] enabled fehlte;
        # stand enabled = no, auf yes mit 127.0.0.1 setzen.  Sonst bleibt alles,
        # wie es ist (der Starter oeffnet den Browser auch ohne open_browser).
        if ($WebLan -or -not $hadWebEnabled) {
            Set-GnosWebSettings $iniPath "lan"
        } elseif ("$($preVals['web.enabled'])".Trim().ToLower() -in @("no", "off", "0", "false")) {
            Set-GnosWebSettings $iniPath "local"
        }
        $vals = Read-IniValues $iniPath
        if ("$($vals['port:hamnet.modem'])" -eq "hamnet" -and -not "$($vals['port:hamnet.secret'])".Trim()) {
            $hamnetNoKey = $true
        }
    }

    # Migration der neuen Version: fehlende DEFAULTS-Schluessel und
    # Versionsschritte mit dem Code der neuen Version nachziehen (nach dem
    # Kopieren; gleichwertig zum Selbst-Update).  Das Setup ist der
    # erforderliche Setup-Lauf, daher --setup.  Laeuft im Zielordner, damit
    # ``-m`` das dort kopierte gnos_ng findet.
    $migOk = $true
    $migNewKeys = 0
    $migError = ""
    if (Test-Path $iniPath) {
        $upgPy = Join-Path $TargetRoot "python\python.exe"
        if (-not (Test-Path -LiteralPath $upgPy)) {
            $py = Find-Python
            if ($py) { $upgPy = $py.Exe }
        }
        if ($upgPy -and (Test-Path -LiteralPath $upgPy)) {
            $migArgs = @("-m", "gnos_ng.updater.migrate", "apply",
                         "--config", $iniPath, "--from", $oldVer, "--to", $newVer, "--setup")
            $migRes = $null
            Push-Location $TargetRoot
            try {
                $migRes = Invoke-Native $upgPy $migArgs
            } finally {
                Pop-Location
            }
            $migOut = @($migRes.Output | ForEach-Object { "$_" })
            if ($migRes.Code -eq 0) {
                foreach ($line in $migOut) {
                    if ($line -like '{"added"*') {
                        try {
                            $mj = $line | ConvertFrom-Json
                            if ($mj.added) { $migNewKeys = @($mj.added).Count }
                        } catch { }
                        break
                    }
                }
            } else {
                $migOk = $false
                $migError = ($migOut -join " ")
            }
        } else {
            $migOk = $false
            $migError = "python not found for settings migration"
        }
    }

    return [pscustomobject]@{
        OldVersion = $oldVer
        NewVersion = $newVer
        BackupPath = ""
        IniPath = $iniPath
        HadWebEnabled = $hadWebEnabled
        HamnetNoKey = $hamnetNoKey
        MigrationOk = $migOk
        MigrationNewKeys = $migNewKeys
        MigrationError = $migError
    }
}

function Add-MissingConfigKeys([string]$Text) {
    # General name for the same back-fill (old name: Add-MissingMeshKeys).
    return Add-MissingMeshKeys $Text
}

function Use-BundledDirewolf([string]$Text) {
    # Direwolf start commands that point outside the gnos folder (e.g.
    # C:\direwolf) are moved to the bundled Direwolf; its config goes to etc\.
    $exe = Find-Direwolf
    if (-not $exe) { return $Text }
    $pattern = '(?im)^((?:direwolf_)?command[ \t]*=[ \t]*)("[^"\r\n]*direwolf\.exe"|[^"\r\n]*?direwolf\.exe)([ \t]+-c[ \t]+("[^"\r\n]*"|[^ \t\r\n]+))?'
    $evaluator = {
        param($match)
        $result = $match.Groups[1].Value + '"' + $exe + '"'
        if ($match.Groups[4].Success) {
            $conf = $match.Groups[4].Value.Trim('"')
            $local = Join-Path $CfgDir "direwolf.conf"
            if (-not $conf.StartsWith($Root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
                if (-not (Test-Path $local) -and (Test-Path $conf)) { Copy-Item $conf $local }
                if (Test-Path $local) { $conf = $local }
            }
            $result += ' -c "' + $conf + '"'
        }
        return $result
    }.GetNewClosure()
    return [regex]::Replace($Text, $pattern, [Text.RegularExpressions.MatchEvaluator]$evaluator)
}

function Import-PreviousInstall([string]$OldRoot) {
    # Konfiguration (gnos.ini, mercury.ini) und Daten (var\: Mailbox,
    # MHeard, empfangene Dateien, Logs) uebernehmen; Pfade auf diesen Ordner
    # umschreiben.  Rueckgabe: Liste der uebernommenen Dateien.
    $done = @()
    New-Item -ItemType Directory -Force -Path $CfgDir, $DataDir | Out-Null
    foreach ($name in @("gnos.ini", "mercury.ini", "direwolf.conf")) {
        $src = Join-Path $OldRoot "etc\$name"
        if (Test-Path $src) {
            $dst = Join-Path $CfgDir $name
            if (Test-Path $dst) { Copy-Item $dst "$dst.bak" -Force }
            Copy-Item $src $dst -Force
            $done += "etc\$name"
        }
    }
    $oldVar = Join-Path $OldRoot "var"
    if (Test-Path $oldVar) {
        Get-ChildItem -Path $oldVar -Force | Where-Object { $_.Name -ne ".keep" } | ForEach-Object {
            Copy-Item -Path $_.FullName -Destination $DataDir -Recurse -Force
            $done += "var\$($_.Name)"
        }
    }
    $gnosIni = Join-Path $CfgDir "gnos.ini"
    if (Test-Path $gnosIni) {
        $pat = [regex]::Escape($OldRoot.TrimEnd('\'))
        $text = [IO.File]::ReadAllText($gnosIni).TrimStart([char]0xFEFF)
        $text = [regex]::Replace($text, $pat, $Root.TrimEnd('\').Replace('$', '$$'),
                                 [Text.RegularExpressions.RegexOptions]::IgnoreCase)
        $text = Use-BundledDirewolf $text
        $text = Add-MissingMeshKeys $text
        [IO.File]::WriteAllText($gnosIni, $text, $Utf8NoBom)
        # Wie beim Upgrade und Selbst-Update die Versionsschritte der neuen
        # Version ausfuehren (z. B. backup_keep 20 -> 0).
        $oldVer = Get-GnosVersion $OldRoot
        $newVer = Get-GnosVersion $Root
        $pyExe = Join-Path $Root "python\python.exe"
        $pyArgs = @()
        if (-not (Test-Path -LiteralPath $pyExe)) {
            $foundPy = Find-Python
            if ($foundPy) { $pyExe = $foundPy.Exe; $pyArgs = @($foundPy.Args) }
        }
        if ($oldVer -and $newVer -and $pyExe -and (Test-Path -LiteralPath $pyExe)) {
            $migArgs = $pyArgs + @("-m", "gnos_ng.updater.migrate", "apply",
                "--config", $gnosIni, "--from", $oldVer, "--to", $newVer, "--setup")
            Push-Location $Root
            try {
                $mig = Invoke-Native $pyExe $migArgs
            } finally {
                Pop-Location
            }
            if ($mig.Code -ne 0) {
                throw ("settings migration failed: " + (@($mig.Output) -join " "))
            }
            $done += "settings migrated ($oldVer -> $newVer)"
        }
    }
    return $done
}
