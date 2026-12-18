# scl_import.ps1 -- Import SCL / DB / UDT source files into a TIA Portal project.
#
# Different from lad_import.ps1: that one feeds SimaticML XML straight into
# Blocks.Import, which CANNOT parse .scl text. Source files have to go through
# ExternalSources.Import + GenerateBlocksFromSource instead.
#
# Encoding: STEP 7 reads external sources with the system ANSI codepage, not UTF-8.
# A UTF-8 file with Chinese comments imports as mojibake and can fail to generate.
# Convert to GBK first (see scripts/deploy_scl.py) or keep the source pure ASCII.
#
# ASCII only -- PowerShell 5.1 misreads UTF-8 without BOM.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scl_import.ps1 -Path x.scl -Project "...ap19"
#   ... -Path <dir>          import every .scl, .db and .udt in the directory, one by one
#   ... -Path <dir> -Merge   concatenate into one source (faster, worse error location)
#   add -NoCompile / -NoSave / -KeepSource

param(
    [Parameter(Mandatory = $true)][string]$Path,
    [Parameter(Mandatory = $true)][string]$Project,
    [switch]$Merge,
    [switch]$ClearAll,
    [switch]$ConfirmClear,
    [switch]$NoCompile,
    [switch]$NoSave,
    [switch]$KeepSource,
    [string[]]$InstanceDB,
    [switch]$ForceOpen,
    [switch]$IKnowVersion,
    [string]$EvidenceDir,
    [string]$VerifySrc,
    [switch]$SaveEvenIfMismatch,
    [string]$PythonExe = 'python'
)
# -EvidenceDir: export every block with GenerateSource to <dir>\before before touching the
# project and to <dir>\after after import+compile. When -VerifySrc (default: -Path before
# merging) is available, this script itself runs readback_verify.py --src <VerifySrc>
# --after <dir>\after and sets ReadbackOk. On mismatch the project is NOT saved unless
# -SaveEvenIfMismatch is given, so the .ap19 on disk stays exactly as it was.
# -InstanceDB takes "DBName=FBName" pairs and creates instance DBs through the
# Openness API. SCL source cannot express this: `DATA_BLOCK "X" "FB_Y"` is not
# recognised and produces an empty DB; only CreateInstanceDB expands the FB interface.

$ErrorActionPreference = 'Stop'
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
$global:CompileOk = $true
$global:ReadbackOk = $true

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

function Get-AllTypes($group) {
    $out = @()
    foreach ($t in @($group.Types)) { $out += $t }
    $sub = @()
    try { $sub = @($group.Groups) } catch { $sub = @() }
    foreach ($g in $sub) { $out += Get-AllTypes $g }
    return $out
}

function Export-AllBlocks($plc, [string]$dir) {
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $grp = $plc.ExternalSourceGroup
    $all = @(Get-AllBlocks $plc.BlockGroup)
    $ok = 0; $fail = 0
    foreach ($b in $all) {
        $tn = $b.GetType().Name
        $ext = '.scl'
        if ($tn -match 'DB|DataBlock') { $ext = '.db' }
        $safe = ($b.Name -replace '[\\/:*?"<>|]', '_')
        $path = Join-Path $dir ($safe + $ext)
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
        try {
            $arr = [Siemens.Engineering.SW.ExternalSources.IGenerateSource[]]@([Siemens.Engineering.SW.ExternalSources.IGenerateSource]$b)
            $grp.GenerateSource($arr, (New-Object System.IO.FileInfo($path)), [Siemens.Engineering.SW.ExternalSources.GenerateOptions]::None)
            $ok++
        }
        catch {
            $fail++
            $msg = $_.Exception.Message
            if ($_.Exception.InnerException) { $msg = $_.Exception.InnerException.Message }
            Write-Output ('  [evidence] export FAIL ' + $b.Name + ': ' + $msg)
        }
    }
    $types = @()
    try { $types = @(Get-AllTypes $plc.TypeGroup) } catch { $types = @() }
    foreach ($t in $types) {
        $tn = $t.GetType().Name
        $safe = ($t.Name -replace '[\\/:*?"<>|]', '_')
        $path = Join-Path $dir ($safe + '.udt')
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
        try {
            $arr = [Siemens.Engineering.SW.ExternalSources.IGenerateSource[]]@([Siemens.Engineering.SW.ExternalSources.IGenerateSource]$t)
            $grp.GenerateSource($arr, (New-Object System.IO.FileInfo($path)), [Siemens.Engineering.SW.ExternalSources.GenerateOptions]::None)
            $ok++
        }
        catch {
            $fail++
            $msg = $_.Exception.Message
            if ($_.Exception.InnerException) { $msg = $_.Exception.InnerException.Message }
            Write-Output ('  [evidence] export FAIL UDT ' + $t.Name + ': ' + $msg)
        }
    }
    return @($ok, $fail)
}

function Flatten-Messages($res) {
    $acc = @()
    foreach ($m in @($res.Messages)) {
        if (($m.PSObject.Properties.Name -contains 'Messages') -and (@($m.Messages).Count -gt 0)) {
            $acc += Flatten-Messages $m
        }
        else { $acc += $m }
    }
    return $acc
}

# Message objects carry Description + Path (line number), not Text. Reading Text
# yields $null and the report comes out empty, which is worse than useless.
function Get-MsgText($m) {
    foreach ($p in @('Text', 'Description')) {
        if ($m.PSObject.Properties.Name -contains $p) {
            $v = $m.$p
            if ($null -ne $v -and "$v".Trim() -ne '') { return "$v".Trim() }
        }
    }
    return '(no text)'
}

function Get-MsgLevel($m) {
    foreach ($p in @('Severity', 'State')) {
        $v = $m.$p
        if ($v) { return [string]$v }
    }
    return ''
}

function Get-MsgPath($m) {
    if ($m.PSObject.Properties.Name -contains 'Path') {
        $p = $m.Path
        if ($null -ne $p) { return "$p" }
    }
    return ''
}

$tia = $null
$proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    if (-not (Test-Path $Project)) { throw "Project not found: $Project" }
    if (-not (Test-Path $Path)) { throw "Path not found: $Path" }

    # ---- Version gate.  TIA opens its own version and older ones only; opening
    # an OLDER project silently UPGRADES it on save, which cannot be undone.
    # The expected extension is DERIVED from the resolved Portal version, never
    # hard-coded: the same script must work on V15..V21 and on any machine.
    # Project NEWER than this TIA -> hard stop (it simply cannot be opened), no
    # escape switch.  Project OLDER -> stop unless -IKnowVersion, because the
    # upgrade is irreversible and must happen on a copy.
    $tiaVer = 0
    $mv = [regex]::Match($api, 'V(\d+)\\?$')
    if ($mv.Success) { $tiaVer = [int]$mv.Groups[1].Value }
    $projVer = 0
    $mp = [regex]::Match([System.IO.Path]::GetExtension($Project).ToLower(), '^\.ap(\d+)$')
    if ($mp.Success) { $projVer = [int]$mp.Groups[1].Value }
    if (($tiaVer -gt 0) -and ($projVer -gt 0)) {
        Write-Output ('[gate] openness V' + $tiaVer + '  project .ap' + $projVer)
        if ($projVer -gt $tiaVer) {
            Write-Output ('[gate] project is NEWER than this TIA: V' + $tiaVer + ' cannot open .ap' + $projVer + '.')
            Write-Output '[gate] Open it with the matching TIA version, or convert it first. Nothing was opened.'
            exit 4
        }
        if ($projVer -lt $tiaVer) {
            if ($IKnowVersion) {
                Write-Output ('[gate] upgrading .ap' + $projVer + ' -> V' + $tiaVer + ' (irreversible) on -IKnowVersion')
            }
            else {
                Write-Output ('[gate] .ap' + $projVer + ' opened in V' + $tiaVer + ' gets UPGRADED on save, and that cannot be undone.')
                Write-Output '[gate] Do it on a copy, then re-run with -IKnowVersion. Nothing was opened.'
                exit 4
            }
        }
    }
    else {
        Write-Output ('[gate] version gate skipped (openness V' + $tiaVer + ', project .ap' + $projVer + ')')
    }

    # ---- Pre-connect state check: is the target project already open in a TIA
    # instance?  GetProcesses() is read-only: it opens nothing, saves nothing and
    # touches no project.  Only "the very same project file is open" is blocked.
    # Another instance holding a DIFFERENT project is fine -- Openness allows it,
    # so blocking there would only break normal runs.
    # A probe failure is never treated as "conflict": it must not stop automation.
    $targetPath = (New-Object System.IO.FileInfo($Project)).FullName
    try {
        $openList = @()
        foreach ($tp in @([Siemens.Engineering.TiaPortal]::GetProcesses())) {
            $pp = $null
            try { $pp = $tp.ProjectPath } catch { }
            if ($pp) { $openList += $pp.FullName }
        }
        if ($openList.Count -gt 0) {
            Write-Output ('[gate] TIA already open: ' + ($openList -join ' | '))
        }
        if ($openList -contains $targetPath) {
            if ($ForceOpen) {
                Write-Output ('[gate] target project is open; continuing on -ForceOpen: ' + $targetPath)
            }
            else {
                Write-Output ('[gate] target project is ALREADY OPEN in TIA: ' + $targetPath)
                Write-Output '[gate] Opening it again collides with the open session; unsaved edits may be lost.'
                Write-Output '[gate] Close it in TIA first, or add -ForceOpen once you have saved.'
                exit 3
            }
        }
    }
    catch {
        Write-Output ('[gate] state probe failed (not blocking): ' + $_.Exception.Message)
    }

    # Collect the files to import
    $verifyPath = $Path
    if ($VerifySrc) { $verifyPath = $VerifySrc }
    $files = @()
    if ((Get-Item $Path).PSIsContainer) {
        # .scl = code blocks, .db = data blocks, .udt = UDT exported by GenerateSource (all TIA sources)
        $files = @(Get-ChildItem -Path $Path -File | Where-Object { $_.Extension -ieq '.scl' -or $_.Extension -ieq '.db' -or $_.Extension -ieq '.udt' } | Sort-Object Name | ForEach-Object { $_.FullName })
        if ($files.Count -eq 0) { throw "No .scl/.db/.udt files under $Path" }
    }
    else {
        $files = @((Get-Item $Path).FullName)
    }

    if ($Merge -and $files.Count -gt 1) {
        $merged = Join-Path ([System.IO.Path]::GetTempPath()) ('scl_merged_' + $PID + '_' + [Environment]::TickCount + '.scl')
        $sb = New-Object System.Text.StringBuilder
        foreach ($f in $files) {
            [void]$sb.AppendLine("// ---- source: " + [System.IO.Path]::GetFileName($f))
            [void]$sb.AppendLine([System.IO.File]::ReadAllText($f, [System.Text.Encoding]::GetEncoding(936)))
        }
        [System.IO.File]::WriteAllText($merged, $sb.ToString(), [System.Text.Encoding]::GetEncoding(936))
        $files = @($merged)
        Write-Output 'MERGED into one source'
    }

    Write-Output "OPEN: $Project"
    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))

    $plc = Get-PlcSoftware $proj
    if (-not $plc) { throw 'PlcSoftware not found in project' }
    Write-Output 'PLC: ok'

    # Evidence BEFORE any mutation: generate source for every block (read-only).
    if ($EvidenceDir) {
        $evBefore = Join-Path ([System.IO.Path]::GetFullPath($EvidenceDir)) 'before'
        $rb = Export-AllBlocks $plc $evBefore
        Write-Output ('[evidence] before: ok=' + $rb[0] + ' fail=' + $rb[1] + ' -> ' + $evBefore)
    }

    # Optional: wipe the block folder first. Needed when re-building a whole generated
    # project into a template project -- otherwise the template's DB_Params/Main collide
    # with the generated ones and you silently test a half-old / half-new program.
    if ($ClearAll) {
        $all = @(Get-AllBlocks $plc.BlockGroup)
        if (-not $ConfirmClear) {
            Write-Output ('--- CLEAR ABORTED: ' + $all.Count + ' block(s) would be deleted ---')
            foreach ($b in $all) { Write-Output ('  ' + $b.GetType().Name + ' ' + $b.Name) }
            Write-Output 'Re-run with -ConfirmClear (deploy_scl.py --clear --yes) to delete these.'
            exit 1
        }
        Write-Output '--- CLEAR BLOCKS ---'
        # DB first: instance DBs point at FBs and cannot be deleted after their FB is gone.
        # Match both '*DB' and 'DataBlock'-style names -- a type name that is neither
        # must still not be deleted before the FBs it may reference.
        $dbs = @($all | Where-Object { $_.GetType().Name -match 'DB|DataBlock' })
        $rest = @($all | Where-Object { $_.GetType().Name -notmatch 'DB|DataBlock' })
        foreach ($b in ($dbs + $rest)) {
            try { $b.Delete(); Write-Output ('  deleted ' + $b.Name) }
            catch {
                # OB1 and friends may refuse; not fatal, the import will replace them.
                Write-Output ('  keep ' + $b.Name + ' (' + $_.Exception.Message + ')')
            }
        }
        # Second pass: anything kept only because it was ordered too early.
        foreach ($b in @(Get-AllBlocks $plc.BlockGroup)) {
            try { $b.Delete(); Write-Output ('  deleted (2nd pass) ' + $b.Name) }
            catch { Write-Output ('  keep ' + $b.Name + ' (' + $_.Exception.Message + ')') }
        }
    }

    $group = $plc.ExternalSourceGroup.ExternalSources
    $genErrors = 0
    foreach ($f in $files) {
        $name = [System.IO.Path]::GetFileName($f)
        Write-Output ('--- SOURCE: ' + $name)
        try {
            # V19 exposes CreateFromFile(name, path) on the composition -- there is no
            # Import(FileInfo, ImportOptions) overload here (that one is for Blocks).
            $esName = [System.IO.Path]::GetFileNameWithoutExtension($f)
            $src = $group.CreateFromFile($esName, $f)
        }
        catch {
            Write-Output ('  [Import FAILED] ' + $_.Exception.Message)
            $e = $_.Exception.InnerException
            $lvl = 1
            while ($e) { Write-Output ('  [' + $lvl + '] ' + $e.Message); $e = $e.InnerException; $lvl++ }
            $genErrors++
            continue
        }
        Write-Output ('  imported: ' + $src.Name)
        try {
            $src.GenerateBlocksFromSource()
            Write-Output '  generated: ok'
        }
        catch {
            Write-Output ('  [Generate FAILED] ' + $_.Exception.Message)
            $e = $_.Exception.InnerException
            $lvl = 1
            while ($e) { Write-Output ('  [' + $lvl + '] ' + $e.Message); $e = $e.InnerException; $lvl++ }
            $genErrors++
        }
        if (-not $KeepSource) {
            try { $src.Delete(); Write-Output '  source deleted' } catch { Write-Output '  source kept (delete failed)' }
        }
    }

    if ($genErrors -gt 0) {
        Write-Output ('RESULT: FAIL (' + $genErrors + ' source(s) failed before compile)')
        $global:CompileOk = $false
    }

    # ---- Instance DBs. A multi-instance member (M01 : "FB_Motor") can only live
    # in an FB's Static section, and "turn that FB into a DB" is not expressible
    # in SCL source. This API expands the FB interface, same as right-click in TIA.
    if ($InstanceDB) {
        Write-Output '--- INSTANCE DB ---'
        # Compile the sources first. CreateInstanceDB reads the FB's interface, and
        # an FB whose Static members are themselves FBs (multi-instance) does not
        # expose those members until it has been compiled once.
        $pre = Get-ServiceOfType $plc ([Siemens.Engineering.Compiler.ICompilable])
        if ($pre) {
            Write-Output '  pre-compile before instancing'
            $null = $pre.Compile()
        }
        # Caller passes all specs via one -File argument ("A=F1,B=F2"), so split here.
        $specs = @()
        foreach ($raw in @($InstanceDB)) {
            foreach ($one in ("$raw" -split ',')) {
                $t = $one.Trim()
                if ($t) { $specs += $t }
            }
        }
        $nextNum = 100
        foreach ($spec in $specs) {
            $parts = $spec.Split('=')
            if ($parts.Count -ne 2) {
                Write-Output ('  [skip] expected DBName=FBName, got: ' + $spec)
                continue
            }
            $dbName = $parts[0].Trim()
            $fbName = $parts[1].Trim()
            try {
                # Manual number: with isAutoNumbered=true the returned block reports
                # Number 0 and comes out without the FB members expanded.
                # Each instance DB needs its OWN number - a fixed 100 collides on #2.
                while (@($plc.BlockGroup.Blocks | Where-Object { $_.Number -eq $nextNum }).Count -gt 0) {
                    $nextNum++
                }
                $db = $plc.BlockGroup.Blocks.CreateInstanceDB($dbName, $false, $nextNum, $fbName)
                Write-Output ('  created ' + $dbName + ' -> ' + $fbName + '  (DB' + $db.Number + ')')
                $nextNum++
            }
            catch {
                Write-Output ('  [InstanceDB FAILED] ' + $dbName + ' -> ' + $fbName + ' : ' + $_.Exception.Message)
                $global:CompileOk = $false
            }
        }
    }

    if (-not $NoCompile) {
        Write-Output '--- COMPILE ---'
        $comp = Get-ServiceOfType $plc ([Siemens.Engineering.Compiler.ICompilable])
        if (-not $comp) { throw 'ICompilable service not found on PlcSoftware' }
        $r = $comp.Compile()

        $msgs = @(Flatten-Messages $r)
        foreach ($m in @($msgs | Where-Object { (Get-MsgLevel $_) -eq 'Error' } | Select-Object -First 25)) {
            Write-Output ('  [Error] line ' + (Get-MsgPath $m) + ' : ' + (Get-MsgText $m))
        }
        foreach ($m in @($msgs | Where-Object { (Get-MsgLevel $_) -eq 'Warning' } | Select-Object -First 10)) {
            Write-Output ('  [Warning] line ' + (Get-MsgPath $m) + ' : ' + (Get-MsgText $m))
        }

        # Counting: $r.Messages can hold several top-level entries and EVERY one
        # carries its own ErrorCount/WarningCount. The trailing summary entry
        # "Compiling finished (errors: 0; warnings: N)" repeats the totals, so
        # summing over all entries double-counts. Measured 2026-12-13 on V19:
        # one real warning, entries (1 + 1) summed to 2, summary entry said 1.
        # Use the summary entry when it is there; sum only as a fallback.
        $errTotal = -1
        $warnTotal = -1
        $sumErr = 0
        $sumWarn = 0
        $entries = 0
        $usedSummary = $false
        foreach ($dev in @($r.Messages)) {
            $entries++
            if ($dev.PSObject.Properties.Name -contains 'ErrorCount') { $sumErr += [int]$dev.ErrorCount }
            if ($dev.PSObject.Properties.Name -contains 'WarningCount') { $sumWarn += [int]$dev.WarningCount }
            if ((-not $usedSummary) -and ((Get-MsgText $dev) -like 'Compiling finished*')) {
                $usedSummary = $true
                if ($dev.PSObject.Properties.Name -contains 'ErrorCount') { $errTotal = [int]$dev.ErrorCount }
                if ($dev.PSObject.Properties.Name -contains 'WarningCount') { $warnTotal = [int]$dev.WarningCount }
            }
        }
        if (-not $usedSummary) { $errTotal = $sumErr; $warnTotal = $sumWarn }
        if ($errTotal -lt 0) { $errTotal = 0 }
        if ($warnTotal -lt 0) { $warnTotal = 0 }
        Write-Output ('COUNT: top-entries=' + $entries + '  sum=' + $sumErr + 'E/' + $sumWarn + 'W  used=' + $errTotal + 'E/' + $warnTotal + 'W  from=' + $(if ($usedSummary) { 'summary entry' } else { 'sum (no summary entry)' }))
        Write-Output ('STATE: ' + $r.State + '   errors=' + $errTotal + '  warnings=' + $warnTotal)
        Write-Output ('RESULT: ' + $(if ($errTotal -eq 0) { 'PASS (0 errors)' } else { 'FAIL' }))
        if ($errTotal -gt 0) { $global:CompileOk = $false }
    }

    if ($EvidenceDir) {
        $evAfter = Join-Path ([System.IO.Path]::GetFullPath($EvidenceDir)) 'after'
        $ra = Export-AllBlocks $plc $evAfter
        Write-Output ('[evidence] after: ok=' + $ra[0] + ' fail=' + $ra[1] + ' -> ' + $evAfter)
        # Readback self-proof BEFORE deciding to save: if the blocks read back different,
        # the project on disk must stay untouched.
        Write-Output '--- READBACK ---'
        $py = Join-Path $PSScriptRoot 'readback_verify.py'
        if (-not (Test-Path $py)) {
            Write-Output 'READBACK: UNVERIFIABLE (readback_verify.py missing)'
            $global:ReadbackOk = $false
        }
        elseif (-not (Test-Path $verifyPath)) {
            Write-Output ('READBACK: UNVERIFIABLE (verify source not found: ' + $verifyPath + ')')
            $global:ReadbackOk = $false
        }
        else {
            $vout = & $PythonExe $py --src $verifyPath --after $evAfter 2>&1
            $vcode = $LASTEXITCODE
            foreach ($ln in @($vout)) { Write-Output ('  ' + $ln) }
            if ($vcode -eq 0) {
                Write-Output 'READBACK: MATCH'
            }
            elseif ($vcode -eq 1) {
                Write-Output ('READBACK: DIFFERS -- evidence kept in ' + $evAfter)
                $global:ReadbackOk = $false
            }
            else {
                Write-Output ('READBACK: UNVERIFIABLE (readback_verify.py exit ' + $vcode + ') -- evidence kept in ' + $evAfter)
                $global:ReadbackOk = $false
            }
        }
    }

    if ($NoSave) { Write-Output 'NOT SAVED (changes discarded on close)' }
    elseif ((-not $global:ReadbackOk) -and (-not $SaveEvenIfMismatch)) {
        Write-Output 'NOT SAVED: readback failed, project file on disk is unchanged (pass -SaveEvenIfMismatch to keep the imported state)'
    }
    else { $proj.Save(); Write-Output 'SAVED' }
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

if (-not $global:ReadbackOk) { exit 6 }
if (-not $global:CompileOk) { exit 2 }
