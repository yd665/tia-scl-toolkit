# Pure-ASCII SimaticML XML preflight (well-formedness + optional XSD).
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File preflight_xml.ps1 -XmlPath <file-or-dir> [-XsdDir <dir>]
# Exit: 0 = pass, 1 = fail, 2 = usage / schema dir problem.
# Note: TIA PublicAPI schemas are namespace-less fragments with overlapping element
# names (e.g. Number). Each XML root is validated against one matching top-level
# schema (with its include closure) at a time, never all schemas together.
param(
    [Parameter(Mandatory = $true)][string]$XmlPath,
    [string]$XsdDir = ''
)

$ErrorActionPreference = 'Stop'

function Get-DefaultXsdDir {
    $roots = @('D:\Siemens\Automation', 'C:\Program Files\Siemens\Automation')
    $best = $null
    $bestVer = -1
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $cands = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match 'Portal V(\d+)' }
        foreach ($p in $cands) {
            if ($p.Name -match 'V(\d+)') { $ver = [int]$Matches[1] } else { $ver = 0 }
            $dir = Get-ChildItem -LiteralPath $p.FullName -Directory -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -eq 'PublicAPI' } | Select-Object -First 1
            if (-not $dir) { continue }
            $schema = Get-ChildItem -LiteralPath $dir.FullName -Directory -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match '^V\d+$' } | Sort-Object Name -Descending | Select-Object -First 1
            if (-not $schema) { continue }
            $sdir = Join-Path $schema.FullName 'Schemas'
            if ((Test-Path -LiteralPath $sdir) -and ($ver -gt $bestVer)) {
                $bestVer = $ver
                $best = $sdir
            }
        }
    }
    return $best
}

if (-not (Test-Path -LiteralPath $XmlPath)) {
    Write-Output "FAIL: XML path not found: $XmlPath"
    exit 2
}
if (-not (Test-Path -LiteralPath $XmlPath -PathType Container)) {
    $files = @(Get-Item -LiteralPath $XmlPath)
} else {
    $files = @(Get-ChildItem -LiteralPath $XmlPath -Recurse -File -Filter *.xml | Sort-Object FullName)
}
if ($files.Count -eq 0) {
    Write-Output "FAIL: no .xml files under $XmlPath"
    exit 2
}

$schemaNote = 'XSD validation skipped (no schema dir)'
$topSchemas = @()
if ([string]::IsNullOrWhiteSpace($XsdDir)) {
    $XsdDir = Get-DefaultXsdDir
}
if (-not [string]::IsNullOrWhiteSpace($XsdDir)) {
    if (-not (Test-Path -LiteralPath $XsdDir)) {
        Write-Output "FAIL: XSD dir not found: $XsdDir"
        exit 2
    }
    $allXsds = @(Get-ChildItem -LiteralPath $XsdDir -File -Filter *.xsd | Sort-Object Name)
    $byName = @{}
    foreach ($x in $allXsds) { $byName[$x.Name] = $x.FullName }
    $referenced = @{}
    foreach ($x in $allXsds) {
        $txt = [System.IO.File]::ReadAllText($x.FullName)
        foreach ($m in [regex]::Matches($txt, 'schemaLocation\s*=\s*"([^"]+)"')) {
            $referenced[$m.Groups[1].Value] = $true
        }
    }
    $tops = @($allXsds | Where-Object { -not $referenced.ContainsKey($_.Name) })
    foreach ($topFile in $tops) {
        $seen = @{}
        $queue = New-Object System.Collections.Queue
        $queue.Enqueue($topFile.Name)
        $elems = @{}
        while ($queue.Count -gt 0) {
            $nm = $queue.Dequeue()
            if ($seen.ContainsKey($nm) -or (-not $byName.ContainsKey($nm))) { continue }
            $seen[$nm] = $true
            $txt = [System.IO.File]::ReadAllText($byName[$nm])
            foreach ($m in [regex]::Matches($txt, '<(?:xs|xsd):element\s+name="([^"]+)"')) {
                $elems[$m.Groups[1].Value] = $true
            }
            foreach ($m in [regex]::Matches($txt, 'schemaLocation\s*=\s*"([^"]+)"')) {
                $queue.Enqueue($m.Groups[1].Value)
            }
        }
        $topSchemas += [pscustomobject]@{
            Name = $topFile.Name
            Path = $topFile.FullName
            Elements = $elems
        }
    }
    $schemaNote = "XSD: $XsdDir (top $($tops.Count)/$($allXsds.Count) fragment schemas)"
}

function Test-WithSchema($topSchema, [string]$fullPath) {
    $msgs = New-Object System.Collections.ArrayList
    try {
        $rs = New-Object System.Xml.XmlReaderSettings
        $rs.XmlResolver = New-Object System.Xml.XmlUrlResolver
        $xr = [System.Xml.XmlReader]::Create($topSchema.Path, $rs)
        try {
            $schemaObj = [System.Xml.Schema.XmlSchema]::Read($xr, $null)
        } finally {
            $xr.Close()
        }
        $ss = New-Object System.Xml.Schema.XmlSchemaSet
        $ss.XmlResolver = New-Object System.Xml.XmlUrlResolver
        [void]$ss.Add($schemaObj)
        $ss.Compile()

        $settings = New-Object System.Xml.XmlReaderSettings
        $settings.ValidationType = [System.Xml.ValidationType]::Schema
        $settings.ValidationFlags = [System.Xml.Schema.XmlSchemaValidationFlags]::ReportValidationWarnings
        $settings.Schemas = $ss
        $settings.add_ValidationEventHandler({
            param($sender, $e)
            [void]$script:tmpMsgs.Add("[$($e.Severity)] $($e.Message)")
        })
        # Use script-scoped collector because the event handler runs on a different scope
        $script:tmpMsgs = $msgs
        $reader = [System.Xml.XmlReader]::Create($fullPath, $settings)
        try {
            while ($reader.Read()) { }
        } finally {
            $reader.Close()
        }
    } catch {
        [void]$msgs.Add("schema/reader error ($($topSchema.Name)): $($_.Exception.Message)")
    }
    return ,$msgs
}

$totalFailed = 0
$xsdChecked = 0
$xsdSkipped = 0
foreach ($f in $files) {
    $ok = $true
    $msgs = New-Object System.Collections.ArrayList
    try {
        $doc = New-Object System.Xml.XmlDocument
        $doc.XmlResolver = $null
        $doc.Load($f.FullName)
        $rootName = $doc.DocumentElement.LocalName
    } catch {
        $ok = $false
        [void]$msgs.Add("XML not well-formed: $($_.Exception.Message)")
        $rootName = ''
    }
    if ($ok -and ($topSchemas.Count -gt 0)) {
        $cands = @($topSchemas | Where-Object { $_.Elements.ContainsKey($rootName) })
        if ($cands.Count -eq 0) {
            Write-Output "PASS_WELLFORMED: $($f.FullName)  (XSD skipped: root <$rootName> not declared in TIA fragment schemas)"
            $xsdSkipped++
            continue
        }
        $anyPass = $false
        $bestMsgs = New-Object System.Collections.ArrayList
        foreach ($cand in $cands) {
            $res = Test-WithSchema $cand $f.FullName
            if ($res.Count -eq 0) { $anyPass = $true; break }
            if (($bestMsgs.Count -eq 0) -or ($res.Count -lt $bestMsgs.Count)) {
                $bestMsgs = $res
            }
        }
        $xsdChecked++
        if ($anyPass) {
            Write-Output "PASS: $($f.FullName)  (XSD ok)"
            continue
        } else {
            $ok = $false
            $msgs = $bestMsgs
        }
    }
    if ($ok) {
        Write-Output "PASS: $($f.FullName)"
    } else {
        $totalFailed++
        Write-Output "FAIL: $($f.FullName)"
        foreach ($m in $msgs) {
            $line = ($m -replace '\r?\n', ' ')
            Write-Output "  $line"
        }
    }
}

Write-Output "RESULT: files=$($files.Count) failed=$totalFailed xsdChecked=$xsdChecked xsdSkipped=$xsdSkipped  $schemaNote"
if ($totalFailed -gt 0) { exit 1 } else { exit 0 }