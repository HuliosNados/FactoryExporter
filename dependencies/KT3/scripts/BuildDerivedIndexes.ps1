param([string]$ExportRoot, [string]$OutDir)
$ErrorActionPreference = "Stop"

$step7IncrementalLib = Join-Path $PSScriptRoot "Step7Incremental.ps1"
if (Test-Path -LiteralPath $step7IncrementalLib) { . $step7IncrementalLib }

function SafeText([object]$v) { if ($v -eq $null) { return "" }; return ("" + $v) }

function ReadTextAuto([string]$path) {
    $bytes = [IO.File]::ReadAllBytes($path)
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
        $txt = [Text.Encoding]::Unicode.GetString($bytes,2,$bytes.Length-2)
        $enc = "UTF-16LE"
    } elseif ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
        $txt = [Text.Encoding]::UTF8.GetString($bytes,3,$bytes.Length-3)
        $enc = "UTF-8-BOM"
    } else {
        $e1252 = [Text.Encoding]::GetEncoding(1252)
        $e1251 = [Text.Encoding]::GetEncoding(1251)
        $t1252 = $e1252.GetString($bytes)
        $t1251 = $e1251.GetString($bytes)
        $cyrRuns = [regex]::Matches($t1251,'[\u0400-\u04FF]{3,}').Count
        if ($cyrRuns -ge 3) { $txt = $t1251; $enc = "Windows-1251(auto)" }
        else { $txt = $t1252; $enc = "Windows-1252(auto)" }
    }
    return New-Object PSObject -Property @{Text=$txt;Encoding=$enc;Lines=($txt -split "`r?`n")}
}

function NormalizeAddress([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return "" }
    $x = $s.Trim().Trim('"').Trim()
    $x = [regex]::Replace($x,'\s+',' ')
    if ($x -match '^(OB|FB|FC|DB|SFB|SFC|UDT)\s*([0-9]+)$') { return ($matches[1].ToUpper() + $matches[2]) }
    if ($x -match '^DB\s*([0-9]+)\s*\.\s*DB([XBWD])\s*([0-9]+)(?:\s*\.\s*([0-9]+))?$') {
        $r = "DB"+$matches[1]+".DB"+$matches[2].ToUpper()+$matches[3]
        if (-not [string]::IsNullOrEmpty($matches[4])) { $r += "."+$matches[4] }
        return $r
    }
    if ($x -match '^(PIW|PEW)\s*([0-9]+)$') { return "PIW"+$matches[2] }
    if ($x -match '^(PQW|PAW)\s*([0-9]+)$') { return "PQW"+$matches[2] }
    if ($x -match '^(IB|EB)\s*([0-9]+)$') { return "IB"+$matches[2] }
    if ($x -match '^(QB|AB)\s*([0-9]+)$') { return "QB"+$matches[2] }
    if ($x -match '^(IW|EW)\s*([0-9]+)$') { return "IW"+$matches[2] }
    if ($x -match '^(QW|AW)\s*([0-9]+)$') { return "QW"+$matches[2] }
    if ($x -match '^(ID|ED)\s*([0-9]+)$') { return "ID"+$matches[2] }
    if ($x -match '^(QD|AD)\s*([0-9]+)$') { return "QD"+$matches[2] }
    if ($x -match '^(I|E)\s*([0-9]+)\.([0-9]+)$') { return "I"+$matches[2]+"."+$matches[3] }
    if ($x -match '^(Q|A)\s*([0-9]+)\.([0-9]+)$') { return "Q"+$matches[2]+"."+$matches[3] }
    if ($x -match '^(MB|MW|MD)\s*([0-9]+)$') { return $matches[1].ToUpper()+$matches[2] }
    if ($x -match '^M\s*([0-9]+)\.([0-9]+)$') { return "M"+$matches[1]+"."+$matches[2] }
    if ($x -match '^(T|C)\s*([0-9]+)$') { return $matches[1].ToUpper()+$matches[2] }
    return $x
}

function AccessClass([string]$op) {
    $u = $op.ToUpper()
    if ($u -eq "=" -or $u -eq "S" -or $u -eq "R" -or $u -eq "T") { return "WRITE" }
    if ($u -eq "FP" -or $u -eq "FN") { return "READ_WRITE" }
    if ($u -eq "CALL" -or $u -eq "UC" -or $u -eq "CC") { return "CALL" }
    if ($u -eq "OPN") { return "OPEN_DB" }
    return "READ_OR_USE"
}

if (-not (Test-Path $ExportRoot)) { throw "ExportRoot not found: $ExportRoot" }
$ExportRoot = [IO.Path]::GetFullPath($ExportRoot.Trim().Trim('"'))
if ([string]::IsNullOrEmpty($OutDir)) { $OutDir = $ExportRoot }
$OutDir = [IO.Path]::GetFullPath($OutDir.Trim().Trim('"'))
function RelativeSourcePath([string]$FullName) {
    try { return $FullName.Substring($ExportRoot.Length).TrimStart('\') } catch { return [IO.Path]::GetFileName($FullName) }
}
$derived = Join-Path $OutDir "derived"
New-Item -ItemType Directory -Force -Path $derived | Out-Null

$sourceSignature = ''
$signatureFile = Join-Path $derived 'SOURCE_SIGNATURE.txt'
$summaryMarker = Join-Path $derived 'DERIVED_INDEX_SUMMARY.txt'
if (Get-Command Get-Step7DerivedSourceSignature -ErrorAction SilentlyContinue) {
    try {
        $sourceSignature = Get-Step7DerivedSourceSignature -ExportRoot $ExportRoot
        if ((Test-Path -LiteralPath $signatureFile) -and (Test-Path -LiteralPath $summaryMarker)) {
            $oldSignature = (Get-Content -LiteralPath $signatureFile -Raw -ErrorAction Stop).Trim()
            if (-not [string]::IsNullOrWhiteSpace($sourceSignature) -and $oldSignature -eq $sourceSignature) {
                Write-Host ('Derived cache hit: source signature ' + $sourceSignature.Substring(0,12) + ' unchanged; rebuild skipped.')
                return
            }
        }
    } catch {
        Write-Host ('Derived signature check failed; full rebuild will continue: ' + $_.Exception.Message)
        $sourceSignature = ''
    }
}

$encodingRows = @()

# STEP7 symbol table -> canonical symbol/address map.
$symMap = @{}
$symRows = @()
$symFiles = @(Get-ChildItem -Path $ExportRoot -Recurse | Where-Object { -not $_.PSIsContainer -and $_.Name -eq "SYMBOL_TABLE.asc" })
foreach ($sf in $symFiles) {
    try {
        $decoded = ReadTextAuto $sf.FullName
        $encodingRows += New-Object PSObject -Property @{File=(RelativeSourcePath $sf.FullName);Encoding=$decoded.Encoding}
        foreach ($ln in $decoded.Lines) {
            if ($ln.Length -lt 39 -or $ln.IndexOf(',') -lt 0) { continue }
            try {
                $name = $ln.Substring(4,24).Trim()
                $addr = $ln.Substring(28,12).Trim()
                $dtype = ""
                if ($ln.Length -ge 50) { $dtype = $ln.Substring(40,10).Trim() }
                $comment = ""
                if ($ln.Length -gt 50) { $comment = $ln.Substring(50).Trim() }
                if (-not [string]::IsNullOrEmpty($name)) {
                    $norm = NormalizeAddress $addr
                    $symMap[$name] = $norm
                    $symRows += New-Object PSObject -Property @{Symbol=$name;Address=$addr;NormalizedAddress=$norm;DataType=$dtype;Comment=$comment;SourceFile=(RelativeSourcePath $sf.FullName)}
                }
            } catch {}
        }
    } catch {}
}
if ($symRows.Count -gt 0) { $symRows | Select-Object Symbol,Address,NormalizedAddress,DataType,Comment,SourceFile | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "SYMBOLS_PARSED.csv") }

$refs = @(); $calls = @(); $blocks = @(); $networks=@(); $dbPointers=@()
$files = @(Get-ChildItem -Path $ExportRoot -Recurse | Where-Object { -not $_.PSIsContainer -and $_.Extension -eq ".awl" -and $_.Name -ne "ALL_BLOCKS.awl" })
$totalLines = 0
foreach ($f in $files) {
    $caller = [IO.Path]::GetFileNameWithoutExtension($f.Name)
    if ($caller -notmatch '^(OB|FB|FC|DB|UDT)[0-9]+$') { continue }
    $blocks += $caller
    $decoded = ReadTextAuto $f.FullName
    $encodingRows += New-Object PSObject -Property @{File=(RelativeSourcePath $f.FullName);Encoding=$decoded.Encoding}

    # DBs are configuration/data, not executable xref. Preserve explicit pointer initializers separately.
    if ($caller -match '^DB[0-9]+$') {
        $lnum=0
        foreach ($line in $decoded.Lines) {
            $lnum++; $totalLines++
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:=\s*P#\s*(DB\s*[0-9]+\s*\.\s*DB[XBWD]\s*[0-9]+(?:\s*\.\s*[0-9]+)?)\s*(.*?);?\s*$') {
                $dbPointers += New-Object PSObject -Property @{DB=$caller;Variable=$matches[1];TargetRaw=$matches[2];Target=NormalizeAddress $matches[2];Tail=$matches[3].Trim();Line=$lnum;SourceFile=(RelativeSourcePath $f.FullName);SourceLine=$line.Trim()}
            }
        }
        continue
    }
    if ($caller -match '^UDT[0-9]+$') { $totalLines += $decoded.Lines.Count; continue }

    $network = 0; $networkTitle = ""; $lineNo = 0; $inCode = $false
    foreach ($line in $decoded.Lines) {
        $lineNo++; $totalLines++
        $trim = $line.Trim()
        if ($trim -eq "BEGIN") { $inCode = $true; continue }
        if ($trim -match '^END_(ORGANIZATION_BLOCK|FUNCTION|FUNCTION_BLOCK)$') { $inCode = $false; continue }
        if (-not $inCode) { continue }
        if ($trim -eq "NETWORK") { $network++; $networkTitle = ""; continue }
        if ($trim -match '^TITLE\s*=\s*(.*)$') { $networkTitle = $matches[1]; $networks += New-Object PSObject -Property @{Block=$caller;Network=$network;Title=$networkTitle;SourceFile=(RelativeSourcePath $f.FullName)}; continue }
        if ([string]::IsNullOrEmpty($trim) -or $trim.StartsWith("//")) { continue }

        $code = $line
        $cpos = $code.IndexOf("//")
        if ($cpos -ge 0) { $code = $code.Substring(0,$cpos) }
        $codeTrim = $code.Trim()
        if ([string]::IsNullOrEmpty($codeTrim)) { continue }

        $opcode = ""
        if ($codeTrim -match '^([A-Za-z][A-Za-z0-9_]*|=)\s+') { $opcode = $matches[1].ToUpper() }
        elseif ($codeTrim.StartsWith("=")) { $opcode = "=" }
        $access = AccessClass $opcode

        if ($codeTrim -match '^(CALL|UC|CC)\s+(.+)$') {
            $callOp = $matches[1].ToUpper(); $rest = $matches[2].Trim()
            if ($rest.EndsWith(";")) { $rest = $rest.Substring(0,$rest.Length-1).Trim() }
            if ($rest.EndsWith("(")) { $rest = $rest.Substring(0,$rest.Length-1).Trim() }
            $targetRaw = $rest; $instanceRaw = ""
            $comma = $rest.IndexOf(',')
            if ($comma -ge 0) { $targetRaw = $rest.Substring(0,$comma).Trim(); $instanceRaw = $rest.Substring($comma+1).Trim() }
            $targetName = $targetRaw.Trim('"').Trim(); $resolved = NormalizeAddress $targetRaw
            if ($symMap.ContainsKey($targetName)) { $resolved = $symMap[$targetName] }
            $instName = $instanceRaw.Trim('"').Trim(); $instResolved = NormalizeAddress $instanceRaw
            if (-not [string]::IsNullOrEmpty($instName) -and $symMap.ContainsKey($instName)) { $instResolved = $symMap[$instName] }
            $calls += New-Object PSObject -Property @{Caller=$caller;Network=$network;NetworkTitle=$networkTitle;Line=$lineNo;CallType=$callOp;TargetRaw=$targetRaw;Target=$resolved;InstanceRaw=$instanceRaw;InstanceDB=$instResolved;SourceFile=(RelativeSourcePath $f.FullName);SourceLine=$trim}
        }

        $qm = [regex]::Matches($code, '"([^"]+)"')
        foreach ($m in $qm) {
            $name = $m.Groups[1].Value; $resolved = ""
            if ($symMap.ContainsKey($name)) { $resolved = $symMap[$name] }
            $refs += New-Object PSObject -Property @{Block=$caller;Network=$network;NetworkTitle=$networkTitle;Line=$lineNo;Opcode=$opcode;Access=$access;ReferenceType="SYMBOL";Reference=$name;ResolvedAddress=$resolved;SourceFile=(RelativeSourcePath $f.FullName);SourceLine=$trim}
        }

        $patterns = @(
            '\bDB\s*[0-9]+\s*\.\s*DB[XBWD]\s*[0-9]+(?:\.[0-9]+)?\b',
            '\bDB[0-9]+\.DB[XBWD][0-9]+(?:\.[0-9]+)?\b',
            '\b(?:PIW|PEW|PQW|PAW|IW|EW|QW|AW|MW|IB|EB|QB|AB|MB|ID|ED|QD|AD|MD|I|E|Q|A|M)\s*[0-9]+(?:\.[0-9]+)?\b',
            '\b(?:T|C)\s+[0-9]+\b'
        )
        foreach ($pat in $patterns) {
            $am = [regex]::Matches($code, $pat, [Text.RegularExpressions.RegexOptions]::IgnoreCase)
            foreach ($m in $am) {
                $raw=$m.Value.Trim(); $norm=NormalizeAddress $raw
                $refs += New-Object PSObject -Property @{Block=$caller;Network=$network;NetworkTitle=$networkTitle;Line=$lineNo;Opcode=$opcode;Access=$access;ReferenceType="ABSOLUTE";Reference=$raw;ResolvedAddress=$norm;SourceFile=(RelativeSourcePath $f.FullName);SourceLine=$trim}
            }
        }
    }
}

$callsPath = Join-Path $derived "PROGRAM_STRUCTURE.csv"
$refsPath = Join-Path $derived "CROSS_REFERENCE_DERIVED.csv"
if ($calls.Count -gt 0) { $calls | Select-Object Caller,Network,NetworkTitle,Line,CallType,TargetRaw,Target,InstanceRaw,InstanceDB,SourceFile,SourceLine | Export-Csv -NoTypeInformation -Encoding Unicode -Path $callsPath }
if ($refs.Count -gt 0) { $refs | Select-Object Block,Network,NetworkTitle,Line,Opcode,Access,ReferenceType,Reference,ResolvedAddress,SourceFile,SourceLine | Export-Csv -NoTypeInformation -Encoding Unicode -Path $refsPath }
if ($dbPointers.Count -gt 0) { $dbPointers | Select-Object DB,Variable,TargetRaw,Target,Tail,Line,SourceFile,SourceLine | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "DB_POINTER_INITIALIZERS.csv") }
if ($networks.Count -gt 0) { $networks | Select-Object Block,Network,Title,SourceFile | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "NETWORK_INDEX.csv") }
if ($encodingRows.Count -gt 0) { $encodingRows | Select-Object File,Encoding | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "ENCODING_REPORT.csv") }

# Reference-name summary.
$usage = @()
if ($refs.Count -gt 0) {
    $groups = $refs | Group-Object Reference
    foreach ($g in $groups) {
        $r=0;$w=0;$rw=0;$c=0
        foreach ($x in $g.Group) {
            if ($x.Access -eq "WRITE") { $w++ }
            elseif ($x.Access -eq "READ_WRITE") { $rw++ }
            elseif ($x.Access -eq "CALL") { $c++ }
            else { $r++ }
        }
        $resolved = ""; if ($g.Group.Count -gt 0) { $resolved = $g.Group[0].ResolvedAddress }
        $usage += New-Object PSObject -Property @{Reference=$g.Name;ResolvedAddress=$resolved;Total=$g.Count;ReadOrUse=$r;Write=$w;ReadWrite=$rw;Call=$c}
    }
    $usage | Sort-Object Total -Descending | Select-Object Reference,ResolvedAddress,Total,ReadOrUse,Write,ReadWrite,Call | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "REFERENCE_USAGE_SUMMARY.csv")
}

# Canonical-address summary merges symbolic and absolute access paths.
$addressRows=@()
$resolvedRefs=@($refs | Where-Object { -not [string]::IsNullOrEmpty($_.ResolvedAddress) })
if($resolvedRefs.Count -gt 0){
    $ag=$resolvedRefs | Group-Object ResolvedAddress
    foreach($g in $ag){
        $blocksUsed=@($g.Group | Select-Object -ExpandProperty Block -Unique)
        $names=@($g.Group | Select-Object -ExpandProperty Reference -Unique)
        $addressRows += New-Object PSObject -Property @{Address=$g.Name;Total=$g.Count;Blocks=($blocksUsed -join ';');References=($names -join ';')}
    }
    $addressRows | Sort-Object Total -Descending | Select-Object Address,Total,Blocks,References | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "ADDRESS_USAGE_SUMMARY.csv")
}

# Reverse call graph.
if($calls.Count -gt 0){
    $calls | Select-Object @{Name='Callee';Expression={$_.Target}},Caller,Network,NetworkTitle,Line,CallType,InstanceDB,SourceFile,SourceLine | Sort-Object Callee,Caller,Line | Export-Csv -NoTypeInformation -Encoding Unicode -Path (Join-Path $derived "PROGRAM_STRUCTURE_REVERSE.csv")
}

# Human-readable call tree from OB roots. Cycles/repeated branches cut.
$edgeMap = @{}
foreach ($e in $calls) {
    $key = $e.Caller
    if (-not $edgeMap.ContainsKey($key)) { $edgeMap[$key] = @() }
    $edgeMap[$key] += $e
}
$treeFile = Join-Path $derived "PROGRAM_STRUCTURE_TREE.txt"
"DERIVED call tree from generated AWL. Repeated/cyclic branches are cut." | Out-File $treeFile -Encoding Unicode
function WriteTree([string]$node, [string]$prefix, [hashtable]$seen, [int]$depth) {
    if ($depth -gt 20) { ($prefix + $node + " [depth-limit]") | Out-File $treeFile -Encoding Unicode -Append; return }
    ($prefix + $node) | Out-File $treeFile -Encoding Unicode -Append
    if ($seen.ContainsKey($node)) { ($prefix + "  [cycle/repeat]") | Out-File $treeFile -Encoding Unicode -Append; return }
    $nextSeen = @{}; foreach ($k in $seen.Keys) { $nextSeen[$k]=$true }; $nextSeen[$node]=$true
    if ($edgeMap.ContainsKey($node)) {
        $uniq=@{}
        foreach ($e in $edgeMap[$node]) {
            $t = SafeText $e.Target
            if ([string]::IsNullOrEmpty($t)) { continue }
            $ik = $t + "|" + (SafeText $e.InstanceDB)
            if ($uniq.ContainsKey($ik)) { continue }; $uniq[$ik]=$true
            $label=$t; if (-not [string]::IsNullOrEmpty((SafeText $e.InstanceDB))) { $label += " [instance " + $e.InstanceDB + "]" }
            WriteTree $label ($prefix + "  ") $nextSeen ($depth+1)
        }
    }
}
$roots = @($blocks | Where-Object { $_ -match '^OB[0-9]+$' } | Sort-Object)
foreach ($r in $roots) { WriteTree $r "" @{} 0; "" | Out-File $treeFile -Encoding Unicode -Append }

@(
    "Factory Exporter v0.7.1 derived indexes",
    ("Generated=" + (Get-Date)),
    ("SourceAWLFiles=" + $files.Count),
    ("CodeLinesScanned=" + $totalLines),
    ("CrossReferenceRows=" + $refs.Count),
    ("ProgramStructureEdges=" + $calls.Count),
    ("ParsedSymbols=" + $symRows.Count),
    ("DBPointerInitializers=" + $dbPointers.Count),
    "",
    "CROSS_REFERENCE_DERIVED.csv contains executable OB/FB/FC references only; DB initializers are separated.",
    "DB_POINTER_INITIALIZERS.csv preserves configured pointer links from DB initial values without pretending they are runtime reads/writes.",
    "Encoding is detected for legacy ANSI STEP7 exports (1252 vs 1251 heuristic) and recorded in ENCODING_REPORT.csv.",
    "Addresses are canonicalized (E/I -> I, A/Q -> Q, whitespace removed) for machine-wide joins.",
    "Access=READ_OR_USE remains conservative where direction cannot be proven from one STL instruction.",
    "Indirect/register-indirect/pointer runtime semantics are not fully resolved by this lightweight parser.",
    "PROGRAM_STRUCTURE.csv records direct CALL/UC/CC edges; PROGRAM_STRUCTURE_REVERSE.csv supports caller lookup."
) | Out-File (Join-Path $derived "DERIVED_INDEX_SUMMARY.txt") -Encoding Unicode

if (-not [string]::IsNullOrWhiteSpace($sourceSignature)) {
    Set-Content -LiteralPath $signatureFile -Encoding UTF8 -Value $sourceSignature
}

Write-Host ("Derived XREF rows: " + $refs.Count)
Write-Host ("Program structure edges: " + $calls.Count)
Write-Host ("DB pointer initializers: " + $dbPointers.Count)
Write-Host ("Derived output: " + $derived)
return
