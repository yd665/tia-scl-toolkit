# lad_import.ps1 -- Import SimaticML XML (LAD or SCL) into a TIA Portal project via Openness.
#
# Verified against D:\tia_smoke\build_all.ps1 which imported fc_flow.xml and compiled E=0 W=0.
# ASCII only -- PowerShell 5.1 misreads UTF-8 without BOM, so no Chinese in this file.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File lad_import.ps1 -Xml out.xml -Project "D:\...\X.ap19"
#   powershell -ExecutionPolicy Bypass -File lad_import.ps1 -Xml out.xml -Project "..." -NoCompile -NoSave
#   powershell -ExecutionPolicy Bypass -File lad_import.ps1 -List -Project "..."     # list blocks + language
#   powershell -ExecutionPolicy Bypass -File lad_import.ps1 -Export D:\out -Project "..."   # export blocks to XML
#   add -Only <regex> to filter block names for -List / -Export
#   -Replace: overwrite an existing block of the same name (default is to refuse)
#   -EvidenceDir <dir>: save candidate/before/after XML and run readback_verify.py.
#                       On mismatch/unverifiable the project is NOT saved (disk file unchanged,
#                       exit 6) unless -SaveEvenIfMismatch is given.
#   -CheckXmlOnly: run only the SimaticML import-window check on -Xml, open nothing

param(
    [string]$Xml,
    [Parameter(Mandatory = $true)][string]$Project,
    [switch]$Replace,
    [switch]$NoCompile,
    [switch]$NoSave,
    [switch]$List,
    [string]$Export,
    [string]$ExportTypes,
    [string]$Only,
    [string]$DiffReport,
    [switch]$NoDiffChecked,
    [string]$EvidenceDir,
    [switch]$CheckXmlOnly,
    [switch]$SaveEvenIfMismatch,
    [string]$PythonExe = 'python'
)
# -EvidenceDir: before/after XML backup + readback verification. Candidate XML is copied to
# candidate.xml, the replaced block exported to before.xml BEFORE deletion and the new block
# exported to after.xml AFTER import/compile; then readback_verify.py compares candidate vs
# after. On mismatch the evidence is kept and the project is NOT saved (-SaveEvenIfMismatch
# keeps it); nothing is auto-repaired or rolled back.
# -CheckXmlOnly: run only the SimaticML import-window check on -Xml (no TIA Portal opened).
# -DiffReport: directory produced by diff_blocks.py (contains diff_blocks.txt).
# -Replace now REQUIRES it, because deleting a block and importing another of the
# same name is the one operation with no undo. -NoDiffChecked is the documented
# opt-out; it prints a banner so the missing evidence is visible in the transcript.

$ErrorActionPreference = 'Stop'
$global:CompileOk = $true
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
$global:ReadbackOk = $true

# ---- SimaticML import window (documented "Version-specific SimaticML import").
# Up to V18 the API version must be >= the file's Engineering version; from V19 the file
# must be within V(api-3)..V(api).  A caller's document is NEVER relabelled: an outside
# header is refused before any native call; an in-window header passes unchanged.
function Get-TiaVersionFromRoot([string]$root) {
    $m = [regex]::Match($root, 'V(\d+)\\?$')
    if ($m.Success) { return [int]$m.Groups[1].Value }
    return 0
}
function Convert-EngineeringVersion([string]$text) {
    if ($null -eq $text) { return $null }
    $m = [regex]::Match($text.Trim(), '^V(?<major>\d{1,2})(?:\.(?<minor>\d{1,2}))?(?:\s+SP(?<sp>\d{1,2}))?$')
    if (-not $m.Success) { return $null }
    if ($m.Groups['minor'].Success -and $m.Groups['sp'].Success) { return $null }
    $major = [int]$m.Groups['major'].Value
    if ($major -lt 10) { return $null }
    $minor = 0
    if ($m.Groups['minor'].Success) { $minor = [int]$m.Groups['minor'].Value }
    elseif ($m.Groups['sp'].Success) { $minor = [int]$m.Groups['sp'].Value }
    return (New-Object System.Version($major, $minor))
}
function Get-SimaticMlHeaderVersion($doc) {
    $headers = @()
    foreach ($n in @($doc.DocumentElement.ChildNodes)) {
        if ($n.NodeType -eq 'Element' -and $n.LocalName -eq 'Engineering') { $headers += $n }
    }
    if ($headers.Count -ne 1) { return $null }
    $attrs = @()
    foreach ($a in @($headers[0].Attributes)) { if ($a.LocalName -eq 'version') { $attrs += $a } }
    if ($attrs.Count -ne 1) { return $null }
    return $attrs[0].Value
}
function Get-ImportWindowText([int]$tiaVer) {
    if ($tiaVer -ge 19) { return ('V' + ($tiaVer - 3) + ' to V' + $tiaVer) }
    return ('versions up to V' + $tiaVer)
}
# Returns $null when inside the window, otherwise the refusal text.
function Test-ImportWindow($doc, [int]$tiaVer) {
    if ($tiaVer -le 0) { return $null }
    $apiVer = New-Object System.Version($tiaVer, 0)
    $window = 'TIA Portal V' + $tiaVer + ' imports SimaticML engineering ' + (Get-ImportWindowText $tiaVer) + ' (Version-specific SimaticML import).'
    $fileVer = Get-SimaticMlHeaderVersion $doc
    if ($null -eq $fileVer) {
        return ('The document has no single Engineering version header; ' + $window + ' The header is never added or rewritten.')
    }
    $v = Convert-EngineeringVersion $fileVer
    if ($null -eq $v) {
        return ("The document's Engineering version '" + $fileVer + "' is not a TIA Portal version; " + $window)
    }
    $lowest = $null
    if ($tiaVer -ge 19) { $lowest = New-Object System.Version(($tiaVer - 3), 0) }
    if (($v -gt $apiVer) -or (($null -ne $lowest) -and ($v -lt $lowest))) {
        return ("The document's Engineering version " + $fileVer + " is outside the import window: " + $window + ' The header is never rewritten; export the object from a TIA Portal release inside the window.')
    }
    return $null
}
# SCL XML from V14 / V14 SP1 can be interface-only, and an SCL XML whose producer version
# cannot be parsed is unverified. Such XML cannot replace a complete PLC program.
# Returns $null (native-xml), 'interface-only' or 'unverified'.
function Get-BlockContentKind($doc, [string]$existingLanguage) {
    $langs = @()
    foreach ($e in @($doc.SelectNodes('//*[local-name()="ProgrammingLanguage"]'))) { $langs += "$($e.InnerText)".Trim() }
    $scl = $false
    foreach ($l in $langs) { if ($l -ieq 'SCL') { $scl = $true } }
    if ($existingLanguage -ieq 'SCL') { $scl = $true }
    $ver = Get-SimaticMlHeaderVersion $doc
    if ($scl -and (($null -ne $ver) -and $ver.ToUpper().StartsWith('V14'))) { return 'interface-only' }
    $producer = Convert-EngineeringVersion $ver
    $known = $false
    if ($null -ne $producer) {
        if (($producer.Major -eq 15 -and $producer.Minor -eq 1) -or ($producer.Major -ge 16 -and $producer.Major -le 21)) { $known = $true }
    }
    if ($scl -and (-not $known)) { return 'unverified' }
    return 'native-xml'
}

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

# Blocks can live in nested user groups, so walk the tree instead of only the root.
function Get-AllBlocks($group) {
    $out = @()
    foreach ($b in @($group.Blocks)) { $out += $b }
    foreach ($g in @($group.Groups)) { $out += Get-AllBlocks $g }
    return $out
}

# Compile() returns one result per device; the real messages live in the children's
# Messages collection. Reading Severity/Text off the top level yields empty strings,
# and the child count was being mistaken for the warning count. Flatten it.
# Compile messages expose either Text/Severity or Description/State depending on
# the Openness version. Try both -- assuming one shape silently drops messages.
function Get-MsgText($m) {
    foreach ($p in @('Text', 'Description')) {
        $v = $m.$p
        if ($v) { return [string]$v }
    }
    return ''
}

function Get-MsgLevel($m) {
    foreach ($p in @('Severity', 'State')) {
        $v = $m.$p
        if ($v) { return [string]$v }
    }
    return ''
}

function Flatten-Messages($res) {
    $acc = @()
    foreach ($m in @($res.Messages)) {
        if (($m.PSObject.Properties.Name -contains 'Messages') -and (@($m.Messages).Count -gt 0)) {
            $acc += Flatten-Messages $m
        }
        else {
            $acc += $m
        }
    }
    return $acc
}

$tia = $null
$proj = $null
try {
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.Contract.dll") | Out-Null
    [System.Reflection.Assembly]::LoadFrom("$api\Bin\PublicAPI\Siemens.Engineering.ClientAdapter.Interfaces.dll") | Out-Null
    Add-Type -Path (Resolve-TiaDll)

    if (-not (Test-Path $Project)) { throw "Project not found: $Project" }

    $doc = $null
    $blockName = $null
    $needXml = (-not ($List -or $Export -or $ExportTypes)) -or $CheckXmlOnly
    if ($needXml) {
        if (-not $Xml) { throw '-Xml is required unless -List / -Export / -ExportTypes is used' }
        if (-not (Test-Path $Xml)) { throw "XML not found: $Xml" }
        [xml]$doc = Get-Content -Path $Xml -Raw -Encoding UTF8
        $tiaVerWin = Get-TiaVersionFromRoot $api
        $refusal = Test-ImportWindow $doc $tiaVerWin
        if ($refusal) {
            Write-Output ('IMPORT WINDOW REFUSED: ' + $refusal)
            exit 5
        }
        $hdr = Get-SimaticMlHeaderVersion $doc
        if ($tiaVerWin -gt 0) { Write-Output ('[window] TIA V' + $tiaVerWin + ' accepts ' + (Get-ImportWindowText $tiaVerWin) + '; file Engineering version = ' + $hdr) }
        else { Write-Output ('[window] skipped (TIA version unknown); file Engineering version = ' + $hdr) }
        if ($CheckXmlOnly) { Write-Output 'WINDOW: OK'; return }
        foreach ($n in @($doc.DocumentElement.ChildNodes)) {
            if ($n.NodeType -ne 'Element' -or $n.LocalName -notlike 'SW.Blocks.*') { continue }
            foreach ($al in @($n.ChildNodes)) {
                if ($al.NodeType -ne 'Element' -or $al.LocalName -ne 'AttributeList') { continue }
                foreach ($a in @($al.ChildNodes)) {
                    if ($a.NodeType -eq 'Element' -and $a.LocalName -eq 'Name') { $blockName = $a.InnerText }
                }
            }
        }
        if (-not $blockName) { throw 'Cannot read <Name> from XML' }
        Write-Output "BLOCK: $blockName"
    }

    Write-Output "OPEN: $Project"
    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithoutUserInterface)
    $proj = $tia.Projects.Open((New-Object System.IO.FileInfo($Project)))

    $plc = Get-PlcSoftware $proj
    if (-not $plc) { throw 'PlcSoftware not found in project' }
    Write-Output 'PLC: ok'

    if ($List) {
        Write-Output '--- BLOCKS ---'
        foreach ($b in (Get-AllBlocks $plc.BlockGroup)) {
            if ($Only -and $b.Name -notmatch $Only) { continue }
            $lang = '?'
            try { $lang = $b.ProgrammingLanguage.ToString() } catch {}
            $num = '?'
            try { $num = $b.Number.ToString() } catch {}
            $extra = ''
            try {
                $db = $b
                if ($lang -eq 'DB') { $extra = '|' + $db.MemoryLayout }
            } catch {}
            Write-Output ('  {0}|{1}|{2}|{3}{4}' -f $b.Name, $b.GetType().Name, $lang, $num, $extra)
        }
        Write-Output '--- END ---'
        return
    }

    # Export every block to SimaticML XML. This is how we learn real Part names,
    # port names and TemplateValue entries for instruction templates we cannot guess.
    if ($Export) {
        if (-not (Test-Path $Export)) { New-Item -ItemType Directory -Path $Export -Force | Out-Null }
        $n = 0
        $skip = 0
        foreach ($b in (Get-AllBlocks $plc.BlockGroup)) {
            if ($Only -and $b.Name -notmatch $Only) { continue }
            $safe = ($b.Name -replace '[\\/:*?"<>|]', '_')
            $path = Join-Path $Export ($safe + '.xml')
            try {
                $b.Export((New-Object System.IO.FileInfo($path)), [Siemens.Engineering.ExportOptions]::None)
                $lang = '?'
                try { $lang = $b.ProgrammingLanguage.ToString() } catch {}
                Write-Output ('  EXPORTED {0}  [{1}]' -f $b.Name, $lang)
                $n++
            }
            catch {
                # System blocks (SFB/SFC) and know-how protected blocks cannot be
                # exported. A protected block's source is exactly what we cannot see.
                Write-Output ('  SKIP {0}' -f $b.Name)
                $skip++
            }
        }
        Write-Output ('EXPORTED: {0}   SKIPPED: {1}' -f $n, $skip)
        return
    }

    # UDT / PlcType live in TypeGroup, not in BlockGroup.
    # The "interface UDT" of a device class is here, which is worth copying more
    # than any block source.
    if ($ExportTypes) {
        if (-not (Test-Path $ExportTypes)) { New-Item -ItemType Directory -Path $ExportTypes -Force | Out-Null }
        $n = 0
        $skip = 0
        foreach ($t in @($plc.TypeGroup.Types)) {
            if ($Only -and $t.Name -notmatch $Only) { continue }
            $safe = ($t.Name -replace '[\\/:*?"<>|]', '_')
            $path = Join-Path $ExportTypes ($safe + '.xml')
            try {
                $t.Export((New-Object System.IO.FileInfo($path)), [Siemens.Engineering.ExportOptions]::None)
                Write-Output ('  EXPORTED TYPE {0}' -f $t.Name)
                $n++
            }
            catch {
                Write-Output ('  SKIP TYPE {0}' -f $t.Name)
                $skip++
            }
        }
        Write-Output ('EXPORTED TYPES: {0}   SKIPPED: {1}' -f $n, $skip)
        return
    }

    $old = $plc.BlockGroup.Blocks.Find($blockName)
    $existingLang = ''
    if ($old) { try { $existingLang = $old.ProgrammingLanguage.ToString() } catch { } }
    $contentKind = Get-BlockContentKind $doc $existingLang
    if ($contentKind -ne 'native-xml') {
        Write-Output ('IMPORT WINDOW REFUSED: ' + $contentKind + ' SCL XML cannot replace a complete PLC program. Nothing was changed.')
        exit 5
    }
    if ($old) {
        if (-not $Replace) {
            Write-Output ('BLOCK EXISTS: ' + $blockName + ' -- pass -Replace to overwrite')
            exit 1
        }
        # Overwriting = delete + import. There is no undo, and until now there was
        # no view of what would change. Refuse unless a diff report is supplied.
        if ($NoDiffChecked) {
            Write-Output 'WARNING: -NoDiffChecked -- overwriting without a diff report.'
            Write-Output 'WARNING: no evidence of what changed is being produced for this run.'
        }
        elseif (-not $DiffReport) {
            Write-Output ('OVERWRITE REFUSED: ' + $blockName)
            Write-Output 'Deleting and re-importing a block has no undo. Produce the diff first:'
            Write-Output '  python scripts\diff_blocks.py --project <copy.ap19> --src <src dir> --report <dir>'
            Write-Output '  then: lad_import.ps1 ... -Replace -DiffReport <dir>'
            Write-Output 'To overwrite anyway, pass -NoDiffChecked (recorded in the output).'
            exit 1
        }
        else {
            if (-not (Test-Path $DiffReport)) {
                Write-Output ('DIFF REPORT NOT FOUND: ' + $DiffReport)
                exit 1
            }
            $diffFile = Join-Path $DiffReport 'diff_blocks.txt'
            if (-not (Test-Path $diffFile)) {
                Write-Output ('DIFF REPORT INCOMPLETE: no diff_blocks.txt under ' + $DiffReport)
                exit 1
            }
            $listed = Select-String -Path $diffFile -Pattern ([regex]::Escape($blockName)) -SimpleMatch -ErrorAction SilentlyContinue
            if (-not $listed) {
                Write-Output ('DIFF REPORT DOES NOT MENTION ' + $blockName + ' -- the report is stale or for another project.')
                Write-Output ('  report: ' + (Resolve-Path $diffFile).Path)
                exit 1
            }
            Write-Output ('DIFF REPORT: ' + (Resolve-Path $diffFile).Path + '  (mentions ' + $blockName + ')')
        }
        $ev = $null
        if ($EvidenceDir) {
            $ev = [System.IO.Path]::GetFullPath($EvidenceDir)
            if (-not (Test-Path $ev)) { New-Item -ItemType Directory -Path $ev -Force | Out-Null }
            Copy-Item -LiteralPath $Xml -Destination (Join-Path $ev 'candidate.xml') -Force
            Write-Output ('[evidence] candidate.xml saved under ' + $ev)
        }
        if ($ev) {
            try {
                $bp = Join-Path $ev 'before.xml'
                if (Test-Path $bp) { Remove-Item -Force $bp }
                $old.Export((New-Object System.IO.FileInfo($bp)), [Siemens.Engineering.ExportOptions]::None)
                $hb = (Get-FileHash -Algorithm SHA256 -LiteralPath $bp).Hash
                Write-Output ('[evidence] before.xml sha256=' + $hb)
            }
            catch { Write-Output ('[evidence] before export FAILED: ' + $_.Exception.Message) }
        }
        $old.Delete()
        Write-Output ('DELETED old block: ' + $blockName)
    }
    if ((-not $old) -and $EvidenceDir) {
        $ev = [System.IO.Path]::GetFullPath($EvidenceDir)
        if (-not (Test-Path $ev)) { New-Item -ItemType Directory -Path $ev -Force | Out-Null }
        Copy-Item -LiteralPath $Xml -Destination (Join-Path $ev 'candidate.xml') -Force
        Write-Output ('[evidence] candidate.xml saved under ' + $ev)
    }

    try {
        $plc.BlockGroup.Blocks.Import((New-Object System.IO.FileInfo($Xml)), [Siemens.Engineering.ImportOptions]::None)
        Write-Output "IMPORT: ok"
    }
    catch {
        # The real reason is usually 2-3 levels down and each level only repeats
        # "Error when calling method 'Import'". Print the whole chain.
        Write-Output 'IMPORT FAIL:'
        $e = $_.Exception
        $lvl = 0
        while ($e -and $lvl -lt 6) {
            Write-Output ('  [' + $lvl + '] ' + $e.Message)
            $e = $e.InnerException
            $lvl++
        }
        throw
    }

    if (-not $NoCompile) {
        Write-Output '--- COMPILE ---'
        # Compile lives on the ICompilable service, not on PlcSoftware directly.
        # A hard cast [ICompilable]$plc throws; the generic GetService<T>() works.
        $comp = Get-ServiceOfType $plc ([Siemens.Engineering.Compiler.ICompilable])
        if (-not $comp) { throw 'ICompilable service not found on PlcSoftware' }
        $r = $comp.Compile()

        # Compile() returns one result per device; the real messages sit in the
        # children's Messages collection. Reading Severity/Text off the top level
        # yields empty strings, so the old code printed "[]" and counted the child
        # results as warnings. Flatten it (Flatten-Messages is defined at the top).
        $msgs = @(Flatten-Messages $r)
        $errMsgs = @($msgs | Where-Object { (Get-MsgLevel $_) -eq 'Error' })
        foreach ($m in $errMsgs) { Write-Output ('  [Error] ' + (Get-MsgText $m)) }
        $warnMsgs = @($msgs | Where-Object { (Get-MsgLevel $_) -eq 'Warning' })
        foreach ($m in ($warnMsgs | Select-Object -First 10)) { Write-Output ('  [Warning] ' + (Get-MsgText $m)) }

        # Counting: summing over every top-level entry double-counts, because the
        # trailing "Compiling finished (errors: 0; warnings: N)" summary entry
        # repeats the totals. Measured 2026-12-13 on V19: one real warning,
        # entries (1 + 1) summed to 2, summary entry said 1. Prefer the summary
        # entry; sum only as a fallback when it is absent.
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

    # ---- Readback self-proof: export the imported block again and compare it with the candidate.
    # Mismatch keeps all evidence (candidate.xml / before.xml / after.xml) and is NOT auto-repaired
    # or rolled back. Exit code 6 marks "import returned but readback differs/unverifiable".
    if ($ev) {
        Write-Output '--- READBACK ---'
        $newBlk = $plc.BlockGroup.Blocks.Find($blockName)
        if (-not $newBlk) {
            Write-Output 'READBACK: UNVERIFIABLE (block not found after import)'
            $global:ReadbackOk = $false
        }
        else {
            $afterPath = Join-Path $ev 'after.xml'
            try {
                if (Test-Path $afterPath) { Remove-Item -Force $afterPath }
                $newBlk.Export((New-Object System.IO.FileInfo($afterPath)), [Siemens.Engineering.ExportOptions]::None)
                $ha = (Get-FileHash -Algorithm SHA256 -LiteralPath $afterPath).Hash
                Write-Output ('[evidence] after.xml sha256=' + $ha)
                $py = Join-Path $PSScriptRoot 'readback_verify.py'
                if (Test-Path $py) {
                    $out = & $PythonExe $py --xml (Join-Path $ev 'candidate.xml') --after $afterPath 2>&1
                    $code = $LASTEXITCODE
                    foreach ($ln in @($out)) { Write-Output ('  ' + $ln) }
                    if ($code -eq 0) { Write-Output 'READBACK: MATCH' }
                    else {
                        Write-Output ('READBACK: DIFFERS -- evidence kept in ' + $ev + '; no auto-repair, no rollback')
                        $global:ReadbackOk = $false
                    }
                }
                else {
                    Write-Output 'READBACK: UNVERIFIABLE (readback_verify.py missing)'
                    $global:ReadbackOk = $false
                }
            }
            catch {
                Write-Output ('READBACK: UNVERIFIABLE (' + $_.Exception.Message + ') -- evidence kept in ' + $ev)
                $global:ReadbackOk = $false
            }
        }
    }

    if ($NoSave) {
        Write-Output 'NOT SAVED (changes discarded on close)'
    }
    elseif ((-not $global:ReadbackOk) -and (-not $SaveEvenIfMismatch)) {
        Write-Output 'NOT SAVED: readback failed, project file on disk is unchanged (pass -SaveEvenIfMismatch to keep the imported state)'
    }
    else {
        $proj.Save()
        Write-Output 'SAVED'
    }
}
catch {
    Write-Output ('FATAL: ' + $_.Exception.Message)
    if ($_.Exception.InnerException) { Write-Output ('INNER: ' + $_.Exception.InnerException.Message) }
    exit 1
}
finally {
    if ($proj) { try { $proj.Close() } catch {} }
    if ($tia) { try { $tia.Dispose() } catch {} }
}

if (-not $global:ReadbackOk) { exit 6 }
if (-not $global:CompileOk) { exit 2 }
