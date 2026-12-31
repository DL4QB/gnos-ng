#requires -Version 5.1
<#
    gnos-ng setup for Windows - graphical wizard (default)

    Started by Setup.exe without a console window
    (powershell.exe -STA -WindowStyle Hidden, CREATE_NO_WINDOW).
    All helper processes (mercury -z, PTT test, python) run hidden too;
    the wizard stays responsive meanwhile.

    Pages:
      1. Welcome   - system check; new setup or take over the settings of
                     an existing installation (update)
      2. Station   - callsign, radio, own MeshCom node, HAMNET
      3. Audio/PTT - sound card, CAT/PTT port, PTT test (1 s transmission)
      4. Finish    - write files, Mercury test start, firewall, shortcut,
                     check

    The console version (diagnosis, unattended) is windows\setup.ps1
    ("Setup.exe --console"). Log: var\setup.log
#>
[CmdletBinding()]
param(
    [switch]$FromLauncher
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = Split-Path -Parent $PSScriptRoot
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$CfgDir = Join-Path $Root "etc"
$DataDir = Join-Path $Root "var"
$MercuryDir = Join-Path $Root "mercury"
$LogPath = Join-Path $DataDir "setup.log"
$Yes = $false
. (Join-Path $PSScriptRoot "setup-common.ps1")

$Version = "?"
try {
    $m = Select-String -Path (Join-Path $Root "gnos_ng\__init__.py") -Pattern '__version__\s*=\s*"([^"]+)"'
    if ($m) { $Version = $m.Matches[0].Groups[1].Value }
} catch { }

# Aus der ZIP heraus gestartet (Temp-Ordner): sofort erklaeren und enden
$tempText = Get-TempInstallText $Root
if ($tempText) {
    Write-SetupDebug "started from a temporary folder: $Root"
    [void][System.Windows.Forms.MessageBox]::Show($tempText, "gnos-ng setup",
        [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
    exit 1
}

# Neues Paket in eine bestehende (alte/fehlgeschlagene) Installation entpackt:
# nicht als Neuinstallation weiterarbeiten.
$unpackText = Get-GnosUnpackError $Root
if ($unpackText) {
    Write-SetupDebug "refusing to run in an existing installation: $Root"
    [void][System.Windows.Forms.MessageBox]::Show($unpackText, "gnos-ng setup",
        [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
    exit 1
}

# Zustand des Assistenten
$S = @{
    Page = 0
    Done = $false
    ExitCode = 1
    Python = $null
    PythonExe = ""
    TextualOk = $false
    Mercury = ""
    RadioDevices = @()
    Cm108 = @()
    IsVm = $false
    Previous = @()
    ModePreset = $false     # "MeshCom only" schon vorbelegt
    Mode = "new"            # new | import
    Audio = $null
    Capture = @()
    Playback = @()
    Com = @()
    PttOk = $false
    DwPttOk = $false
    Civ = $null
    PttMenu = $null
    BackedUp = $false
    Existing = @{}
    ExistingMerc = @{}
    BbsGateway = "DB0SEP-2"
    BbsForwarder = "DB0SEP-2"
    BbsHf = "DL4QB-2"
    BbsNode = "DB0SEP-12"
}

# ------------------------------------------------------------------ Hilfen
function Write-Log([string]$Text) {
    try {
        New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
        $line = "{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $Text
        [IO.File]::AppendAllText($LogPath, "$line`r`n", $Utf8NoBom)
    } catch { }
    Write-SetupDebug $Text
}

function Pump { [System.Windows.Forms.Application]::DoEvents() }

function Show-Info([string]$Text) {
    Write-SetupDebug "message: $Text"
    [void][System.Windows.Forms.MessageBox]::Show($form, $Text, "gnos-ng Setup",
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Information)
}

function Show-Warn([string]$Text) {
    Write-SetupDebug "WARNING shown: $Text"
    [void][System.Windows.Forms.MessageBox]::Show($form, $Text, "gnos-ng Setup",
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Warning)
}

function Show-Error([string]$Text) {
    Write-Log "ERROR: $Text"
    [void][System.Windows.Forms.MessageBox]::Show($form, $Text, "gnos-ng Setup",
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Error)
}

function Ask-YesNo([string]$Text) {
    $r = [System.Windows.Forms.MessageBox]::Show($form, $Text, "gnos-ng Setup",
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Question)
    Write-SetupDebug "question: $Text -> $r"
    return ($r -eq [System.Windows.Forms.DialogResult]::Yes)
}

function Invoke-Hidden {
    # Startet ein Programm ohne Fenster und haelt die Oberflaeche bedienbar.
    param([string]$Exe, [string[]]$Arguments = @(), [int]$TimeoutSec = 120,
          [string]$WorkDir = $Root)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $quoted = foreach ($a in $Arguments) {
        if ($a -match '[\s"]' -or $a -eq "") { '"' + ($a -replace '"', '\"') + '"' } else { $a }
    }
    $psi.Arguments = ($quoted -join " ")
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.WorkingDirectory = $WorkDir
    $p = [System.Diagnostics.Process]::Start($psi)
    $out = $p.StandardOutput.ReadToEndAsync()
    $err = $p.StandardError.ReadToEndAsync()
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $timedOut = $false
    while (-not $p.HasExited) {
        Pump
        Start-Sleep -Milliseconds 40
        if ($sw.Elapsed.TotalSeconds -gt $TimeoutSec) {
            $timedOut = $true
            try { $p.Kill() } catch { }
            break
        }
    }
    $p.WaitForExit()
    $text = "$($out.Result)`n$($err.Result)"
    $lines = @($text -split "`r?`n" | Where-Object { $_.Trim() -ne "" })
    $code = if ($timedOut) { -1 } else { $p.ExitCode }
    Write-Log ("{0} {1} -> {2}" -f (Split-Path $Exe -Leaf), $psi.Arguments, $code)
    return [pscustomobject]@{ Code = $code; Output = $lines; TimedOut = $timedOut }
}

function Wait-Pump([int]$Milliseconds) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $Milliseconds) { Pump; Start-Sleep -Milliseconds 40 }
}

function Set-Busy([bool]$Busy, [string]$Text = "") {
    $form.UseWaitCursor = $Busy
    $btnNext.Enabled = -not $Busy
    $btnBack.Enabled = (-not $Busy) -and ($S.Page -gt 0) -and -not $S.Done
    $lblStatus.Text = $Text
    Pump
}

function Stop-RunningMercury {
    # Fuer Geraeteerkennung und PTT-Test muss der Port frei sein.
    $procs = @(Get-Process -Name mercury, mercury-ui -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) { return $true }
    $ok = Ask-YesNo ("Mercury is already running (e.g. from a running gnos-ng).`n`n" +
                     "Quit gnos in the web interface, then continue - or click Yes to stop Mercury now?")
    if (-not $ok) { return $false }
    $procs | Stop-Process -Force -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 40; $i++) {
        if (-not (Test-Port 8300)) { break }
        Wait-Pump 250
    }
    Write-Log "Mercury stopped (was running)."
    return $true
}

# ------------------------------------------------------------------ Oberflaeche
$font = New-Object System.Drawing.Font("Segoe UI", 9)
$fontBold = New-Object System.Drawing.Font("Segoe UI", 9, [System.Drawing.FontStyle]::Bold)
$fontTitle = New-Object System.Drawing.Font("Segoe UI", 12, [System.Drawing.FontStyle]::Bold)
$colOk = [System.Drawing.Color]::FromArgb(0, 120, 40)
$colWarn = [System.Drawing.Color]::FromArgb(180, 100, 0)
$colErr = [System.Drawing.Color]::FromArgb(190, 20, 20)
$colHint = [System.Drawing.Color]::FromArgb(90, 90, 90)

$form = New-Object System.Windows.Forms.Form
$form.Text = "gnos-ng $Version setup"
$form.ClientSize = New-Object System.Drawing.Size(700, 600)
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
$form.MaximizeBox = $false
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$form.Font = $font
try {
    $exeIcon = Join-Path $Root "gnos-ng.exe"
    if (Test-Path $exeIcon) { $form.Icon = [System.Drawing.Icon]::ExtractAssociatedIcon($exeIcon) }
} catch { }

function Add-Ctl($Parent, $Ctl, [int]$X, [int]$Y, [int]$W, [int]$H) {
    $Ctl.Location = New-Object System.Drawing.Point($X, $Y)
    $Ctl.Size = New-Object System.Drawing.Size($W, $H)
    $Parent.Controls.Add($Ctl)
    return $Ctl
}

function New-Label($Parent, [string]$Text, [int]$X, [int]$Y, [int]$W, [int]$H = 20) {
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $Text
    return (Add-Ctl $Parent $l $X $Y $W $H)
}

function New-Hint($Parent, [string]$Text, [int]$X, [int]$Y, [int]$W, [int]$H = 20) {
    $l = New-Label $Parent $Text $X $Y $W $H
    $l.ForeColor = $colHint
    return $l
}

function Get-GuiAx25Baud {
    if ($cbAx25Baud -and $cbAx25Baud.SelectedIndex -eq 1) { return "2400" }
    return "1200"
}

function New-Combo($Parent, [int]$X, [int]$Y, [int]$W, [switch]$Editable) {
    $c = New-Object System.Windows.Forms.ComboBox
    if (-not $Editable) { $c.DropDownStyle = [System.Windows.Forms.ComboBoxStyle]::DropDownList }
    return (Add-Ctl $Parent $c $X $Y $W 24)
}

function New-TextBox($Parent, [string]$Text, [int]$X, [int]$Y, [int]$W) {
    $t = New-Object System.Windows.Forms.TextBox
    $t.Text = $Text
    return (Add-Ctl $Parent $t $X $Y $W 24)
}

function New-Check($Parent, [string]$Text, [int]$X, [int]$Y, [int]$W, [bool]$Checked = $false) {
    $c = New-Object System.Windows.Forms.CheckBox
    $c.Text = $Text
    $c.Checked = $Checked
    return (Add-Ctl $Parent $c $X $Y $W 22)
}

function New-Radio($Parent, [string]$Text, [int]$X, [int]$Y, [int]$W) {
    $r = New-Object System.Windows.Forms.RadioButton
    $r.Text = $Text
    return (Add-Ctl $Parent $r $X $Y $W 22)
}

function New-Group($Parent, [string]$Text, [int]$X, [int]$Y, [int]$W, [int]$H) {
    $g = New-Object System.Windows.Forms.GroupBox
    $g.Text = $Text
    return (Add-Ctl $Parent $g $X $Y $W $H)
}

# Kopfbereich
$header = New-Object System.Windows.Forms.Panel
$header.Dock = [System.Windows.Forms.DockStyle]::Top
$header.Height = 64
$header.BackColor = [System.Drawing.Color]::White
$lblTitle = New-Label $header "" 20 10 640 24
$lblTitle.Font = $fontTitle
$lblSub = New-Label $header "" 22 36 650 20
$lblSub.ForeColor = $colHint
$sepTop = New-Object System.Windows.Forms.Label
$sepTop.BorderStyle = [System.Windows.Forms.BorderStyle]::Fixed3D
$sepTop.Dock = [System.Windows.Forms.DockStyle]::Top
$sepTop.Height = 2

# Fussbereich
$footer = New-Object System.Windows.Forms.Panel
$footer.Dock = [System.Windows.Forms.DockStyle]::Bottom
$footer.Height = 52
$sepBottom = New-Object System.Windows.Forms.Label
$sepBottom.BorderStyle = [System.Windows.Forms.BorderStyle]::Fixed3D
$sepBottom.Dock = [System.Windows.Forms.DockStyle]::Bottom
$sepBottom.Height = 2
$lblStatus = New-Label $footer "" 16 17 330 20
$lblStatus.ForeColor = $colHint
$btnBack = Add-Ctl $footer (New-Object System.Windows.Forms.Button) 382 12 94 28
$btnBack.Text = "< &Back"
$btnNext = Add-Ctl $footer (New-Object System.Windows.Forms.Button) 480 12 94 28
$btnNext.Text = "&Next >"
$btnCancel = Add-Ctl $footer (New-Object System.Windows.Forms.Button) 590 12 94 28
$btnCancel.Text = "Cancel"
$form.AcceptButton = $btnNext

$body = New-Object System.Windows.Forms.Panel
$body.Dock = [System.Windows.Forms.DockStyle]::Fill
$form.Controls.Add($body)
$form.Controls.Add($sepTop)
$form.Controls.Add($header)
$form.Controls.Add($sepBottom)
$form.Controls.Add($footer)

$pages = @()
for ($i = 0; $i -lt 4; $i++) {
    $p = New-Object System.Windows.Forms.Panel
    $p.Location = New-Object System.Drawing.Point(0, 0)
    $p.Size = New-Object System.Drawing.Size(700, 480)
    $p.Visible = $false
    $body.Controls.Add($p)
    $pages += $p
}

# ---------------------------------------------------------- Seite 1: Willkommen
$p0 = $pages[0]
New-Label $p0 "System check" 20 12 300 | ForEach-Object { $_.Font = $fontBold }
$lvCheck = New-Object System.Windows.Forms.ListView
$lvCheck.View = [System.Windows.Forms.View]::Details
$lvCheck.FullRowSelect = $true
$lvCheck.HeaderStyle = [System.Windows.Forms.ColumnHeaderStyle]::Nonclickable
[void]$lvCheck.Columns.Add("Check", 150)
[void]$lvCheck.Columns.Add("Result", 500)
Add-Ctl $p0 $lvCheck 20 36 660 160 | Out-Null
$btnFix = Add-Ctl $p0 (New-Object System.Windows.Forms.Button) 500 198 180 26
$btnFix.Text = "Install missing parts"
$btnFix.Visible = $false

$grpMode = New-Group $p0 "Procedure" 20 220 660 206
$rbUpgrade = New-Radio $grpMode "Upgrade existing installation (keep configuration and data)" 16 18 620
$cbUpgrade = New-Combo $grpMode 36 42 514
$btnBrowseUpgrade = Add-Ctl $grpMode (New-Object System.Windows.Forms.Button) 556 41 84 24
$btnBrowseUpgrade.Text = "Browse..."
$rbNew = New-Radio $grpMode "New setup (callsign, MeshCom node, BBS; with radio: sound card, PTT test)" 16 70 620
# Vorbelegung nach der Funkgeraete-Erkennung (siehe Pruefschritt).
$chkMeshOnly = New-Check $grpMode ("MeshCom only: no radio and no Mercury " +
                                   "(the screen is the same, with all windows)") 36 92 610 $false
$chkHamnetOnly = New-Check $grpMode ("Hamnet only: no radio interface - connect to the central station " +
                                     "over HAMNET (TCP/IP)") 36 114 610 $false
$rbImport = New-Radio $grpMode "Take over the settings of an existing installation (update)" 16 138 620
$cbPrev = New-Combo $grpMode 36 162 514
$btnBrowsePrev = Add-Ctl $grpMode (New-Object System.Windows.Forms.Button) 556 161 84 24
$btnBrowsePrev.Text = "Browse..."
$lblPrevHint = New-Hint $grpMode ("Taken over: etc\gnos.ini, etc\mercury.ini and var\ (mailbox, MHeard, " +
                                  "received files).") 36 186 610 18

# ---------------------------------------------------------- Seite 2: Station
$p1 = $pages[1]
New-Label $p1 "Your callsign with SSID:" 20 18 170 | Out-Null
$tbCall = New-TextBox $p1 "" 200 15 140
New-Hint $p1 "e.g. DL1ABC-1 (one station per computer)" 352 18 320 | Out-Null

New-Label $p1 "Radio:" 20 54 170 | Out-Null
$cbModel = New-Combo $p1 200 51 250
$lblDetected = New-Hint $p1 "" 462 54 220
New-Label $p1 "Hamlib model / baud:" 20 88 170 | Out-Null
$tbHamlib = New-TextBox $p1 "" 200 85 80
$cbBaud = New-Combo $p1 290 85 100 -Editable
foreach ($b in @("4800", "9600", "19200", "38400", "57600", "115200")) { [void]$cbBaud.Items.Add($b) }
$lblModelHint = New-Hint $p1 "CAT/CI-V baud rate as in the radio menu" 402 88 280

New-Label $p1 "Radio ports:" 20 122 170 | Out-Null
$cbPorts = New-Combo $p1 200 119 470
[void]$cbPorts.Items.Add("Shortwave with Mercury (or SSB on VHF)")
[void]$cbPorts.Items.Add("VHF/UHF packet radio (AX.25)")
# preselected from the radio's frequency (CAT); VHF/UHF if unknown
$cbPorts.SelectedIndex = 1
$lblPortsHint = New-Hint $p1 "" 200 143 470 20

$grpMesh = New-Group $p1 "Your MeshCom node (EXTUDP, UDP)" 20 156 660 100
$chkMesh = New-Check $grpMesh "Use MeshCom" 16 24 300 $true
New-Label $grpMesh "Node IP:" 16 56 75 | Out-Null
$tbNodeIp = New-TextBox $grpMesh "" 95 53 125
New-Label $grpMesh "Callsign:" 230 56 70 | Out-Null
$tbNodeCall = New-TextBox $grpMesh "" 304 53 110
New-Label $grpMesh "UDP port:" 426 56 75 | Out-Null
$tbNodePort = New-TextBox $grpMesh "1799" 505 53 70
New-Hint $grpMesh ("Your OWN MeshCom node (e.g. DF4QB-1). Receive port defaults to 1799 " +
                   "(TX stays 1799). EXTUDP must point to this computer.") 16 78 630 20 | Out-Null

$grpHamnet = New-Group $p1 "HAMNET: central station over TCP/IP (as if by radio)" 20 260 660 76
New-Label $grpHamnet "Address:" 16 24 60 | Out-Null
$tbHamnetHost = New-TextBox $grpHamnet "dl4qb.ikev2.hamnet.cloud" 80 21 342
New-Label $grpHamnet "Port:" 430 24 40 | Out-Null
$tbHamnetPort = New-TextBox $grpHamnet "8093" 472 21 60
$btnHamnet = Add-Ctl $grpHamnet (New-Object System.Windows.Forms.Button) 542 19 100 26
$btnHamnet.Text = "Test"
$btnHamnet.Enabled = $false
New-Label $grpHamnet "Key:" 16 51 60 | Out-Null
$tbHamnetKey = New-TextBox $grpHamnet "" 80 48 260
$tbHamnetKey.UseSystemPasswordChar = $true
New-Hint $grpHamnet "(optional - enter later in the web interface)" 350 51 290 | Out-Null

# ---------------------------------------------------------- Seite 3: Audio/PTT
$p2 = $pages[2]
New-Label $p2 "Capture (from the radio):" 20 18 180 | Out-Null
$cbCapture = New-Combo $p2 210 15 470
New-Label $p2 "Playback (to the radio):" 20 50 180 | Out-Null
$cbPlayback = New-Combo $p2 210 47 470
$lblAudioHint = New-Hint $p2 "" 20 78 660 36

$grpPtt = New-Group $p2 "PTT" 20 116 660 168
$rbHamlib = New-Radio $grpPtt "Hamlib/CAT via the CI-V port (recommended)" 16 22 320
$rbSerial = New-Radio $grpPtt "Serial via RTS/DTR" 340 22 300
New-Label $grpPtt "COM port:" 16 56 100 | Out-Null
$cbCom = New-Combo $grpPtt 120 53 380
New-Label $grpPtt "Line:" 516 56 60 | Out-Null
$cbLine = New-Combo $grpPtt 578 53 64
[void]$cbLine.Items.Add("rts"); [void]$cbLine.Items.Add("dtr")
$lblComHint = New-Hint $grpPtt "" 16 84 630 20
$btnPtt = Add-Ctl $grpPtt (New-Object System.Windows.Forms.Button) 16 112 130 28
$btnPtt.Text = "&Test PTT"
$lblPtt = New-Label $grpPtt "Not tested yet." 160 117 480
New-Hint $grpPtt "The test keys the radio for about 1 second (transmission). Connect an antenna or dummy load." 16 144 630 | Out-Null
$chkSkipPtt = New-Check $p2 "Skip the PTT test (transmitting is then not verified)" 20 294 500 $false

$grpDirewolf = New-Group $p2 "Direwolf (VHF/UHF, AX.25 with FX.25)" 20 320 660 160
New-Label $grpDirewolf "direwolf.exe:" 16 26 100 | Out-Null
$tbDirewolf = New-TextBox $grpDirewolf (Join-Path $Root "direwolf\direwolf.exe") 130 23 410
$tbDirewolf.ReadOnly = $true
New-Hint $grpDirewolf "in gnos folder" 550 26 100 | Out-Null
New-Label $grpDirewolf "PTT:" 16 58 100 | Out-Null
# "COMx DTR|RTS"; filled from the detected radio, never a blind default
$tbDirewolfPtt = New-Combo $grpDirewolf 130 55 120 -Editable
$btnDwPtt = Add-Ctl $grpDirewolf (New-Object System.Windows.Forms.Button) 260 53 130 28
$btnDwPtt.Text = "Find / test P&TT"
$lblDwPtt = New-Label $grpDirewolf "Not tested yet." 398 58 252
New-Label $grpDirewolf "ADEVICE:" 16 90 100 | Out-Null
$cbDirewolfAudio = New-Combo $grpDirewolf 130 87 220
$lblDwOut = New-Label $grpDirewolf "Speaker (to radio):" 358 90 110
$cbDirewolfOut = New-Combo $grpDirewolf 470 87 180
New-Hint $grpDirewolf "Sound card number for Direwolf; for 'auto' the same card as Mercury." 220 90 430 | Out-Null
New-Label $grpDirewolf "Speed:" 16 118 100 | Out-Null
# AX.25 speed (same choice as setup.sh --ax25-baud), always with FX.25
$cbAx25Baud = New-Combo $grpDirewolf 130 115 220
[void]$cbAx25Baud.Items.Add("1200 Bd AFSK (classic packet)")
[void]$cbAx25Baud.Items.Add("2400 Bd QPSK (standard)")
$cbAx25Baud.SelectedIndex = 1
New-Hint $grpDirewolf "FX.25 always on; etc\direwolf.conf gets MYCALL, PTT, KISSPORT 8001." 358 118 292 | Out-Null
$chkFixMenu = New-Check $grpDirewolf "Set USB SEND and DATA MOD on the radio via CI-V if needed" 16 138 630 $false

# ---------------------------------------------------------- Seite 4: Abschluss
$p3 = $pages[3]
$lblSummary = New-Label $p3 "" 20 12 660 96
$chkShortcut = New-Check $p3 "Create the desktop shortcut 'gnos-ng' (or point it to this folder)" 20 112 660 $true
$chkFirewall = New-Check $p3 "Firewall rules: allow MeshCom UDP 1799, Mercury local only (may ask for admin rights)" 20 136 660 $true
# Seit 0.22.3 kein Start aus dem Setup heraus (das Fenster lag danach
# hinter dem Explorer): Hinweis auf das Desktop-Symbol.
$chkStart = New-Check $p3 "Start gnos-ng after the setup" 20 160 660 $false
$chkStart.Checked = $false
$chkStart.Visible = $false
# Weboberflaeche: nur dieser PC / Heimnetz (Firewallregel), Passwort
New-Label $p3 "Web interface:" 20 164 100 | Out-Null
$cbWeb = New-Combo $p3 124 161 250
[void]$cbWeb.Items.Add("only this computer")
[void]$cbWeb.Items.Add("also home network (LAN)")
$cbWeb.SelectedIndex = 1
$lblWebHint = New-Hint $p3 "From outside only via VPN - no port forwarding." 384 164 296
New-Label $p3 "Password:" 20 194 100 | Out-Null
$tbWebPw = New-TextBox $p3 "" 124 191 160
$tbWebPw.UseSystemPasswordChar = $true
New-Label $p3 "Repeat:" 296 194 60 | Out-Null
$tbWebPw2 = New-TextBox $p3 "" 358 191 160
$tbWebPw2.UseSystemPasswordChar = $true
$lblWebPw = New-Hint $p3 "empty = default admin" 528 194 152
New-Hint $p3 "At least 8 characters and 2 special characters (if entered)." 124 214 556 16 | Out-Null
$cbWeb.Add_SelectedIndexChanged({
    if (-not $S.WebSetting) { $S.WebTouched = $true }
    $tbWebPw.Enabled = $true; $tbWebPw2.Enabled = $true
})
$tbLog = New-Object System.Windows.Forms.TextBox
$tbLog.Multiline = $true
$tbLog.ReadOnly = $true
$tbLog.ScrollBars = [System.Windows.Forms.ScrollBars]::Vertical
$tbLog.BackColor = [System.Drawing.Color]::White
$tbLog.Font = New-Object System.Drawing.Font("Consolas", 9)
Add-Ctl $p3 $tbLog 20 232 660 158 | Out-Null

function Add-Progress([string]$Text) {
    $tbLog.AppendText("$Text`r`n")
    Write-Log $Text
    Pump
}

# ------------------------------------------------------------------ Seitenlogik
$titles = @(
    @("Welcome", "This wizard sets up gnos-ng $Version on this computer."),
    @("Station", "Callsign, MeshCom node and HAMNET (no radio)."),
    @("Sound card, PTT and Direwolf", "Audio devices and keying for Mercury/Direwolf."),
    @("Finish", "Write and check the configuration.")
)

function Show-Page([int]$N) {
    Write-SetupDebug "page $($N + 1) shown"
    for ($i = 0; $i -lt $pages.Count; $i++) { $pages[$i].Visible = ($i -eq $N) }
    $S.Page = $N
    $lblTitle.Text = $titles[$N][0]
    $lblSub.Text = $titles[$N][1]
    $btnBack.Enabled = ($N -gt 0) -and -not $S.Done
    if ($N -eq 3) {
        $btnNext.Text = if ($S.Done) { "&Finish" } else { "&Install" }
        Update-Summary
    } else {
        $btnNext.Text = "&Next >"
    }
    $lblStatus.Text = ""
}

function Get-SelectedModel {
    $i = $cbModel.SelectedIndex
    $models = @(Get-RadioModels)
    if ($i -lt 0) { return [pscustomobject]@{ Name = "not specified"; Hamlib = 0; Baud = 0; Match = "" } }
    if ($i -ge 0 -and $i -lt $models.Count) { return $models[$i] }
    $n = 0
    [void][int]::TryParse($tbHamlib.Text.Trim(), [ref]$n)
    return [pscustomobject]@{ Name = "Hamlib $n"; Hamlib = $n; Baud = 19200; Match = "" }
}

function Update-ModelFields {
    $models = @(Get-RadioModels)
    $i = $cbModel.SelectedIndex
    if ($i -ge 0 -and $i -lt $models.Count) {
        if (Test-IsCm108Model $models[$i]) {
            $tbHamlib.Text = ""
            $tbHamlib.ReadOnly = $true
            $cbBaud.Text = ""
            if ($cbPorts.SelectedIndex -ne 1) { $cbPorts.SelectedIndex = 1 }
        } else {
            $tbHamlib.Text = "$($models[$i].Hamlib)"
            $tbHamlib.ReadOnly = $true
            $cbBaud.Text = "$($models[$i].Baud)"
        }
    } elseif ($i -ge $models.Count) {
        $tbHamlib.ReadOnly = $false
        $tbHamlib.Focus() | Out-Null
    } else {
        # nothing chosen yet
        $tbHamlib.Text = ""
        $tbHamlib.ReadOnly = $true
        $cbBaud.Text = ""
    }
    Update-PortsFields
}

function Update-ModelHint {
    # explain grey or empty fields, so nobody is left wondering
    # (the label next to the baud field; little room, so short texts)
    if (-not $lblModelHint) { return }
    $models = @(Get-RadioModels)
    $other = $cbModel.SelectedIndex -ge $models.Count
    if ((Test-NoRadio)) {
        $lblModelHint.Text = ""
    } elseif (Test-IsCm108Model (Get-SelectedModel)) {
        $lblModelHint.Text = "no CAT cable: PTT via the interface"
    } elseif ((Get-PortsValue) -eq "vhf") {
        $lblModelHint.Text = "VHF/UHF: not needed, PTT on next page"
    } elseif ($other) {
        $lblModelHint.Text = "e.g. 1035 = Yaesu FT-991/991A"
    } else {
        $lblModelHint.Text = "CAT/CI-V baud rate as in the radio menu"
    }
}

function Update-PttFields {
    $cbLine.Enabled = $rbSerial.Checked
    $S.PttOk = $false
    $lblPtt.Text = "Not tested yet."
    $lblPtt.ForeColor = [System.Drawing.SystemColors]::ControlText
}

function Get-PortsValue {
    switch ($cbPorts.SelectedIndex) {
        1 { return "vhf" }
        default { return "hf" }
    }
}

function Test-NoRadio {
    # MeshCom only or Hamnet only: no radio, no Mercury, no PTT
    return ($chkMeshOnly.Checked -or $chkHamnetOnly.Checked)
}

function Update-PortsFields {
    $ports = Get-PortsValue
    $meshOnly = (Test-NoRadio)
    $isCm108 = Test-IsCm108Model (Get-SelectedModel)
    $hasDirewolf = ($ports -ne "hf") -and -not $meshOnly
    $direwolfOnly = ($ports -eq "vhf") -and -not $meshOnly
    $cbPorts.Enabled = (-not $meshOnly) -and (-not $isCm108)
    $grpDirewolf.Visible = $hasDirewolf
    $grpDirewolf.Enabled = $hasDirewolf
    $grpPtt.Enabled = -not $direwolfOnly -and -not $meshOnly
    $chkSkipPtt.Enabled = -not $direwolfOnly -and -not $meshOnly
    $cbCapture.Enabled = -not $direwolfOnly -and -not $meshOnly
    $cbPlayback.Enabled = -not $direwolfOnly -and -not $meshOnly
    # the radio is always freely selectable; for VHF only it is not needed
    # (Direwolf keys through the serial PTT, no Hamlib)
    $cbModel.Enabled = -not $meshOnly
    $tbHamlib.Enabled = -not $direwolfOnly -and -not $meshOnly -and -not $isCm108
    $cbBaud.Enabled = -not $direwolfOnly -and -not $meshOnly -and -not $isCm108
    Update-ModelHint
    switch ($ports) {
        "vhf" {
            if ($isCm108) {
                $lblPortsHint.Text = "Digirig Lite (no CAT): VHF/UHF only (Direwolf, CM108 PTT)."
            } else {
                $lblPortsHint.Text = "Direwolf only: any radio (choice optional), keyed by the serial PTT on the next page."
            }
        }
        "both" { $lblPortsHint.Text = "Two radios: Mercury on HF, Direwolf on VHF (separate sound cards)." }
        "auto" { $lblPortsHint.Text = "One radio: CAT/rigctld (127.0.0.1:4532) chooses Mercury or Direwolf." }
        default { $lblPortsHint.Text = "Mercury only, no AX.25 on VHF/UHF." }
    }
    $titles[1][1] = if ($meshOnly) {
        "Callsign, MeshCom node and HAMNET (no radio)."
    } elseif ($direwolfOnly) {
        "Callsign, radio ports, MeshCom node and HAMNET (Direwolf only)."
    } else {
        "Callsign, radio, MeshCom node and HAMNET."
    }
    $S.PttOk = $false
    $lblPtt.Text = "Not tested yet."
}

function Get-WebSource {
    # gnos.ini, deren [web]-Werte gelten: uebernommene oder vorhandene
    if ($S.Mode -eq "import" -and $cbPrev.SelectedIndex -ge 0) {
        return (Join-Path $S.Previous[$cbPrev.SelectedIndex].Root "etc\gnos.ini")
    }
    return (Join-Path $CfgDir "gnos.ini")
}

function Update-WebControls {
    if (-not $S.WebTouched) {
        $S.Web = Get-WebSettings (Get-WebSource)
        $S.WebSetting = $true
        $cbWeb.SelectedIndex = if ($S.Web.Mode -eq "lan") { 1 } else { 0 }
        $S.WebSetting = $false
    }
    $tbWebPw.Enabled = $true; $tbWebPw2.Enabled = $true
    $lblWebPw.Text = if ($S.Web -and $S.Web.Hash) { "empty = keep the password" } else { "empty = default admin" }
}

function Get-WebMode {
    if ($cbWeb.SelectedIndex -eq 1) { return "lan" }
    return "local"
}

function Test-WebInput {
    if ((Get-WebMode) -eq "off") { return $true }
    $pw = $tbWebPw.Text
    # leer = bisheriges Passwort bzw. Standard-Passwort admin
    if (-not $pw) { return $true }
    if ($pw -ne $tbWebPw2.Text) { Show-Warn "The two web passwords differ."; return $false }
    if (-not (Test-WebPassword $pw)) { Show-Warn "The web password needs at least 8 characters and 2 special characters."; return $false }
    return $true
}

function Update-Summary {
    if ($S.Done) { return }
    Update-WebControls
    $lines = @()
    if ($S.Mode -eq "upgrade") {
        $u = $S.Upgrades[$cbUpgrade.SelectedIndex]
        $lines += "Upgrade:        $($u.Root)"
        $lines += "Version:        $($u.Version) -> $Version"
        $lines += "Callsign:       $($u.Callsign)"
        $lines += "Config/Data:    kept (backup ZIP + missing keys + HAMNET port)"
    } elseif ($S.Mode -eq "import") {
        $prev = $S.Previous[$cbPrev.SelectedIndex]
        $lines += "Taken from:     $($prev.Root)"
        $lines += "Callsign:       $($prev.Callsign)"
        $vals = Read-IniValues (Join-Path $prev.Root "etc\gnos.ini")
        $S.MeshOn = ("$($vals['meshcom.enabled'])" -match '^(yes|true|1|on)$')
        if ($prev.MeshOnly) { $lines += "Radio:          none - MeshCom only (no Mercury, no PTT)" }
        else {
            $oldPorts = if ($prev.Ports) { $prev.Ports } else { "HF only (Mercury)" }
            $lines += "Radio ports:    $oldPorts - kept; choose 'New setup' to change"
        }
        $lines += "MeshCom:        " + $(if ($S.MeshOn) { "on, node $($prev.NodeCall) ($($prev.NodeIp))" } else { "off" })
    } else {
        $lines += "Callsign:       $($tbCall.Text.Trim().ToUpper())"
        if ($chkHamnetOnly.Checked) {
            $lines += "Radio:          none - Hamnet only (no Mercury, no PTT)"
        } elseif ((Test-NoRadio)) {
            $lines += "Radio:          none - MeshCom only (no Mercury, no PTT)"
        } else {
            $model = Get-SelectedModel
            $ports = Get-PortsValue
            if ($ports -eq "vhf") {
                $lines += "Radio:          $($model.Name)"
            } else {
                $lines += "Radio:          $($model.Name) (Hamlib $($tbHamlib.Text), $($cbBaud.Text) baud)"
            }
            $lines += "Radio ports:    $ports"
            if ($ports -ne "hf") {
                $dw = $tbDirewolf.Text.Trim()
                $lines += "Direwolf:       $dw, PTT $($tbDirewolfPtt.Text), sound $($cbDirewolfAudio.Text) / $($cbDirewolfOut.Text)"
            }
            $lines += "Audio:          $($cbCapture.Text)"
            $dwPttText = Format-DirewolfPtt $tbDirewolfPtt.Text
            $ptt = if ($ports -eq "vhf") {
                       if ($dwPttText -match '^CM108\s+') { $dwPttText } else { "serial $dwPttText" }
                   } elseif ($rbHamlib.Checked) { "Hamlib/CAT" } else { "serial $($cbLine.Text)" }
            $ok = if ($ports -eq "vhf") { $S.DwPttOk } else { $S.PttOk }
            $tested = if ($ok) { "tested" } else { "NOT tested" }
            $lines += "PTT:            $ptt ($tested)"
        }
        $mesh = if ($chkMesh.Checked) { "on, your node $($tbNodeCall.Text) ($($tbNodeIp.Text), UDP RX $($tbNodePort.Text.Trim()))" } else { "off" }
        $lines += "MeshCom:        $mesh"
        $bbsInfo = if ($S.BbsForwarder) { $S.BbsForwarder } else { "off (own delivery)" }
        $lines += "BBS:            $bbsInfo (fixed, change in gnos.ini)"
        $S.MeshOn = $chkMesh.Checked
    }
    $lblSummary.Text = ($lines -join "`n")
    $lblSummary.Font = New-Object System.Drawing.Font("Consolas", 9)
}

# ------------------------------------------------------------------ Systemprüfung
function Add-CheckRow([string]$Name, [string]$Result, [string]$Level = "ok") {
    $item = New-Object System.Windows.Forms.ListViewItem($Name)
    [void]$item.SubItems.Add($Result)
    Write-SetupDebug "check: $Name = $Result [$Level]"
    $item.ForeColor = switch ($Level) { "ok" { $colOk } "warn" { $colWarn } "err" { $colErr } default { $colHint } }
    [void]$lvCheck.Items.Add($item)
    Pump
}

function Invoke-SystemCheck {
    Set-Busy $true "Checking the system ..."
    $lvCheck.Items.Clear()
    $S.OtherMissing = $false
    $S.MercuryMissing = $false
    $S.DirewolfMissing = $false
    $missing = $false
    try {
        if (-not [Environment]::Is64BitOperatingSystem) {
            Add-CheckRow "Windows" "32 bit - gnos-ng needs a 64-bit Windows" "err"
            $missing = $true; $S.OtherMissing = $true
        } else {
            $S.IsVm = $false
            try {
                $cs = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue
                if ($cs -and ($cs.Manufacturer -match 'innotek|VirtualBox' -or $cs.Model -match 'VirtualBox')) { $S.IsVm = $true }
            } catch { }
            $os = (Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue).Caption
            $vm = if ($S.IsVm) { ", VirtualBox VM" } else { "" }
            Add-CheckRow "Windows" "$os, 64 bit$vm"
        }
        if (-not (Test-Path (Join-Path $Root "gnos_ng\__main__.py"))) {
            Add-CheckRow "gnos-ng" "program files missing - extract the package completely" "err"
            $missing = $true; $S.OtherMissing = $true
        } else {
            Add-CheckRow "gnos-ng" "$Version in $Root"
        }

        $S.Python = Find-Python
        if ($S.Python) {
            $pyArgs = @($S.Python.Args) + @("-c", "import sys; print(sys.executable)")
            $r = Invoke-Hidden $S.Python.Exe $pyArgs 30
            $S.PythonExe = if ($r.Code -eq 0 -and $r.Output) { "$($r.Output[-1])".Trim() } else { $S.Python.Exe }
            Add-CheckRow "Python" "$($S.Python.Version)  ($($S.PythonExe))"
            $t = Invoke-Hidden $S.PythonExe @("-c", "import textual; print(textual.__version__)") 60
            $S.TextualOk = ($t.Code -eq 0)
            if ($S.TextualOk) {
                Add-CheckRow "Textual" "$($t.Output[-1])"
            } else {
                Add-CheckRow "Textual" "optional (only for --terminal)" "hint"
            }
        } else {
            Add-CheckRow "Python" "3.9 or newer not found" "err"
            Add-CheckRow "Textual" "-" "hint"
            $missing = $true; $S.OtherMissing = $true
        }

        $own = Get-ChildItem -Path $MercuryDir -Recurse -Filter "mercury.exe" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        $S.Mercury = if ($own) { $own.FullName } else { Find-MercuryInstalled "" }
        if ($S.Mercury) {
            Add-CheckRow "Mercury" $S.Mercury
        } else {
            Add-CheckRow "Mercury" "mercury.exe not found (needed for HF/both/auto, not for Direwolf-only)" "warn"
            $S.MercuryMissing = $true
        }

        if (Find-Direwolf) {
            Add-CheckRow "Direwolf" (Find-Direwolf)
            $S.DirewolfMissing = $false
        } else {
            Add-CheckRow "Direwolf" "not in the gnos folder (needed for VHF/UHF)" "warn"
            $S.DirewolfMissing = $true
        }

        $S.RadioDevices = @(Get-RadioPnpDevices)
        # Nur beim ersten Pruefen vorbelegen, nie eine Wahl ueberschreiben.
        # In einer VM ist das Funkgeraet nicht sichtbar: dann "voll".
        if (-not $S.ModePreset) {
            $S.ModePreset = $true
            $chkMeshOnly.Checked = ($S.RadioDevices.Count -eq 0 -and -not $S.IsVm)
        }
        if ($S.RadioDevices.Count -gt 0) {
            Add-CheckRow "Radio (USB)" (($S.RadioDevices | ForEach-Object { $_.FriendlyName } |
                Select-Object -Unique) -join "; ")
        } elseif ($S.IsVm) {
            Add-CheckRow "Radio (USB)" "not visible in the VM - COM/audio are passed through" "warn"
        } else {
            Add-CheckRow "Radio (USB)" "not detected (only needed for a full installation)" "hint"
        }

        $S.Cm108 = @(Find-Cm108Devices $S.PythonExe)
        $digirigFound = @(Get-DigirigDevices $S.Cm108)
        if ($digirigFound.Count -gt 0) {
            Add-CheckRow "Digirig Lite" "Digirig Lite found ($($digirigFound[0].Name))"
            $S.Civ = $null
            $S.PttMenu = $null
            Write-SetupDebug "CAT: skipped (Digirig Lite / CM108 detected)"
        } else {
            # No model name from Windows (VM, plain serial port): ask via CI-V.
            # (also gives the CAT port, needed to suggest the Direwolf PTT)
            $S.Civ = Find-CivRadio
            $S.PttMenu = $null
            if ($S.Civ) {
                Add-CheckRow "Radio (CAT)" "$($S.Civ.Model.Name) answers on $($S.Civ.Port)"
                $S.PttMenu = Get-RadioPttSettings $S.Civ
                if ($S.PttMenu) {
                    $problem = Get-RadioPttText $S.PttMenu
                    if ($problem) {
                        Add-CheckRow "PTT (radio menu)" "not ready - see message" "warn"
                        if ($chkFixMenu) { $chkFixMenu.Checked = $true }
                        Show-Warn $problem
                    } else {
                        Add-CheckRow "PTT (radio menu)" "USB SEND and DATA MOD are set"
                    }
                }
            } else {
                Write-SetupDebug "CAT: no Icom or Yaesu answered"
                $busyText = Get-CivBusyText
                if ($busyText) {
                    Add-CheckRow "Radio (CAT)" "$($script:CivBusyPorts -join ', ') in use by another program" "warn"
                    Write-SetupDebug "CI-V: $busyText"
                } else {
                    Add-CheckRow "Radio (CAT)" ("no Icom or Yaesu answered - no problem: choose your radio on the next page, " +
                                                "then the COM port and the PTT test") "hint"
                }
            }
        }

        $S.Upgrades = @(Find-GnosInstall | Where-Object { (Compare-GnosVersion $_.Version $Version) -le 0 })
        foreach ($ex in @($script:GnosExcluded)) {
            Add-CheckRow "Upgrade" "skipped: $ex" "hint"
        }
        $cbUpgrade.Items.Clear()
        foreach ($u in $S.Upgrades) {
            $call = if ($u.Callsign) { $u.Callsign } else { "no callsign" }
            [void]$cbUpgrade.Items.Add(("{0}   -   {1}   (v{2})" -f $u.Root, $call, $u.Version))
        }
        $S.Previous = @(Find-PreviousInstalls)
        $cbPrev.Items.Clear()
        foreach ($prev in $S.Previous) {
            [void]$cbPrev.Items.Add(("{0}   -   {1}   ({2:yyyy-MM-dd HH:mm})" -f $prev.Root, $prev.Callsign, $prev.Modified))
        }
        $ownIni = Join-Path $CfgDir "gnos.ini"
        if (Test-Path $ownIni) {
            Add-CheckRow "Configuration" "present ($ownIni) - backed up (.bak) on a new setup" "hint"
        }
        $rbUpgrade.Enabled = $true
        if ($S.Upgrades.Count -gt 0) {
            Add-CheckRow "Upgrade" "$($S.Upgrades.Count) found, newest: $($S.Upgrades[0].Root) (v$($S.Upgrades[0].Version))" "hint"
            $cbUpgrade.SelectedIndex = 0
            $cbUpgrade.Enabled = $true
            $btnBrowseUpgrade.Enabled = $true
            $rbUpgrade.Checked = $true
        } else {
            $unconf = @(Find-UnconfiguredGnosInstall)
            if ($unconf.Count -gt 0) {
                Add-CheckRow "Upgrade" "Found unconfigured gnos-ng ($($unconf[0].Root), v$($unconf[0].Version)) - not set up yet, use 'New setup'" "hint"
            }
            $cbUpgrade.Enabled = $false
            $btnBrowseUpgrade.Enabled = $false
        }
        $rbImport.Enabled = $true
        if ($S.Previous.Count -gt 0) {
            Add-CheckRow "Previous installation" "$($S.Previous.Count) found, newest: $($S.Previous[0].Root)" "hint"
            $cbPrev.SelectedIndex = 0
            $cbPrev.Enabled = ($rbImport.Checked)
            $btnBrowsePrev.Enabled = ($rbImport.Checked)
            if (-not $rbUpgrade.Checked -and -not (Test-Path $ownIni)) { $rbImport.Checked = $true }
            elseif (-not $rbUpgrade.Checked) { $rbNew.Checked = $true }
        } else {
            $cbPrev.Enabled = $false
            $btnBrowsePrev.Enabled = $false
            if (-not $rbUpgrade.Checked) { $rbNew.Checked = $true }
        }
    } finally {
        $btnFix.Visible = ($missing -or $S.MercuryMissing -or $S.DirewolfMissing) -and [Environment]::Is64BitOperatingSystem
        $S.CheckOk = -not $missing
        Set-Busy $false ""
        $btnNext.Focus() | Out-Null
        if ($missing) {
            $lblStatus.Text = "Parts are missing."
            $lblStatus.ForeColor = $colErr
        } else {
            $lblStatus.ForeColor = $colHint
        }
    }
}

function Install-Missing {
    Set-Busy $true "Installing missing parts ..."
    try {
        if (-not $S.Python) {
            if (Ask-YesNo "Install Python 3.12 from python.org now (for this user, needs internet)?") {
                $S.Python = Install-Python
            }
        }
        if ($S.Python -and -not $S.TextualOk) {
            $py = $S.Python.Exe
            if (Ask-YesNo "Install Textual via pip now (needs internet)?") {
                $lblStatus.Text = "Installing Textual ..."
                Invoke-Hidden $py (@($S.Python.Args) + @("-m", "ensurepip", "--upgrade")) 300 | Out-Null
                $r = Invoke-Hidden $py (@($S.Python.Args) + @("-m", "pip", "install", "--user", "--upgrade", "textual")) 600
                if ($r.Code -ne 0) {
                    Invoke-Hidden $py (@($S.Python.Args) + @("-m", "pip", "install", "--upgrade", "textual")) 600 | Out-Null
                }
            }
        }
        if (-not $S.Mercury) {
            if (Ask-YesNo "Download the official Mercury ZIP and extract it to `"$MercuryDir`"?") {
                $lblStatus.Text = "Downloading Mercury ..."
                Pump
                Get-MercuryZip | Out-Null
            }
        }
        if (-not (Find-Direwolf)) {
            if (Ask-YesNo "Download Direwolf and extract it into the gnos folder?") {
                $lblStatus.Text = "Downloading Direwolf ..."
                Pump
                Get-DirewolfZip | Out-Null
            }
        }
    } catch {
        Show-Error "Installation failed:`n`n$_"
    } finally {
        Set-Busy $false ""
    }
    Invoke-SystemCheck
}

# ------------------------------------------------------------------ Vorbelegung
function Initialize-StationPage {
    $models = @(Get-RadioModels)
    $cbModel.Items.Clear()
    foreach ($m in $models) {
        if ($m.Cm108) { [void]$cbModel.Items.Add($m.Name) }
        else { [void]$cbModel.Items.Add("$($m.Name)  (Hamlib $($m.Hamlib))") }
    }
    [void]$cbModel.Items.Add("Other radio (Hamlib number)")

    $S.Existing = Read-IniValues (Join-Path $CfgDir "gnos.ini")
    $S.ExistingMerc = Read-IniValues (Join-Path $CfgDir "mercury.ini")
    $call = Get-IniCallsign $S.Existing
    if ($call) { $tbCall.Text = $call }
    # Feste Vorgabe fuer BBS/Mailserver; vorhandene Werte aus alter gnos.ini uebernehmen.
    $S.BbsGateway = "DB0SEP-2"
    $S.BbsForwarder = "DB0SEP-2"
    $S.BbsHf = "DL4QB-2"
    $S.BbsNode = "DB0SEP-12"
    if ($S.Existing.ContainsKey("smtp.mailforwarder")) {
        $S.BbsForwarder = "$($S.Existing['smtp.mailforwarder'])".Trim().ToUpper()
        $S.BbsGateway = $S.BbsForwarder
    }
    if ($S.Existing.ContainsKey("smtp.gateway")) {
        $S.BbsGateway = "$($S.Existing['smtp.gateway'])".Trim().ToUpper()
    }
    if ($S.Existing.ContainsKey("smtp.mailforwarder_node")) {
        $S.BbsNode = "$($S.Existing['smtp.mailforwarder_node'])".Trim().ToUpper()
    }
    if ($S.Existing.ContainsKey("smtp.mailforwarder_hf")) {
        $S.BbsHf = "$($S.Existing['smtp.mailforwarder_hf'])".Trim().ToUpper()
    }
    if ($S.Existing.ContainsKey("meshcom.enabled")) {
        $chkMesh.Checked = ("$($S.Existing['meshcom.enabled'])" -match '^(yes|true|1|on)$')
    }
    if ($S.Existing["meshcom.node_ip"]) { $tbNodeIp.Text = $S.Existing["meshcom.node_ip"] }
    if ($S.Existing["meshcom.node_call"]) { $tbNodeCall.Text = $S.Existing["meshcom.node_call"] }
    $tbNodePort.Text = if ($S.Existing["meshcom.port"]) { $S.Existing["meshcom.port"].Trim() } else { "1799" }
    # HAMNET-Client aus der alten gnos.ini (Adresse, Port, Schluessel)
    if ("$($S.Existing['port:hamnet.modem'])" -eq "hamnet") {
        if ($S.Existing["port:hamnet.host"]) { $tbHamnetHost.Text = $S.Existing["port:hamnet.host"] }
        if ($S.Existing["port:hamnet.kiss_port"]) { $tbHamnetPort.Text = $S.Existing["port:hamnet.kiss_port"] }
        if ($S.Existing["port:hamnet.secret"]) { $tbHamnetKey.Text = $S.Existing["port:hamnet.secret"] }
    }

    # no preselection: only a detected radio or the one from mercury.ini
    $index = -1
    # by device name only Icom (Yaesu has no model name in Windows); Icom
    # entries come first in $models, so the index stays the same
    $detected = @(Find-DetectedModels $S.RadioDevices @(Get-IcomModels))
    if ($null -eq $S.Cm108) { $S.Cm108 = @(Find-Cm108Devices $S.PythonExe) }
    $hamlibOld = 0
    [void][int]::TryParse("$($S.ExistingMerc['ptt.hamlib_model'])", [ref]$hamlibOld)
    if ($detected.Count -ge 1) {
        $index = [array]::IndexOf(@($models | ForEach-Object { $_.Hamlib }), $detected[0].Hamlib)
        $lblDetected.Text = "detected: " + (($detected | ForEach-Object { $_.Name }) -join ", ")
    } elseif (@(Get-DigirigDevices $S.Cm108).Count -ge 1) {
        for ($mi = 0; $mi -lt $models.Count; $mi++) {
            if ($models[$mi].Cm108) { $index = $mi; break }
        }
        $lblDetected.Text = "Digirig Lite found"
        $cbPorts.SelectedIndex = 1
        Write-SetupDebug "station page: Digirig Lite preselected (index $index)"
    } elseif ($S.Civ) {
        $index = [array]::IndexOf(@($models | ForEach-Object { $_.Hamlib }), $S.Civ.Model.Hamlib)
        $lblDetected.Text = "detected on $($S.Civ.Port): $($S.Civ.Model.Name)"
    } elseif ($hamlibOld -gt 0) {
        $index = [array]::IndexOf(@($models | ForEach-Object { $_.Hamlib }), $hamlibOld)
        if ($index -lt 0) { $index = $models.Count; $tbHamlib.Text = "$hamlibOld" }
        $lblDetected.Text = "from existing mercury.ini"
    } else {
        $lblDetected.Text = "not detected - no problem, choose"
    }
    $cbModel.SelectedIndex = $index
    # radio ports follow the frequency read from the radio
    if ($S.Civ -and $S.Civ.Frequency -gt 0) {
        $cbPorts.SelectedIndex = $(if ($S.Civ.Frequency -lt 30000000) { 0 } else { 1 })
        $lblDetected.Text = "detected on $($S.Civ.Port): $($S.Civ.Model.Name), $([math]::Round($S.Civ.Frequency / 1e6, 3)) MHz"
        Write-SetupDebug "radio ports preselected from $($S.Civ.Frequency) Hz: $(Get-PortsValue)"
    }
    Update-ModelFields
    # Yaesu: the baud rate it answered at (CAT RATE in its menu) wins
    if ($S.Civ -and $S.Civ.Vendor -eq "yaesu") { $cbBaud.Text = "$($S.Civ.Baud)" }
    if ($S.ExistingMerc["ptt.hamlib_serial_speed"] -and $detected.Count -eq 0 -and -not $S.Civ) {
        $cbBaud.Text = $S.ExistingMerc["ptt.hamlib_serial_speed"]
    }
}

function Initialize-AudioPage {
    if ($S.Audio) { return $true }
    if (-not (Stop-RunningMercury)) { return $false }
    Set-Busy $true "Detecting sound cards (mercury -z) ..."
    try {
        $r = Invoke-Hidden $S.Mercury @("-z") 60 (Split-Path $S.Mercury -Parent)
        $parsed = ConvertFrom-MercuryDevices $r.Output
        New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
        [IO.File]::WriteAllLines((Join-Path $DataDir "mercury-devices.txt"), [string[]]$parsed.Raw, $Utf8NoBom)
        $audio = $parsed.Devices
        if ($audio.playback.Count -eq 0 -or $audio.capture.Count -eq 0) {
            Show-Error ("No sound cards detected.`n`nPlease connect the radio via USB, " +
                        "switch it on and check the driver.`n`nOutput of mercury -z: var\mercury-devices.txt")
            return $false
        }
        $S.Audio = $audio
        $usbPattern = 'IC-7100|IC-7300|IC-7610|IC-705|IC-9700|USB Audio|CODEC|SignaLink|USB.*Audio'
        $S.Capture = @($audio.capture)
        $S.Playback = @($audio.playback)
        $cbCapture.Items.Clear(); $cbPlayback.Items.Clear()
        foreach ($d in $S.Capture) { [void]$cbCapture.Items.Add($d.Name) }
        foreach ($d in $S.Playback) { [void]$cbPlayback.Items.Add($d.Name) }
        $oldIn = "$($S.ExistingMerc['main.input_device_name'])"
        $oldOut = "$($S.ExistingMerc['main.output_device_name'])"
        $ci = Find-Index $S.Capture $oldIn $usbPattern
        $pi = Find-Index $S.Playback $oldOut $usbPattern
        $cbCapture.SelectedIndex = $ci
        $cbPlayback.SelectedIndex = $pi
        $usbFound = ($S.Capture | Where-Object { $_.Name -match $usbPattern }) -and
                    ($S.Playback | Where-Object { $_.Name -match $usbPattern })
        if (-not $usbFound) {
            $lblAudioHint.ForeColor = $colWarn
            if ($S.IsVm) {
                $lblAudioHint.Text = "VM: no USB sound card visible. The virtual card is used - " +
                                     "the host audio must be routed to the radio's USB codec."
            } else {
                $lblAudioHint.Text = "No USB audio codec found. Connect the radio via USB " +
                                     "or choose an internal device on purpose."
            }
        } else {
            $lblAudioHint.ForeColor = $colHint
            $lblAudioHint.Text = "The radio's USB audio was preselected."
        }

        $S.Com = @(Get-ComChoices)
        $cbCom.Items.Clear()
        foreach ($c in $S.Com) {
            $txt = if ($c.Name) { "$($c.Port)   $($c.Name)" } else { $c.Port }
            [void]$cbCom.Items.Add($txt)
        }
        if ($S.Com.Count -eq 0) {
            $lblComHint.Text = "No COM port found - PTT is not possible without a serial port."
            $lblComHint.ForeColor = $colErr
        } else {
            $oldPort = "$($S.ExistingMerc['ptt.device'])"
            $sel = -1
            for ($i = 0; $i -lt $S.Com.Count; $i++) { if ($S.Com[$i].Port -ieq $oldPort) { $sel = $i } }
            if ($sel -lt 0) {
                for ($i = 0; $i -lt $S.Com.Count; $i++) {
                    if ($S.Com[$i].Usb -and $S.Com[$i].Name -match 'IC-|CP210|Silicon') { $sel = $i; break }
                }
            }
            if ($sel -lt 0) {
                for ($i = 0; $i -lt $S.Com.Count; $i++) { if ($S.Com[$i].Usb) { $sel = $i; break } }
            }
            if ($sel -lt 0) { $sel = 0 }
            # the port on which the radio answered over CAT wins
            if ($S.Civ) {
                for ($k = 0; $k -lt $S.Com.Count; $k++) {
                    if ($S.Com[$k].Port -eq $S.Civ.Port) { $sel = $k }
                }
                $cbBaud.Text = "$($S.Civ.Baud)"
            }
            $cbCom.SelectedIndex = $sel
            Write-SetupDebug "CAT port preselected: $($cbCom.Text), baud $($cbBaud.Text)"
            if (-not ($S.Com | Where-Object { $_.Usb })) {
                $lblComHint.ForeColor = $colWarn
                $lblComHint.Text = if ($S.IsVm) { "VM: no USB COM visible; the passed-through port is usually COM1." }
                                   else { "No USB serial port found." }
            } else {
                $lblComHint.ForeColor = $colHint
                $lblComHint.Text = if ($S.Civ -and $S.Civ.Vendor -eq "yaesu") {
                    "Yaesu: CAT on the 'Enhanced' COM port, PTT (RTS) on the 'Standard' one."
                } else { "IC-7100: CI-V/CAT is on the first of the two USB COM ports (Silicon Labs CP210x)." }
            }
        }
        if ("$($S.ExistingMerc['ptt.method'])" -eq "serial") { $rbSerial.Checked = $true } else { $rbHamlib.Checked = $true }
        $cbLine.SelectedIndex = if ("$($S.ExistingMerc['ptt.line'])" -eq "dtr") { 1 } else { 0 }
        Update-PttFields
        return $true
    } finally {
        Set-Busy $false ""
    }
}

function Find-Index($List, [string]$Name, [string]$Pattern) {
    $arr = @($List)
    if ($Name) {
        for ($i = 0; $i -lt $arr.Count; $i++) { if ($arr[$i].Name -eq $Name) { return $i } }
    }
    for ($i = 0; $i -lt $arr.Count; $i++) { if ($arr[$i].Name -match $Pattern) { return $i } }
    return 0
}

# ------------------------------------------------------------------ Schreiben
function Backup-Config {
    if ($S.BackedUp) { return }
    foreach ($name in @("gnos.ini", "mercury.ini")) {
        $f = Join-Path $CfgDir $name
        if (Test-Path $f) {
            Copy-Item $f "$f.bak" -Force
            Write-Log "Backup: $f.bak"
        }
    }
    $S.BackedUp = $true
}

function Save-MercuryIni {
    Backup-Config
    $model = Get-SelectedModel
    $method = if ($rbHamlib.Checked) { "hamlib" } else { "serial" }
    $port = $S.Com[$cbCom.SelectedIndex].Port
    $line = if ($cbLine.Text) { $cbLine.Text } else { "rts" }
    $baud = $cbBaud.Text.Trim()
    $path = Join-Path $CfgDir "mercury.ini"
    Write-MercuryIni $path $S.Capture[$cbCapture.SelectedIndex] $S.Playback[$cbPlayback.SelectedIndex] `
        $port $line $method "$($model.Hamlib)" $baud
    return $path
}

function Invoke-PttTest {
    if ($cbCom.SelectedIndex -lt 0) { Show-Warn "Please choose a COM port."; return }
    if (-not (Test-StationInput)) { return }
    if (-not (Stop-RunningMercury)) { return }
    $ini = Save-MercuryIni
    $lblPtt.Text = "Transmitting about 1 second ..."
    $lblPtt.ForeColor = $colWarn
    Set-Busy $true "PTT test running ..."
    $btnPtt.Enabled = $false
    try {
        $r = Invoke-Hidden $S.Mercury @("-C", $ini, "-Q") 45 (Split-Path $S.Mercury -Parent)
        Write-Log ("PTT test: " + ($r.Output -join " | "))
    } finally {
        $btnPtt.Enabled = $true
        Set-Busy $false ""
    }
    if ($r.Code -eq 0) {
        if (Ask-YesNo "Did the radio transmit (TX indicator)?") {
            $S.PttOk = $true
            $lblPtt.Text = "PTT OK - the radio keyed up."
            $lblPtt.ForeColor = $colOk
            Write-Log "PTT confirmed."
            return
        }
        $lblPtt.Text = "Not confirmed - check COM port, line and the USB Send menu."
    } else {
        $tail = ($r.Output | Select-Object -Last 6) -join "`n"
        $lblPtt.Text = "PTT test failed (code $($r.Code))."
        Show-Warn "The PTT test failed (code $($r.Code)).`n`n$tail`n`nCheck COM port, method and baud rate."
    }
    $lblPtt.ForeColor = $colErr
    $S.PttOk = $false
}

function Test-StationInput {
    $call = $tbCall.Text.Trim().ToUpper()
    if (-not (Test-Callsign $call 6)) {
        Show-Warn "Invalid callsign: '$call'`n`nMust contain letters and a digit (example: DL1ABC-1)."
        return $false
    }
    if (-not (Test-StationCallsign $call)) {
        Show-Warn "Enter a station callsign with SSID 0-15. SSID 7 is reserved for mail.`n`nCallsign: '$call'."
        return $false
    }
    $n = 0
    $ports = Get-PortsValue
    if (-not (Test-NoRadio) -and $ports -ne "vhf" -and $cbModel.SelectedIndex -lt 0) {
        Show-Warn "Please choose your radio."
        return $false
    }
    if ((Test-NoRadio) -or $ports -eq "vhf") {
        # kein Mercury/CAT: Hamlib/Baud entfallen (Direwolf nutzt serielle PTT)
    } elseif (-not [int]::TryParse($tbHamlib.Text.Trim(), [ref]$n) -or $n -le 0) {
        Show-Warn "Please enter a valid Hamlib model number (e.g. 3070 for IC-7100)."
        return $false
    }
    $baud = 0
    if ((Test-NoRadio) -or $ports -eq "vhf") {
    } elseif (-not [int]::TryParse($cbBaud.Text.Trim(), [ref]$baud) -or $baud -le 0) {
        Show-Warn "Please enter a valid baud rate (e.g. 19200)."
        return $false
    }
    if (-not $chkMeshOnly.Checked) {
        if (-not $tbHamnetHost.Text.Trim() -or $tbHamnetHost.Text.Trim() -match "\s") {
            Show-Warn "Please enter the address of the central station (name or IP, e.g. dl4qb.ikev2.hamnet.cloud or 192.168.1.10)."
            return $false
        }
        $hp = 0
        if (-not [int]::TryParse($tbHamnetPort.Text.Trim(), [ref]$hp) -or $hp -lt 1 -or $hp -gt 65535) {
            Show-Warn "Invalid HAMNET port: '$($tbHamnetPort.Text.Trim())' (default 8093)."
            return $false
        }
    }
    if ($chkMesh.Checked) {
        $ip = $null
        if (-not [Net.IPAddress]::TryParse($tbNodeIp.Text.Trim(), [ref]$ip)) {
            Show-Warn "Please enter the IP of YOUR MeshCom node."
            return $false
        }
        if (-not (Test-Callsign $tbNodeCall.Text.Trim() 7)) {
            Show-Warn "Please enter the callsign of YOUR MeshCom node (e.g. DF4QB-1)."
            return $false
        }
        $mp = 0
        if (-not [int]::TryParse($tbNodePort.Text.Trim(), [ref]$mp) -or $mp -lt 1 -or $mp -gt 65535) {
            Show-Warn "Invalid MeshCom UDP port: '$($tbNodePort.Text.Trim())' (default 1799)."
            return $false
        }
        # Live 22.11.: own node IP, callsign left at DB0SEP-12 -> gnos
        # dropped all DMs to the own node.  The BBS node belongs to the BBS.
        if ($S.BbsNode -and $tbNodeIp.Text.Trim() -ne "192.168.1.50" -and
                $tbNodeCall.Text.Trim().ToUpper() -eq $S.BbsNode) {
            $answer = [System.Windows.Forms.MessageBox]::Show($form,
                ("Your node IP is $($tbNodeIp.Text.Trim()), but the node callsign is " +
                 "$($tbNodeCall.Text.Trim().ToUpper()) - that is the node of the BBS " +
                 "(192.168.1.50).`n`nPlease enter the callsign of YOUR node at this IP " +
                 "(e.g. DF4QB-1).`n`n" +
                 "Continue with $($tbNodeCall.Text.Trim().ToUpper()) anyway?"),
                "gnos-ng Setup", [System.Windows.Forms.MessageBoxButtons]::YesNo,
                [System.Windows.Forms.MessageBoxIcon]::Warning)
            if ($answer -ne [System.Windows.Forms.DialogResult]::Yes) {
                $tbNodeCall.Focus() | Out-Null
                return $false
            }
        }
    }
    if (-not (Test-NoRadio) -and $ports -ne "hf") {
        if (-not (Find-Direwolf)) {
            Show-Warn ("Direwolf is missing in the gnos folder. Please use 'Install missing parts' " +
                       "on the first page.")
            return $false
        }
    }
    return $true
}

function Initialize-DirewolfAudio {
    $w = Get-WaveDevices
    $cmAudio = $null
    if ((Test-IsCm108Model (Get-SelectedModel)) -and @($S.Cm108).Count -ge 1) {
        $cmAudio = Get-Cm108AudioIndices $S.Cm108[0] $w.Inputs $w.Outputs
        Write-SetupDebug "Direwolf CM108 audio indices: in=$($cmAudio.Input) out=$($cmAudio.Output) (card='$($S.Cm108[0].Card)')"
    }
    $pairs = @(
        @($cbDirewolfAudio, $w.Inputs, $(if ($cmAudio) { $cmAudio.Input } else { -1 })),
        @($cbDirewolfOut, $w.Outputs, $(if ($cmAudio) { $cmAudio.Output } else { -1 }))
    )
    foreach ($pair in $pairs) {
        $combo = $pair[0]; $names = @($pair[1]); $forcedIdx = [int]$pair[2]
        if ($combo.Items.Count -gt 0) { continue }
        foreach ($n in $names) { [void]$combo.Items.Add($n) }
        $combo.SelectedIndex = if ($forcedIdx -ge 0) { $forcedIdx } else { Find-RadioAudio $names }
        Write-SetupDebug "Direwolf sound preselected: $($combo.Text)"
    }
    if ($w.Inputs.Count -eq 0 -or $w.Outputs.Count -eq 0) {
        Show-Warn ("Windows shows no sound card for input and output. Connect the radio by USB " +
                   "(or the sound interface) and start the setup again.")
    }
}

function Initialize-DirewolfPtt {
    $names = @(Get-SerialPortNames)
    $current = $tbDirewolfPtt.Text
    $tbDirewolfPtt.Items.Clear()
    foreach ($dev in @($S.Cm108)) {
        [void]$tbDirewolfPtt.Items.Add("CM108 $($dev.Gpio) $($dev.Hid)")
    }
    foreach ($n in $names) {
        [void]$tbDirewolfPtt.Items.Add("$n DTR")
        [void]$tbDirewolfPtt.Items.Add("$n RTS")
    }
    $isCm108 = Test-IsCm108Model (Get-SelectedModel)
    if ($isCm108 -and @($S.Cm108).Count -ge 1) {
        # CM108-Geraet hat Vorrang vor COM-Ports
        if (-not $current -or ($current.Trim() -notmatch '^(?i)CM108\s+')) {
            $current = "CM108 $($S.Cm108[0].Gpio) $($S.Cm108[0].Hid)"
        }
    } elseif (-not $current) {
        # an existing direwolf.conf of this folder wins over the suggestion
        $conf = Join-Path $CfgDir "direwolf.conf"
        if (Test-Path $conf) {
            $m = Select-String -Path $conf -Pattern '^\s*PTT\s+(COM[0-9]+\s+(RTS|DTR)|CM108\s+[1-8]\s+\S+)\s*$' |
                Select-Object -First 1
            if ($m) { $current = Format-DirewolfPtt $m.Matches[0].Groups[1].Value }
        }
        # with two radios ("both") the detected one need not be the VHF radio
        if (-not $current -and (Get-PortsValue) -ne "both") {
            $current = Get-PttFromSettings $S.PttMenu $S.Civ $names
            if (-not $current) { $current = Get-DirewolfPttSuggestion $S.Civ $names }
        }
    }
    $tbDirewolfPtt.Text = $current
    Write-SetupDebug "Direwolf PTT preselected: '$current' (ports: $($names -join ', '), cm108: $(@($S.Cm108).Count))"
}

function Invoke-DirewolfPttTest {
    if (-not (Ask-YesNo ("The test keys the transmitter for a moment (a few short times at most). " +
                         "Antenna or dummy load connected, gnos closed?"))) { return }
    $names = @(Get-SerialPortNames)
    $found = ""
    $pttVal = Format-DirewolfPtt $tbDirewolfPtt.Text
    $isCm108Ptt = ($pttVal -match '^CM108\s+([1-8])\s+(.+)$')
    $cm108Gpio = if ($isCm108Ptt) { [int]$matches[1] } else { 0 }
    $cm108Hid = if ($isCm108Ptt) { $matches[2].Trim() } else { "" }
    Write-SetupDebug "PTT test clicked; field '$($tbDirewolfPtt.Text)', CAT $(Get-CivSetting $S.Civ)"
    if (-not $isCm108Ptt -and -not (Test-IsCm108Model (Get-SelectedModel)) -and $S.Civ) {
        $S.PttMenu = Get-RadioPttSettings $S.Civ
        $problem = Get-RadioPttText $S.PttMenu
        if ($problem -and $chkFixMenu.Checked -and $S.PttMenu) {
            $fix = Set-RadioPttSettings $S.Civ $S.PttMenu (Format-DirewolfPtt $tbDirewolfPtt.Text) @(Get-SerialPortNames)
            if ($fix -and $fix.Ok) {
                $S.PttMenu = Get-RadioPttSettings $S.Civ
                $problem = Get-RadioPttText $S.PttMenu
                Write-SetupDebug "radio menu fix before PTT test: $($fix.Message)"
            }
        }
        if ($problem) { Show-Warn $problem; return }
    }
    Set-Busy $true "Testing the PTT ..."
    try {
        if ($isCm108Ptt) {
            Send-Cm108Ptt $cm108Hid $cm108Gpio 1000
            if (Ask-YesNo "Did the radio transmit?") { $found = "CM108 $cm108Gpio $cm108Hid" }
        } elseif (Test-IsCm108Model (Get-SelectedModel)) {
            Show-Warn "Please choose the CM108 PTT entry first."
            return
        } else {
            if (-not $S.Civ) { $S.Civ = Find-CivRadio }
            if ($S.Civ -and $S.Civ.Vendor -ne "yaesu" -and (Get-PortsValue) -ne "both") {
                $found = Find-DirewolfPtt $S.Civ $names
            } elseif ($pttVal -match '^(COM[0-9]+)\s+(RTS|DTR)$') {
                $name = $matches[1]; $signal = $matches[2]
                Send-SerialPtt $name $signal
                if (Ask-YesNo "Did the radio transmit?") { $found = "$name $signal" }
            } else {
                Show-Warn "Please choose the COM port and line first."
                return
            }
        }
    } finally {
        Set-Busy $false ""
    }
    Write-SetupDebug "PTT test result: '$found'"
    $fromMenu = ""
    if (-not $isCm108Ptt -and -not $found -and $S.Civ) { $fromMenu = Get-PttFromSettings $S.PttMenu $S.Civ $names }
    # the radio did not report TX: let the operator check the TX lamp
    $chosen = Format-DirewolfPtt $tbDirewolfPtt.Text
    if (-not $isCm108Ptt -and -not $found -and $S.Civ -and $chosen -match '^(COM[0-9]+)\s+(RTS|DTR)$') {
        $name = $matches[1]; $signal = $matches[2]
        if (Ask-YesNo ("The radio did not report a transmission. Key $chosen once more for about a " +
                       "second and watch the radio?")) {
            Send-SerialPtt $name $signal 1000
            if (Ask-YesNo "Did the radio transmit (TX lamp)?") { $found = $chosen }
            Write-SetupDebug "PTT check by operator: '$found'"
        }
    }
    if ($found) {
        $tbDirewolfPtt.Text = $found
        $S.DwPttOk = $true
        $lblDwPtt.Text = "OK: transmits with $found"
        $lblDwPtt.ForeColor = $colOk
    } else {
        $S.DwPttOk = $false
        $lblDwPtt.Text = "Not confirmed."
        $lblDwPtt.ForeColor = $colErr
        if ($fromMenu -and $fromMenu -eq $chosen) {
            Show-Info ("The test could not confirm the transmission, but $fromMenu matches the " +
                       "setting of the radio. You can continue; check it in gnos with the beacon.")
            return
        }
        if ($isCm108Ptt) {
            Show-Warn "The radio did not transmit. Check the Digirig Lite cable and HID device, then test again."
        } else {
            Show-Warn ("The radio did not transmit.`n`nIn the radio menu set 'USB SEND' to DTR (or RTS), " +
                       "close other programs using the COM ports and test again.")
        }
    }
}

function Test-DirewolfInput {
    $ports = Get-PortsValue
    if (-not (Test-NoRadio) -and $ports -ne "hf") {
        if (-not (Test-DirewolfPtt $tbDirewolfPtt.Text)) {
            Show-Warn "Direwolf PTT must be 'COMx RTS', 'COMx DTR', or 'CM108 <gpio> <hid>'."
            return $false
        }
        if ($cbDirewolfAudio.SelectedIndex -lt 0 -or $cbDirewolfOut.SelectedIndex -lt 0) {
            Show-Warn "Please choose the sound card of the radio (input and output)."
            return $false
        }
    }
    return $true
}

function Test-MercuryStart {
    if (Test-Port 8300) {
        Add-Progress "   Mercury already runs on port 8300 - test start skipped."
        return $true
    }
    $outLog = Join-Path $DataDir "mercury.out.log"
    $errLog = Join-Path $DataDir "mercury.err.log"
    $proc = Start-Process -FilePath $S.Mercury -ArgumentList @("-C", "`"$(Join-Path $CfgDir 'mercury.ini')`"") `
        -WorkingDirectory (Split-Path $S.Mercury -Parent) -WindowStyle Hidden `
        -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
    $ok = $false
    for ($i = 0; $i -lt 60; $i++) {
        Wait-Pump 250
        if (Test-Port 8300) { $ok = $true; break }
        if ($proc.HasExited) { break }
    }
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    if ($ok) {
        Add-Progress "   Mercury starts and opens port 8300."
    } else {
        $tail = @()
        if (Test-Path $errLog) { $tail = @(Get-Content $errLog -Tail 4) }
        Add-Progress "   WARNING: Mercury did not open port 8300. Logs: var\mercury.*.log"
        foreach ($t in $tail) { Add-Progress "     $t" }
    }
    return $ok
}

function Write-SetupChoices {
    Write-SetupDebug "---- choices ----"
    Write-SetupDebug "mode $($S.Mode); mesh only $($chkMeshOnly.Checked); call $($tbCall.Text); ports $(Get-PortsValue)"
    Write-SetupDebug "radio $($cbModel.Text); CAT $(Get-CivSetting $S.Civ); Hamlib $($tbHamlib.Text) $($cbBaud.Text)"
    Write-SetupDebug "Mercury audio in '$($cbCapture.Text)' out '$($cbPlayback.Text)'; COM '$($cbCom.Text)' line $($cbLine.Text); PTT tested $($S.PttOk)"
    Write-SetupDebug "Direwolf PTT '$($tbDirewolfPtt.Text)' tested $($S.DwPttOk); sound in $($cbDirewolfAudio.SelectedIndex) '$($cbDirewolfAudio.Text)' out $($cbDirewolfOut.SelectedIndex) '$($cbDirewolfOut.Text)'"
    # nie das Passwort, nur ob eines eingegeben wurde
    Write-SetupDebug "web $(Get-WebMode); new password entered $([bool]$tbWebPw.Text)"
}

function Invoke-Install {
    Write-SetupChoices
    Set-Busy $true "Installing ..."
    $btnCancel.Enabled = $false
    $chkShortcut.Enabled = $false; $chkFirewall.Enabled = $false; $chkStart.Enabled = $false
    $cbWeb.Enabled = $false; $tbWebPw.Enabled = $false; $tbWebPw2.Enabled = $false
    $tbLog.Clear()
    $warnings = 0
    # Ohne Mercury: neu "nur MeshCom" oder Uebernahme einer solchen
    # Installation (die hat keine mercury.ini; live 22.11.: Uebernahme
    # schlug fehl, Neueinrichtung setzte Standardwerte).
    $prevMeshOnly = ($S.Mode -eq "import" -and [bool]$S.Previous[$cbPrev.SelectedIndex].MeshOnly)
    $prevRoot = if ($S.Mode -eq "import") { $S.Previous[$cbPrev.SelectedIndex].Root } else { "" }
    $prevNoMercury = ($S.Mode -eq "import" -and [bool]$S.Previous[$cbPrev.SelectedIndex].NoMercury)
    $portsValue = if ($S.Mode -eq "import" -or (Test-NoRadio)) { "hf" } else { Get-PortsValue }
    $direwolfOnly = ($portsValue -eq "vhf" -and $S.Mode -ne "import")
    $noMercury = ((Test-NoRadio) -and $S.Mode -ne "import") -or $prevNoMercury -or $direwolfOnly
    $direwolfConf = Join-Path $CfgDir "direwolf.conf"
    $direwolfCommand = ""
    $mercuryCommand = ""
    try {
        if ($S.Mode -eq "upgrade") {
            $u = $S.Upgrades[$cbUpgrade.SelectedIndex]
            $normU = [IO.Path]::GetFullPath($u.Root).TrimEnd('\')
            $runningU = @(Get-Process -Name "gnos-ng", "python" -ErrorAction SilentlyContinue | Where-Object {
                try { $_.Path -and $_.Path.StartsWith($normU, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
            })
            if ($runningU.Count -gt 0) {
                if (-not (Ask-YesNo ("gnos-ng is running in the background ($($u.Root)).`n`n" +
                                      "Quit gnos in the web interface, then continue - or click Yes to stop it now?"))) {
                    throw "Quit gnos in the web interface, then continue."
                }
            }
            Add-Progress "1. Upgrading $($u.Root) ($($u.Version) -> $Version) ..."
            $res = Invoke-GnosUpgrade -SourceRoot $Root -TargetRoot $u.Root -StopRunning
            Add-Progress "   Backup: $($res.BackupPath)"
            Add-Progress "   Config: $($res.IniPath)"
            $webAfter = Get-WebSettings $res.IniPath
            Add-Progress "   Web interface: $($webAfter.Mode) (opens in browser)"
            if ($res.MigrationOk) {
                Add-Progress "   Settings: $($res.MigrationNewKeys) new keys added"
            } else {
                Add-Progress "   WARNING: Settings migration failed (backup: $($res.BackupPath)): $($res.MigrationError)"
            }
            # ab 0.42.0: Freigaben portbasiert (gelten nach Selbst-Updates in neue Ordner)
            if (Convert-GnosFirewallToPortRules $u.Root) {
                Add-Progress "   Firewall: MeshCom/web rules are port based (valid after self-updates)"
            } else {
                Add-Progress "   Firewall: rules not changed (administrator rights declined)"
            }
            if ($res.HamnetNoKey) {
                Add-Progress "   HAMNET: no key set (optional - only needed if the server requires one)"
            }
            # UKW/UHF: Geraet auf FM-D mit breitestem Filter stellen (nie fatal).
            Set-GnosRadioPacketFm -PythonExe $S.PythonExe -IniPath $res.IniPath
            $S.LaunchRoot = $u.Root
            $S.Done = $true
            $S.ExitCode = 0
            Add-Progress ""
            Add-Progress "Done."
            $btnNext.Text = "Close"
            $btnCancel.Enabled = $false
            $lblStatus.Text = "gnos-ng is upgraded."
            $lblStatus.ForeColor = $colOk
            return
        }
        New-Item -ItemType Directory -Force -Path $CfgDir, $DataDir, (Join-Path $DataDir "received") | Out-Null
        $hadConfig = Test-Path -LiteralPath (Join-Path $CfgDir "gnos.ini")
        $isFreshInstall = ($S.Mode -ne "import") -and (-not $hadConfig)
        if ($S.Mode -eq "upgrade") {
        $u = $S.Upgrades[$cbUpgrade.SelectedIndex]
        $lines += "Upgrade:        $($u.Root)"
        $lines += "Version:        $($u.Version) -> $Version"
        $lines += "Callsign:       $($u.Callsign)"
        $lines += "Config/Data:    kept (backup ZIP + missing keys + HAMNET port)"
    } elseif ($S.Mode -eq "import") {
            $prev = $S.Previous[$cbPrev.SelectedIndex]
            Add-Progress "1. Taking over the settings from $($prev.Root)"
            foreach ($f in @(Import-PreviousInstall $prev.Root)) { Add-Progress "   $f" }
            if ($prevNoMercury) {
                Add-Progress "   no mercury.ini needed"
            } elseif (-not (Test-Path (Join-Path $CfgDir "mercury.ini"))) {
                throw "The previous installation has no etc\mercury.ini. Please choose 'New setup'."
            }
        } else {
            if ($chkHamnetOnly.Checked) {
                Add-Progress "1. Hamnet only: no radio, no mercury.ini"
            } elseif ((Test-NoRadio)) {
                Add-Progress "1. MeshCom only: no radio, no mercury.ini"
            } elseif ($direwolfOnly) {
                Add-Progress "1. VHF/UHF only: no Mercury, writing etc\direwolf.conf"
                Write-DirewolfConf $direwolfConf $tbCall.Text.Trim().ToUpper() "$($cbDirewolfAudio.SelectedIndex) $($cbDirewolfOut.SelectedIndex)" (Format-DirewolfPtt $tbDirewolfPtt.Text) $S.IsVm $(Get-GuiAx25Baud)
                $direwolfCommand = "`"$($tbDirewolf.Text.Trim())`" -c `"$direwolfConf`" -t 0"
            } else {
                Add-Progress "1. Writing etc\mercury.ini"
                Save-MercuryIni | Out-Null
                if ($portsValue -ne "hf") {
                    Add-Progress "   Writing etc\direwolf.conf"
                    Write-DirewolfConf $direwolfConf $tbCall.Text.Trim().ToUpper() "$($cbDirewolfAudio.SelectedIndex) $($cbDirewolfOut.SelectedIndex)" (Format-DirewolfPtt $tbDirewolfPtt.Text) $S.IsVm $(Get-GuiAx25Baud)
                    $direwolfCommand = "`"$($tbDirewolf.Text.Trim())`" -c `"$direwolfConf`" -t 0"
                }
                if ($portsValue -eq "auto") {
                    $mercuryCommand = "`"$($S.Mercury)`" -C `"$(Join-Path $CfgDir 'mercury.ini')`""
                }
            }
            # Daten aus dem alten AppData-Layout uebernehmen, falls vorhanden.
            $oldDataDir = Join-Path $env:LOCALAPPDATA "gnos-ng"
            if (Test-Path $oldDataDir) {
                foreach ($name in @("mailbox.db", "mheard.json")) {
                    $oldFile = Join-Path $oldDataDir $name
                    $newFile = Join-Path $DataDir $name
                    if ((Test-Path $oldFile) -and -not (Test-Path $newFile)) {
                        Copy-Item -LiteralPath $oldFile -Destination $newFile -Force -ErrorAction SilentlyContinue
                        Add-Progress "   taken over: $name from $oldDataDir"
                    }
                }
            }
            Add-Progress "   Writing etc\gnos.ini"
            $S.Web = Get-WebSettings (Join-Path $CfgDir "gnos.ini")
            $gw = $S.BbsGateway
            $fwd = $S.BbsForwarder
            $fwdHf = $S.BbsHf
            $fwdNode = $S.BbsNode
            Write-GnosIni -Path (Join-Path $CfgDir "gnos.ini") -Callsign $tbCall.Text -DataDir $DataDir `
                -Gateway $gw -Forwarder $fwd -ForwarderHf $fwdHf -ForwarderNode $fwdNode -MeshEnabled $chkMesh.Checked -MeshNodeIp $tbNodeIp.Text.Trim() `
                -MeshNodeCall $tbNodeCall.Text.Trim().ToUpper() -MeshNodePort $tbNodePort.Text.Trim() -MeshOnly $chkMeshOnly.Checked `
                -HamnetOnly $chkHamnetOnly.Checked -HamnetHost $(if (-not $chkMeshOnly.Checked) { $tbHamnetHost.Text.Trim() } else { "" }) `
                -HamnetPort $tbHamnetPort.Text.Trim() -HamnetKey $tbHamnetKey.Text `
                -Ports $portsValue -MercuryCommand $mercuryCommand -DirewolfCommand $direwolfCommand -Civ (Get-CivSetting $S.Civ) -Ax25Baud (Get-GuiAx25Baud)
            # UKW/UHF auf FM-D (breitester Filter), Kurzwelle auf USB-D
            # (mind. 3 kHz); beide per CAT, nie fatal.
            if (-not $chkMeshOnly.Checked -and -not $chkHamnetOnly.Checked) {
                Set-GnosRadioPacketFm -PythonExe $S.PythonExe -Civ (Get-CivSetting $S.Civ) -Rig "127.0.0.1:4532" -Ports $portsValue
            }
        }

        # Weboberflaeche: Wahl und Passwort-Hash in etc\gnos.ini (bei Uebernahme
        # bringt die alte gnos.ini Port und Hash mit)
        $iniPath = Join-Path $CfgDir "gnos.ini"
        $webMode = Get-WebMode
        $webHash = if ($S.Web) { $S.Web.Hash } else { "" }
        if ($webMode -ne "off" -and $tbWebPw.Text) {
            $webHash = Get-WebPasswordHash $S.PythonExe $tbWebPw.Text
            if (-not $webHash) { $warnings++; Add-Progress "   WARNING: web password not stored; the default 'admin' applies - change it in the browser (Settings)." }
        }
        $tbWebPw.Text = ""; $tbWebPw2.Text = ""
        $webPwChangeReq = if ($webHash) {
            "no"
        } elseif ($isFreshInstall) {
            "yes"
        } elseif ($S.Web -and $S.Web.PasswordChangeRequired) {
            "yes"
        } else {
            "no"
        }
        Set-GnosWebSettings $iniPath $webMode $webHash $webPwChangeReq
        $webInfo = Get-WebSettings $iniPath
        $webCertRes = $null
        if ($webMode -ne "off" -and $webInfo.Https) {
            $webCertRes = Install-GnosWebCert $S.PythonExe $CfgDir
        }
        $webPort = $webInfo.Port
        $webProto = if ($webInfo.Https) { "https" } else { "http" }
        switch ($webMode) {
            "local" { Add-Progress "   Web interface: ${webProto}://127.0.0.1:$webPort/" }
            "lan" { Add-Progress "   Web interface: home network, TCP $webPort (from outside only via VPN)" }
            default { Add-Progress "   Web interface: off" }
        }
        if ($webMode -ne "off" -and $webInfo.Https) {
            if ($webCertRes -and $webCertRes.Store) {
                Add-Progress "   HTTPS certificate trusted for Edge/Chrome/Firefox."
            } else {
                Add-Progress "   Note: the browser will show a certificate warning on first visit (confirm once)."
            }
        }
        if ($webMode -ne "off" -and -not $webHash) {
            if ($webPwChangeReq -eq "yes") {
                Add-Progress "   Web password: default 'admin' - you must change it on first web login."
            } else {
                Add-Progress "   Web password: default 'admin' - please change it in the browser (Settings)."
            }
        }
        $webFwPort = if ($webMode -eq "lan") { $webPort } else { "" }

        if ($chkFirewall.Checked) {
            Add-Progress "2. Firewall rules (before the first Mercury start)"
            $mercFw = if ($noMercury) { "" } else { $S.Mercury }
            $dwFw = ""
            if (Select-String -Path (Join-Path $CfgDir "gnos.ini") -Pattern '^\s*(direwolf_)?command\s*=.*direwolf\.exe' -Quiet) {
                $dwFw = Find-Direwolf
            }
            $meshFwPort = if ($tbNodePort.Text.Trim()) { $tbNodePort.Text.Trim() } else { "1799" }
            $fw = Set-GnosFirewallRules $S.PythonExe $mercFw ([bool]$S.MeshOn) $prevRoot $dwFw $webFwPort $meshFwPort
            if ($webFwPort) {
                if ($fw.Web) { Add-Progress "   Web: TCP $webFwPort allowed for $($S.PythonExe) (private/domain networks)." }
                else { $warnings++; Add-Progress "   WARNING: web rule not set; other devices cannot reach the web interface." }
            }
            if ($S.MeshOn) {
                if ($fw.Mesh) { Add-Progress "   MeshCom: UDP $meshFwPort allowed for $($S.PythonExe)." }
                else { $warnings++; Add-Progress "   WARNING: MeshCom rule not set (declined?). Allow access on the first start." }
            }
            if (-not $mercFw) {
                if (-not $S.MeshOn) { Add-Progress "   no MeshCom or Mercury rule needed for this installation" }
            }
            elseif ($fw.Mercury) { Add-Progress "   Mercury: incoming blocked (local only)." }
            else { $warnings++; Add-Progress "   WARNING: Mercury rule not set; Windows asks on the first start." }
        } else {
            Add-Progress "2. Firewall rules: skipped"
        }

        if ($noMercury) {
            if ($direwolfOnly) {
                Add-Progress "3. Mercury test start: not needed (VHF/UHF only, Direwolf)"
            } else {
                Add-Progress "3. Mercury test start: not needed (MeshCom only)"
            }
        } else {
            Add-Progress "3. Mercury test start"
            if (-not (Test-MercuryStart)) { $warnings++ }
        }

        Add-Progress "4. Writing etc\windows.json"
        $mercInfo = if ($noMercury) { "" } else { $S.Mercury }
        Write-WindowsInfo $S.PythonExe $mercInfo | Out-Null

        if ($chkShortcut.Checked) {
            $lnk = New-GnosShortcut
            Add-Progress "5. Shortcut: $($lnk.Path)"
            if ($lnk.Note) { Add-Progress "   $($lnk.Note)" }
        } else {
            Add-Progress "5. Shortcut: skipped"
        }

        Add-Progress "6. Checking gnos-ng"
        $r = Invoke-Hidden $S.PythonExe @("-m", "gnos_ng", "--version") 60 $Root
        if ($r.Code -ne 0) {
            throw ("gnos-ng does not start:`n" + (($r.Output | Select-Object -Last 6) -join "`n"))
        }
        Add-Progress "   $($r.Output[-1])"
        $c = Invoke-Hidden $S.PythonExe @("-m", "gnos_ng", "--config", (Join-Path $CfgDir "gnos.ini"), "--print-config") 60 $Root
        if ($c.Code -ne 0) {
            throw ("etc\gnos.ini is not accepted:`n" + (($c.Output | Select-Object -Last 6) -join "`n"))
        }

        $S.Done = $true
        $S.ExitCode = 0
        Add-Progress ""
        if ($warnings -gt 0) {
            Add-Progress "Done with $warnings warning(s) - see above."
            Add-Progress "Click 'Finish' to start gnos-ng in the background and open your browser."
        } else {
            Add-Progress "Done. gnos-ng is set up."
            Add-Progress "Click 'Finish' to start gnos-ng in the background and open your browser."
        }
        Add-Progress "Use 'Quit gnos' in the web interface to stop gnos-ng."
        $lblSummary.ForeColor = $colOk
    } catch {
        Add-Progress ""
        Add-Progress "ERROR: $_"
        Show-Error "The setup failed:`n`n$_`n`nLog: var\setup.log"
        $chkShortcut.Enabled = $true; $chkFirewall.Enabled = $true; $chkStart.Enabled = $true
        $cbWeb.Enabled = $true; Update-WebControls
    } finally {
        $btnCancel.Enabled = -not $S.Done
        Set-Busy $false ""
        Show-Page 3
        if ($S.Done) {
            $btnBack.Enabled = $false
            $lblStatus.Text = "Set up."
            $lblStatus.ForeColor = $colOk
        }
    }
}

# ------------------------------------------------------------------ Ereignisse
function Invoke-Safe([scriptblock]$Block) {
    try { & $Block } catch {
        Write-SetupDebug "ERROR: $_ | $($_.ScriptStackTrace)"
        Set-Busy $false ""
        Show-Error "Unexpected error:`n`n$_`n`n$($_.ScriptStackTrace)"
    }
}

$cbModel.Add_SelectedIndexChanged({ Invoke-Safe { Update-ModelFields; $S.PttOk = $false } })
$cbPorts.Add_SelectedIndexChanged({ Invoke-Safe { Update-PortsFields } })
$rbHamlib.Add_CheckedChanged({ Invoke-Safe { Update-PttFields } })
$rbSerial.Add_CheckedChanged({ Invoke-Safe { Update-PttFields } })
$cbCom.Add_SelectedIndexChanged({ Invoke-Safe { Update-PttFields } })
$cbLine.Add_SelectedIndexChanged({ Invoke-Safe { Update-PttFields } })
$cbCapture.Add_SelectedIndexChanged({ Invoke-Safe { Update-PttFields } })
$cbPlayback.Add_SelectedIndexChanged({ Invoke-Safe { Update-PttFields } })
$chkMesh.Add_CheckedChanged({
    $tbNodeIp.Enabled = $chkMesh.Checked
    $tbNodeCall.Enabled = $chkMesh.Checked
    $tbNodePort.Enabled = $chkMesh.Checked
})
function Update-ModeControls {
    $cbUpgrade.Enabled = $rbUpgrade.Checked
    $btnBrowseUpgrade.Enabled = $rbUpgrade.Checked
    $cbPrev.Enabled = $rbImport.Checked
    $btnBrowsePrev.Enabled = $rbImport.Checked
    $chkMeshOnly.Enabled = $rbNew.Checked
    $chkHamnetOnly.Enabled = $rbNew.Checked
}
$rbUpgrade.Add_CheckedChanged({ Update-ModeControls })
$rbNew.Add_CheckedChanged({ Update-ModeControls })
$rbImport.Add_CheckedChanged({ Update-ModeControls })

function Select-GnosInstallFolder([string]$Title) {
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = $Title
    $parent = Split-Path ([IO.Path]::GetFullPath($Root).TrimEnd('\')) -Parent
    if ($parent -and (Test-Path $parent)) { $dlg.SelectedPath = $parent }
    if ($dlg.ShowDialog($form) -ne [System.Windows.Forms.DialogResult]::OK) { return $null }
    $info = Resolve-GnosInstallDir $dlg.SelectedPath
    if ($null -eq $info) {
        Show-Warn ("No existing gnos-ng installation found in:`r`n$($dlg.SelectedPath)`r`n`r`n" +
                   "Expected etc\gnos.ini and gnos-ng.exe (or gnos_ng\__main__.py).")
        return $null
    }
    if ($info.Rejected) {
        $activeText = if ($info.Active) { "`r`nThe active installation is: $($info.Active)" } else { "" }
        Show-Warn ("The selected folder is not a usable gnos-ng installation:`r`n$($info.Root)`r`n$($info.Reason).$activeText")
        return $null
    }
    if (-not $info.Configured) {
        Show-Info ("The selected older version (v$($info.Version) in $($info.Root)) was never configured (no etc\gnos.ini).`r`n`r`n" +
                   "There are no settings or data to upgrade. Please run a New setup in this new version.")
        $rbNew.Checked = $true
        Update-ModeControls
        return $null
    }
    return $info
}

$btnBrowseUpgrade.Add_Click({
    $info = Select-GnosInstallFolder "Select the existing gnos-ng installation folder to upgrade"
    if ($null -eq $info) { return }
    $idx = -1
    for ($i = 0; $i -lt $S.Upgrades.Count; $i++) {
        if ($S.Upgrades[$i].Root -ieq $info.Root) { $idx = $i; break }
    }
    if ($idx -lt 0) {
        $S.Upgrades = @($info) + @($S.Upgrades)
        $call = if ($info.Callsign) { $info.Callsign } else { "no callsign" }
        $cbUpgrade.Items.Insert(0, ("{0}   -   {1}   (v{2})" -f $info.Root, $call, $info.Version))
        $idx = 0
    }
    $rbUpgrade.Checked = $true
    $cbUpgrade.SelectedIndex = $idx
    Update-ModeControls
})

$btnBrowsePrev.Add_Click({
    $info = Select-GnosInstallFolder "Select an existing gnos-ng installation folder to import settings from"
    if ($null -eq $info) { return }
    $idx = -1
    for ($i = 0; $i -lt $S.Previous.Count; $i++) {
        if ($S.Previous[$i].Root -ieq $info.Root) { $idx = $i; break }
    }
    if ($idx -lt 0) {
        $S.Previous = @($info) + @($S.Previous)
        $call = if ($info.Callsign) { $info.Callsign } else { "no callsign" }
        $cbPrev.Items.Insert(0, ("{0}   -   {1}   ({2:yyyy-MM-dd HH:mm})" -f $info.Root, $call, $info.Modified))
        $idx = 0
    }
    $rbImport.Checked = $true
    $cbPrev.SelectedIndex = $idx
    Update-ModeControls
})
function Update-MeshOnly {
    # MeshCom only: no radio, MeshCom is required.
    # Hamnet only: no radio, HAMNET is required, MeshCom optional.
    $on = $chkMeshOnly.Checked
    $cbPorts.Enabled = -not (Test-NoRadio)
    if ($on) { $chkMesh.Checked = $true }
    $chkMesh.Enabled = -not $on
    Update-HamnetFields
    Update-PortsFields
}
function Update-HamnetFields {
    $on = -not $chkMeshOnly.Checked
    $tbHamnetHost.Enabled = $on
    $tbHamnetPort.Enabled = $on
    $tbHamnetKey.Enabled = $on
    $btnHamnet.Enabled = $on
}
function Invoke-HamnetTest {
    # Name, HAMNET aktiv, gnos-Server antwortet (gnos_ng.hamnet check)
    $h = $tbHamnetHost.Text.Trim(); $hp = $tbHamnetPort.Text.Trim()
    $call = $tbCall.Text.Trim().ToUpper()
    $py = if ($S.PythonExe) { $S.PythonExe } else { Join-Path $Root "python\python.exe" }
    $checkArgs = @("-m", "gnos_ng.hamnet", "check", $h, $hp)
    if ($call) { $checkArgs += @("--call", $call) }
    if ($tbHamnetKey.Text.Trim().Length -gt 0) {
        $env:GNOS_HAMNET_SECRET = $tbHamnetKey.Text
    } else {
        Remove-Item Env:GNOS_HAMNET_SECRET -ErrorAction SilentlyContinue
    }
    try {
        $x = Invoke-Hidden $py $checkArgs 30 $Root
    } finally {
        Remove-Item Env:GNOS_HAMNET_SECRET -ErrorAction SilentlyContinue
    }
    $r = [pscustomobject]@{ Ok = ($x.Code -eq 0); Lines = @($x.Output | ForEach-Object { "$_" } | Where-Object { $_ }) }
    Write-SetupDebug "hamnet check $h`:$hp -> $($r.Ok); $($r.Lines -join ' | ')"
    $S.HamnetOk = $r.Ok
    $text = ($r.Lines | ForEach-Object {
        $_ -replace "^OK ", "OK:  " -replace "^WARN ", "Note: " -replace "^ERR ", "Error: " }) -join "`r`n"
    if ($r.Ok) {
        Show-Info ("The central station answers.`r`n`r`n" + $text)
    } else {
        Show-Warn ("The central station does not answer (yet). Check the HAMNET VPN (or the address in the LAN), " +
                   "ask the sysop to put your callsign on the allow list, and check the HAMNET key; gnos keeps trying.`r`n`r`n" + $text)
    }
}
# Meshcom only und Hamnet only schliessen sich aus
$chkMeshOnly.Add_CheckedChanged({ if ($chkMeshOnly.Checked) { $chkHamnetOnly.Checked = $false }; Update-MeshOnly })
$chkHamnetOnly.Add_CheckedChanged({ if ($chkHamnetOnly.Checked) { $chkMeshOnly.Checked = $false }; Update-MeshOnly })
$tbHamnetKey.Add_TextChanged({ Update-HamnetFields })
$btnHamnet.Add_Click({ Invoke-Safe { Invoke-HamnetTest } })
Update-MeshOnly
$btnFix.Add_Click({ Invoke-Safe { Install-Missing } })
$btnPtt.Add_Click({ Invoke-Safe { Invoke-PttTest } })
$btnDwPtt.Add_Click({ Invoke-Safe { Invoke-DirewolfPttTest } })
$tbDirewolfPtt.Add_TextChanged({ Invoke-Safe {
    $S.DwPttOk = $false
    $lblDwPtt.Text = "Not tested yet."
    $lblDwPtt.ForeColor = [System.Drawing.SystemColors]::ControlText
} })

$btnBack.Add_Click({
    Invoke-Safe {
        if ($S.Page -eq 3 -and ($S.Mode -eq "import" -or $S.Mode -eq "upgrade")) { Show-Page 0 }
        elseif ($S.Page -eq 3 -and (Test-NoRadio)) { Show-Page 1 }
        elseif ($S.Page -gt 0) { Show-Page ($S.Page - 1) }
    }
})

$btnNext.Add_Click({
    Invoke-Safe {
        switch ($S.Page) {
            0 {
                $prevMesh = ($rbImport.Checked -and $cbPrev.SelectedIndex -ge 0 -and
                             [bool]$S.Previous[$cbPrev.SelectedIndex].MeshOnly)
                $meshOnlyOk = ((($rbNew.Checked -and (Test-NoRadio)) -or $prevMesh) -and
                               -not $S.OtherMissing)
                if (-not $S.CheckOk -and -not $meshOnlyOk) {
                    Show-Warn "Parts are missing (see system check). Please choose 'Install missing parts'."
                    return
                }
                if ($rbUpgrade.Checked) {
                    if ($cbUpgrade.SelectedIndex -lt 0) { Show-Warn "Please choose an installation."; return }
                    $S.Mode = "upgrade"
                    Show-Page 3
                } elseif ($rbImport.Checked) {
                    if ($cbPrev.SelectedIndex -lt 0) { Show-Warn "Please choose an installation."; return }
                    $S.Mode = "import"
                    Show-Page 3
                } else {
                    $S.Mode = "new"
                    if (-not $S.StationReady) { Initialize-StationPage; $S.StationReady = $true }
                    Show-Page 1
                    $tbCall.Focus() | Out-Null
                }
            }
            1 {
                if (-not (Test-StationInput)) { return }
                if ((Test-NoRadio)) { Show-Page 3; return }
                if ((Get-PortsValue) -ne "vhf" -and -not $S.Mercury) {
                    Show-Warn ("Mercury is needed for HF/both/auto. Please use 'Install missing parts' " +
                               "on the first page or choose 'VHF/UHF only'.")
                    return
                }
                Show-Page 2
                if ((Get-PortsValue) -ne "hf") { Initialize-DirewolfPtt; Initialize-DirewolfAudio }
                if ((Get-PortsValue) -eq "vhf") { return }
                if (-not (Initialize-AudioPage)) { Show-Page 1 }
            }
            2 {
                if (-not (Test-DirewolfInput)) { return }
                if ((Get-PortsValue) -ne "hf" -and -not $S.DwPttOk -and
                        -not (Ask-YesNo "The Direwolf PTT is not tested. Continue anyway?")) { return }
                if ($chkFixMenu.Checked -and $S.Civ -and $S.PttMenu) {
                    $fix = Set-RadioPttSettings $S.Civ $S.PttMenu (Format-DirewolfPtt $tbDirewolfPtt.Text) @(Get-SerialPortNames)
                    if ($fix -and $fix.Ok) {
                        $S.PttMenu = Get-RadioPttSettings $S.Civ
                        Write-SetupDebug "radio menu fix: $($fix.Message)"
                    } else {
                        Show-Warn "The radio settings could not be set via CI-V. Please set DATA MOD = USB and USB SEND manually in the radio menu."
                    }
                } elseif ($S.Civ -and $S.PttMenu) {
                    $mismatch = Get-RadioPttMismatch $S.PttMenu $S.Civ (Format-DirewolfPtt $tbDirewolfPtt.Text) @(Get-SerialPortNames)
                    if ($mismatch) { Show-Warn ($mismatch + "`r`n`r`nEnable the checkbox 'Set USB SEND and DATA MOD ...' or change the radio menu.") }
                }
                if ((Get-PortsValue) -eq "vhf") {
                    if (-not (Test-StationInput)) { return }
                    Show-Page 3
                    return
                }
                if ($cbCapture.SelectedIndex -lt 0 -or $cbPlayback.SelectedIndex -lt 0) {
                    Show-Warn "Please choose the capture and playback device."; return
                }
                if ($cbCom.SelectedIndex -lt 0) { Show-Warn "Please choose a COM port."; return }
                if (-not $S.PttOk -and -not $chkSkipPtt.Checked) {
                    Show-Warn "Please run 'Test PTT' first - or skip the test on purpose."
                    return
                }
                Show-Page 3
            }
            3 {
                if ($S.Done) {
                    $form.Hide()
                    if (-not $FromLauncher -and -not $env:GNOS_SETUP_SHOTS) {
                        $launchRoot = if ($S.LaunchRoot) { $S.LaunchRoot } else { $Root }
                        $exe = Join-Path $launchRoot "gnos-ng.exe"
                        $cmd = Join-Path $launchRoot "windows\start.cmd"
                        $target = if (Test-Path -LiteralPath $exe) { $exe } elseif (Test-Path -LiteralPath $cmd) { $cmd } else { "" }
                        if ($target -and (Test-Path -LiteralPath (Join-Path $launchRoot "etc\gnos.ini"))) {
                            try {
                                Start-Process -FilePath $target -WorkingDirectory $launchRoot | Out-Null
                            } catch {
                                Write-SetupDebug "start after setup failed: $_"
                            }
                        }
                    }
                    $form.Close()
                } else {
                    if (-not (Test-WebInput)) { return }
                    Invoke-Install
                }
            }
        }
    }
})

# Feste Namen (UI-Automation-ID) fuer Bedienungshilfen und automatische Tests
$btnBack.Name = "btnBack"
$btnNext.Name = "btnNext"
$btnCancel.Name = "btnCancel"
$btnFix.Name = "btnFix"
$rbUpgrade.Name = "rbUpgrade"
$cbUpgrade.Name = "cbUpgrade"
$rbNew.Name = "rbNew"
$rbImport.Name = "rbImport"
$cbPrev.Name = "cbPrev"
$tbCall.Name = "tbCall"
$cbModel.Name = "cbModel"
$cbPorts.Name = "cbPorts"
$grpDirewolf.Name = "grpDirewolf"
$tbDirewolf.Name = "tbDirewolf"
$tbDirewolfPtt.Name = "tbDirewolfPtt"
$btnDwPtt.Name = "btnDwPtt"
$cbDirewolfAudio.Name = "cbDirewolfAudio"
$cbDirewolfOut.Name = "cbDirewolfOut"
$tbHamlib.Name = "tbHamlib"
$cbBaud.Name = "cbBaud"
$chkMesh.Name = "chkMesh"
$tbNodeIp.Name = "tbNodeIp"
$tbNodeCall.Name = "tbNodeCall"
$tbNodePort.Name = "tbNodePort"
$chkMeshOnly.Name = "chkMeshOnly"
$chkHamnetOnly.Name = "chkHamnetOnly"
$cbCapture.Name = "cbCapture"
$cbPlayback.Name = "cbPlayback"
$rbHamlib.Name = "rbHamlib"
$rbSerial.Name = "rbSerial"
$cbCom.Name = "cbCom"
$cbLine.Name = "cbLine"
$btnPtt.Name = "btnPtt"
$lblPtt.Name = "lblPtt"
$chkSkipPtt.Name = "chkSkipPtt"
$lblSummary.Name = "lblSummary"
$chkShortcut.Name = "chkShortcut"
$chkFirewall.Name = "chkFirewall"
$cbWeb.Name = "cbWeb"
$tbWebPw.Name = "tbWebPw"
$tbWebPw2.Name = "tbWebPw2"
$chkStart.Name = "chkStart"
$tbLog.Name = "tbLog"
$lvCheck.Name = "lvCheck"
$lblStatus.Name = "lblStatus"

function Save-ShotBitmap([string]$OutDir, [string]$FileName) {
    $form.Refresh()
    Pump
    Start-Sleep -Milliseconds 250
    Pump
    $bmp = New-Object System.Drawing.Bitmap($form.Width, $form.Height)
    $form.DrawToBitmap($bmp, (New-Object System.Drawing.Rectangle(0, 0, $form.Width, $form.Height)))
    $bmp.Save((Join-Path $OutDir $FileName), [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
}

function Invoke-SetupScreenshots([string]$OutDir) {
    # Nur fuer Handbuch-Screenshots: fuellt Beispielwerte und speichert
    # Fensterbilder ohne Installation, ohne Schreiben und ohne UAC.
    try {
        if ($S.Upgrades.Count -gt 0) {
            $rbUpgrade.Checked = $true
            $cbUpgrade.SelectedIndex = 0
            $S.Mode = "upgrade"
            Show-Page 0
            Save-ShotBitmap $OutDir "S_28_win_upgrade.png"
        }

        $rbNew.Checked = $true
        $chkMeshOnly.Checked = $false
        $chkHamnetOnly.Checked = $false
        $S.Mode = "new"
        Show-Page 0
        Save-ShotBitmap $OutDir "S_23_win_willkommen.png"

        Initialize-StationPage
        $tbCall.Text = "DL1ABC-2"
        $cbPorts.SelectedIndex = 1
        $chkMesh.Checked = $true
        $tbNodeIp.Text = "192.168.1.50"
        $tbNodeCall.Text = "DL1ABC-1"
        $tbNodePort.Text = "1799"
        $tbHamnetHost.Text = "dl4qb.ikev2.hamnet.cloud"
        $tbHamnetPort.Text = "8093"
        $tbHamnetKey.Text = ""
        Update-PortsFields
        Show-Page 1
        Save-ShotBitmap $OutDir "S_24_win_station.png"

        if ($cbCapture.Items.Count -eq 0) {
            [void]$cbCapture.Items.Add("Line (USB Audio CODEC)")
            $cbCapture.SelectedIndex = 0
        }
        if ($cbPlayback.Items.Count -eq 0) {
            [void]$cbPlayback.Items.Add("Speakers (USB Audio CODEC)")
            $cbPlayback.SelectedIndex = 0
        }
        $lblAudioHint.ForeColor = $colHint
        $lblAudioHint.Text = "The radio's USB audio was preselected."
        if ($cbCom.Items.Count -eq 0) {
            [void]$cbCom.Items.Add("COM3   Silicon Labs CP210x USB to UART Bridge")
            $cbCom.SelectedIndex = 0
        }
        $rbHamlib.Checked = $true
        $cbLine.SelectedIndex = 0
        $lblComHint.ForeColor = $colHint
        $lblComHint.Text = "IC-7100: CI-V/CAT is on the first of the two USB COM ports (Silicon Labs CP210x)."
        if ($cbDirewolfAudio.Items.Count -eq 0) {
            [void]$cbDirewolfAudio.Items.Add("0: USB Audio CODEC")
            $cbDirewolfAudio.SelectedIndex = 0
        }
        if ($cbDirewolfOut.Items.Count -eq 0) {
            [void]$cbDirewolfOut.Items.Add("0: USB Audio CODEC")
            $cbDirewolfOut.SelectedIndex = 0
        }
        if ([string]::IsNullOrWhiteSpace($tbDirewolfPtt.Text)) {
            $tbDirewolfPtt.Text = "COM4 RTS"
        }
        $cbAx25Baud.SelectedIndex = 1
        Update-PortsFields
        Update-PttFields
        Show-Page 2
        Save-ShotBitmap $OutDir "S_25_win_soundkarte.png"

        # Variante Kurzwelle: Mercury aktiv, PTT ueber CAT
        $cbPorts.SelectedIndex = 0
        Update-PortsFields
        Show-Page 1
        Save-ShotBitmap $OutDir "S_24b_win_station_kw.png"
        Show-Page 2
        Save-ShotBitmap $OutDir "S_25b_win_soundkarte_kw.png"

        # Variante nur HAMNET: keine Funkanlage, Schluessel der Zentrale noetig
        $chkHamnetOnly.Checked = $true
        $tbHamnetKey.Text = "EXAMPLE-KEY-FROM-THE-SYSOP"
        Update-HamnetFields
        Show-Page 0
        Save-ShotBitmap $OutDir "S_23b_win_willkommen_nur_hamnet.png"
        Show-Page 1
        Save-ShotBitmap $OutDir "S_24c_win_station_nur_hamnet.png"

        # zurueck zur Ausgangslage fuer die folgenden Bilder
        $chkHamnetOnly.Checked = $false
        $tbHamnetKey.Text = ""
        $cbPorts.SelectedIndex = 1
        Update-HamnetFields
        Update-PortsFields
        Update-PttFields
        Show-Page 2

        $cbWeb.SelectedIndex = 1
        $tbWebPw.Text = ""
        $tbWebPw2.Text = ""
        $S.Mode = "new"
        Show-Page 3
        Save-ShotBitmap $OutDir "S_26_win_abschluss.png"

        $chkShortcut.Enabled = $false
        $chkFirewall.Enabled = $false
        $chkStart.Enabled = $false
        $cbWeb.Enabled = $false
        $tbWebPw.Enabled = $false
        $tbWebPw2.Enabled = $false
        $btnCancel.Enabled = $false
        $btnBack.Enabled = $false
        $pyShow = if ($S.PythonExe) { $S.PythonExe } else { Join-Path $Root "python\python.exe" }
        $deskShow = Join-Path ([Environment]::GetFolderPath("Desktop")) "gnos-ng.lnk"
        $tbLog.Clear()
        $doneLines = @(
            "1. VHF/UHF only: no Mercury, writing etc\direwolf.conf",
            "   Writing etc\gnos.ini",
            "   Web interface: home network, TCP 8780 (from outside only via VPN)",
            "   Note: the browser will show a certificate warning on first visit (confirm once).",
            "   Web password: default 'admin' - please change it in the browser (Settings).",
            "2. Firewall rules (before the first Mercury start)",
            "   Web: TCP 8780 allowed for $pyShow (private/domain networks).",
            "   MeshCom: UDP 1799 allowed for $pyShow.",
            "3. Mercury test start: not needed (VHF/UHF only, Direwolf)",
            "4. Writing etc\windows.json",
            "5. Shortcut: $deskShow",
            "6. Checking gnos-ng",
            "   gnos-ng $Version",
            "",
            "Done. gnos-ng is set up.",
            "Start gnos-ng with the desktop icon 'gnos-ng'."
        )
        $tbLog.Text = ($doneLines -join "`r`n") + "`r`n"
        $S.Done = $true
        $S.ExitCode = 0
        $lblSummary.ForeColor = $colOk
        Show-Page 3
        $btnBack.Enabled = $false
        $lblStatus.Text = "Set up."
        $lblStatus.ForeColor = $colOk
        Save-ShotBitmap $OutDir "S_27_win_fertig.png"
    } finally {
        $S.Done = $true
        $S.ExitCode = 0
        $form.Close()
    }
}

$btnCancel.Add_Click({ $form.Close() })

$form.Add_FormClosing({
    param($sender, $e)
    Write-SetupDebug "window closing on page $($S.Page + 1), done=$($S.Done)"
    if (-not $S.Done -and $btnCancel.Enabled) {
        if (-not (Ask-YesNo "Cancel the setup? gnos-ng is then not set up.")) {
            $e.Cancel = $true
        }
    } elseif (-not $S.Done) {
        $e.Cancel = $true      # waehrend des Einrichtens nicht schliessen
    }
})

$form.Add_Shown({
    Invoke-Safe {
        Show-Page 0
        $form.Activate()
        Write-SetupSnapshot
        Invoke-SystemCheck
        Write-SetupDebug "CI-V: $(Get-CivSetting $S.Civ) $($S.Civ.Model.Name) $($S.Civ.Frequency) Hz"
        $shotsDir = $env:GNOS_SETUP_SHOTS
        if (-not [string]::IsNullOrWhiteSpace($shotsDir) -and (Test-Path -LiteralPath $shotsDir -PathType Container)) {
            Invoke-SetupScreenshots $shotsDir
        }
    }
})

Write-Log "Setup wizard $Version started ($Root)"
try {
    [void]$form.ShowDialog()
} catch {
    Write-Log "ERROR: $_"
    [void][System.Windows.Forms.MessageBox]::Show("Unexpected error in the setup:`n`n$_", "gnos-ng Setup",
        [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Error)
}
Write-SetupFile (Join-Path $CfgDir "gnos.ini")
Write-SetupFile (Join-Path $CfgDir "direwolf.conf")
Write-Log "Setup wizard ended (code $($S.ExitCode))"
exit $S.ExitCode
