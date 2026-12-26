param(
    [Parameter(Mandatory=$true)][string]$InputJson,
    [Parameter(Mandatory=$true)][string]$TempDir
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Step7ComCommon.ps1')

function SafeName([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return 'unnamed' }
    foreach ($c in [IO.Path]::GetInvalidFileNameChars()) { $s = $s.Replace([string]$c,'_') }
    return $s.Trim()
}

function CommitCanonical([string]$source,[string]$target) {
    if ([string]::IsNullOrWhiteSpace($target)) { return }
    $parent = Split-Path $target -Parent
    if (-not [string]::IsNullOrWhiteSpace($parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $tmp = $target + '.recovery.tmp'
    Copy-Item -LiteralPath $source -Destination $tmp -Force
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue }
    Move-Item -LiteralPath $tmp -Destination $target -Force
}

function ExitWorker([int]$code) {
    try { [Console]::Out.Flush() } catch {}
    try { [Console]::Error.Flush() } catch {}
    [Environment]::Exit($code)
}

$InputJson = ConvertTo-Step7FullPath $InputJson
$TempDir = ConvertTo-Step7FullPath $TempDir
New-Item -ItemType Directory -Force -Path $TempDir | Out-Null
$resultsPath = Join-Path $TempDir 'RESULTS.json'
$completePath = Join-Path $TempDir 'WORKER_COMPLETE.json'
$currentPath = Join-Path $TempDir 'CURRENT_BLOCK.json'
$startedPath = Join-Path $TempDir 'WORKER_STARTED.json'
$stagePath = Join-Path $TempDir 'WORKER_STAGE.json'
$containerPath = Join-Path $TempDir 'BLOCK_CONTAINER.json'
$mapSummaryPath = Join-Path $TempDir 'BLOCK_MAP_SUMMARY.json'
$results = [System.Collections.Generic.List[object]]::new()

function WriteStage([string]$stage,[string]$detail='') {
    Write-Step7JsonAtomic ([PSCustomObject]@{Stage=$stage;Detail=$detail;At=(Get-Date).ToString('o');Pid=$PID}) $stagePath 4
}
function WriteResults { Write-Step7JsonAtomic @($results) $resultsPath 8 }

try { $cfg = Get-Content -LiteralPath $InputJson -Raw | ConvertFrom-Json }
catch { Write-Error ('Invalid input JSON: ' + $_.Exception.Message); ExitWorker 2 }

$entries = @()
foreach ($e in @($cfg.Entries)) { $entries += $e }
$expectedCount = 0
try { $expectedCount = [int]$cfg.ExpectedBlockCount } catch { $expectedCount = 0 }
$requiredBlock = '' + $cfg.RequiredBlock

Write-Step7JsonAtomic ([PSCustomObject]@{
    Started=$true;StartedAt=(Get-Date).ToString('o');Pid=$PID;Program=(''+$cfg.ProgramName);ProgramIndex=(''+$cfg.ProgramIndex);ProgramInstanceId=(''+$cfg.ProgramInstanceId);ProgramLogPath=(''+$cfg.ProgramLogPath);
    Requested=$entries.Count;ExpectedBlockCount=$expectedCount;RequiredBlock=$requiredBlock
}) $startedPath 5

WriteStage 'COM_CREATE_BEGIN'
try {
    $sim = New-Step7ComSession
    WriteStage 'COM_CREATED'
} catch {
    WriteStage 'COM_CREATE_FAILED' $_.Exception.Message
    Write-Error ('Cannot create Simatic.Simatic.1: ' + $_.Exception.Message)
    ExitWorker 3
}

$project = $null
$resolvedIndex = 0
$resolvedName = ''
$resolvedLogPath = ''
$resolutionMode = ''
$directIndex = 0
try { $directIndex = [int]$cfg.ProjectIndex } catch { $directIndex = 0 }
$directLogPath = '' + $cfg.ProjectLogPath
$allowFullScan = $true
try { if ($null -ne $cfg.AllowFullScanFallback) { $allowFullScan = [bool]$cfg.AllowFullScanFallback } } catch {}

if ($directIndex -gt 0) {
    WriteStage 'PROJECT_DIRECT_BEGIN' ('index=' + $directIndex + '; ' + (''+$cfg.ProjectName))
    $dr = Resolve-Step7ProjectAtIndexCommon -sim $sim -ProjectIndex $directIndex -ProjectPath (''+$cfg.ProjectPath) -ProjectName (''+$cfg.ProjectName) -ProjectLogPath $directLogPath
    Write-Step7JsonAtomic ([PSCustomObject]@{
        Valid=$dr.Valid;Reason=$dr.Reason;VisibleCount=$dr.VisibleCount;RequestedIndex=$directIndex;
        ExpectedName=(''+$cfg.ProjectName);ExpectedLogPath=$dr.ExpectedLogPath;ActualName=$dr.ActualName;ActualLogPath=$dr.ActualLogPath;
        NameMatch=$dr.NameMatch;PathMatch=$dr.PathMatch
    }) (Join-Path $TempDir 'PROJECT_DIRECT.json') 6
    if ($dr.Valid) {
        $project = $dr.Match.Object
        $resolvedIndex = [int]$dr.Match.Index
        $resolvedName = '' + $dr.Match.Name
        $resolvedLogPath = '' + $dr.Match.LogPath
        $resolutionMode = 'DIRECT_INDEX'
        WriteStage 'PROJECT_DIRECT_OK' ('index=' + $resolvedIndex + '; ' + $resolvedName)
    } else {
        WriteStage 'PROJECT_DIRECT_MISMATCH' $dr.Reason
    }
}

if ($null -eq $project -and $allowFullScan) {
    WriteStage 'PROJECT_FULL_SCAN_BEGIN' (''+$cfg.ProjectName)
    $pr = Resolve-Step7ProjectCommon $sim (''+$cfg.ProjectPath) (''+$cfg.ProjectName) $true
    if ($null -ne $pr.Match) {
        $project = $pr.Match.Object
        $resolvedIndex = [int]$pr.Match.Index
        $resolvedName = '' + $pr.Match.Name
        $resolvedLogPath = '' + $pr.Match.LogPath
        $resolutionMode = 'FULL_SCAN_FALLBACK'
        Write-Step7JsonAtomic ([PSCustomObject]@{VisibleCount=$pr.VisibleCount;SelectedIndex=$resolvedIndex;SelectedName=$resolvedName;SelectedLogPath=$resolvedLogPath;Score=$pr.Match.Score;Sample=$pr.Sample;ResolutionMode=$resolutionMode}) (Join-Path $TempDir 'PROJECT_RESOLVE.json') 6
        WriteStage 'PROJECT_FULL_SCAN_OK' ('index=' + $resolvedIndex + '; ' + $resolvedName)
    } else {
        Write-Step7JsonAtomic ([PSCustomObject]@{VisibleCount=$pr.VisibleCount;Sample=$pr.Sample;ResolutionMode='FULL_SCAN_FALLBACK'}) (Join-Path $TempDir 'PROJECT_RESOLVE.json') 6
    }
}
if ($null -eq $project) {
    WriteStage 'PROJECT_RESOLVE_FAILED'
    Write-Error 'Project not resolved in STEP7 COM collection.'
    ExitWorker 4
}
Write-Step7JsonAtomic ([PSCustomObject]@{
    SchemaVersion=1;ResolvedAt=(Get-Date).ToString('o');ResolutionMode=$resolutionMode;
    ProjectIndex=$resolvedIndex;ProjectName=$resolvedName;ProjectLogPath=$resolvedLogPath;ProjectPath=(''+$cfg.ProjectPath)
}) (Join-Path $TempDir 'RESOLVED_COM_TARGET.json') 5
WriteStage 'PROJECT_READY' ('index=' + $resolvedIndex + '; ' + $resolvedName)

WriteStage 'PROGRAM_RESOLVE_BEGIN' ((''+$cfg.ProgramName) + '; index=' + (''+$cfg.ProgramIndex) + '; logPath=' + (''+$cfg.ProgramLogPath))
$programIndex = 0
try { $programIndex = [int]$cfg.ProgramIndex } catch {}
$program = Resolve-Step7ProgramCommon -project $project -ProgramName (''+$cfg.ProgramName) -ProgramLogPath (''+$cfg.ProgramLogPath) -ProgramIndex $programIndex -ExpectedProgramInstanceId (''+$cfg.ProgramInstanceId) -ControllerId (''+$cfg.ControllerId)
if ($null -eq $program) { WriteStage 'PROGRAM_RESOLVE_FAILED'; Write-Error ('Program not uniquely resolved: name=' + $cfg.ProgramName + '; index=' + $programIndex + '; logPath=' + (''+$cfg.ProgramLogPath)); ExitWorker 5 }
WriteStage 'PROGRAM_READY' ((''+$cfg.ProgramName) + '; index=' + $programIndex + '; logPath=' + (''+$cfg.ProgramLogPath))

WriteStage 'BLOCK_CONTAINER_BEGIN'
$resolution = Resolve-Step7BlocksContainer -Program $program -ExpectedBlockCount $expectedCount -RequiredBlock $requiredBlock -DiagnosticsPath $containerPath
if (-not $resolution.Valid) {
    WriteStage 'BLOCK_CONTAINER_FAILED' $resolution.Reason
    Write-Error ('Blocks container validation failed: ' + $resolution.Reason)
    ExitWorker 6
}
WriteStage 'BLOCK_CONTAINER_READY' ($resolution.Name + '; blocks=' + $resolution.BlockCount)
$map = $resolution.BlockMap
$requiredPresent = $null
if (-not [string]::IsNullOrWhiteSpace($requiredBlock)) { $requiredPresent = $map.ContainsKey($requiredBlock) }
Write-Step7JsonAtomic ([PSCustomObject]@{
    Program=(''+$cfg.ProgramName);Container=$resolution.Name;BlockMapCount=$map.Count;
    ExpectedBlockCount=$expectedCount;Delta=($map.Count-$expectedCount);RequiredBlock=$requiredBlock;
    RequiredPresent=$requiredPresent;Sample=@($map.Keys | Sort-Object | Select-Object -First 60)
}) $mapSummaryPath 6
WriteStage 'BLOCK_MAP_READY' ('Blocks=' + $map.Count + '; Container=' + $resolution.Name)

# Probe diagnostics: if a required block was requested, record the exact COM methods
# exposed by the selected Blocks container and by that block object. This makes a
# failed capability probe actionable without another blind code change.
if (-not [string]::IsNullOrWhiteSpace($requiredBlock) -and $map.ContainsKey($requiredBlock)) {
    try {
        $blockMethods = @(Get-Member -InputObject $map[$requiredBlock] -MemberType Method -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name | Sort-Object -Unique)
        $containerMethods = @(Get-Member -InputObject $resolution.Container -MemberType Method -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name | Sort-Object -Unique)
        Write-Step7JsonAtomic ([PSCustomObject]@{
            Block=$requiredBlock;BlockMethods=$blockMethods;Container=$resolution.Name;ContainerMethods=$containerMethods
        }) (Join-Path $TempDir 'COM_METHODS.json') 6
    } catch {}
}

$ordinal = 0
foreach ($entry in $entries) {
    $ordinal++
    $bn = '' + $entry.Block
    $canonical = '' + $entry.File
    Write-Step7JsonAtomic ([PSCustomObject]@{Block=$bn;Ordinal=$ordinal;StartedAt=(Get-Date).ToString('o')}) $currentPath 4
    WriteStage 'BLOCK_GENERATE' $bn

    if (-not $map.ContainsKey($bn)) {
        [void]$results.Add([PSCustomObject]@{Block=$bn;Status='NOT_FOUND';Bytes=0;CanonicalFile=$canonical;Validation='NOT_FOUND';Message='Block is absent from the validated Blocks container map.'})
        WriteResults
        continue
    }

    $tmp = Join-Path $TempDir (('GENERATED_' + (SafeName $bn)) + '.awl')
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    $gen = $null
    try { $gen = Invoke-Step7BlockGenerateSource -BlockObject $map[$bn] -BlockId $bn -TempPath $tmp }
    catch {
        [void]$results.Add([PSCustomObject]@{Block=$bn;Status='GENERATE_ERROR';Bytes=0;CanonicalFile=$canonical;Validation='GENERATE_ERROR';Message=$_.Exception.Message})
        WriteResults
        continue
    }

    $v = $gen.Validation
    if ($gen.Ok) {
        try {
            CommitCanonical $tmp $canonical
            $cv = Get-Step7BlockSourceValidation $canonical $bn
            if ($cv.Ok) {
                [void]$results.Add([PSCustomObject]@{Block=$bn;Status='OK';Bytes=$cv.Bytes;CanonicalFile=$canonical;Validation=$cv.Status;Identity=$cv.Identity;Mode=$gen.Mode;Message='Individual COM GenerateSource produced a validated complete source and committed it immediately.'})
            } else {
                [void]$results.Add([PSCustomObject]@{Block=$bn;Status=$cv.Status;Bytes=0;CanonicalFile=$canonical;Validation=$cv.Status;Identity=$cv.Identity;Mode=$gen.Mode;Message=('Canonical validation failed after commit: ' + $cv.Message)})
            }
        } catch {
            [void]$results.Add([PSCustomObject]@{Block=$bn;Status='GENERATE_ERROR';Bytes=0;CanonicalFile=$canonical;Validation='GENERATE_ERROR';Mode=$gen.Mode;Message=('Canonical commit failed: ' + $_.Exception.Message)})
        }
    } else {
        $attemptMsgs = @()
        foreach ($a in @($gen.Attempts)) {
            $attemptMsgs += ($a.Mode + ':' + $a.Validation.Status + $(if(-not [string]::IsNullOrWhiteSpace($a.Error)){(' ['+$a.Error+']')}else{''}))
        }
        [void]$results.Add([PSCustomObject]@{Block=$bn;Status=$v.Status;Bytes=0;CanonicalFile=$canonical;Validation=$v.Status;Identity=$v.Identity;Mode='';Message=(($attemptMsgs -join ' | ') + ' | ' + $v.Message)})
    }
    WriteResults
}

WriteStage 'WORKER_COMPLETE_BEGIN'
Write-Step7JsonAtomic ([PSCustomObject]@{
    Completed=$true;CompletedAt=(Get-Date).ToString('o');Program=(''+$cfg.ProgramName);
    Requested=$entries.Count;Results=$results.Count;BlockMapCount=$map.Count;ExpectedBlockCount=$expectedCount
}) $completePath 5
WriteStage 'WORKER_COMPLETE_WRITTEN'
ExitWorker 0
