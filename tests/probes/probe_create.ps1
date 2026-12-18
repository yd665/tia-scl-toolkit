# probe_create.ps1 -- create a throwaway project and dump what Openness exposes
# about hardware addresses and blocks. ASCII only. Read-only w.r.t. existing projects.
param(
    [Parameter(Mandatory = $true)][string]$Target,
    [string[]]$OrderNumber = @(
        'OrderNumber:6ES7 214-1AG40-0XB0/V4.4',
        'OrderNumber:6ES7 214-1AG40-0XB0/V4.3',
        'OrderNumber:6ES7 214-1AG40-0XB0/V4.2',
        'OrderNumber:6ES7 214-1AG40-0XB0/V4.1',
        'OrderNumber:6ES7 214-1AG40-0XB0/V4.0',
        'OrderNumber:6ES7 214-1AG40-0XB0'
    )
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

    $fi = New-Object System.IO.FileInfo($Target)
    if (-not (Test-Path $fi.DirectoryName)) { New-Item -ItemType Directory -Path $fi.DirectoryName -Force | Out-Null }
    Write-Output ('CREATE: ' + $fi.FullName)
    $createMethods = @($tia.Projects.GetType().GetMethods() | Where-Object { $_.Name -eq 'Create' })
    foreach ($m in $createMethods) {
        Write-Output ('  Create overload: ' + (($m.GetParameters() | ForEach-Object { $_.ParameterType.Name + ' ' + $_.Name }) -join ', '))
    }
    # V19 signature: Projects.Create(DirectoryInfo targetDirectory, String name)
    $parentDir = [System.IO.DirectoryInfo]::new([System.IO.Path]::GetDirectoryName($fi.FullName))
    $projName = [System.IO.Path]::GetFileNameWithoutExtension($fi.Name)
    $proj = $tia.Projects.Create($parentDir, $projName)
    Write-Output ('CREATE OK: ' + $proj.Path.FullName)

    $dev = $null
    foreach ($m in @($proj.Devices.GetType().GetMethods() | Where-Object { $_.Name -eq 'CreateWithItem' })) {
        Write-Output ('  CreateWithItem overload: ' + (($m.GetParameters() | ForEach-Object { $_.ParameterType.FullName + ' ' + $_.Name }) -join ', '))
    }
    foreach ($on in $OrderNumber) {
        try {
            # V19: CreateWithItem(typeIdentifier, name, DeviceUserRole) -- role enum value 0
            $dev = $proj.Devices.CreateWithItem($on, 'PLC_1', 0)
            Write-Output ('DEVICE OK: ' + $on)
            break
        }
        catch {
            Write-Output ('DEVICE FAIL: ' + $on + ' -> ' + $_.Exception.Message)
        }
    }
    if (-not $dev) { throw 'no candidate order number accepted' }

    Write-Output '--- DEVICE ITEM TREE ---'
    function Dump-Item($item, [int]$depth) {
        $pad = '  ' * $depth
        $props = @()
        foreach ($p in $item.PSObject.Properties) {
            if ($p.Name -in @('Parent', 'DeviceItems', 'GetService', 'PositionNumber', 'Name', 'TypeIdentifier')) { continue }
            $v = $null
            try { $v = $p.Value } catch { continue }
            if ($null -eq $v) { continue }
            if ($v -is [System.Collections.IEnumerable] -and -not ($v -is [string])) { $v = '<collection>' }
            $props += ($p.Name + '=' + "$v")
        }
        Write-Output ($pad + 'ITEM ' + $item.Name + ' | ' + $item.TypeIdentifier + ' | pos=' + $item.PositionNumber)
        Write-Output ($pad + '  props: ' + ($props -join ' ; '))
        $methods = @($item.GetType().GetMethods() | Where-Object { $_.Name -like '*Address*' -or $_.Name -like '*Channel*' } | ForEach-Object { $_.Name })
        if ($methods.Count -gt 0) { Write-Output ($pad + '  methods: ' + (($methods | Select-Object -Unique) -join ',')) }
        foreach ($sub in @($item.DeviceItems)) { Dump-Item $sub ($depth + 1) }
    }
    Dump-Item $dev (1)

    Write-Output '--- BLOCKS ---'
    foreach ($di in @($dev.DeviceItems)) {
        $sc = $null
        $gm = $di.GetType().GetMethods() | Where-Object { $_.Name -eq 'GetService' -and $_.IsGenericMethod } | Select-Object -First 1
        if ($gm) {
            try {
                $bound = $gm.MakeGenericMethod([Siemens.Engineering.HW.Features.SoftwareContainer])
                $sc = $bound.Invoke($di, @())
            }
            catch {}
        }
        if ($sc) {
            $sw = $sc.Software
            Write-Output ('  PLC software: ' + $sw.GetType().Name)
            foreach ($b in @($sw.BlockGroup.Blocks)) { Write-Output ('    block: ' + $b.Name + ' (' + $b.GetType().Name + ')') }
            break
        }
    }

    $proj.Save()
    Write-Output 'SAVED'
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
