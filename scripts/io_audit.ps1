# io_audit.ps1 -- read-only export of hardware I/Q address space from a TIA project.
#
# Dumps every device item that carries addresses/channels to JSON; the comparison
# with spec.json is done by io_audit.py. Splitting it this way keeps the rule
# (bit vs word vs dword, alignment) in testable Python and keeps this side dumb.
#
# Does NOT modify, does NOT save. Safe to run on a project someone else has open
# -- it opens a second handle, which TIA allows for read.
#
# ASCII only -- PowerShell 5.1 misreads UTF-8 without BOM.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File io_audit.ps1 -Project x.ap19 -Out io.json
#   optional -Device PLC_1 to export one device only

param(
    [Parameter(Mandatory = $true)][string]$Project,
    [Parameter(Mandatory = $true)][string]$Out,
    [string]$Device = ''
)

$ErrorActionPreference = 'Stop'

function Resolve-TiaApi {
    if ($env:TIA_OPENNESS_ROOT) {
        $cand = $env:TIA_OPENNESS_ROOT
        if (Test-Path (Join-Path $cand 'PublicAPI')) { return $cand }
    }
    $bases = @('D:\Siemens\Automation', 'C:\Program Files\Siemens\Automation')
    $best = $null; $bestN = -1
    foreach ($b in $bases) {
        if (-not (Test-Path $b)) { continue }
        foreach ($d in (Get-ChildItem -Path $b -Directory -Filter 'Portal V*' -ErrorAction SilentlyContinue)) {
            if (-not (Test-Path (Join-Path $d.FullName 'PublicAPI'))) { continue }
            $n = [int]($d.Name -replace '\D')
            if ($n -gt $bestN) { $bestN = $n; $best = $d.FullName }
        }
    }
    if (-not $best) { throw 'TIA Openness PublicAPI not found. Set TIA_OPENNESS_ROOT to the Portal Vxx folder.' }
    return $best
}

function Resolve-TiaDll {
    $root = Resolve-TiaApi
    $pub = Join-Path $root 'PublicAPI'
    $best = $null; $bestN = -1
    foreach ($d in (Get-ChildItem -Path $pub -Directory -Filter 'V*' -ErrorAction SilentlyContinue)) {
        $n = [int]($d.Name -replace '\D')
        if ($n -gt $bestN -and (Test-Path (Join-Path $d.FullName 'Siemens.Engineering.dll'))) { $bestN = $n; $best = $d.FullName }
    }
    if (-not $best) { throw ('Siemens.Engineering.dll not found under ' + $pub) }
    return (Join-Path $best 'Siemens.Engineering.dll')
}

function Get-ServiceOfType($item, [type]$serviceType) {
    $gm = $item.GetType().GetMethods() | Where-Object { $_.Name -eq 'GetService' -and $_.IsGenericMethod } | Select-Object -First 1
    if (-not $gm) { return $null }
    try { $bound = $gm.MakeGenericMethod($serviceType); return $bound.Invoke($item, @()) } catch { return $null }
}

$api = Resolve-TiaApi
$tia = $null
$proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    if (-not (Test-Path $Project)) { throw ('Project not found: ' + $Project) }

    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))
    Write-Output ('OPEN: ' + $proj.Name + '  ' + $proj.Path.FullName)

    $devicesOut = @()

    function Collect-Item($item) {
        $addrs = @($item.Addresses)
        $chs = @($item.Channels)
        # Do NOT early-return when this item has no addresses: the root device item
        # has none, and its children (CPU, DI/DQ, AI) are the ones that do. An
        # early return here silently produces an empty export.
        $acc = @()
        if ($addrs.Count -gt 0 -or $chs.Count -gt 0) {
            $al = @()
            foreach ($a in $addrs) {
                $al += [pscustomobject]@{
                    io     = "$($a.IoType)"
                    start  = [int]$a.StartAddress
                    length = [int]$a.Length
                }
            }
            $cl = @()
            foreach ($c in $chs) {
                $cl += [pscustomobject]@{
                    io     = "$($c.IoType)"
                    number = [int]$c.Number
                    type   = "$($c.Type)"
                }
            }
            $acc += [pscustomobject]@{
                name      = "$($item.Name)"
                type      = "$($item.TypeIdentifier)"
                position  = "$($item.PositionNumber)"
                addresses = $al
                channels  = $cl
            }
        }
        foreach ($sub in @($item.DeviceItems)) { $acc += @(Collect-Item $sub) }
        return $acc
    }

    foreach ($dev in @($proj.Devices)) {
        if ($Device -ne '' -and $dev.Name -ne $Device) { continue }
        $items = @()
        foreach ($it in @($dev.DeviceItems)) { $items += @(Collect-Item $it) }
        $devicesOut += [pscustomobject]@{
            device = "$($dev.Name)"
            type   = "$($dev.TypeIdentifier)"
            items  = $items
        }
    }

    $payload = [pscustomobject]@{
        project     = "$($proj.Path.FullName)"
        projectName = "$($proj.Name)"
        exportedAt  = (Get-Date).ToString('s')
        devices     = $devicesOut
    }

    $enc = New-Object System.Text.UTF8Encoding($false)
    $dir = [System.IO.Path]::GetDirectoryName($Out)
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [System.IO.File]::WriteAllText($Out, ($payload | ConvertTo-Json -Depth 8), $enc)
    Write-Output ('IO_EXPORT_OK: ' + $Out)

    $proj.Close()
    Write-Output 'CLOSED'
}
catch {
    Write-Output ('FATAL: ' + $_.Exception.Message)
    $e = $_.Exception.InnerException; $lvl = 1
    while ($e) { Write-Output ('  [' + $lvl + '] ' + $e.Message); $e = $e.InnerException; $lvl++ }
    exit 1
}
finally {
    if ($proj) { try { $proj.Close() } catch {} }
    if ($tia) { try { $tia.Dispose() } catch {} }
}
