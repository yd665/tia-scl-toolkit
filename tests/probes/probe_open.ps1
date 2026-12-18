# probe_open.ps1 -- read-only: can Openness open this project? what is inside?
# ASCII only. Does NOT save, does NOT modify anything.
param(
    [Parameter(Mandatory = $true)][string]$Project,
    [switch]$TryCreate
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
        if ($n -gt $bestN -and (Test-Path (Join-Path $d.FullName 'Siemens.Engineering.dll'))) {
            $bestN = $n; $best = $d.FullName
        }
    }
    if (-not $best) { throw ('Siemens.Engineering.dll not found under ' + $pub) }
    return (Join-Path $best 'Siemens.Engineering.dll')
}

$api = Resolve-TiaApi
$tia = $null
$proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    Write-Output 'TIA: launched'

    if ($TryCreate) {
        $fi = New-Object System.IO.FileInfo($Project)
        if (-not (Test-Path $fi.DirectoryName)) { New-Item -ItemType Directory -Path $fi.DirectoryName -Force | Out-Null }
        if (Test-Path $Project) { Remove-Item $Project -Recurse -Force -Confirm:$false }
        Write-Output ('CREATE: ' + $fi.FullName)
        $proj = $tia.Projects.Create($fi, [Siemens.Engineering.ProjectComposition]::SingleUser)
        Write-Output 'CREATE OK'
    }
    else {
        $fi = New-Object System.IO.FileInfo($Project)
        Write-Output ('OPEN: ' + $fi.FullName)
        $proj = $tia.Projects.Open($fi)
    }

    Write-Output ('PROJECT: ' + $proj.Name + '  path=' + $proj.Path.FullName)
    Write-Output ('DEVICES: ' + @($proj.Devices).Count)
    foreach ($dev in @($proj.Devices)) {
        Write-Output ('  device: ' + $dev.Name + '  type=' + $dev.TypeIdentifier)
        foreach ($it in @($dev.DeviceItems)) {
            Write-Output ('    item: ' + $it.Name + '  pos=' + $it.PositionNumber + '  type=' + $it.TypeIdentifier)
        }
    }

    foreach ($dev in @($proj.Devices)) {
        foreach ($it in @($dev.DeviceItems)) {
            $addr = $null
            foreach ($p in @('StartAddress', 'Addresses')) {
                if ($it.PSObject.Properties.Name -contains $p) { $addr = $it.$p; break }
            }
            if ($addr) { Write-Output ('    ADDR ' + $it.Name + ' -> ' + $addr) }
        }
    }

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
