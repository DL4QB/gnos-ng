param(
    [Parameter(Mandatory=$true)][ValidateRange(1,65535)][int]$Port,
    [Parameter(Mandatory=$true)][string]$PythonExe,
    [switch]$OfferElevation
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$PythonExe = [IO.Path]::GetFullPath($PythonExe)
if ($PythonExe.Contains('"') -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw 'Invalid GNOS Python path.'
}

$displayName = "gnos-ng Web TCP $Port"
$managedName = "gnos-ng-web-lan-$Port"
$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

function Request-FirewallElevation {
    if (-not $OfferElevation -or -not [Environment]::UserInteractive) { exit 3 }
    $params = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Port $Port -PythonExe `"$PythonExe`""
    try {
        $child = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $params -Verb RunAs -Wait -PassThru -WindowStyle Hidden
    } catch {
        Write-Warning 'Windows firewall changes require administrator approval.'
        exit 3
    }
    exit $child.ExitCode
}

function Test-WebFirewallReady {
    # COM liefert die Regeln lesend auch ohne Adminrechte; NetSecurity
    # verweigert Nicht-Admins den Zugriff (PermissionDenied).  Sind die
    # benoetigten Regeln bereits vorhanden, darf kein UAC-Fenster erscheinen.
    try {
        $fw = New-Object -ComObject HNetCfg.FwPolicy2
    } catch {
        return $false
    }
    $managed = $false
    $programAllowed = $false
    $legacy = $false
    foreach ($rule in @($fw.Rules)) {
        $name = "$($rule.Name)"
        if ($name -ne $displayName -and $name -ne 'gnos-ng Python') { continue }
        if ([int]$rule.Direction -ne 1) { continue }
        if ([int]$rule.Protocol -ne 6) { continue }
        $ports = @("$($rule.LocalPorts)" -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($ports.Count -ne 1 -or $ports[0] -ne "$Port") { continue }
        $allow = ([int]$rule.Action -eq 1)
        $enabled = [bool]$rule.Enabled
        $profiles = [int64]$rule.Profiles
        $allProfiles = (($profiles -band 7) -eq 7)
        $remotes = @("$($rule.RemoteAddresses)" -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        $localSubnet = ($remotes.Count -eq 1 -and $remotes[0] -ieq 'LocalSubnet')
        $program = "$($rule.ApplicationName)".Trim()
        $isAny = (-not $program) -or ($program -ieq '*') -or ($program -ieq 'Any')
        if ($allow -and $enabled -and $allProfiles -and $localSubnet) {
            if ($name -eq $displayName -and $isAny) {
                $managed = $true
                continue
            }
            if ($program -ieq $PythonExe) {
                $programAllowed = $true
                continue
            }
        }
        if (($name -eq $displayName -and $isAny -and $allow) -or
            ($program -ieq $PythonExe)) {
            $legacy = $true
        }
    }
    return ($managed -and $programAllowed -and -not $legacy)
}

if (Test-WebFirewallReady) { exit 0 }

try {
    $rules = @(Get-NetFirewallRule -PolicyStore PersistentStore |
        Where-Object { $_.Direction -eq 'Inbound' -and $_.DisplayName -in @($displayName, 'gnos-ng Python') })
} catch {
    if (-not $isAdmin -and $_.CategoryInfo.Category -eq 'PermissionDenied') {
        Request-FirewallElevation
    }
    throw
}

$legacy = @()
$managed = $null
$programAllowed = $false
foreach ($rule in $rules) {
    $app = $rule | Get-NetFirewallApplicationFilter
    $filter = $rule | Get-NetFirewallPortFilter
    if ($filter.Protocol -ne 'TCP' -or @($filter.LocalPort).Count -ne 1 -or $filter.LocalPort -ne "$Port") {
        continue
    }
    $allow = $rule.Action -eq 'Allow'
    if ($allow -and $rule.Enabled -eq 'True' -and $rule.Profile -eq 'Any') {
        $address = $rule | Get-NetFirewallAddressFilter
        if (@($address.RemoteAddress).Count -eq 1 -and $address.RemoteAddress -eq 'LocalSubnet') {
            if ($rule.DisplayName -eq $displayName -and $app.Program -eq 'Any') {
                $managed = $rule
                continue
            }
            if ($app.Program -ieq $PythonExe) {
                $programAllowed = $true
                continue
            }
        }
    }
    if (($rule.DisplayName -eq $displayName -and $app.Program -eq 'Any' -and $allow) -or
        $app.Program -ieq $PythonExe) {
        $legacy += $rule
    }
}
if ($managed -and $programAllowed -and -not $legacy) { exit 0 }

if (-not $isAdmin) { Request-FirewallElevation }

if (-not $managed) {
    $existing = @($legacy | Where-Object Name -eq $managedName)
    if ($existing) {
        $existing | Set-NetFirewallRule -Enabled True -Profile Any -RemoteAddress LocalSubnet
        $legacy = @($legacy | Where-Object Name -ne $managedName)
    } else {
        New-NetFirewallRule -PolicyStore PersistentStore -Name $managedName -DisplayName $displayName `
            -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -Profile Any `
            -RemoteAddress LocalSubnet | Out-Null
    }
}
if (-not $programAllowed) {
    New-NetFirewallRule -PolicyStore PersistentStore -DisplayName 'gnos-ng Python' `
        -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -Profile Any `
        -RemoteAddress LocalSubnet -Program $PythonExe | Out-Null
}
if ($legacy) { $legacy | Remove-NetFirewallRule }
