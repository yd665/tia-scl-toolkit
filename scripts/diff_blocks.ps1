# diff_blocks.ps1 -- read-only dump of the block list in a TIA project, as JSON.
#
# Used by diff_blocks.py to build the three tables (new / overwritten / project-only)
# BEFORE anything is written. This side only reads; it never calls Save().
#
# ASCII only -- PowerShell 5.1 misreads UTF-8 without BOM.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File diff_blocks.ps1 -Project x.ap19 -Out blocks.json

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
    if (-not $best) { throw 'TIA Openness PublicAPI not found.' }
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

function Get-PlcSoftware($proj) {
    foreach ($dev in @($proj.Devices)) {
        foreach ($it in @($dev.DeviceItems)) {
            $sc = Get-ServiceOfType $it ([Siemens.Engineering.HW.Features.SoftwareContainer])
            if ($sc) {
                $sw = $sc.Software
                if ($sw -is [Siemens.Engineering.SW.PlcSoftware]) { return $sw }
            }
        }
    }
    return $null
}

# Scalar properties only -- collections would blow up the JSON and mean nothing here.
function Get-BlockProps($b) {
    $h = @{}
    foreach ($p in $b.PSObject.Properties) {
        if ($p.Name -in @('Parent', 'BlockGroup', 'InstanceOfName', 'MemoryLayout')) { continue }
        $v = $null
        try { $v = $p.Value } catch { continue }
        if ($null -eq $v) { continue }
        if ($v -is [System.Collections.IEnumerable] -and -not ($v -is [string])) { continue }
        if ($v -is [datetime]) { $h[$p.Name] = $v.ToString('s'); continue }
        if ($v -is [string] -or $v -is [int] -or $v -is [long] -or $v -is [bool]) {
            $h[$p.Name] = "$v"
        }
        elseif ($v.GetType().IsEnum) { $h[$p.Name] = "$v" }
        else { $h[$p.Name] = "$v" }
    }
    return $h
}

function Get-AllBlocks($group) {
    $out = @()
    foreach ($b in @($group.Blocks)) { $out += $b }
    foreach ($g in @($group.Groups)) { $out += Get-AllBlocks $g }
    return $out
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
    Write-Output ('OPEN: ' + $proj.Name)

    $plc = Get-PlcSoftware $proj
    if (-not $plc) { throw 'PlcSoftware not found in project' }

    $list = @()
    foreach ($b in @(Get-AllBlocks $plc.BlockGroup)) {
        $list += [pscustomobject]@{
            name  = "$($b.Name)"
            kind  = $b.GetType().Name
            props = (Get-BlockProps $b)
        }
    }

    $groups = @()
    foreach ($g in @($plc.BlockGroup.Groups)) { $groups += "$($g.Name)" }

    $payload = [pscustomobject]@{
        project     = "$($proj.Path.FullName)"
        projectName = "$($proj.Name)"
        plcName     = "$($plc.Name)"
        exportedAt  = (Get-Date).ToString('s')
        groups      = $groups
        blocks      = $list
    }

    $enc = New-Object System.Text.UTF8Encoding($false)
    $dir = [System.IO.Path]::GetDirectoryName($Out)
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [System.IO.File]::WriteAllText($Out, ($payload | ConvertTo-Json -Depth 6), $enc)
    Write-Output ('BLOCK_EXPORT_OK: ' + $list.Count + ' blocks -> ' + $Out)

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
