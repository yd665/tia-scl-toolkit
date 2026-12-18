# probe_addr.ps1 -- dump Addresses / Channels shape on a real project (read-only).
# ASCII only. Never saves.
param(
    [Parameter(Mandatory = $true)][string]$Project,
    [string]$ItemFilter = ''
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

function Dump-Obj($o, [string]$pad) {
    if ($null -eq $o) { Write-Output ($pad + '(null)'); return }
    foreach ($p in $o.PSObject.Properties) {
        if ($p.Name -in @('Parent', 'Container')) { continue }
        $v = $null
        try { $v = $p.Value } catch { continue }
        if ($v -is [System.Collections.IEnumerable] -and -not ($v -is [string])) { Write-Output ($pad + $p.Name + ' = <collection>'); continue }
        Write-Output ($pad + $p.Name + ' = ' + "$v")
    }
}

$api = Resolve-TiaApi
$tia = $null; $proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))
    Write-Output ('OPEN OK: ' + $proj.Name)

    $dev = @($proj.Devices)[0]
    function Walk($item, [int]$depth) {
        $pad = '  ' * $depth
        $nm = $item.Name
        if ($ItemFilter -eq '' -or $nm -like $ItemFilter) {
            Write-Output ($pad + '=== ITEM: ' + $nm + ' | ' + $item.TypeIdentifier)
            $addrs = @($item.Addresses)
            Write-Output ($pad + '  Addresses.Count=' + $addrs.Count)
            foreach ($a in $addrs) {
                Write-Output ($pad + '  -- address --')
                Dump-Obj $a ($pad + '    ')
            }
            $chs = @($item.Channels)
            Write-Output ($pad + '  Channels.Count=' + $chs.Count)
            $k = 0
            foreach ($c in $chs) {
                if ($k -ge 3) { Write-Output ($pad + '    ...'); break }
                Write-Output ($pad + '  -- channel --')
                Dump-Obj $c ($pad + '    ')
                $k++
            }
        }
        foreach ($s in @($item.DeviceItems)) { Walk $s ($depth + 1) }
    }
    Walk $dev 1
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
