# diagnose_compile.ps1 -- dump every compile message with full nesting, because
# the top-level result only carries counts, not text.
param(
    [Parameter(Mandatory = $true)][string]$Project
)

# Locate TIA Openness install. Override with TIA_OPENNESS_ROOT=<Portal Vxx folder>.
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
    if (-not $best) { throw 'TIA Openness PublicAPI not found. Set TIA_OPENNESS_ROOT to the Portal Vxx folder.' }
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
            $bestN = $n; $best = $d.FullName
        }
    }
    if (-not $best) { throw ('Siemens.Engineering.dll not found under ' + $pub) }
    return (Join-Path $best 'Siemens.Engineering.dll')
}

$api = Resolve-TiaApi

function Get-ServiceOfType($item, [type]$serviceType) {
    $gm = $item.GetType().GetMethods() | Where-Object { $_.Name -eq 'GetService' -and $_.IsGenericMethod } | Select-Object -First 1
    if (-not $gm) { return $null }
    try { return $gm.MakeGenericMethod($serviceType).Invoke($item, @()) } catch { return $null }
}

function Get-PlcSoftware($proj) {
    foreach ($dev in @($proj.Devices)) {
        foreach ($it in $dev.DeviceItems) {
            $sc = Get-ServiceOfType $it ([Siemens.Engineering.HW.Features.SoftwareContainer])
            if ($sc) {
                $sw = $sc.Software
                if ($sw -is [Siemens.Engineering.SW.PlcSoftware]) { return $sw }
            }
        }
    }
    return $null
}

function Dump-Result($res, $indent) {
    $pad = ' ' * $indent
    $typeName = $res.GetType().Name
    $props = ($res.PSObject.Properties | ForEach-Object { $_.Name }) -join ','
    Write-Output ($pad + 'NODE ' + $typeName + ' props=' + $props)
    foreach ($p in @('State', 'ErrorCount', 'WarningCount', 'Text', 'Severity', 'Description', 'Path')) {
        if ($res.PSObject.Properties.Name -contains $p) {
            $v = ''
            try { $v = $res.$p } catch {}
            if ($null -ne $v -and "$v" -ne '') { Write-Output ($pad + '  ' + $p + ' = ' + "$v") }
        }
    }
    if ($res.PSObject.Properties.Name -contains 'Messages') {
        foreach ($m in @($res.Messages)) { Dump-Result $m ($indent + 2) }
    }
}

$tia = $null
$proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))
    $plc = Get-PlcSoftware $proj
    Write-Output ('PLC: ' + $plc.Name)

    $comp = Get-ServiceOfType $plc ([Siemens.Engineering.Compiler.ICompilable])
    $r = $comp.Compile()
    Write-Output ('TOP STATE: ' + $r.State)
    Dump-Result $r 0
}
catch {
    Write-Output ('FATAL: ' + $_.Exception.Message)
}
finally {
    if ($proj) { try { $proj.Close() } catch {} }
    if ($tia) { try { $tia.Dispose() } catch {} }
}
