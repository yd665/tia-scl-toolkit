# scl_export.ps1 -- export every PLC block as SCL/DB source through Openness GenerateSource.
#
# V19 Openness exposes PlcExternalSourceSystemGroup.GenerateSource(IGenerateSource[], FileInfo[, GenerateOptions]).
# PlcBlock implements IGenerateSource. DB blocks must be given a '.db' target file name,
# code blocks a '.scl' target file name and UDT (PlcType/PlcStruct) a '.udt' target file
# name; otherwise TIA refuses the call (measured on V19 Update 4).
# The exported text keeps block titles, NON_RETAIN, library versions and comments, so it is
# a higher-fidelity "read back existing project" than the SimaticML XML export.
#
# Read-only: opens the project without UI, exports, closes WITHOUT Save.
# ASCII only -- PowerShell 5.1 misreads UTF-8 without BOM.
#
# Usage:
#   powershell -File scl_export.ps1 -Project "copy.ap19" -OutDir ".\_src_readback"
#   ... -Force          overwrite files already present in -OutDir
#   ... -Only "<regex>" only blocks whose name matches
#   ... -IKnowVersion / -ForceOpen   bypass the two pre-connect gates (same meaning as scl_import.ps1)

param(
    [Parameter(Mandatory = $true)][string]$Project,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [switch]$Force,
    [string]$Only,
    [switch]$IKnowVersion,
    [switch]$ForceOpen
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
    try { $bound = $gm.MakeGenericMethod($serviceType); return $bound.Invoke($item, @()) } catch { return $null }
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

function Get-AllBlocks($group) {
    $out = @()
    foreach ($b in @($group.Blocks)) { $out += $b }
    foreach ($g in @($group.Groups)) { $out += Get-AllBlocks $g }
    return $out
}

# UDT (PlcType) live in TypeGroup, not in BlockGroup. PlcType also implements IGenerateSource.
function Get-AllTypes($group) {
    $out = @()
    foreach ($t in @($group.Types)) { $out += $t }
    $sub = @()
    try { $sub = @($group.Groups) } catch { $sub = @() }
    foreach ($g in $sub) { $out += Get-AllTypes $g }
    return $out
}

# Write-rights probe: TIA reports a missing folder permission only in localized text.
# Only UnauthorizedAccessException means "rights"; a full disk or a lost connection is not.
# Returns $null when writable, otherwise the folder path.
function Test-FolderWritable($folder) {
    try {
        if (-not (Test-Path $folder)) { New-Item -ItemType Directory -Path $folder -Force | Out-Null }
    }
    catch [System.UnauthorizedAccessException] { return $folder }
    $probe = Join-Path $folder ('.write-probe-' + [Guid]::NewGuid().ToString('N'))
    try {
        $fs = New-Object System.IO.FileStream($probe, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None, 1, [System.IO.FileOptions]::DeleteOnClose)
        $fs.WriteByte(0)
        $fs.Dispose()
        return $null
    }
    catch [System.UnauthorizedAccessException] { return $folder }
    catch [System.IO.IOException] { return $null }
}

$tia = $null
$proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    if (-not (Test-Path $Project)) { throw "Project not found: $Project" }

    # ---- Version gate (same as scl_import.ps1): the expected extension is derived
    # from the resolved Portal version, never hard-coded.
    $tiaVer = 0
    $mv = [regex]::Match($api, 'V(\d+)\\?$')
    if ($mv.Success) { $tiaVer = [int]$mv.Groups[1].Value }
    $projVer = 0
    $mp = [regex]::Match([System.IO.Path]::GetExtension($Project).ToLower(), '^\.ap(\d+)$')
    if ($mp.Success) { $projVer = [int]$mp.Groups[1].Value }
    if (($tiaVer -gt 0) -and ($projVer -gt 0)) {
        Write-Output ('[gate] openness V' + $tiaVer + '  project .ap' + $projVer)
        if ($projVer -gt $tiaVer) {
            Write-Output ('[gate] project is NEWER than this TIA: V' + $tiaVer + ' cannot open .ap' + $projVer + '. Nothing was opened.')
            exit 4
        }
        if ($projVer -lt $tiaVer) {
            if ($IKnowVersion) { Write-Output ('[gate] opening .ap' + $projVer + ' in V' + $tiaVer + ' on -IKnowVersion') }
            else {
                Write-Output ('[gate] .ap' + $projVer + ' opened in V' + $tiaVer + ' gets UPGRADED on save, and that cannot be undone.')
                Write-Output '[gate] Nothing is saved by this export, but use a copy and re-run with -IKnowVersion. Nothing was opened.'
                exit 4
            }
        }
    }
    else { Write-Output ('[gate] version gate skipped (openness V' + $tiaVer + ', project .ap' + $projVer + ')') }

    # ---- Pre-connect state check: block only when the SAME project file is already open.
    $targetPath = (New-Object System.IO.FileInfo($Project)).FullName
    try {
        $openList = @()
        foreach ($tp in @([Siemens.Engineering.TiaPortal]::GetProcesses())) {
            $pp = $null
            try { $pp = $tp.ProjectPath } catch { }
            if ($pp) { $openList += $pp.FullName }
        }
        if ($openList.Count -gt 0) { Write-Output ('[gate] TIA already open: ' + ($openList -join ' | ')) }
        if ($openList -contains $targetPath) {
            if ($ForceOpen) { Write-Output ('[gate] target project is open; continuing on -ForceOpen: ' + $targetPath) }
            else {
                Write-Output ('[gate] target project is ALREADY OPEN in TIA: ' + $targetPath)
                Write-Output '[gate] Close it in TIA first, or add -ForceOpen.'
                exit 3
            }
        }
    }
    catch { Write-Output ('[gate] state probe failed (not blocking): ' + $_.Exception.Message) }

    # ---- Export folder write-rights preflight (before opening TIA).
    $full = [System.IO.Path]::GetFullPath($OutDir)
    $denied = Test-FolderWritable $full
    if ($denied) {
        Write-Output ('[gate] export folder is NOT writable: ' + $denied)
        Write-Output '[gate] TIA Portal cannot write generated source there. Choose a folder you can write to. Nothing was opened.'
        exit 5
    }

    Write-Output "OPEN: $Project"
    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))
    $plc = Get-PlcSoftware $proj
    if (-not $plc) { throw 'PlcSoftware not found in project' }
    Write-Output 'PLC: ok'

    $group = $plc.ExternalSourceGroup
    $all = @(Get-AllBlocks $plc.BlockGroup)
    Write-Output ('blocks total: ' + $all.Count)
    $ok = 0; $fail = 0; $exists = 0
    foreach ($b in $all) {
        if ($Only -and $b.Name -notmatch $Only) { continue }
        $tn = $b.GetType().Name
        $ext = '.scl'
        if ($tn -match 'DB|DataBlock') { $ext = '.db' }
        $safe = ($b.Name -replace '[\\/:*?"<>|]', '_')
        $path = Join-Path $full ($safe + $ext)
        if (Test-Path -LiteralPath $path) {
            if (-not $Force) {
                Write-Output ('  EXISTS ' + $b.Name + ' (' + $tn + ') ' + $ext + ' -- pass -Force to overwrite')
                $exists++
                continue
            }
            Remove-Item -LiteralPath $path -Force
        }
        try {
            $arr = [Siemens.Engineering.SW.ExternalSources.IGenerateSource[]]@([Siemens.Engineering.SW.ExternalSources.IGenerateSource]$b)
            $group.GenerateSource($arr, (New-Object System.IO.FileInfo($path)), [Siemens.Engineering.SW.ExternalSources.GenerateOptions]::None)
            $ok++
            Write-Output ('  OK ' + $b.Name + ' (' + $tn + ') ' + $ext + ' ' + (Get-Item -LiteralPath $path).Length)
        }
        catch {
            $fail++
            $msg = $_.Exception.Message
            if ($_.Exception.InnerException) { $msg = $_.Exception.InnerException.Message }
            Write-Output ('  FAIL ' + $b.Name + ' (' + $tn + '): ' + $msg)
        }
    }
    $types = @()
    try { $types = @(Get-AllTypes $plc.TypeGroup) } catch { $types = @() }
    Write-Output ('types total: ' + $types.Count)
    $tOk = 0; $tFail = 0; $tExists = 0
    foreach ($t in $types) {
        if ($Only -and $t.Name -notmatch $Only) { continue }
        $tn = $t.GetType().Name
        $ext = '.udt'
        $safe = ($t.Name -replace '[\\/:*?"<>|]', '_')
        $path = Join-Path $full ($safe + $ext)
        if (Test-Path -LiteralPath $path) {
            if (-not $Force) {
                Write-Output ('  EXISTS ' + $t.Name + ' (' + $tn + ') ' + $ext + ' -- pass -Force to overwrite')
                $tExists++
                continue
            }
            Remove-Item -LiteralPath $path -Force
        }
        try {
            $arr = [Siemens.Engineering.SW.ExternalSources.IGenerateSource[]]@([Siemens.Engineering.SW.ExternalSources.IGenerateSource]$t)
            $group.GenerateSource($arr, (New-Object System.IO.FileInfo($path)), [Siemens.Engineering.SW.ExternalSources.GenerateOptions]::None)
            $tOk++
            Write-Output ('  OK UDT ' + $t.Name + ' (' + $tn + ') ' + $ext + ' ' + (Get-Item -LiteralPath $path).Length)
        }
        catch {
            $tFail++
            $msg = $_.Exception.Message
            if ($_.Exception.InnerException) { $msg = $_.Exception.InnerException.Message }
            Write-Output ('  FAIL UDT ' + $t.Name + ' (' + $tn + '): ' + $msg)
        }
    }
    $ok += $tOk; $fail += $tFail; $exists += $tExists
    Write-Output ('EXPORTED: ok=' + $ok + ' (UDT ' + $tOk + ') fail=' + $fail + ' exists=' + $exists)
    if ($fail -gt 0 -or $exists -gt 0) {
        Write-Output ('RESULT: FAIL (ok=' + $ok + ' fail=' + $fail + ' exists=' + $exists + ')')
        exit 2
    }
    Write-Output 'RESULT: OK'
}
catch {
    Write-Output ('FATAL: ' + $_.Exception.Message)
    $e = $_.Exception.InnerException
    $lvl = 1
    while ($e) { Write-Output ('  [' + $lvl + '] ' + $e.Message); $e = $e.InnerException; $lvl++ }
    exit 1
}
finally {
    if ($proj) { try { $proj.Close() } catch {} }
    if ($tia) { try { $tia.Dispose() } catch {} }
}