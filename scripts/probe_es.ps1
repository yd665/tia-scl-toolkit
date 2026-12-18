# probe_es.ps1 -- reflect over the ExternalSources API to find the real import methods.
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
[System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
[System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
Add-Type -Path (Resolve-TiaDll)

$asm = [Siemens.Engineering.TiaPortal].Assembly
$types = $asm.GetTypes() | Where-Object { $_.FullName -like '*ExternalSources*' }
foreach ($t in $types) {
    Write-Output ('TYPE: ' + $t.FullName)
    foreach ($m in $t.GetMethods() | Where-Object { $_.DeclaringType -eq $t }) {
        $ps = ($m.GetParameters() | ForEach-Object { $_.ParameterType.Name + ' ' + $_.Name }) -join ', '
        Write-Output ('   M ' + $m.ReturnType.Name + ' ' + $m.Name + '(' + $ps + ')')
    }
    foreach ($p in $t.GetProperties() | Where-Object { $_.DeclaringType -eq $t }) {
        Write-Output ('   P ' + $p.PropertyType.Name + ' ' + $p.Name)
    }
}

Write-Output '--- PlcSoftware members mentioning Source ---'
foreach ($p in [Siemens.Engineering.SW.PlcSoftware].GetProperties()) {
    if ($p.Name -like '*Source*') { Write-Output ('   P ' + $p.PropertyType.FullName + ' ' + $p.Name) }
}
