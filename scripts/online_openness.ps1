# online_openness.ps1 -- TIA Portal V19 Openness online status, watch-table XML
# export/import and force-table read/export. ASCII only (PowerShell 5.1).
#
# Safety: watches are NOT force tables. This script never activates a force
# table. Project is opened WithoutUserInterface; it is saved ONLY with -Save.
#
# Actions:
#   state         read OnlineProvider.State and list CPUs
#   routes        list connection modes / PC interfaces / target interfaces / addresses
#   connect       apply route (optional -PcInterface/-TargetInterface/-TargetAddress)
#                 and poll OnlineProvider.State to Online (does NOT save)
#   disconnect    GoOffline and poll until Offline
#   watch-list    list watch tables (recursive groups)
#   watch-export  -TableName + -OutFile
#   watch-import  -XmlFile (ImportOptions.Override); -Save optional
#   force-list    list force tables (never activates)
#   force-export  -TableName + -OutFile (offline configuration only)

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('state', 'routes', 'connect', 'disconnect', 'watch-list', 'watch-create', 'watch-export', 'watch-import', 'force-list', 'force-export')]
    [string]$Action,
    [Parameter(Mandatory = $true)][string]$Project,
    [string]$Plc = '',
    [string]$PcInterface = '',
    [string]$TargetInterface = '',
    [string]$TargetAddress = '',
    [int]$TimeoutSec = 30,
    [string]$TableName = '',
    [string]$OutFile = '',
    [string]$XmlFile = '',
    [switch]$Save
)

$ErrorActionPreference = 'Stop'

function Resolve-TiaApi {
    if ($env:TIA_OPENNESS_ROOT) {
        $cand = $env:TIA_OPENNESS_ROOT
        if (Test-Path (Join-Path $cand 'PublicAPI')) { return $cand }
    }
    $bases = @('D:\Siemens\Automation', 'C:\Program Files\Siemens\Automation')
    $best = $null
    $bestN = -1
    foreach ($b in $bases) {
        if (-not (Test-Path $b)) { continue }
        foreach ($d in (Get-ChildItem -Path $b -Directory -Filter 'Portal V*' -ErrorAction SilentlyContinue)) {
            if (-not (Test-Path (Join-Path $d.FullName 'PublicAPI'))) { continue }
            $n = [int]($d.Name -replace '\D')
            if ($n -gt $bestN) { $bestN = $n; $best = $d.FullName }
        }
    }
    if (-not $best) { throw 'TIA Openness PublicAPI not found. Set TIA_OPENNESS_ROOT.' }
    return $best
}

function Resolve-TiaDll {
    $root = Resolve-TiaApi
    $pub = Join-Path $root 'PublicAPI'
    $best = $null
    $bestN = -1
    foreach ($d in (Get-ChildItem -Path $pub -Directory -Filter 'V*' -ErrorAction SilentlyContinue)) {
        $n = [int]($d.Name -replace '\D')
        if ($n -gt $bestN -and (Test-Path (Join-Path $d.FullName 'Siemens.Engineering.dll'))) {
            $bestN = $n
            $best = $d.FullName
        }
    }
    if (-not $best) { throw ('Siemens.Engineering.dll not found under ' + $pub) }
    return (Join-Path $best 'Siemens.Engineering.dll')
}

$api = Resolve-TiaApi
[System.Reflection.Assembly]::LoadFrom("$api\bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
[System.Reflection.Assembly]::LoadFrom("$api\bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
Add-Type -Path (Resolve-TiaDll)

function Get-ServiceOfType($item, [type]$serviceType) {
    $gm = $item.GetType().GetMethods() | Where-Object { $_.Name -eq 'GetService' -and $_.IsGenericMethod } | Select-Object -First 1
    if (-not $gm) { return $null }
    try {
        $bound = $gm.MakeGenericMethod($serviceType)
        return $bound.Invoke($item, @())
    }
    catch { return $null }
}

function Get-CpuContexts($proj) {
    $out = @()
    foreach ($dev in @($proj.Devices)) {
        foreach ($it in @($dev.DeviceItems)) {
            $sc = Get-ServiceOfType $it ([Siemens.Engineering.HW.Features.SoftwareContainer])
            if (-not $sc) { continue }
            $sw = $sc.Software
            if ($sw -is [Siemens.Engineering.SW.PlcSoftware]) {
                $out += [pscustomobject]@{ Device = $dev.Name; CpuItem = $it; Software = $sw }
            }
        }
    }
    return $out
}

function Get-CpuContext($proj, [string]$plcName) {
    $all = @(Get-CpuContexts $proj)
    if ($all.Count -eq 0) { throw 'No PlcSoftware found in project.' }
    if ([string]::IsNullOrWhiteSpace($plcName)) { return $all[0] }
    $hit = $all | Where-Object {
        ($_.Software.Name -ieq $plcName) -or ($_.Device -ieq $plcName) -or ($_.CpuItem.Name -ieq $plcName)
    } | Select-Object -First 1
    if (-not $hit) {
        $names = ($all | ForEach-Object { $_.Software.Name }) -join ', '
        throw ("PLC '$plcName' not found. Available: " + $names)
    }
    return $hit
}

function Get-WatchTablesRecursive($group, [string]$prefix) {
    $out = @()
    foreach ($t in @($group.WatchTables)) {
        $out += [pscustomobject]@{ Name = $t.Name; Group = $prefix }
    }
    foreach ($g in @($group.Groups)) {
        $p = if ($prefix) { $prefix + '/' + $g.Name } else { $g.Name }
        $out += Get-WatchTablesRecursive $g $p
    }
    return $out
}

function Get-ForceTablesRecursive($group, [string]$prefix) {
    $out = @()
    foreach ($t in @($group.ForceTables)) {
        $out += [pscustomobject]@{ Name = $t.Name; Group = $prefix }
    }
    foreach ($g in @($group.Groups)) {
        $p = if ($prefix) { $prefix + '/' + $g.Name } else { $g.Name }
        $out += Get-ForceTablesRecursive $g $p
    }
    return $out
}

function Find-TableByName($group, [string]$name, [string]$kind) {
    $prop = if ($kind -eq 'watch') { 'WatchTables' } else { 'ForceTables' }
    foreach ($t in @($group.$prop)) {
        if ($t.Name -ieq $name) { return $t }
    }
    foreach ($g in @($group.Groups)) {
        $hit = Find-TableByName $g $name $kind
        if ($hit) { return $hit }
    }
    return $null
}

function Get-ErrorChain($ex) {
    $parts = @()
    $cur = $ex
    while ($cur -and $parts.Count -lt 8) {
        $m = $cur.Message
        if ($m -and ($parts -notcontains $m)) { $parts += $m }
        $cur = $cur.InnerException
    }
    return ($parts -join ' <- ')
}

function Emit($obj, [int]$code = 0) {
    $json = $obj | ConvertTo-Json -Depth 10 -Compress
    Write-Output $json
    exit $code
}

$tia = $null
$proj = $null
$result = [ordered]@{ action = $Action; project = $Project; ok = $false }
$provider = $null
$wasOnline = $false
$weConnected = $false
$exitCode = 0

try {
    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))
    $ctx = Get-CpuContext $proj $Plc
    $sw = $ctx.Software
    $result.plc = $sw.Name
    $result.device = $ctx.Device

    if ($Action -eq 'state' -or $Action -eq 'routes' -or $Action -eq 'connect' -or $Action -eq 'disconnect') {
        $provider = Get-ServiceOfType $ctx.CpuItem ([Siemens.Engineering.Online.OnlineProvider])
        if (-not $provider) {
            $result.error = 'OnlineProvider service is not available on this CPU.'
            Emit $result 1
        }
        $result.stateBefore = $provider.State.ToString()
        $wasOnline = ($result.stateBefore -eq 'Online')
    }

    switch ($Action) {
        'state' {
            $result.state = $provider.State.ToString()
            $result.isOnline = ($result.state -eq 'Online')
            $result.ok = $true
        }
        'routes' {
            $modes = @()
            foreach ($mode in @($provider.Configuration.Modes)) {
                $pcs = @()
                foreach ($pc in @($mode.PcInterfaces)) {
                    $targets = @()
                    foreach ($tif in @($pc.TargetInterfaces)) {
                        $addrs = @()
                        foreach ($a in @($tif.Addresses)) { $addrs += $a.Address }
                        $targets += [pscustomobject]@{ name = $tif.Name; addresses = $addrs }
                    }
                    $pcs += [pscustomobject]@{ name = $pc.Name; targets = $targets }
                }
                $modes += [pscustomobject]@{ name = $mode.Name; pcInterfaces = $pcs }
            }
            $result.modes = $modes
            $result.ok = $true
        }
        'connect' {
            $result.connectedByScript = $false
            if ($wasOnline) {
                $result.state = 'Online'
                $result.isOnline = $true
                $result.ok = $true
                $result.note = 'Already online; route not changed.'
                break
            }
            $selected = $null
            $selectedAddress = $null
            $selectedDesc = ''
            foreach ($mode in @($provider.Configuration.Modes)) {
                foreach ($pc in @($mode.PcInterfaces)) {
                    if ($PcInterface -and ($pc.Name -ine $PcInterface) -and ($pc.Name -notlike "*$PcInterface*")) { continue }
                    foreach ($tif in @($pc.TargetInterfaces)) {
                        if ($TargetInterface -and ($tif.Name -ine $TargetInterface) -and ($tif.Name -notlike "*$TargetInterface*")) { continue }
                        $addrs = @()
                        foreach ($a in @($tif.Addresses)) { $addrs += $a }
                        if ($TargetAddress) {
                            $hit = $addrs | Where-Object { $_.Address -ieq $TargetAddress } | Select-Object -First 1
                            if (-not $hit) { continue }
                            if (-not $selected) {
                                $selected = $tif
                                $selectedAddress = $hit
                                $selectedDesc = ($mode.Name + ' / ' + $pc.Name + ' / ' + $tif.Name + ' / ' + $hit.Address)
                            }
                        }
                        else {
                            if (-not $selected) {
                                $selected = $tif
                                $selectedAddress = if ($addrs.Count -gt 0) { $addrs[0] } else { $null }
                                $selectedDesc = ($mode.Name + ' / ' + $pc.Name + ' / ' + $tif.Name + $(if ($selectedAddress) { ' / ' + $selectedAddress.Address } else { '' }))
                            }
                        }
                    }
                }
            }
            if (-not $selected) {
                $result.error = 'No route matched. Run -Action routes and pass -PcInterface / -TargetInterface / -TargetAddress explicitly.'
                Emit $result 1
            }
            $result.route = $selectedDesc
            $applied = $false
            if ($selectedAddress) { $applied = $provider.Configuration.ApplyConfiguration($selectedAddress) }
            else { $applied = $provider.Configuration.ApplyConfiguration($selected) }
            $result.routeApplied = $applied
            if (-not $applied) {
                $result.error = 'ConnectionConfiguration.ApplyConfiguration returned false.'
                Emit $result 1
            }
            $weConnected = $true
            $goState = $provider.GoOnline()
            $result.goOnlineReturned = $goState.ToString()
            $deadline = (Get-Date).AddSeconds($TimeoutSec)
            while ((Get-Date) -lt $deadline) {
                if ($provider.State.ToString() -eq 'Online') { break }
                Start-Sleep -Milliseconds 250
            }
            $result.state = $provider.State.ToString()
            $result.isOnline = ($result.state -eq 'Online')
            $result.ok = $result.isOnline
            if (-not $result.isOnline) { $result.error = 'GoOnline did not reach Online before timeout.'; $exitCode = 1 }
        }
        'disconnect' {
            if ($provider.State.ToString() -eq 'Offline') {
                $result.state = 'Offline'
                $result.isOnline = $false
                $result.ok = $true
                break
            }
            $provider.GoOffline()
            $deadline = (Get-Date).AddSeconds($TimeoutSec)
            while ((Get-Date) -lt $deadline) {
                if ($provider.State.ToString() -eq 'Offline') { break }
                Start-Sleep -Milliseconds 250
            }
            $result.state = $provider.State.ToString()
            $result.isOnline = ($result.state -eq 'Online')
            $result.ok = ($result.state -eq 'Offline')
            if (-not $result.ok) { $result.error = 'GoOffline did not reach Offline before timeout.'; $exitCode = 1 }
        }
        'watch-list' {
            $tables = @(Get-WatchTablesRecursive $sw.WatchAndForceTableGroup '')
            $result.tables = $tables
            $result.count = $tables.Count
            $result.ok = $true
        }
        'watch-create' {
            if (-not $TableName) { throw 'watch-create needs -TableName.' }
            $exists = Find-TableByName $sw.WatchAndForceTableGroup $TableName 'watch'
            if ($exists) {
                $result.table = $exists.Name
                $result.created = $false
            }
            else {
                $t = $sw.WatchAndForceTableGroup.WatchTables.Create($TableName)
                $result.table = $t.Name
                $result.created = $true
            }
            if ($Save) { $proj.Save(); $result.saved = $true } else { $result.saved = $false }
            $result.ok = $true
        }
        'watch-export' {
            if (-not $TableName -or -not $OutFile) { throw 'watch-export needs -TableName and -OutFile.' }
            $t = Find-TableByName $sw.WatchAndForceTableGroup $TableName 'watch'
            if (-not $t) { throw ("Watch table not found: " + $TableName) }
            $fi = New-Object System.IO.FileInfo($OutFile)
            if ($fi.Directory -and -not $fi.Directory.Exists) { $fi.Directory.Create() }
            $t.Export($fi, [Siemens.Engineering.ExportOptions]::None)
            $result.table = $t.Name
            $result.outFile = $fi.FullName
            $result.bytes = $fi.Length
            $result.ok = $true
        }
        'watch-import' {
            if (-not $XmlFile) { throw 'watch-import needs -XmlFile.' }
            $fi = New-Object System.IO.FileInfo($XmlFile)
            if (-not $fi.Exists) { throw ("XML file not found: " + $XmlFile) }
            $imported = @($sw.WatchAndForceTableGroup.WatchTables.Import($fi, [Siemens.Engineering.ImportOptions]::Override))
            $result.imported = @($imported | ForEach-Object { $_.Name })
            $bad = @()
            foreach ($it in $imported) {
                try {
                    if (-not $it.IsConsistent) { $bad += $it.Name }
                }
                catch { $bad += $it.Name }
            }
            if ($bad.Count -gt 0) {
                $result.inconsistent = $bad
                $result.saved = $false
                throw ('Watch table inconsistent after import (address may not exist in this PLC project): ' + ($bad -join ', '))
            }
            if ($Save) { $proj.Save(); $result.saved = $true } else { $result.saved = $false }
            $result.ok = $true
        }
        'force-list' {
            $tables = @(Get-ForceTablesRecursive $sw.WatchAndForceTableGroup '')
            $result.tables = $tables
            $result.count = $tables.Count
            $result.note = 'Offline configuration listing only; no force table is activated.'
            $result.ok = $true
        }
        'force-export' {
            if (-not $TableName -or -not $OutFile) { throw 'force-export needs -TableName and -OutFile.' }
            $t = Find-TableByName $sw.WatchAndForceTableGroup $TableName 'force'
            if (-not $t) { throw ("Force table not found: " + $TableName) }
            $fi = New-Object System.IO.FileInfo($OutFile)
            if ($fi.Directory -and -not $fi.Directory.Exists) { $fi.Directory.Create() }
            $t.Export($fi, [Siemens.Engineering.ExportOptions]::None)
            $result.table = $t.Name
            $result.outFile = $fi.FullName
            $result.bytes = $fi.Length
            $result.note = 'Offline configuration export only; no force table is activated.'
            $result.ok = $true
        }
    }
}
catch {
    $result.ok = $false
    $result.error = Get-ErrorChain $_.Exception
    if (-not $result.Contains('state') -and $provider) {
        try { $result.state = $provider.State.ToString() } catch {}
    }
    $exitCode = 1
}
finally {
    if ($provider -and $weConnected) {
        try {
            if ($provider.State.ToString() -eq 'Online') {
                $provider.GoOffline()
                Start-Sleep -Milliseconds 300
            }
        }
        catch {}
    }
    if ($proj) { try { $proj.Dispose() } catch {} }
    if ($tia) { try { $tia.Dispose() } catch {} }
}

Emit $result $exitCode