#requires -Version 5.1
<#
    gnos-ng setup for Windows (console version)

    Checks and installs after asking:
      - Python 3.9+ (winget, otherwise python.org)
      - Textual (pip)
      - Mercury for Windows (official ZIP; full installation only)
    Detects sound cards (mercury -z) and COM ports (PnP) and writes
    mercury.ini and gnos.ini.

    Console version (diagnosis, unattended). The default is the graphical
    wizard setup-gui.ps1 via Setup.exe; this version is started with
    "Setup.exe --console" or windows\setup.cmd.

    Usage: windows\setup.cmd
    Options: -Callsign DL1ABC-1 -NodeIp 192.168.1.50 -NodeCall DL1ABC-12 -NodePort 1799
             -Bbs DB0SEP-2 -BbsHf DL4QB-2 -BbsNode DB0SEP-12 -NoBbs -Full -Yes
             -Ports hf|vhf|both|auto (default vhf)
             -DirewolfPtt "COM2 DTR" -DirewolfAudio 0
             -SkipTextual -SkipPttTest
             -Web (web interface, this PC) -WebLan (also home network) -NoWeb
             -HamnetOnly (no radio, central station over HAMNET) -Hamnet -NoHamnet
             -HamnetHost dl4qb.ikev2.hamnet.cloud (name or IP, also LAN) -HamnetPort 8093
             -HamnetKey KEY (secret key from the sysop of the central station)
#>
[CmdletBinding()]
param(
    [string]$Callsign = "",
    [string]$MercuryExe = "",
    [switch]$Yes,
    [switch]$SkipTextual,
    [switch]$SkipPttTest,
    [switch]$MeshOnly,
    [switch]$Full,
    [switch]$HamnetOnly,
    [switch]$Hamnet,
    [switch]$NoHamnet,
    [string]$HamnetHost = "dl4qb.ikev2.hamnet.cloud",
    [string]$HamnetPort = "8093",
    [string]$HamnetKey = "",
    [string]$NodeIp = "",
    [string]$NodeCall = "",
    [string]$NodePort = "",
    [string]$Bbs = "DB0SEP-2",
    [string]$BbsHf = "DL4QB-2",
    [string]$BbsNode = "DB0SEP-12",
    [switch]$NoBbs,
    [ValidateSet("ask", "hf", "vhf", "both", "auto")]
    [string]$Ports = "ask",
    [string]$Ax25Baud = "ask",
    [string]$DirewolfPtt = "",
    [string]$DirewolfAudio = "",
    [int]$HamlibModel = 0,
    [int]$HamlibBaud = 0,
    [switch]$Web,
    [switch]$WebLan,
    [switch]$NoWeb,
    [switch]$Upgrade,
    [string]$Target = "",
    [switch]$Fresh
)

$ErrorActionPreference = "Stop"
trap {
    if ($script:StartedMercury -and -not $script:StartedMercury.HasExited) {
        Stop-Process -Id $script:StartedMercury.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host ""
    Write-Host "ERROR: $_" -ForegroundColor Red
    exit 1
}
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = Split-Path -Parent $PSScriptRoot
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$script:StartedMercury = $null
$CfgDir = Join-Path $Root "etc"
$DataDir = Join-Path $Root "var"
$MercuryDir = Join-Path $Root "mercury"

. (Join-Path $PSScriptRoot "setup-common.ps1")


Say "gnos-ng setup for Windows"
$tempText = Get-TempInstallText $Root
if ($tempText) { throw $tempText }
$unpackText = Get-GnosUnpackError $Root
if ($unpackText) { throw $unpackText }
Write-Host "Project: $Root"

if (-not (Test-Path (Join-Path $Root "gnos_ng\__main__.py"))) {
    throw "gnos_ng not found. Please run setup.cmd in the windows folder of the project."
}
if (-not [Environment]::Is64BitOperatingSystem) {
    throw "gnos-ng needs a 64-bit Windows."
}

# ---------------------------------------------------------------- Upgrade
if (-not $Fresh) {
    $upgradeCand = $null
    $newVer = Get-GnosVersion $Root
    if ($Target) {
        if (-not (Test-Path $Target)) { throw "Upgrade target directory not found: $Target" }
        $targetReject = Get-GnosTargetReject $Target
        if ($targetReject) { throw $targetReject }
        $oldVer = Get-GnosVersion $Target
        if (-not $oldVer) { $oldVer = "0.0.0" }
        $upgradeCand = [pscustomobject]@{ Root = ([IO.Path]::GetFullPath($Target).TrimEnd('\')); Version = $oldVer }
    } else {
        $allCands = @(Find-GnosInstall)
        foreach ($c in $allCands) {
            if ((Compare-GnosVersion $c.Version $newVer) -le 0) {
                $upgradeCand = $c
                break
            }
        }
    }
    if ($upgradeCand -and ((Compare-GnosVersion $upgradeCand.Version $newVer) -le 0)) {
        $doUpgrade = $Yes
        if (-not $Yes) {
            $doUpgrade = Ask "Found gnos-ng $($upgradeCand.Version) in $($upgradeCand.Root). Upgrade to $newVer?"
        }
        if ($doUpgrade) {
            $running = @(Get-Process -Name "gnos-ng", "python" -ErrorAction SilentlyContinue | Where-Object {
                try { $_.Path -and $_.Path.StartsWith($upgradeCand.Root, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
            })
            $stopProc = $false
            if ($running.Count -gt 0) {
                Warn "gnos-ng is currently running in $($upgradeCand.Root)."
                $stopProc = if ($Yes) { $true } else { Ask "Stop running gnos-ng process for the upgrade?" }
            }
            $res = Invoke-GnosUpgrade -SourceRoot $Root -TargetRoot $upgradeCand.Root -StopRunning:$stopProc -WebLan:$WebLan
            $upgWeb = Get-WebSettings $res.IniPath
            $upgPy = Join-Path $upgradeCand.Root "python\python.exe"
            if (-not (Test-Path -LiteralPath $upgPy)) { $upgPy = $script:PyFull }
            if ($upgWeb.Mode -ne "off" -and $upgWeb.Https) {
                $null = Install-GnosWebCert $upgPy (Split-Path $res.IniPath -Parent)
            }
            Say "Upgrade complete ($($res.OldVersion) -> $($res.NewVersion))"
            Write-Host "  Backup: $($res.BackupPath)"
            Write-Host "  Config: $($res.IniPath)"
            if ($res.MigrationOk) {
                Write-Host "  Settings: $($res.MigrationNewKeys) new keys added"
            } else {
                Warn "Settings migration failed (backup: $($res.BackupPath)): $($res.MigrationError)"
            }
            # ab 0.42.0: Freigaben portbasiert (gelten nach Selbst-Updates in neue Ordner)
            if (Convert-GnosFirewallToPortRules $upgradeCand.Root) {
                Write-Host "  Firewall: MeshCom/web rules are port based (valid after self-updates)"
            } else {
                Warn "Firewall rules not changed (administrator rights declined)."
            }
            if ($res.HamnetNoKey) {
                Write-Host "  HAMNET: no key set (optional - only needed if the server requires one)"
            }
            # UKW/UHF: Geraet auf FM-D mit breitestem Filter stellen (nie fatal).
            $fmPy = $upgPy
            if (-not $fmPy) { $fmPy = (Find-Python).Exe }
            if ($fmPy) { Set-GnosRadioPacketFm -PythonExe $fmPy -IniPath $res.IniPath }
            exit 0
        }
    } elseif ($Upgrade) {
        throw "No existing gnos-ng installation found to upgrade."
    }
}

$script:IsVm = $false
try {
    $cs = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue
    if ($cs -and ($cs.Manufacturer -match 'innotek|VirtualBox' -or $cs.Model -match 'VirtualBox')) {
        $script:IsVm = $true
    }
} catch { }
if ($script:IsVm) {
    Write-Host "  VirtualBox VM detected."
}

Say "Checking the internet connection"
try {
    Invoke-WebRequest -Uri "https://www.python.org/" -UseBasicParsing -TimeoutSec 20 | Out-Null
} catch {
    throw "No internet connection to python.org. Please check network/proxy."
}

# ---------------------------------------------------------------- Python
Say "Checking Python"
Refresh-Path
$py = Find-Python
if (-not $py) {
    Warn "Python 3.9 or newer was not found."
    if (Ask "Install Python 3.12 from python.org now (for this user)?") {
        try {
            $py = Install-Python
        } catch {
            Warn "Direct Python installation failed: $_"
        }
    }
}
if (-not $py) {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget -and (Ask "Install Python 3.12 via winget instead?")) {
        $wingetResult = Invoke-Native "winget" @(
            "install", "-e", "--id", "Python.Python.3.12",
            "--accept-package-agreements", "--accept-source-agreements"
        )
        if ($wingetResult.Code -ne 0) {
            Warn "winget reported an error (code $($wingetResult.Code))."
        }
        Refresh-Path
        $py = Find-Python
    }
}
if (-not $py) {
    throw "Python is missing. Please install it from https://www.python.org/downloads/windows/ and choose 'Add Python to PATH'."
}
$pyArgList = @($py.Args)
$script:PyFull = (& $py.Exe @pyArgList -c "import sys; print(sys.executable)" 2>$null | Select-Object -Last 1).Trim()
if (-not $script:PyFull) { $script:PyFull = $py.Exe }
$env:Path = "$(Split-Path $script:PyFull -Parent);$env:Path"
Write-Host "  Python $($py.Version): $script:PyFull"

# ---------------------------------------------------------------- Textual
Say "Checking Textual"
$textualProbe = Invoke-Native $script:PyFull @("-c", "import textual")
if ($textualProbe.Code -ne 0) {
    if ($SkipTextual) {
        Write-Host "  Textual not installed (optional, only for --terminal)."
    } else {
        Write-Host "  Textual is not installed (optional, only needed for --terminal)."
        if (-not $Yes -and (Ask "Install Textual via pip now?")) {
            $ensure = Invoke-Native $script:PyFull @("-m", "ensurepip", "--upgrade")
            if ($ensure.Code -ne 0) {
                Warn "ensurepip returned code $($ensure.Code); trying pip anyway."
            }
            $pipResult = Invoke-Native $script:PyFull @("-m", "pip", "install", "--user", "--upgrade", "pip", "textual")
            if ($pipResult.Code -ne 0) {
                Warn "Installation with --user failed, trying system-wide."
                $pipResult = Invoke-Native $script:PyFull @("-m", "pip", "install", "--upgrade", "pip", "textual")
            }
            $textualProbe = Invoke-Native $script:PyFull @("-c", "import textual")
        }
    }
}
if ($textualProbe.Code -eq 0) {
    $textualVersionProbe = Invoke-Native $script:PyFull @("-c", "import textual; print(textual.__version__)")
    $textualVersion = ($textualVersionProbe.Output | Select-Object -Last 1).ToString().Trim()
    Write-Host "  Textual $textualVersion"
}

# ---------------------------------------------------------------- callsign
Say "Callsign"
if (-not $Callsign -and $Yes) {
    throw "Please give -Callsign when using -Yes."
}
if ($Yes) {
    $Callsign = $Callsign.Trim().ToUpper()
    if (-not (Test-Callsign $Callsign 6)) {
        throw "Invalid callsign: $Callsign (must contain letters and a digit, e.g. DL1ABC-1)."
    }
    if (-not (Test-StationCallsign $Callsign)) {
        throw "Enter a station callsign with SSID 0-15; SSID 7 is reserved for mail: $Callsign"
    }
} else {
    do {
        if (-not $Callsign) {
            $Callsign = Read-Host "Your callsign with SSID (e.g. DL1ABC-1)"
        }
        $Callsign = $Callsign.Trim().ToUpper()
        if (-not (Test-Callsign $Callsign 6)) {
            Warn "Invalid callsign: $Callsign (must contain letters and a digit, e.g. DL1ABC-1)."
            $Callsign = ""
        } elseif (-not (Test-StationCallsign $Callsign)) {
            Warn "Enter a station callsign with SSID 0-15; SSID 7 is reserved for mail."
            $Callsign = ""
        }
    } while (-not $Callsign)
}
$base = ($Callsign -split "-")[0]
$ssid = "0"
if ($Callsign -match "-([0-9]{1,2})$") { $ssid = $matches[1] }
Write-Host "  $Callsign"

# ---------------------------------------------------------------- installation type
# Unbeaufsichtigt ohne -Full: nur MeshCom.  Die Ansicht ist immer die volle.
if ($HamnetOnly) {
    $MeshOnly = $true; $Hamnet = $true
} elseif ($Full) {
    $MeshOnly = $false
} elseif (-not $MeshOnly) {
    $MeshOnly = $true
    if (-not $Yes) {
        if (Ask-No "Hamnet only: no radio interface, central station over HAMNET (TCP/IP)?") {
            $HamnetOnly = $true; $Hamnet = $true
        } else {
            $MeshOnly = [bool](Ask-No "MeshCom only, without radio and Mercury? (No = full installation)")
        }
    }
}

# ---------------------------------------------------------------- own MeshCom node
Say "Your MeshCom node"
if (-not $NodePort) {
    $existingMeshCfg = Join-Path $CfgDir "gnos.ini"
    if (Test-Path $existingMeshCfg) {
        $oldMeshVals = Read-IniValues $existingMeshCfg
        if ($oldMeshVals["meshcom.port"]) { $NodePort = $oldMeshVals["meshcom.port"].Trim() }
    }
    if (-not $NodePort) { $NodePort = "1799" }
}
Write-Host "  The node's EXTUDP must point to this computer (a node delivers to one IP only)."
if (-not $Yes) {
    $answer = Read-Host "IP of YOUR MeshCom node [$NodeIp]"
    if ($answer) { $NodeIp = $answer.Trim() }
    $NodeCall = Read-ValidCallsign "Callsign of YOUR MeshCom node (e.g. DF4QB-1)" $NodeCall 7 $true
    if ($MeshOnly -or $NodeIp) {
        while ($true) {
            $pAnswer = Read-Host "UDP receive port for MeshCom node (default 1799; TX stays 1799) [$NodePort]"
            $candPort = if ($pAnswer) { $pAnswer.Trim() } else { $NodePort }
            $pInt = 0
            if ([int]::TryParse($candPort, [ref]$pInt) -and $pInt -ge 1 -and $pInt -le 65535) {
                $NodePort = "$pInt"
                break
            }
            Warn "Invalid UDP port '$candPort' (1..65535)."
        }
    }
}
$pCheck = 0
if (-not [int]::TryParse($NodePort.Trim(), [ref]$pCheck) -or $pCheck -lt 1 -or $pCheck -gt 65535) {
    throw "Invalid MeshCom UDP port: $NodePort"
}
$NodePort = "$pCheck"
$NodeCall = $NodeCall.Trim().ToUpper()
if ($NodeCall -and -not (Test-Callsign $NodeCall 7)) {
    throw "Invalid MeshCom node callsign: $NodeCall"
}
$meshOn = [bool](($MeshOnly -and -not $HamnetOnly) -or $NodeIp)

# ---------------------------------------------------------------- HAMNET
# Port "hamnet": AX.25 over KISS/TCP to the central station (name or IP,
# HAMNET or LAN), as if by radio.
if ($HamnetOnly) {
    $Hamnet = $true
} elseif ($NoHamnet) {
    $Hamnet = $false
} elseif (-not $MeshOnly) {
    $Hamnet = $true
}
if ($Hamnet) {
    Say "HAMNET: central station"
    if (-not $HamnetKey) {
        $existingCfg = Join-Path $CfgDir "gnos.ini"
        if (Test-Path $existingCfg) {
            $oldVals = Read-IniValues $existingCfg
            if ($oldVals["port:hamnet.secret"]) { $HamnetKey = $oldVals["port:hamnet.secret"] }
        }
    }
    if ($HamnetOnly -and -not $Yes) {
        $answer = Read-Host "Address of the central station (name or IP) [$HamnetHost]"
        if ($answer) { $HamnetHost = $answer.Trim() }
        $answer = Read-Host "TCP port [$HamnetPort]"
        if ($answer) { $HamnetPort = $answer.Trim() }
        $secKey = Read-Host "HAMNET key (optional - only if the server requires one; empty = none)" -AsSecureString
        $keyPlain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secKey))
        if ($keyPlain) { $HamnetKey = $keyPlain }
    }
    if ($HamnetPort -notmatch '^[0-9]+$') { throw "Invalid HAMNET port: $HamnetPort" }
    $hamnetPy = Join-Path (Split-Path $PSScriptRoot -Parent) "python\python.exe"
    if (-not (Test-Path $hamnetPy)) { $hamnetPy = "python" }
    Push-Location (Split-Path $PSScriptRoot -Parent)
    if ($HamnetKey) {
        $env:GNOS_HAMNET_SECRET = $HamnetKey
    } else {
        Remove-Item Env:GNOS_HAMNET_SECRET -ErrorAction SilentlyContinue
    }
    try {
        $checkArgs = @("-m", "gnos_ng.hamnet", "check", $HamnetHost, $HamnetPort)
        if ($Callsign) { $checkArgs += @("--call", $Callsign.Trim().ToUpper()) }
        $out = & $hamnetPy @checkArgs 2>&1
        $hamnetOk = ($LASTEXITCODE -eq 0)
    } catch { $out = @("ERR $_"); $hamnetOk = $false }
    Remove-Item Env:GNOS_HAMNET_SECRET -ErrorAction SilentlyContinue
    Pop-Location
    foreach ($l in @($out)) { Write-Host "  $l" }
    if (-not $hamnetOk) {
        Warn "The central station does not answer yet. Check the HAMNET VPN (or LAN address), the callsign/allow list, and a key only if the server requires one; gnos keeps trying."
    }
}
if ($meshOn -and -not $NodeIp) { Warn "No node IP given; set [meshcom] node_ip later." }
if ($meshOn -and -not $NodeCall) { Warn "No node callsign given; gnos learns it from the node." }

# ---------------------------------------------------------------- BBS (mail server)
# Feste Vorgabe im Setup (keine interaktive Abfrage); vorhandene Werte aus
# einer alten gnos.ini bleiben unveraendert erhalten.
Say "BBS (mail server)"
$bbsGateway = ""
$hasOldGateway = $false
$existingBbsCfg = Join-Path $CfgDir "gnos.ini"
if (Test-Path $existingBbsCfg) {
    $oldBbs = Read-IniValues $existingBbsCfg
    if (-not $PSBoundParameters.ContainsKey("Bbs") -and $oldBbs.ContainsKey("smtp.mailforwarder")) {
        $Bbs = $oldBbs["smtp.mailforwarder"]
    }
    if (-not $PSBoundParameters.ContainsKey("BbsHf") -and $oldBbs.ContainsKey("smtp.mailforwarder_hf")) {
        $BbsHf = $oldBbs["smtp.mailforwarder_hf"]
    }
    if (-not $PSBoundParameters.ContainsKey("BbsNode") -and $oldBbs.ContainsKey("smtp.mailforwarder_node")) {
        $BbsNode = $oldBbs["smtp.mailforwarder_node"]
    }
    if ($oldBbs.ContainsKey("smtp.gateway")) {
        $bbsGateway = $oldBbs["smtp.gateway"].Trim().ToUpper()
        $hasOldGateway = $true
    }
}
$forwarder = ""
$forwarderHf = ""
$forwarderNode = ""
if (-not $NoBbs) {
    $forwarder = $Bbs.Trim().ToUpper()
    $forwarderHf = $BbsHf.Trim().ToUpper()
    $forwarderNode = $BbsNode.Trim().ToUpper()
    if ($forwarder -and -not (Test-Callsign $forwarder 7)) { throw "Invalid BBS callsign: $forwarder" }
    if ($forwarderHf -and -not (Test-Callsign $forwarderHf 6)) { throw "Invalid BBS HF callsign: $forwarderHf" }
    if ($forwarderNode -and -not (Test-Callsign $forwarderNode 7)) { throw "Invalid BBS node callsign: $forwarderNode" }
}
if (-not $hasOldGateway) {
    $bbsGateway = if ($forwarder) { $forwarder } else { "DB0SEP-2" }
}
if ($forwarder) { Write-Host "  Mail via $forwarder (HF $forwarderHf, node $forwarderNode) (fixed; change in gnos.ini)" } else { Write-Host "  off (own delivery) (fixed; change in gnos.ini)" }

# ---------------------------------------------------------------- radio ports
$portsValue = "hf"
$cm108Devices = @()
if (-not $MeshOnly) {
    $cm108Devices = @(Get-DigirigDevices (Find-Cm108Devices $script:PyFull))
    if ($cm108Devices.Count -gt 0) {
        Write-Host "  Digirig Lite found: $($cm108Devices[0].Name)"
        Write-SetupDebug "console setup: CM108 found ($($cm108Devices[0].Name)), HID='$($cm108Devices[0].Hid)', GPIO=$($cm108Devices[0].Gpio), card='$($cm108Devices[0].Card)'"
    }
    if ($Ports -eq "ask") {
        if ($cm108Devices.Count -gt 0) {
            $portsValue = "vhf"
            Write-Host "  Digirig Lite (no CAT): using VHF/UHF only (Direwolf)."
        } elseif ($Yes) {
            $portsValue = "vhf"
        } else {
            $portsValue = Select-PortMode "vhf"
        }
    } else {
        $portsValue = $Ports
    }
    Write-Host "  Radio ports: $portsValue"
}
# AX.25 speed (1200/2400 Bd, always FX.25), same as setup.sh --ax25-baud
if ($Ax25Baud -eq "ask") {
    if ($Yes -or $MeshOnly -or $portsValue -eq "hf") { $Ax25Baud = "2400" } else { $Ax25Baud = Select-Ax25Baud }
}
if ($Ax25Baud -notin @("1200", "2400")) { throw "-Ax25Baud must be 1200 or 2400." }
$direwolfConf = Join-Path $CfgDir "direwolf.conf"
$direwolfCommand = ""
$mercuryCommand = ""
if (-not $MeshOnly -and $portsValue -ne "hf") {
    Say "Direwolf (AX.25 modem)"
    $DirewolfExe = Find-Direwolf
    if (-not $DirewolfExe -and (Ask "Download Direwolf and extract it into the gnos folder?")) {
        $DirewolfExe = Get-DirewolfZip
    }
    if (-not $DirewolfExe) {
        throw "Direwolf is missing in the gnos folder ($Root\direwolf)."
    }
    Write-Host "  $DirewolfExe"
    # PTT: CM108 (Digirig Lite) hat Vorrang; sonst ueber CAT-Port (CI-V) ermitteln
    $comNames = @(Get-SerialPortNames)
    $dwCiv = $null
    if ($cm108Devices.Count -gt 0) {
        if (-not $DirewolfPtt) {
            $DirewolfPtt = "CM108 $($cm108Devices[0].Gpio) $($cm108Devices[0].Hid)"
        }
        Write-Host "  CM108 PTT: $DirewolfPtt"
        if (-not $Yes) {
            if (Ask "Test the CM108 PTT now? This keys the transmitter for about 1 second") {
                Send-Cm108Ptt $cm108Devices[0].Hid $cm108Devices[0].Gpio 1000
                if (Ask "Did the radio transmit?") {
                    Write-Host "  CM108 PTT confirmed."
                } else {
                    Warn "The radio did not transmit; check the Digirig Lite cable and HID device."
                }
            }
            $answer = Read-Host "Direwolf PTT (COMx RTS, COMx DTR, or CM108 <gpio> <hid>) [$DirewolfPtt]"
            if ($answer) { $DirewolfPtt = Format-DirewolfPtt $answer }
        }
    } else {
        $dwCiv = Find-CivRadio
        if ($dwCiv) { Write-Host "  $($dwCiv.Model.Name) answers on $($dwCiv.Port) (CAT)" }
        elseif (Get-CivBusyText) { Warn (Get-CivBusyText) }
        else { Write-Host "  No Icom or Yaesu answered - no problem: enter the COM port and line for the PTT below." }
        $dwMenu = Get-RadioPttSettings $dwCiv
        $problem = Get-RadioPttText $dwMenu
        if ($problem) { Warn $problem }
        if (-not $DirewolfPtt -and $portsValue -ne "both") {
            $DirewolfPtt = Get-PttFromSettings $dwMenu $dwCiv $comNames
        }
        if (-not $DirewolfPtt -and $portsValue -ne "both") {
            $DirewolfPtt = Get-DirewolfPttSuggestion $dwCiv $comNames
        }
        if ($dwCiv -and $dwMenu) {
            $mismatch = Get-RadioPttMismatch $dwMenu $dwCiv $DirewolfPtt $comNames
            if ($mismatch) { Warn $mismatch }
            if ($problem -or $mismatch) {
                if ($dwCiv -and $dwMenu -and (Ask "Set USB SEND and DATA MOD on the radio via CI-V now?")) {
                    $fix = Set-RadioPttSettings $dwCiv $dwMenu $DirewolfPtt $comNames
                    if ($fix -and $fix.Ok) {
                        Write-Host "  Radio menu set: $($fix.Message)"
                        $dwMenu = Get-RadioPttSettings $dwCiv
                        $DirewolfPtt = Get-PttFromSettings $dwMenu $dwCiv $comNames
                    } else { Warn "Could not set the radio menu; please set it manually." }
                }
            }
        }
        if (-not $SkipPttTest -and $dwCiv -and $dwCiv.Vendor -ne "yaesu" -and $portsValue -ne "both") {
            if ($Yes -or (Ask "Test the PTT line now? This keys the transmitter for a moment")) {
                $found = Find-DirewolfPtt $dwCiv $comNames
                if ($found) {
                    Write-Host "  The radio transmits with $found."
                    $DirewolfPtt = $found
                } else {
                    Warn "The radio did not transmit; check 'USB SEND' (DTR or RTS) in the radio menu."
                    if ($Yes) { throw "PTT test failed. Setup aborted." }
                }
            }
        }
        if (-not $Yes) {
            Write-Host "  COM ports: $($comNames -join ', ')"
            $answer = Read-Host "Direwolf PTT (COMx RTS, COMx DTR, or CM108 <gpio> <hid>) [$DirewolfPtt]"
            if ($answer) { $DirewolfPtt = Format-DirewolfPtt $answer }
        }
    }
    if (-not $Yes) {
        $wave = Get-WaveDevices
        for ($i = 0; $i -lt $wave.Inputs.Count; $i++) { Write-Host "  input  $i : $($wave.Inputs[$i])" }
        for ($i = 0; $i -lt $wave.Outputs.Count; $i++) { Write-Host "  output $i : $($wave.Outputs[$i])" }
        if ($cm108Devices.Count -gt 0) {
            $cmAudio = Get-Cm108AudioIndices $cm108Devices[0] $wave.Inputs $wave.Outputs
            $in = [Math]::Max(0, $cmAudio.Input)
            $out = [Math]::Max(0, $cmAudio.Output)
            Write-SetupDebug "console CM108 audio indices: in=$in out=$out (card='$($cm108Devices[0].Card)')"
        } else {
            $in = [Math]::Max(0, (Find-RadioAudio $wave.Inputs))
            $out = [Math]::Max(0, (Find-RadioAudio $wave.Outputs))
        }
        $default = if ($DirewolfAudio) { $DirewolfAudio } else { "$in $out" }
        $answer = Read-Host "Sound card numbers for Direwolf: input output [$default]"
        $DirewolfAudio = if ($answer -match '^\s*[0-9]+(\s+[0-9]+)?\s*$') { $answer.Trim() } else { $default }
    }
    if (-not (Test-DirewolfPtt $DirewolfPtt)) {
        throw "Direwolf PTT must be 'COMx RTS', 'COMx DTR', or 'CM108 <gpio> <hid>'."
    }
    $DirewolfPtt = Format-DirewolfPtt $DirewolfPtt
    if (-not $DirewolfAudio) {
        $wave = Get-WaveDevices
        if ($cm108Devices.Count -gt 0) {
            $cmAudio = Get-Cm108AudioIndices $cm108Devices[0] $wave.Inputs $wave.Outputs
            $DirewolfAudio = "$([Math]::Max(0, $cmAudio.Input)) $([Math]::Max(0, $cmAudio.Output))"
        } else {
            $DirewolfAudio = "$([Math]::Max(0, (Find-RadioAudio $wave.Inputs))) $([Math]::Max(0, (Find-RadioAudio $wave.Outputs)))"
        }
    }
    Write-SetupSnapshot
    Write-SetupDebug "console setup: PTT $DirewolfPtt, ADEVICE $DirewolfAudio, CI-V $(Get-CivSetting $dwCiv)"
    Write-DirewolfConf $direwolfConf $Callsign "$DirewolfAudio" $DirewolfPtt $script:IsVm $Ax25Baud
    $direwolfCommand = "`"$DirewolfExe`" -c `"$direwolfConf`" -t 0"
    Write-Host "  Direwolf config: $direwolfConf (ADEVICE $DirewolfAudio, PTT $DirewolfPtt)"
}

$mercury = ""
$mercuryIni = ""
if ($MeshOnly) {
    Say "MeshCom only: no radio, Mercury or PTT test"
} else {
    if ($portsValue -eq "vhf") {
        Say "VHF/UHF only: no Mercury, no Mercury PTT test"
    } else {
    # ---------------------------------------------------------------- Mercury
    Say "Mercury for Windows"
    $mercury = Find-MercuryInstalled $MercuryExe
    if ($mercury) {
        Write-Host "  Found: $mercury"
        $portablePrefix = [IO.Path]::GetFullPath($MercuryDir).TrimEnd('\') + '\'
        $mercuryFull = [IO.Path]::GetFullPath($mercury)
        if (-not $mercuryFull.StartsWith($portablePrefix, [StringComparison]::OrdinalIgnoreCase)) {
            if (Ask "Copy Mercury into the project folder `"$MercuryDir`"?") {
                $sourceDir = Split-Path $mercury -Parent
                $leaf = Split-Path $sourceDir -Leaf
                New-Item -ItemType Directory -Force -Path $MercuryDir | Out-Null
                Copy-Item -Path $sourceDir -Destination (Join-Path $MercuryDir $leaf) -Recurse -Force
                $copied = Get-ChildItem -Path $MercuryDir -Recurse -Filter "mercury.exe" |
                    Select-Object -First 1
                if ($copied) {
                    $mercury = $copied.FullName
                    Write-Host "  Copied: $mercury"
                }
            }
        }
        if (-not (Ask "Use the existing Mercury?")) {
            $mercury = ""
        }
    }
    if (-not $mercury) {
        if (Ask "Download the official Mercury ZIP and extract it to `"$MercuryDir`"?") {
            try {
                $mercury = Get-MercuryZip
                Write-Host "  Installed: $mercury"
            } catch {
                Warn "ZIP installation failed: $_"
            }
        }
    }
    if (-not $mercury) {
        $answer = Read-Host "Path to mercury.exe (or leave empty)"
        if ($answer -and (Test-Path $answer)) { $mercury = $answer }
    }
    if (-not $mercury) {
        throw "Without mercury.exe the setup cannot detect the devices."
    }

    # ---------------------------------------------------------------- Funkgeraet
    Say "Detecting the radio"
    $radioDevices = @(Get-RadioPnpDevices)
    if ($radioDevices.Count -gt 0) {
        foreach ($dev in $radioDevices) {
            Write-Host "  $($dev.FriendlyName)"
        }
    } else {
        Warn "No USB radio detected via PnP (IC-7100/CP210x/USB Audio)."
    }

    # ---------------------------------------------------------------- Modell
    Say "Choosing the radio"
    $models = Get-RadioModels
    $selectedModel = $null
    if ($HamlibModel -gt 0) {
        $selectedModel = Get-ModelByHamlib $HamlibModel
        if (-not $selectedModel) {
            $baud = if ($HamlibBaud -gt 0) { $HamlibBaud } else { 19200 }
            $selectedModel = [pscustomobject]@{
                Name = "Hamlib $HamlibModel"; Hamlib = $HamlibModel; Baud = $baud; Match = ""
            }
        }
        Write-Host "  Given: $($selectedModel.Name) (Hamlib $($selectedModel.Hamlib))"
    } else {
        $detected = @(Find-DetectedModels $radioDevices @(Get-IcomModels))
        if ($detected.Count -eq 0) {
            $civ = Find-CivRadio
            if ($civ) {
                Write-Host "  $($civ.Model.Name) answers on $($civ.Port) (CAT)"
                if ($civ.Model.Hamlib -gt 0) { $detected = @($civ.Model) }
            } elseif (Get-CivBusyText) {
                Warn (Get-CivBusyText)
            }
        }
        if ($detected.Count -eq 1) {
            $selectedModel = $detected[0]
            if (-not $Yes -and -not (Ask "Detected: $($selectedModel.Name) - use it?")) {
                $selectedModel = Select-RadioModelInteractive $models
            }
        } elseif ($detected.Count -gt 1) {
            Write-Host "  Several models detected:"
            foreach ($m in $detected) { Write-Host "    $($m.Name)" }
            if ($Yes) {
                throw "Several radios detected; please give -HamlibModel."
            }
            $selectedModel = Select-RadioModelInteractive $detected
        } else {
            if ($Yes) {
                throw "No radio detected; please give -HamlibModel (e.g. 3070 for IC-7100)."
            }
            Write-Host "  No Icom or Yaesu radio answered - no problem: please choose it from the list."
            $selectedModel = Select-RadioModelInteractive $models
        }
        Write-Host "  Model: $($selectedModel.Name) (Hamlib $($selectedModel.Hamlib))"
    }
    $pttModel = "$($selectedModel.Hamlib)"
    $pttSpeed = "$($selectedModel.Baud)"
    if ($HamlibBaud -gt 0) { $pttSpeed = "$HamlibBaud" }

    # ---------------------------------------------------------------- Audio
    Say "Detecting sound cards (mercury -z)"
    $parsed = Parse-MercuryDevices $mercury
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    [IO.File]::WriteAllLines((Join-Path $DataDir "mercury-devices.txt"), $parsed.Raw, $Utf8NoBom)
    $audio = $parsed.Devices
    if ($audio.playback.Count -eq 0 -or $audio.capture.Count -eq 0) {
        Write-Host "  Raw output of mercury -z:"
        $parsed.Raw | ForEach-Object { Write-Host "    $_" }
        throw "No sound cards detected. Please connect the radio and check the drivers."
    }
    $usbPattern = 'IC-7100|IC-7300|IC-7610|IC-705|IC-9700|USB Audio|CODEC|SignaLink|USB.*Audio'
    $usbCapture = @($audio.capture | Where-Object { $_.Name -match $usbPattern })
    $usbPlayback = @($audio.playback | Where-Object { $_.Name -match $usbPattern })
    if ($usbCapture.Count -eq 0 -or $usbPlayback.Count -eq 0) {
        if ($script:IsVm) {
            Warn "VM: no USB sound card visible; using the virtual HD audio card."
            Write-Host "  The host input must be routed to 'USB Audio CODEC'."
            Write-Host "  The host output must be routed to the radio as well."
            if (-not (Ask "Is the host audio routed to the radio?")) {
                throw "Please route the host audio to the USB codec first."
            }
            $captureList = @($audio.capture)
            $playbackList = @($audio.playback)
        } else {
            Warn "No USB audio codec found. Only internal devices are offered:"
            $audio.capture | ForEach-Object { Write-Host "    Capture:  $($_.Name)" }
            $audio.playback | ForEach-Object { Write-Host "    Playback: $($_.Name)" }
            if (-not (Ask-No "Use internal audio devices anyway?")) {
                throw "Connect the radio via USB (USB audio codec) and run the setup again."
            }
            $captureList = @($audio.capture)
            $playbackList = @($audio.playback)
        }
    } else {
        $captureList = if ($usbCapture.Count -gt 0) { $usbCapture } else { @($audio.capture) }
        $playbackList = if ($usbPlayback.Count -gt 0) { $usbPlayback } else { @($audio.playback) }
    }
    $capture = Select-AudioDevice $captureList "Capture" $usbPattern
    $playback = Select-AudioDevice $playbackList "Playback" $usbPattern
    if (-not $capture -or -not $playback) {
        throw "No audio device selected."
    }

    # ---------------------------------------------------------------- PTT-Methode
    Say "PTT method"
    $pttMethod = "hamlib"
    if (-not $Yes) {
        $answer = Read-Host "PTT method: [h] Hamlib/CAT or [s] serial RTS/DTR [h]"
        if ($answer -match '^s') { $pttMethod = "serial" }
    }
    if ($pttMethod -eq "hamlib") {
        Write-Host "  Hamlib/CAT, model $pttModel, $pttSpeed baud"
    } else {
        Write-Host "  Serial RTS/DTR"
    }

    # ---------------------------------------------------------------- COM/PTT
    Say "Detecting serial ports"
    $comChoices = @(Get-ComChoices)
    if ($comChoices.Count -eq 0) {
        throw "No COM port found. PTT is not possible without a serial port."
    }
    $comLabel = if ($pttMethod -eq "hamlib") { "CAT/CI-V COM port" } else { "PTT COM port" }
    $usbCom = @($comChoices | Where-Object { $_.Usb })
    if ($usbCom.Count -eq 0) {
        if ($script:IsVm) {
            Warn "VM: no USB COM visible; COM1 is the passed-through port."
            $pttPort = $comChoices[0].Port
        } else {
            Warn "No USB serial port found. Available:"
            foreach ($choice in $comChoices) {
                Write-Host "    $($choice.Port)  $($choice.Name)"
            }
            if (-not (Ask-No "Use an internal COM port anyway?")) {
                throw "Connect the radio via USB; the COM port is missing."
            }
            $pttPort = Select-ComPort $comChoices $comLabel "IC-|CP210|USB Serial|Silicon|Prolific|FTDI"
        }
    } else {
        $pttPort = Select-ComPort $usbCom $comLabel "IC-|CP210|USB Serial|Silicon|Prolific|FTDI"
    }
    if (-not $pttPort) {
        throw "No COM port selected."
    }
    $selectedCom = $comChoices | Where-Object { $_.Port -eq $pttPort } | Select-Object -First 1
    if ($selectedCom -and -not $selectedCom.Usb) {
        Warn "The selected port is not a USB port: $($selectedCom.Name)"
    }
    $pttLine = "rts"
    if ($pttMethod -eq "hamlib") {
        if (-not $Yes) {
            $answer = Read-Host "Hamlib baud rate [$pttSpeed]"
            if ($answer -match '^[0-9]+$') { $pttSpeed = $answer }
        }
    } else {
        if (-not $Yes) {
            $answer = Read-Host "PTT line (rts/dtr) [rts]  (IC-7100: USB Send = USB(B) RTS -> rts)"
            if ($answer -match '^(rts|dtr)$') { $pttLine = $answer }
        }
    }

    # ---------------------------------------------------------------- Mercury-INI
    Say "Writing mercury.ini"
    $mercuryIni = Join-Path $CfgDir "mercury.ini"
    Write-MercuryIni $mercuryIni $capture $playback $pttPort $pttLine $pttMethod $pttModel $pttSpeed
    Write-Host "  $mercuryIni"

    # ---------------------------------------------------------------- PTT-Test
    Stop-MercuryForSetup
    if ($SkipPttTest) {
        Warn "PTT test skipped (-SkipPttTest). Transmitting is not verified."
    } else {
        for ($attempt = 1; $attempt -le 4; $attempt++) {
            Say "PTT test (attempt $attempt)"
            $pttResult = Invoke-Native $mercury @("-C", $mercuryIni, "-Q")
            $pttOutput = ($pttResult.Output | ForEach-Object { "$_" }) -join "`n"
            if ($pttOutput) { Write-Host $pttOutput }
            $ok = ($pttResult.Code -eq 0)
            if ($ok -and -not $Yes) {
                $ok = Ask "Did the radio key up?"
            }
            if ($ok) {
                Write-Host "  PTT OK."
                break
            }
            Warn "PTT test failed (code $($pttResult.Code))."
            if ($attempt -ge 4 -or $Yes) {
                throw "PTT could not be keyed. Setup aborted. Please check COM port, line and the USB Send menu."
            }
            if ($pttMethod -eq "serial") {
                Write-Host "  [l] test the other line (rts <-> dtr)"
            }
            Write-Host "  [p] choose another COM port"
            Write-Host "  [a] abort"
            $choice = Read-Host "Choice"
            if ($choice -match '^l' -and $pttMethod -eq "serial") {
                if ($pttLine -eq "rts") { $pttLine = "dtr" } else { $pttLine = "rts" }
                Write-MercuryIni $mercuryIni $capture $playback $pttPort $pttLine $pttMethod $pttModel $pttSpeed
                continue
            }
            if ($choice -match '^p') {
                $pttPort = Select-ComPort $comChoices "PTT COM port" "IC-|CP210|USB Serial|Silicon|Prolific|FTDI"
                Write-MercuryIni $mercuryIni $capture $playback $pttPort $pttLine $pttMethod $pttModel $pttSpeed
                continue
            }
            throw "PTT test aborted. Please check cabling, COM port and the USB Send menu."
        }
    }

    # ---------------------------------------------------------------- Mercury starten
    if (Test-Port 8300) {
        throw "Port 8300 is still in use after the PTT test."
    }
    Say "Starting Mercury"
    $outLog = Join-Path $DataDir "mercury.out.log"
    $errLog = Join-Path $DataDir "mercury.err.log"
    $script:StartedMercury = Start-Process -FilePath $mercury `
        -ArgumentList @("-C", $mercuryIni) `
        -WindowStyle Hidden `
        -RedirectStandardOutput $outLog `
        -RedirectStandardError $errLog `
        -PassThru
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Port 8300) { break }
    }
    if (-not (Test-Port 8300)) {
        $tail = @()
        if (Test-Path $errLog) { $tail = Get-Content $errLog -Tail 10 }
        throw ("Mercury is not reachable on port 8300. Logs: $outLog / $errLog`n" +
            ($tail -join "`n"))
    }
    Write-Host "  Mercury running on 8300."
    }
    if ($portsValue -eq "auto") {
        $mercuryCommand = "`"$mercury`" -C `"$mercuryIni`""
    }
}

# ---------------------------------------------------------------- gnos-INI
Say "Writing gnos.ini"
New-Item -ItemType Directory -Force -Path $CfgDir, $DataDir, (Join-Path $DataDir "received"), $MercuryDir | Out-Null

# Daten aus dem alten AppData-Layout uebernehmen, falls vorhanden.
$oldDataDir = Join-Path $env:LOCALAPPDATA "gnos-ng"
if (Test-Path $oldDataDir) {
    foreach ($name in @("mailbox.db", "mheard.json")) {
        $oldFile = Join-Path $oldDataDir $name
        $newFile = Join-Path $DataDir $name
        if ((Test-Path $oldFile) -and -not (Test-Path $newFile)) {
            Copy-Item -LiteralPath $oldFile -Destination $newFile -Force -ErrorAction SilentlyContinue
        }
    }
    $oldReceived = Join-Path $oldDataDir "received"
    if (Test-Path $oldReceived) {
        Copy-Item -Path (Join-Path $oldReceived "*") -Destination (Join-Path $DataDir "received") -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$configPath = Join-Path $CfgDir "gnos.ini"
$hadConfig = Test-Path -LiteralPath $configPath
# Weboberflaeche: bisherige Wahl, Port und Passwort-Hash bleiben erhalten
$oldWeb = Get-WebSettings $configPath
Write-GnosIni -Path $configPath -Callsign $Callsign -DataDir $DataDir -MeshOnly ([bool]$MeshOnly) `
    -MeshEnabled $meshOn -MeshNodeIp $NodeIp -MeshNodeCall $NodeCall -MeshNodePort $NodePort `
    -Gateway $bbsGateway -Forwarder $forwarder -ForwarderNode $forwarderNode -ForwarderHf $forwarderHf `
    -Ports $portsValue -MercuryCommand $mercuryCommand -DirewolfCommand $direwolfCommand -Civ (Get-CivSetting $dwCiv) -Ax25Baud $Ax25Baud `
    -HamnetOnly ([bool]$HamnetOnly) -HamnetHost $(if ($Hamnet) { $HamnetHost } else { "" }) -HamnetPort $HamnetPort -HamnetKey $HamnetKey
Write-Host "  $configPath"

# UKW/UHF auf FM-D (breitester Filter), Kurzwelle auf USB-D (mind. 3 kHz);
# beide per CAT, nie fatal.
if (-not $MeshOnly -and -not $HamnetOnly) {
    Set-GnosRadioPacketFm -PythonExe $script:PyFull -Civ (Get-CivSetting $dwCiv) -Rig "127.0.0.1:4532" -Ports $portsValue
}

# ---------------------------------------------------------------- Weboberflaeche
Say "Web interface"
$webMode = $oldWeb.Mode
if ($webMode -eq "off") { $webMode = "lan" }
if ($NoWeb) { $webMode = "off" }
elseif ($WebLan) { $webMode = "lan" }
elseif ($Web) { $webMode = "local" }
elseif (-not $Yes) {
    Write-Host "  gnos runs in the background and is used in a web browser (PC, tablet, phone)."
    Write-Host "  1 = only on this computer ($(if ($oldWeb.Https) { 'https' } else { 'http' })://127.0.0.1:$($oldWeb.Port))"
    Write-Host "  2 = also in the home network (LAN); from outside only via VPN"
    $def = if ($webMode -eq "lan") { "2" } else { "1" }
    $answer = Read-Host "Web interface [$def]"
    if (-not $answer) { $answer = $def }
    $webMode = switch ($answer.Trim()) { "2" { "lan" } default { "local" } }
}
$webHash = $oldWeb.Hash
if ($webMode -ne "off" -and -not $webHash) {
    if (-not $Yes) {
        for ($try = 0; $try -lt 3 -and -not $webHash; $try++) {
            $pw1 = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR(
                (Read-Host "Web password (at least 8 chars, 2 special chars, empty = default admin)" -AsSecureString)))
            if (-not $pw1) { break }
            $pw2 = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR(
                (Read-Host "Repeat the web password" -AsSecureString)))
            if ($pw1 -ne $pw2) { Warn "The passwords differ."; continue }
            if (-not (Test-WebPassword $pw1)) { Warn "At least 8 characters and 2 special characters."; continue }
            $webHash = Get-WebPasswordHash $script:PyFull $pw1
            if (-not $webHash) { Warn "The password could not be stored." }
        }
        $pw1 = $null; $pw2 = $null
    }
    $webPwChangeReq = if ($webHash) {
        "no"
    } elseif (-not $hadConfig) {
        "yes"
    } elseif ($oldWeb.PasswordChangeRequired) {
        "yes"
    } else {
        "no"
    }
    if (-not $webHash) {
        if ($webPwChangeReq -eq "yes") {
            Write-Host "  Web password: default 'admin' - you must change it on first web login."
        } else {
            Write-Host "  Web password: default 'admin' - please change it in the browser (Settings)."
        }
    }
} else {
    $webPwChangeReq = if ($webHash) { "no" } elseif (-not $hadConfig) { "yes" } elseif ($oldWeb.PasswordChangeRequired) { "yes" } else { "no" }
}
Set-GnosWebSettings $configPath $webMode $webHash $webPwChangeReq
$webCertRes = $null
if ($webMode -ne "off" -and $oldWeb.Https) {
    $webCertRes = Install-GnosWebCert $script:PyFull $CfgDir
}
$webFwPort = if ($webMode -eq "lan") { $oldWeb.Port } else { "" }
$webProto = if ($oldWeb.Https) { "https" } else { "http" }
switch ($webMode) {
    "local" { Write-Host "  Web interface: ${webProto}://127.0.0.1:$($oldWeb.Port)/" }
    "lan" { Write-Host "  Web interface in the home network, port $($oldWeb.Port); from outside only via VPN." }
    default { Write-Host "  Web interface: off" }
}
if ($webMode -ne "off" -and $oldWeb.Https) {
    if ($webCertRes -and $webCertRes.Store) {
        Write-Host "  HTTPS certificate trusted for Edge/Chrome/Firefox."
    } else {
        Write-Host "  Note: the browser will show a certificate warning on first visit (confirm once)."
    }
}

# MeshCom: eingehendes UDP 1799 fuer das portable Python freigeben.
# Setup.exe laeuft ohne Adminrechte; nur fuer diese Regeln per UAC erhoehen.
# Regeln anderer Installationen bleiben unangetastet.
Say "Firewall rules (only for this installation)"
Write-Host "  Windows may ask for admin rights (only for these rules)."
$dwFw = if ($direwolfCommand) { $DirewolfExe } else { "" }
$fw = Set-GnosFirewallRules $script:PyFull $mercury $meshOn "" $dwFw $webFwPort $NodePort
if ($webFwPort) {
    if ($fw.Web) { Write-Host "  Rule 'gnos-ng Web TCP $webFwPort' created (private/domain networks)." }
    else { Write-Host "  WARNING: web rule not created; other devices cannot reach the web interface." }
}
if (-not $meshOn -and -not $mercury) {
    Write-Host "  No MeshCom or Mercury rule needed."
} else {
    if ($meshOn) {
        if ($fw.Mesh) {
            Write-Host "  Rule 'gnos-ng MeshCom UDP $NodePort' created ($script:PyFull)."
        } else {
            Write-Host "  WARNING: MeshCom rule not created. MeshCom reception needs"
            Write-Host "  incoming UDP $NodePort; allow access on the first start of gnos-ng."
        }
    }
    if ($mercury) {
        if ($fw.Mercury) {
            Write-Host "  Rule 'gnos-ng Mercury local only' created ($mercury)."
        } else {
            Write-Host "  WARNING: Mercury rule not created; Windows asks on the first start."
        }
    }
}

Write-WindowsInfo $script:PyFull $mercury | Out-Null

# ---------------------------------------------------------------- Pruefen
Say "Checking gnos-ng"
Push-Location $Root
try {
    $versionResult = Invoke-Native $script:PyFull @("-m", "gnos_ng", "--version")
    $versionResult.Output | ForEach-Object { Write-Host "  $_" }
    if ($versionResult.Code -ne 0) { throw "gnos-ng could not be started." }
} finally {
    Pop-Location
}

# ---------------------------------------------------------------- Verknuepfung
if (Ask "Create a desktop shortcut for gnos-ng?") {
    $lnk = New-GnosShortcut
    Write-Host "  Shortcut: $($lnk.Path)"
    if ($lnk.Note) { Write-Host "  $($lnk.Note)" }
}

Say "Done"
Write-Host "Start:            $(Join-Path $PSScriptRoot 'start.cmd')"
Write-Host "gnos config:      $configPath"
Write-Host "BBS (mail):       $(if ($forwarder) { "$forwarder / HF $forwarderHf via $forwarderNode" } else { "off" }) (fixed; change in gnos.ini)"
if ($Hamnet) {
    $keyNote = if ($HamnetKey) { "key set" } else { "no key" }
    Write-Host "HAMNET:           ${HamnetHost}:$HamnetPort ($keyNote)"
}
if ($HamnetOnly) {
    Write-Host "Mode:             Hamnet only (no radio, no Mercury)"
} elseif ($MeshOnly) {
    Write-Host "Mode:             MeshCom client with mail (no radio, no Mercury)"
} else {
    Write-Host "Radio ports:      $portsValue"
    if ($mercury) {
        Write-Host "Mercury:          $mercury"
        Write-Host "Mercury config:   $mercuryIni"
        Write-Host "Audio:            $($capture.Name)"
    }
    if ($direwolfCommand) {
        Write-Host "Direwolf:         $DirewolfExe"
        Write-Host "Direwolf config:  $direwolfConf"
    }
}
if ($MeshOnly) {
} elseif ($portsValue -eq "vhf") {
    Write-Host "PTT:              Direwolf serial $DirewolfPtt (no CAT/Hamlib)"
} elseif ($pttMethod -eq "hamlib") {
    Write-Host "PTT:              Hamlib model $pttModel, $pttSpeed baud on $pttPort"
} else {
    Write-Host "PTT:              serial $pttPort $pttLine"
}
Write-Host ""
Write-Host "gnos-ng runs in the background and opens in your web browser."
Write-Host "To stop gnos-ng, click 'Quit gnos' in the web interface."
if (-not $Yes) {
    $exe = Join-Path $Root "gnos-ng.exe"
    $cmd = Join-Path $PSScriptRoot "start.cmd"
    $target = if (Test-Path -LiteralPath $exe) { $exe } elseif (Test-Path -LiteralPath $cmd) { $cmd } else { "" }
    if ($target) {
        Start-Process -FilePath $target -WorkingDirectory $Root | Out-Null
    }
}
exit 0
