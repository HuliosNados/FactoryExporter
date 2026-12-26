param(
    [Parameter(Mandatory=$true)][string]$ProjectPath,
    [Parameter(Mandatory=$true)][string]$ProjectName,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$BuilderScript = "",
    [switch]$ReuseExisting,
    [switch]$Targeted,
    [string]$RunId = '',
    [string]$RunStartedUtc = ''
)

$ErrorActionPreference = "Stop"
if ($Targeted) { throw "FATAL_TARGETED_PHASE1: targeted recovery cannot invoke full STEP7 Phase1." }
. (Join-Path $PSScriptRoot 'Step7ComCommon.ps1')
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')

function FullPath([string]$p) {
    $p = ("" + $p).Trim().Trim('"')
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\') }
    return [IO.Path]::GetFullPath($p)
}

function SafeName([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return "unnamed" }
    foreach ($c in [IO.Path]::GetInvalidFileNameChars()) { $s = $s.Replace([string]$c, "_") }
    return $s.Trim()
}

function TryGet($obj, [string]$prop, $default) {
    try { return $obj.$prop } catch { return $default }
}

function Get-ShortStableId([string]$Text,[int]$Length=12) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return '' }
    $sha=[Security.Cryptography.SHA256]::Create()
    try {
        $b=[Text.Encoding]::UTF8.GetBytes($Text)
        $d=$sha.ComputeHash($b)
        $h=(($d | ForEach-Object { $_.ToString('x2') }) -join '')
        if ($Length -gt 0 -and $Length -lt $h.Length) { return $h.Substring(0,$Length) }
        return $h
    } finally { $sha.Dispose() }
}

function AddLog([string]$s) {
    $s | Out-File -FilePath $script:LogFile -Encoding Unicode -Append
    Write-Host $s
}

function SameFileContent([string]$A,[string]$B) {
    if (-not (Test-Path -LiteralPath $A) -or -not (Test-Path -LiteralPath $B)) { return $false }
    try {
        $fa = Get-Item -LiteralPath $A
        $fb = Get-Item -LiteralPath $B
        if ($fa.Length -ne $fb.Length) { return $false }
        $ha = (Get-FileHash -Algorithm SHA256 -LiteralPath $A).Hash
        $hb = (Get-FileHash -Algorithm SHA256 -LiteralPath $B).Hash
        return ($ha -eq $hb)
    } catch { return $false }
}

function ReplaceFile([string]$Source,[string]$Destination) {
    if (Test-Path -LiteralPath $Destination) { Remove-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue }
    Move-Item -LiteralPath $Source -Destination $Destination -Force
}

function ExitExporter([int]$Code) {
    # Known early failures get an explicit current-run failure marker; an unhandled crash leaves none.
    if ($Code -in @(10,12) -and $null -ne $script:RunContext) {
        try {
            $failureStatus = if ($Code -eq 12) {'TODO_STEP7_NOT_VISIBLE'} else {'FAILED_STEP7_COM'}
            Write-Step7CompletionMarker -Path $completionFile -ExitCode $Code -Status $failureStatus -RecoveryPhase 'PHASE1_FAILED'
        } catch { try { [Console]::Error.WriteLine('Failure marker could not be committed: ' + $_.Exception.Message) } catch {} }
    }
    try { [Console]::Out.Flush() } catch {}
    try { [Console]::Error.Flush() } catch {}
    # STEP7 COM finalization can leave Windows PowerShell alive after [7/7] Done.
    # All exporter writes are synchronous; terminate the host without waiting for COM finalizers.
    [Environment]::Exit($Code)
}

function Write-Step7CompletionMarker {
    param(
        [Parameter(Mandatory=$true)][string]$Path,
        [Parameter(Mandatory=$true)][int]$ExitCode,
        [Parameter(Mandatory=$true)][string]$Status,
        [int]$ExpectedUserBlocks = 0,
        [int]$BlocksOk = 0,
        [int]$BlocksFailed = 0,
        [double]$CoveragePercent = 0,
        [int]$ProgramsWithBlocks = 0,
        [bool]$ReuseExisting = $false,
        [int]$RecoveryQueueCount = 0,
        [string]$RecoveryPhase = 'PHASE1_COMPLETE',
        [int]$BlocksProtected = 0,
        [int]$BlocksManualRequired = 0,
        [int]$BlocksUnresolved = 0,
        [int]$ClassifiedBlocks = 0,
        [double]$ClassifiedCoveragePercent = 0
    )
    $obj = [PSCustomObject]@{
        ExporterVersion='0.8.2.5';ExitCode=$ExitCode;Status=$Status;
        ExpectedUserBlocks=$ExpectedUserBlocks;BlocksOk=$BlocksOk;BlocksFailed=$BlocksFailed;
        CoveragePercent=$CoveragePercent;ProgramsWithBlocks=$ProgramsWithBlocks;ReuseExisting=$ReuseExisting;
        RecoveryQueueCount=$RecoveryQueueCount;RecoveryPhase=$RecoveryPhase;BlocksProtected=$BlocksProtected;
        BlocksManualRequired=$BlocksManualRequired;BlocksUnresolved=$BlocksUnresolved;
        ClassifiedBlocks=$ClassifiedBlocks;ClassifiedCoveragePercent=$ClassifiedCoveragePercent
    }
    Write-Step7RunCompletion $obj $OutDir $script:RunContext $ProjectPath
}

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
    return [PSCustomObject]@{Text=$txt;Encoding=$enc;Lines=($txt -split "`r?`n")}
}

function NormalizeBlockAddress([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return "" }
    $x = $s.Trim().Trim('"').Trim()
    if ($x -match '^(OB|FB|FC|DB|UDT)\s*([0-9]+)$') { return $matches[1].ToUpperInvariant()+$matches[2] }
    return ""
}

function LoadSymbolBlockMap([string]$SymbolFile) {
    $map = @{}
    if (-not (Test-Path $SymbolFile)) { return $map }
    try {
        $decoded = ReadTextAuto $SymbolFile
        foreach ($ln in $decoded.Lines) {
            if ($ln.Length -lt 39 -or $ln.IndexOf(',') -lt 0) { continue }
            try {
                $name = $ln.Substring(4,24).Trim()
                $addr = $ln.Substring(28,12).Trim()
                $norm = NormalizeBlockAddress $addr
                if (-not [string]::IsNullOrEmpty($name) -and -not [string]::IsNullOrEmpty($norm)) {
                    $map[$name] = $norm
                }
            } catch {}
        }
    } catch {}
    return $map
}

function ResolveHeaderBlockId([string]$Line, $SymbolMap) {
    $trim = $Line.Trim()
    $keyword = ""
    $rest = ""

    if ($trim -match '^ORGANIZATION_BLOCK\s+(.+)$') { $keyword="OB"; $rest=$matches[1] }
    elseif ($trim -match '^FUNCTION_BLOCK\s+(.+)$') { $keyword="FB"; $rest=$matches[1] }
    elseif ($trim -match '^FUNCTION\s+(.+)$') { $keyword="FC"; $rest=$matches[1] }
    elseif ($trim -match '^DATA_BLOCK\s+(.+)$') { $keyword="DB"; $rest=$matches[1] }
    elseif ($trim -match '^TYPE\s+(.+)$') { $keyword="UDT"; $rest=$matches[1] }
    else { return "" }

    $rest = $rest.Trim()

    # Absolute form: FUNCTION FC 123 : VOID, DATA_BLOCK DB 7, ...
    if ($rest -match '^(OB|FB|FC|DB|UDT)\s*([0-9]+)\b') {
        return $matches[1].ToUpperInvariant()+$matches[2]
    }

    # Symbolic form: FUNCTION "My_Block" : VOID
    $sym = ""
    if ($rest -match '^"([^"]+)"') { $sym = $matches[1] }
    elseif ($rest -match '^([^:\s]+)') { $sym = $matches[1] }

    if (-not [string]::IsNullOrEmpty($sym)) {
        if ($SymbolMap.ContainsKey($sym)) {
            $candidate = "" + $SymbolMap[$sym]
            if ($candidate -match ('^' + $keyword + '[0-9]+$')) { return $candidate }
            # Symbol table may point to a block of another class only if the header parse was unexpected.
            if ($candidate -match '^(OB|FB|FC|DB|UDT)[0-9]+$') { return $candidate }
        }
        $direct = NormalizeBlockAddress $sym
        if (-not [string]::IsNullOrEmpty($direct)) { return $direct }
    }
    return ""
}

function GetEndMarker([string]$Line) {
    $trim = $Line.Trim()
    if ($trim -eq "END_ORGANIZATION_BLOCK") { return "OB" }
    if ($trim -eq "END_FUNCTION_BLOCK") { return "FB" }
    if ($trim -eq "END_FUNCTION") { return "FC" }
    if ($trim -eq "END_DATA_BLOCK") { return "DB" }
    if ($trim -eq "END_TYPE") { return "UDT" }
    return ""
}

function SaveSplitBlock([string]$BlockDir,[string]$BlockId,$Lines) {
    $out = Join-Path $BlockDir ($BlockId + ".awl")
    $text = (@($Lines) -join [Environment]::NewLine)
    $write = $true
    if (Test-Path -LiteralPath $out) {
        try {
            $old = (ReadTextAuto $out).Text
            if ($old.TrimEnd([char[]]"`r`n") -eq $text.TrimEnd([char[]]"`r`n")) { $write = $false }
        } catch {}
    }
    if ($write) { $text | Out-File -Encoding Unicode -FilePath $out }
    return $out
}

function SplitAggregate([string]$BulkFile,[string]$BlockDir,[string]$SymbolFile) {
    $result = @{}
    if (-not (Test-Path $BulkFile)) { return $result }
    $symMap = LoadSymbolBlockMap $SymbolFile
    $decoded = ReadTextAuto $BulkFile
    $currentId = ""
    $buf = New-Object System.Collections.Generic.List[string]

    foreach ($line in $decoded.Lines) {
        $candidate = ResolveHeaderBlockId $line $symMap

        if (-not [string]::IsNullOrEmpty($candidate)) {
            if (-not [string]::IsNullOrEmpty($currentId) -and $buf.Count -gt 0) {
                # Previous block had no matching END_* marker: discard the fragment.
                # It must remain missing so isolated fallback can retry it safely.
                $currentId = ""
                $buf = New-Object System.Collections.Generic.List[string]
            }
            $currentId = $candidate
            $buf = New-Object System.Collections.Generic.List[string]
            $buf.Add($line)
            continue
        }

        if (-not [string]::IsNullOrEmpty($currentId)) {
            $buf.Add($line)
            $endClass = GetEndMarker $line
            if (-not [string]::IsNullOrEmpty($endClass)) {
                $out = SaveSplitBlock $BlockDir $currentId $buf
                $result[$currentId] = $out
                $currentId = ""
                $buf = New-Object System.Collections.Generic.List[string]
            }
        }
    }

    # Intentionally discard an unterminated final block. Field evidence
    # showed Siemens can truncate a large generated source at a problematic DB (DB582),
    # while returning a non-empty file. Counting that tail as exported corrupts coverage.
    return $result
}

function Test-StandaloneSourceFile([string]$Path,[string]$BlockId) {
    return (Test-Step7StandaloneSourceFile $Path $BlockId)
}


function Resolve-Step7Project($sim,[string]$projectPath,[string]$projectName,[bool]$logCandidates=$false) {
    $r = Resolve-Step7ProjectCommon $sim $projectPath $projectName $logCandidates
    if ($null -ne $r.Match) { return $r.Match }
    if ($logCandidates) {
        AddLog '  STEP7 collection sample (no match):'
        foreach ($n in @($r.Sample)) { AddLog ('    [' + $n.Index + '] ' + $n.Name + ' | ' + $n.LogPath) }
    }
    return $null
}

$ProjectPath = FullPath $ProjectPath
$OutDir = FullPath $OutDir
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$script:RunContext = New-Step7RunContext -RunId $RunId -RunStartedUtc $RunStartedUtc
Start-Step7RunArtifacts $OutDir $script:RunContext $ProjectPath 'PHASE1'
$sourceRoot = Join-Path $OutDir "source"
New-Item -ItemType Directory -Force -Path $sourceRoot | Out-Null
$completionFile = Join-Path $OutDir 'STEP7_EXPORT_COMPLETE.json'
Remove-Item -LiteralPath $completionFile -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath ($completionFile + '.tmp') -Force -ErrorAction SilentlyContinue
$recoveryQueueFile = Join-Path $OutDir 'STEP7_RECOVERY_QUEUE.json'
$recoveryCompleteFile = Join-Path $OutDir 'STEP7_RECOVERY_COMPLETE.json'
Remove-Item -LiteralPath $recoveryQueueFile,$recoveryCompleteFile -Force -ErrorAction SilentlyContinue

$script:LogFile = Join-Path $OutDir "EXPORT_LOG.txt"
$errFile = Join-Path $OutDir "EXPORT_ERRORS.txt"
$metaFile = Join-Path $OutDir "BLOCK_METADATA.csv"
$statusFile = Join-Path $OutDir "BLOCK_EXPORT_STATUS.csv"
$programInstancesFile = Join-Path $OutDir 'STEP7_PROGRAM_INSTANCES.csv'
$identityConflictsFile = Join-Path $OutDir 'STEP7_IDENTITY_CONFLICTS.csv'
# v0.8.2: every ACTUAL STEP7 export is controller-aware. Existing unchanged projects are not opened by normal resume,
# so this does not force migration/re-export. If a project is legitimately re-exported, new canonical evidence is
# written under controller/program-instance paths; legacy flat files are left untouched as historical payload.
$controllerAwareLayout = $true
"" | Out-File $errFile -Encoding Unicode

AddLog "Factory Exporter v0.8.2.5 - STEP7 PHASE 1 BULK/CACHE"
AddLog ("Generated: " + (Get-Date))
AddLog ("ProjectPath: " + $ProjectPath)
AddLog ("ProjectName hint: " + $ProjectName)
AddLog ("Output: " + $OutDir)
AddLog ("ReuseExisting: " + $ReuseExisting)
AddLog ("STEP7 source layout: " + $(if($controllerAwareLayout){'CONTROLLER_AWARE_V2 (controller/program instance)'}else{'LEGACY_COMPAT'}))
AddLog ("PowerShell: " + $PSVersionTable.PSVersion.ToString())
AddLog ("Process64Bit: " + [Environment]::Is64BitProcess)
AddLog ""
AddLog "[1/7] Connecting to Simatic.Simatic.1 ..."

try { $sim = New-Step7ComSession }
catch {
    ("Cannot create Simatic.Simatic.1: " + $_.Exception.Message) | Out-File $errFile -Encoding Unicode -Append
    ExitExporter 10
}

$projects = $sim.Projects
AddLog ("STEP7 projects visible: " + $projects.Count)

$best = Resolve-Step7Project $sim $ProjectPath $ProjectName $false

$project = $null
if ($null -ne $best) {
    $project = $best.Object
    AddLog ("[2/7] Selected STEP7 project: " + $best.Name + " index=" + $best.Index + " score=" + $best.Score + " LogPath=" + $best.LogPath)
} else {
    # IMPORTANT: unattended-safe mode. Do NOT launch SIMATIC Manager/s7tgtopx here.
    # Field test 2026-09-20 showed repeated modal error 257:24
    # (OpenEnvironment not implemented), which can block a night run indefinitely.
    AddLog "[2/7] Project not resolved in STEP7 COM collection."
    AddLog "  GUI auto-open is DISABLED in unattended-safe mode to prevent Siemens modal dialogs."
    [void](Resolve-Step7Project $sim $ProjectPath $ProjectName $true)
    AddLog "Project stays retryable as TODO_STEP7_NOT_VISIBLE."
    ExitExporter 12
}

$projectResolvedName = "" + (TryGet $project "Name" $ProjectName)
$projectResolvedIndex = [int]$best.Index
$projectResolvedLogPath = "" + $best.LogPath
$comTargetFile = Join-Path $OutDir 'STEP7_COM_TARGET.json'
Write-Step7JsonAtomic ([PSCustomObject]@{
    SchemaVersion=1;CapturedAt=(Get-Date).ToString('o');Source='PHASE1_COM_RESOLVE';
    ProjectIndex=$projectResolvedIndex;ProjectName=$projectResolvedName;ProjectLogPath=$projectResolvedLogPath;ProjectPath=$ProjectPath
}) $comTargetFile 5
AddLog ("  COM target persisted: index=" + $projectResolvedIndex + " name=" + $projectResolvedName)
$programs = $project.Programs
$foundPrograms = 0
$bulkOK = 0
$splitOK = 0
$fallbackOK = 0
$cacheOK = 0
$programCacheHits = 0
$protectedCount = 0
$symbolOK = 0
$expectedBlocks = 0
$meta = @()
$status = @()
$programInstances = @()
$identityConflicts = @()
$fallbackQueue = [System.Collections.Generic.List[object]]::new()

# Capture and validate the complete hierarchy BEFORE exporting any symbol or block.
$hierarchy = @(Get-Step7HierarchyInventory -Project $project)
$programInstances = @($hierarchy)
$identityByIndex = @{}
foreach ($entry in $hierarchy) {
    $ownerFolder = $entry.ControllerId
    if (-not $ownerFolder) { $ownerFolder = 'unresolved_' + $entry.ProgramInstanceId }
    $sourceDirectory = Join-Path (Join-Path (Join-Path $sourceRoot 'controllers') $ownerFolder) (Join-Path 'programs' $entry.ProgramInstanceId)
    $entry | Add-Member -NotePropertyName BlockInventoryStatus -NotePropertyValue 'NOT_READ' -Force
    $entry | Add-Member -NotePropertyName ExpectedBlockCount -NotePropertyValue -1 -Force
    $entry | Add-Member -NotePropertyName SourceDirectory -NotePropertyValue $sourceDirectory -Force
    $entry | Add-Member -NotePropertyName SymbolFile -NotePropertyValue (Join-Path $sourceDirectory 'SYMBOL_TABLE.asc') -Force
    $identityByIndex[[int]$entry.ProgramIndex] = $entry
}
$hierarchy | Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $programInstancesFile
Write-Step7JsonAtomic ([PSCustomObject]@{SchemaVersion=3;Project=$projectResolvedName;Complete=$true;Programs=$hierarchy;CapturedBeforeBlockExport=$true}) (Join-Path $OutDir 'STEP7_HIERARCHY.json') 8

AddLog "[3/7] Enumerating programs; exporting one aggregate source per program ..."
for ($pi=1; $pi -le $programs.Count; $pi++) {
    try { $program = $programs.Item($pi) } catch {
        $identityByIndex[$pi].BlockInventoryStatus = 'FAILED'
        AddLog ('Program object unavailable after hierarchy capture: index=' + $pi)
        continue
    }
    $progName = "" + (TryGet $program "Name" ("Program_"+$pi))
    $programIdentity = $identityByIndex[$pi]
    $currentIdentity = Get-Step7ProgramIdentity -Program $program -ProgramIndex $pi -ProgramName $progName
    if ($currentIdentity.ProgramInstanceId -ne $programIdentity.ProgramInstanceId) { throw 'FATAL_HIERARCHY_CHANGED_DURING_EXPORT' }
    $progDir = $programIdentity.SourceDirectory
    $sourceLayoutMode = 'CONTROLLER_AWARE_V3'
    $containerDiag = Join-Path $progDir 'BLOCK_CONTAINER_PHASE1.json'
    New-Item -ItemType Directory -Force -Path $progDir | Out-Null

    # One resolver for both phase 1 and phase 2. Do not duplicate STEP7 child-container heuristics here.
    $blockResolution = Resolve-Step7BlocksContainer -Program $program -DiagnosticsPath $containerDiag
    if (-not $blockResolution.Valid) {
        $programIdentity.BlockInventoryStatus = 'FAILED'
        AddLog ("  " + $progName + ": no validated Blocks container (" + $blockResolution.Reason + ")")
        continue
    }
    $blocks = $blockResolution.Container
    $blockObjects = $blockResolution.BlockMap
    $programExpected = @($blockObjects.Keys | Sort-Object)
    $programIdentity.BlockInventoryStatus = $(if ($blockResolution.InventoryComplete) {'READ'} else {'READ_PARTIAL'})
    $programIdentity.ExpectedBlockCount = $programExpected.Count
    if ($programExpected.Count -le 0) { continue }

    $foundPrograms++
    $blockDir = Join-Path $progDir "blocks"
    New-Item -ItemType Directory -Force -Path $blockDir | Out-Null

    $symFile = Join-Path $progDir "SYMBOL_TABLE.asc"
    $symTmp = $symFile + ".new"
    Remove-Item -LiteralPath $symTmp -Force -ErrorAction SilentlyContinue
    try {
        $sym = $program.SymbolTable
        if ($sym -ne $null) {
            $sym.Export($symTmp)
            if ((Test-Path $symTmp) -and ((Get-Item $symTmp).Length -gt 0)) {
                if ((Test-Path $symFile) -and (SameFileContent $symTmp $symFile)) {
                    Remove-Item -LiteralPath $symTmp -Force -ErrorAction SilentlyContinue
                    $symbolOK++
                    AddLog ("  " + $progName + ": symbol table UNCHANGED")
                } else {
                    ReplaceFile $symTmp $symFile
                    $symbolOK++
                    AddLog ("  " + $progName + ": symbol table UPDATED")
                }
            }
        }
    } catch {
        Remove-Item -LiteralPath $symTmp -Force -ErrorAction SilentlyContinue
        ("SYMBOL TABLE FAIL | " + $progName + " | " + $_.Exception.Message) | Out-File $errFile -Encoding Unicode -Append
        if ((Test-Path $symFile) -and ((Get-Item $symFile).Length -gt 0)) {
            $symbolOK++
            AddLog ("  " + $progName + ": symbol export failed; existing cached table retained")
        }
    }

    foreach ($bn in $programExpected) {
        $b = $blockObjects[$bn]
        $expectedBlocks++
        $lang = "" + (TryGet $b "Language" "")
        $comment = "" + (TryGet $b "Comment" "")
        $size = "" + (TryGet $b "Size" "")
        $kh = "" + (TryGet $b "KnowHowProtection" "")
        $enc = "" + (TryGet $b "IsEncrypted" "")
        if ($kh -eq "True") { $protectedCount++ }
        $meta += [PSCustomObject]@{
            Project=$projectResolvedName;Program=$progName;ProgramIndex=$pi;ProgramInstanceId=$programIdentity.ProgramInstanceId;ProgramLogPath=$programIdentity.ProgramLogPath;
            ControllerId=$programIdentity.ControllerId;ControllerDisplay=$programIdentity.ControllerDisplay;Block=$bn;Language=$lang;Size=$size;
            KnowHowProtection=$kh;IsEncrypted=$enc;Comment=$comment
        }
    }

    $cachedBefore = @{}
    if ($ReuseExisting) {
        foreach ($bn in $programExpected) {
            $cachedFile = Join-Path $blockDir ((SafeName $bn) + ".awl")
            if (Test-StandaloneSourceFile $cachedFile $bn) { $cachedBefore[$bn] = $true }
            elseif (Test-Path -LiteralPath $cachedFile) {
                Remove-Item -LiteralPath $cachedFile -Force -ErrorAction SilentlyContinue
                AddLog ("  " + $progName + ": removed invalid/incomplete cached split " + $bn)
            }
        }
        if ($cachedBefore.Count -gt 0) {
            AddLog ("  " + $progName + ": incremental cache has " + $cachedBefore.Count + "/" + $programExpected.Count + " split blocks")
        }
    }

    $bulkFile = Join-Path $progDir "ALL_BLOCKS.awl"
    $bulkTmp = $bulkFile + ".new"
    Remove-Item -LiteralPath $bulkTmp -Force -ErrorAction SilentlyContinue
    $bulkWorked = $false
    $bulkChanged = $true
    try {
        # Always refresh ONE aggregate per S7 program. This is the cheap/safe change detector.
        # Missing ordinary blocks are recovered later by isolated child workers in bounded batches.
        $blocks.GenerateSource($bulkTmp, 0)
        if ((Test-Path $bulkTmp) -and ((Get-Item $bulkTmp).Length -gt 0)) {
            $bulkWorked = $true
            $bulkOK++
            if ((Test-Path $bulkFile) -and (SameFileContent $bulkTmp $bulkFile)) {
                $bulkChanged = $false
                Remove-Item -LiteralPath $bulkTmp -Force -ErrorAction SilentlyContinue
                AddLog ("  " + $progName + ": BULK UNCHANGED; canonical aggregate retained")
            } else {
                ReplaceFile $bulkTmp $bulkFile
                $bulkChanged = $true
                AddLog ("  " + $progName + ": BULK UPDATED (" + (Get-Item $bulkFile).Length + " bytes)")
            }
        }
    } catch {
        Remove-Item -LiteralPath $bulkTmp -Force -ErrorAction SilentlyContinue
        ("BULK FAIL | " + $progName + " | " + $_.Exception.Message) | Out-File $errFile -Encoding Unicode -Append
        if ($ReuseExisting -and (Test-Path $bulkFile) -and ((Get-Item $bulkFile).Length -gt 0)) {
            $bulkWorked = $true
            $bulkChanged = $false
            $bulkOK++
            AddLog ("  " + $progName + ": bulk refresh failed; existing aggregate retained for offline split")
        } else {
            AddLog ("  " + $progName + ": bulk export failed; unattended mode will NOT run per-block GenerateSource for this program")
        }
    }

    if ($bulkChanged) {
        # Remove stale split files for blocks that no longer exist in this program.
        $expectedSet = @{}
        foreach ($bn in $programExpected) { $expectedSet[(SafeName $bn).ToLowerInvariant()] = $true }
        foreach ($oldFile in @(Get-ChildItem -LiteralPath $blockDir -Filter '*.awl' -File -ErrorAction SilentlyContinue)) {
            if (-not $expectedSet.ContainsKey($oldFile.BaseName.ToLowerInvariant())) {
                Remove-Item -LiteralPath $oldFile.FullName -Force -ErrorAction SilentlyContinue
            }
        }
    }

    $split = @{}
    if ($bulkWorked) {
        if ($ReuseExisting -and -not $bulkChanged) {
            # The canonical Siemens aggregate is byte-identical to the previous run.
            # Re-splitting would rewrite hundreds of unchanged block files for no gain.
            # Keep the already exported split files and retry only genuinely missing items.
            $programCacheHits++
            AddLog ("  " + $progName + ": BULK CACHE HIT; aggregate unchanged, split regeneration skipped")
        } else {
            try {
                $split = SplitAggregate $bulkFile $blockDir $symFile
                AddLog ("  " + $progName + ": aggregate split resolved " + $split.Count + " blocks")
            } catch {
                ("SPLIT FAIL | " + $progName + " | " + $_.Exception.Message) | Out-File $errFile -Encoding Unicode -Append
                $split = @{}
            }
        }
    }

    foreach ($bn in $programExpected) {
        $b = $blockObjects[$bn]
        $lang = "" + (TryGet $b "Language" "")
        $kh = "" + (TryGet $b "KnowHowProtection" "")
        $singleFile = Join-Path $blockDir ((SafeName $bn) + ".awl")
        $st = ""
        $msg = ""
        $bytes = 0

        if ($split.ContainsKey($bn) -and (Test-StandaloneSourceFile $singleFile $bn)) {
            $st = "OK_BULK_SPLIT"
            $bytes = (Get-Item $singleFile).Length
            $splitOK++
        } elseif ($ReuseExisting -and -not $bulkChanged -and $cachedBefore.ContainsKey($bn) -and (Test-Path $singleFile) -and ((Get-Item $singleFile).Length -gt 0)) {
            $st = "OK_CACHED_RETAINED"
            $msg = "Current Siemens aggregate is unchanged; an earlier successful split export of this block is retained without rewriting it."
            $bytes = (Get-Item $singleFile).Length
            $cacheOK++
        } elseif ($bulkWorked) {
            $enc = "" + (TryGet $b "IsEncrypted" "")
            if ($kh -eq 'True' -or $enc -eq 'True' -or $lang -match '^F-') {
                $st = "PROTECTED"
                $msg = "Protected/encrypted or Safety-language block. Source recovery is intentionally skipped; metadata remains available."
            } else {
                $st = "RECOVERY_QUEUED"
                $msg = "Aggregate source did not contain this ordinary block; queued for phase 2 after the phase 1 COM process exits completely."
                [void]$fallbackQueue.Add([PSCustomObject]@{Program=$progName;ProgramIndex=$pi;ProgramInstanceId=$programIdentity.ProgramInstanceId;ProgramLogPath=$programIdentity.ProgramLogPath;ControllerId=$programIdentity.ControllerId;Block=$bn;Language=$lang;File=$singleFile})
            }
            ("BLOCK MISSING AFTER BULK | " + $progName + " | " + $bn) | Out-File $errFile -Encoding Unicode -Append
        } else {
            $enc = "" + (TryGet $b "IsEncrypted" "")
            if ($kh -eq 'True' -or $enc -eq 'True' -or $lang -match '^F-') {
                $st = "PROTECTED"
                $msg = "Protected/encrypted or Safety-language block. Source recovery is intentionally skipped; metadata remains available."
            } else {
                $st = "RECOVERY_QUEUED"
                $msg = "Program bulk failed; ordinary block queued for phase 2 after the phase 1 COM process exits completely."
                [void]$fallbackQueue.Add([PSCustomObject]@{Program=$progName;ProgramIndex=$pi;ProgramInstanceId=$programIdentity.ProgramInstanceId;ProgramLogPath=$programIdentity.ProgramLogPath;ControllerId=$programIdentity.ControllerId;Block=$bn;Language=$lang;File=$singleFile})
            }
            ("PROGRAM BULK FAILED | " + $progName + " | " + $bn) | Out-File $errFile -Encoding Unicode -Append
        }

        $status += [PSCustomObject]@{
            Project=$projectResolvedName;Program=$progName;ProgramIndex=$pi;ProgramInstanceId=$programIdentity.ProgramInstanceId;ProgramLogPath=$programIdentity.ProgramLogPath;
            ControllerId=$programIdentity.ControllerId;ControllerDisplay=$programIdentity.ControllerDisplay;Block=$bn;Language=$lang;Status=$st;Bytes=$bytes;
            KnowHowProtection=$kh;File=$singleFile;Message=$msg
        }
    }
}

# Persist controller/program identity independently from block extraction. Program names are NOT unique in STEP7.
if ($programInstances.Count -gt 0) {
    $programInstances |
        Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $programInstancesFile
    foreach($g in @($programInstances | Group-Object ProgramName | Where-Object {$_.Count -gt 1})) {
        foreach($x in @($g.Group)) {
            $identityConflicts += [PSCustomObject]@{
                Type='DUPLICATE_PROGRAM_NAME';ProgramName=$g.Name;ProgramIndex=$x.ProgramIndex;ProgramInstanceId=$x.ProgramInstanceId;
                ProgramLogPath=$x.ProgramLogPath;ControllerId=$x.ControllerId;ControllerDisplay=$x.ControllerDisplay;
                SourceLayoutMode=$x.SourceLayoutMode;Risk=$(if($x.SourceLayoutMode -eq 'LEGACY_COMPAT'){'SOURCE_PATH_COLLISION_POSSIBLE'}else{'NONE_LAYOUT_ISOLATED'})
            }
        }
    }
    if($identityConflicts.Count -gt 0){
        $identityConflicts | Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $identityConflictsFile
    } else { Remove-Item -LiteralPath $identityConflictsFile -Force -ErrorAction SilentlyContinue }
}

$blockInventoryComplete = (@($programInstances | Where-Object {$_.BlockInventoryStatus -ne 'READ'}).Count -eq 0)
Write-Step7JsonAtomic ([PSCustomObject]@{SchemaVersion=3;Project=$projectResolvedName;Complete=$true;BlockInventoryComplete=$blockInventoryComplete;ExpectedUserBlocks=$expectedBlocks;Programs=$programInstances;CapturedBeforeBlockExport=$true}) (Join-Path $OutDir 'STEP7_HIERARCHY.json') 8

# Phase boundary: do NOT start recovery workers from this process.
# Field evidence from v0.6.8 showed that child workers can hang while this host still
# owns the STEP7 COM graph. Persist the queue, write the phase-1 completion marker, then hard-exit.
# NightlyRoot starts phase 2 only after this process has exited (or has been killed after the marker).
if ($fallbackQueue.Count -gt 0) {
    $queueObj = [PSCustomObject]@{
        SchemaVersion = 4
        ExporterVersion = '0.8.2.5'
        RunId = $script:RunContext.RunId
        RunStartedUtc = $script:RunContext.RunStartedUtc
        GeneratedAt = [DateTimeOffset]::UtcNow.ToString('o')
        ProjectPath = $ProjectPath
        ProjectName = $projectResolvedName
        ProjectIndex = $projectResolvedIndex
        ProjectLogPath = $projectResolvedLogPath
        OutDir = $OutDir
        Items = @($fallbackQueue)
    }
    $tmpQueue = $recoveryQueueFile + '.tmp'
    $encQueue = New-Object System.Text.UTF8Encoding($true)
    [IO.File]::WriteAllText($tmpQueue,($queueObj | ConvertTo-Json -Depth 7),$encQueue)
    if (Test-Path -LiteralPath $recoveryQueueFile) { Remove-Item -LiteralPath $recoveryQueueFile -Force -ErrorAction SilentlyContinue }
    Move-Item -LiteralPath $tmpQueue -Destination $recoveryQueueFile -Force
    AddLog ("[3b/7] Phase 2 recovery queue written: " + $fallbackQueue.Count + " ordinary blocks")
} else {
    AddLog "[3b/7] No ordinary recovery queue; phase 2 is not required."
}

$phase1Unresolved = @($status | Where-Object { (''+$_.Status) -eq 'RECOVERY_QUEUED' }).Count
$protectedUnavailable = @($status | Where-Object { (''+$_.Status) -eq 'PROTECTED' }).Count

if ($meta.Count -gt 0) {
    $meta | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Size,KnowHowProtection,IsEncrypted,Comment |
        Export-Csv -NoTypeInformation -Encoding Unicode -Path $metaFile
}
if ($status.Count -gt 0) {
    $status | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
        Export-Csv -NoTypeInformation -Encoding Unicode -Path $statusFile
    $phase1Exceptions = @($status | Where-Object { ('' + $_.Status) -notmatch '^OK_' })
    $phase1Protected = @($status | Where-Object { ('' + $_.Status) -eq 'PROTECTED' })
    $exceptionsCsv = Join-Path $OutDir 'STEP7_EXCEPTIONS.csv'
    $protectedCsv = Join-Path $OutDir 'STEP7_PROTECTED.csv'
    if ($phase1Exceptions.Count -gt 0) {
        $phase1Exceptions | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
            Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $exceptionsCsv
    } else { Remove-Item -LiteralPath $exceptionsCsv -Force -ErrorAction SilentlyContinue }
    if ($phase1Protected.Count -gt 0) {
        $phase1Protected | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
            Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $protectedCsv
    } else { Remove-Item -LiteralPath $protectedCsv -Force -ErrorAction SilentlyContinue }
    # Phase 1 has no MANUAL_REQUIRED rows yet; remove any stale list before recovery reclassifies it.
    Remove-Item -LiteralPath (Join-Path $OutDir 'STEP7_MANUAL_REQUIRED.csv') -Force -ErrorAction SilentlyContinue
}

AddLog "[4/7] Validating coverage ..."
$okTotal = $splitOK + $fallbackOK + $cacheOK
$automaticCoverage = 0
if ($expectedBlocks -gt 0) { $automaticCoverage = [Math]::Round((100.0 * $okTotal / $expectedBlocks), 2) }
$classifiedPhase1 = $okTotal + $protectedUnavailable
$classifiedCoverage = 0
if ($expectedBlocks -gt 0) { $classifiedCoverage = [Math]::Round((100.0 * $classifiedPhase1 / $expectedBlocks), 2) }
$coverageStatus = 'COMPLETE'
if ($phase1Unresolved -gt 0) { $coverageStatus = 'RECOVERY_PENDING' }
elseif ($protectedUnavailable -gt 0) { $coverageStatus = 'COMPLETE_CLASSIFIED' }

AddLog ("Expected user blocks: " + $expectedBlocks)
AddLog ("Bulk-split blocks: " + $splitOK)
AddLog ("Phase 2 recovered blocks: 0 (deferred)" )
AddLog ("Cached blocks reused: " + $cacheOK)
AddLog ("Programs with split regeneration skipped: " + $programCacheHits)
AddLog ("Recovery pending: " + $phase1Unresolved)
AddLog ("Protected/Safety classified: " + $protectedUnavailable)
AddLog ("Automatic source coverage: " + $automaticCoverage + "%")
AddLog ("Classified coverage: " + $classifiedCoverage + "%")

$classificationSummary = Join-Path $OutDir 'STEP7_CLASSIFICATION_SUMMARY.json'
Write-Step7JsonAtomic ([PSCustomObject]@{
    SchemaVersion=1;ExporterVersion='0.8.2.5';GeneratedAt=(Get-Date).ToString('o');Project=$projectResolvedName;Phase='PHASE1';
    Expected=$expectedBlocks;AutomaticSource=$okTotal;ManualRequired=0;Protected=$protectedUnavailable;Unresolved=$phase1Unresolved;
    Classified=$classifiedPhase1;AutomaticCoveragePercent=$automaticCoverage;ClassifiedCoveragePercent=$classifiedCoverage;CoverageStatus=$coverageStatus
}) $classificationSummary 5

AddLog "[5/7] Writing summary ..."
@(
    "Factory Exporter v0.8.2.5 STEP7 PHASE 1 BULK/CACHE",
    ("RunId=" + $script:RunContext.RunId),
    ("Project=" + $projectResolvedName),
    ("ProjectPath=" + $ProjectPath),
    ("ProgramsWithBlocks=" + $foundPrograms),
    ("ExpectedUserBlocks=" + $expectedBlocks),
    ("BulkProgramsOK=" + $bulkOK),
    ("BlocksFromBulkSplit=" + $splitOK),
    ("BlocksFromRecoveryPhase2=0"),
    ("BlocksFromIncrementalCache=" + $cacheOK),
    ("ProgramsSplitSkippedByCache=" + $programCacheHits),
    ("ReuseExisting=" + $ReuseExisting),
    ("BlocksFailed=" + $phase1Unresolved),
    ("BlocksUnresolved=" + $phase1Unresolved),
    ("BlocksProtected=" + $protectedUnavailable),
    ("BlocksManualRequired=0"),
    ("ClassifiedBlocks=" + $classifiedPhase1),
    ("KnowHowProtectedBlocks=" + $protectedCount),
    ("SymbolTablesOK=" + $symbolOK),
    ("CoveragePercent=" + $automaticCoverage),
    ("AutomaticCoveragePercent=" + $automaticCoverage),
    ("ClassifiedCoveragePercent=" + $classifiedCoverage),
    ("CoverageStatus=" + $coverageStatus),
    ("Output=" + $OutDir),
    "",
    "STEP7 strategy: phase 1 performs bulk/cache only and writes STEP7_RECOVERY_QUEUE.json. It then exits completely. Phase 2 is supervised by NightlyRoot and runs in a separate process after STEP7 COM ownership from phase 1 is gone. Complete cached block files are never regenerated. Protected/encrypted/Safety misses are not forced.",
    "ALL_BLOCKS.awl is immutable Siemens-generated evidence. Split block files are derived convenience artifacts.",
    "Project and PLC are read-only: no compile, download, upload, delete or project save is performed."
) | Out-File (Join-Path $OutDir "EXPORT_SUMMARY.txt") -Encoding Unicode

AddLog "[6/7] Derived indexes ..."
if ($fallbackQueue.Count -gt 0) {
    AddLog "Derived rebuild deferred until recovery phase 2 completes."
} else {
    if ([string]::IsNullOrEmpty($BuilderScript)) { $BuilderScript = Join-Path (Split-Path $MyInvocation.MyCommand.Path -Parent) "BuildDerivedIndexes.ps1" }
    if (Test-Path $BuilderScript) {
        try { & $BuilderScript -ExportRoot $sourceRoot -OutDir $OutDir } catch { AddLog ("Derived builder failed: " + $_.Exception.Message) }
    } else { AddLog ("Derived builder not found: " + $BuilderScript) }
}

AddLog "[7/7] Done."
$finalCode = 0
$finalStatus = 'DONE_STEP7'
if ($foundPrograms -eq 0 -or $expectedBlocks -eq 0) { $finalCode = 20; $finalStatus = 'FAILED_STEP7_NO_BLOCKS' }
elseif ($phase1Unresolved -gt 0) { $finalCode = 22; $finalStatus = 'PARTIAL_STEP7' }
elseif ($okTotal -eq 0 -and $protectedUnavailable -eq 0) { $finalCode = 21; $finalStatus = 'FAILED_STEP7_NO_EXPORT' }
elseif ($protectedUnavailable -gt 0) { $finalCode = 0; $finalStatus = 'DONE_STEP7_CLASSIFIED' }
$recoveryPhase = if ($fallbackQueue.Count -gt 0) { 'PHASE1_COMPLETE_RECOVERY_PENDING' } else { 'FINAL_NO_RECOVERY' }
Write-Step7CompletionMarker -Path $completionFile -ExitCode $finalCode -Status $finalStatus -ExpectedUserBlocks $expectedBlocks -BlocksOk $okTotal -BlocksFailed $phase1Unresolved -CoveragePercent $automaticCoverage -ProgramsWithBlocks $foundPrograms -ReuseExisting ([bool]$ReuseExisting) -RecoveryQueueCount $fallbackQueue.Count -RecoveryPhase $recoveryPhase -BlocksProtected $protectedUnavailable -BlocksManualRequired 0 -BlocksUnresolved $phase1Unresolved -ClassifiedBlocks $classifiedPhase1 -ClassifiedCoveragePercent $classifiedCoverage
AddLog ("Completion marker written: " + $completionFile + " ExitCode=" + $finalCode)
ExitExporter $finalCode
