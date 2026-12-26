param(
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$BuilderScript = '',
    [int]$StartupTimeoutSeconds = 240,
    [int]$ProjectTimeoutSeconds = 180,
    [int]$BlockTimeoutSeconds = 60,
    [int]$ShutdownTimeoutSeconds = 10,
    [int]$ResultGraceSeconds = 20,
    [int]$BatchSize = 20,
    [switch]$ProbeOnly,
    [string]$ProbeProgram = '',
    [string]$ProbeBlock = '',
    [string]$ProbeControllerId = '',
    [string]$ProbeProgramInstanceId = '',
    [string]$SelectionFile = '',
    [string]$SourceRunId = '',
    [string]$RunId = '',
    [string]$RunStartedUtc = '',
    [int]$ProjectIndexHint = 0
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Step7ComCommon.ps1')
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')

function SafeName([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return 'unnamed' }
    foreach ($c in [IO.Path]::GetInvalidFileNameChars()) { $s = $s.Replace([string]$c,'_') }
    return $s.Trim()
}

function AddLog([string]$s) {
    $s | Out-File -LiteralPath $script:LogFile -Encoding Unicode -Append
    Write-Host $s
}

function Stop-WorkerProcessFast($Proc,[string]$AttemptDir,[string]$Reason,[string]$Current,[string]$Stage) {
    if ($null -eq $Proc) { return }
    $pidValue = 0
    try { $pidValue = [int]$Proc.Id } catch {}

    # Persist the watchdog decision before touching the process. Field evidence
    # showed that a synchronous taskkill /T can itself block while Siemens COM is wedged.
    # The controller must never wait on cleanup: preserve evidence, kill the PowerShell host
    # directly and never block the queue on process-tree cleanup.
    if (-not [string]::IsNullOrWhiteSpace($AttemptDir)) {
        try {
            Write-Step7JsonAtomic ([PSCustomObject]@{
                Fired=$true;At=(Get-Date).ToString('o');Reason=$Reason;Pid=$pidValue;
                CurrentBlock=$Current;Stage=$Stage
            }) (Join-Path $AttemptDir 'WATCHDOG_FIRE.json') 5
        } catch {}
    }

    try { if ($Proc.HasExited) { return } } catch {}

    # Fast local kill first. Process.Kill()/Stop-Process target only the recovery worker;
    # they do not synchronously traverse a potentially wedged Siemens COM process tree.
    try { $Proc.Kill() }
    catch {
        if ($pidValue -gt 0) {
            try { Stop-Process -Id $pidValue -Force -ErrorAction SilentlyContinue } catch {}
        }
    }

    # Bounded confirmation only; never let teardown become the new watchdog hang.
    $exitObserved = $false
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds(2)
        while ([DateTime]::UtcNow -lt $deadline) {
            if ($Proc.WaitForExit(100)) { $exitObserved = $true; break }
        }
        if (-not $exitObserved) { try { $exitObserved = $Proc.HasExited } catch {} }
    } catch {}

    # Do not call taskkill /T here. The Siemens COM server is not a useful child-tree target,
    # and a synchronous taskkill was the field hang in v0.6.9.2. The recovery PowerShell host
    # is the ownership boundary: once it is killed, the controller immediately continues.
    if (-not [string]::IsNullOrWhiteSpace($AttemptDir)) {
        try {
            Write-Step7JsonAtomic ([PSCustomObject]@{
                At=(Get-Date).ToString('o');Pid=$pidValue;Reason=$Reason;ExitObserved=$exitObserved
            }) (Join-Path $AttemptDir 'WORKER_TERMINATION.json') 4
        } catch {}
    }
}

function Get-PS32Path {
    $p = Join-Path $env:SystemRoot 'SysWOW64\WindowsPowerShell\v1.0\powershell.exe'
    if (Test-Path -LiteralPath $p) { return $p }
    return (Join-Path $PSHOME 'powershell.exe')
}

function ReadJsonSafe([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try { return (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json) }
    catch { return $null }
}

function Read-CurrentBlock([string]$dir) {
    $o = ReadJsonSafe (Join-Path $dir 'CURRENT_BLOCK.json')
    if ($null -eq $o) { return '' }
    return ('' + $o.Block)
}

function Read-WorkerStageObject([string]$dir) {
    return (ReadJsonSafe (Join-Path $dir 'WORKER_STAGE.json'))
}

function Read-ResultsMap([string]$dir) {
    $m = @{}
    $o = ReadJsonSafe (Join-Path $dir 'RESULTS.json')
    if ($null -ne $o) {
        foreach ($r in @($o)) { $m['' + $r.Block] = $r }
    }
    return $m
}

function Update-StatusRow($row,[string]$Status,[int]$Bytes,[string]$Message) {
    $row.Status = $Status
    $row.Bytes = $Bytes
    $row.Message = $Message
}

function Get-Step7ProgramIdentityKey($Row) {
    $controller = '' + $Row.ControllerId
    $programIdentityValue = '' + $Row.ProgramInstanceId
    if (-not $controller -or -not $programIdentityValue) { throw 'FATAL_RECOVERY_IDENTITY_REQUIRED' }
    return ('ID:' + $controller.Length + ':' + $controller + '|' + $programIdentityValue)
}
function Get-Step7ItemKey($Row) { return ((Get-Step7ProgramIdentityKey $Row) + '|' + ('' + $Row.Block)) }
function Get-ExpectedProgramCount($Item,$MetaRows) {
    $pk = Get-Step7ProgramIdentityKey $Item
    return @($MetaRows | Where-Object { (Get-Step7ProgramIdentityKey $_) -eq $pk }).Count
}

function Find-FactoryExportRoot([string]$Path) {
    try { $d = [IO.DirectoryInfo]::new($Path) } catch { return $null }
    if (-not $d.Exists) { try { $d = [IO.DirectoryInfo]::new((Split-Path $Path -Parent)) } catch { return $null } }
    while ($null -ne $d) {
        if ($d.Name -ieq 'assets') { return $d.Parent.FullName }
        $d = $d.Parent
    }
    return $null
}

function New-ComTargetDescriptor([int]$Index,[string]$Name,[string]$LogPath,[string]$ProjectPath,[string]$Source,[string]$InventoryFile='') {
    return [PSCustomObject]@{
        SchemaVersion=1;CapturedAt=(Get-Date).ToString('o');Source=$Source;
        ProjectIndex=$Index;ProjectName=$Name;ProjectLogPath=$LogPath;ProjectPath=$ProjectPath;InventoryFile=$InventoryFile
    }
}

function Get-ComTargetFromLatestInventory([string]$OutDir,[string]$ProjectPath,[string]$ProjectName) {
    $root = Find-FactoryExportRoot $OutDir
    if ([string]::IsNullOrWhiteSpace($root)) { return $null }
    $runs = Join-Path $root 'runs'
    if (-not (Test-Path -LiteralPath $runs)) { return $null }
    $targetLog = ''
    try { $targetLog = Normalize-Step7Path (Split-Path $ProjectPath -Parent) } catch {}
    $dirs = @(Get-ChildItem -LiteralPath $runs -Directory -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 40)
    foreach ($d in $dirs) {
        $csv = Join-Path $d.FullName 'STEP7_VISIBLE_PROJECTS.csv'
        if (-not (Test-Path -LiteralPath $csv)) { continue }
        try { $rows = @(Import-Csv -LiteralPath $csv -Encoding UTF8) } catch { continue }
        foreach ($r in $rows) {
            $n = '' + $r.Name
            $lp = '' + $r.LogPath
            if ($n -ne $ProjectName) { continue }
            $pathOk = $true
            if (-not [string]::IsNullOrWhiteSpace($targetLog)) { $pathOk = ((Normalize-Step7Path $lp) -eq $targetLog) }
            if (-not $pathOk) { continue }
            $idx = 0
            try { $idx = [int]$r.Index } catch { $idx = 0 }
            if ($idx -gt 0) { return (New-ComTargetDescriptor $idx $n $lp $ProjectPath 'LATEST_STEP7_VISIBLE_PROJECTS' $csv) }
        }
    }
    return $null
}

function Get-InitialComTarget($Queue,[string]$OutDir,[string]$ProjectPath,[string]$ProjectName,[int]$IndexHint) {
    $sidecar = Join-Path $OutDir 'STEP7_COM_TARGET.json'
    $existing = ReadJsonSafe $sidecar
    if ($null -ne $existing) {
        $ix=0;try{$ix=[int]$existing.ProjectIndex}catch{}
        if($ix -gt 0 -and (''+$existing.ProjectName) -eq $ProjectName){ return $existing }
    }
    $qix=0;try{$qix=[int]$Queue.ProjectIndex}catch{}
    if($qix -gt 0){ return (New-ComTargetDescriptor $qix $ProjectName (''+$Queue.ProjectLogPath) $ProjectPath 'RECOVERY_QUEUE') }
    $inv = Get-ComTargetFromLatestInventory $OutDir $ProjectPath $ProjectName
    if($null -ne $inv){ return $inv }
    if($IndexHint -gt 0){ return (New-ComTargetDescriptor $IndexHint $ProjectName (Split-Path $ProjectPath -Parent) $ProjectPath 'EXPLICIT_INDEX_HINT') }
    return (New-ComTargetDescriptor 0 $ProjectName (Split-Path $ProjectPath -Parent) $ProjectPath 'NO_DIRECT_TARGET')
}

$script:RecoveryAdapterRevision = 'STEP7_FAST_R13_STABLE_CLASSIFIED'

function Get-RecoveryQueueGeneration([object]$Queue) {
    try { return ([DateTime]::Parse('' + $Queue.GeneratedAt).ToUniversalTime().ToString('o')) }
    catch { return '' + $Queue.GeneratedAt }
}

function Read-RecoveryQuarantine([string]$Path,[string]$QueueGeneration) {
    $map = @{}
    $o = ReadJsonSafe $Path
    if ($null -eq $o) { return $map }
    if (('' + $o.AdapterRevision) -ne $script:RecoveryAdapterRevision) { return $map }
    if (('' + $o.QueueGeneratedAt) -ne $QueueGeneration) { return $map }
    foreach ($it in @($o.Items)) {
        $programKey = '' + $it.Program
        if ($programKey -notmatch '^(ID:|PATH:|NAME:)') { $programKey = 'NAME:' + $programKey }
        $k = $programKey + '|' + ('' + $it.Block)
        if (-not [string]::IsNullOrWhiteSpace($k)) { $map[$k] = $it }
    }
    return $map
}

function Write-RecoveryQuarantine([string]$Path,$Map,[string]$QueueGeneration) {
    $items = @($Map.Keys | Sort-Object | ForEach-Object { $Map[$_] })
    Write-Step7JsonAtomic ([PSCustomObject]@{
        SchemaVersion=1;AdapterRevision=$script:RecoveryAdapterRevision;
        UpdatedAt=(Get-Date).ToString('o');QueueGeneratedAt=$QueueGeneration;Items=$items
    }) $Path 7
}

function Add-RecoveryQuarantine([string]$Path,$Map,[string]$QueueGeneration,[string]$Program,[string]$Block,[string]$Reason,[string]$Stage) {
    $key = $Program + '|' + $Block
    $now = (Get-Date).ToString('o')
    if ($Map.ContainsKey($key)) {
        $old = $Map[$key]
        $attempts = 1
        try { $attempts = [int]$old.Attempts + 1 } catch { $attempts = 1 }
        $first = '' + $old.FirstSeen
        if ([string]::IsNullOrWhiteSpace($first)) { $first = $now }
        $Map[$key] = [PSCustomObject]@{
            Program=$Program;Block=$Block;Reason=$Reason;Stage=$Stage;FirstSeen=$first;LastSeen=$now;Attempts=$attempts
        }
    } else {
        $Map[$key] = [PSCustomObject]@{
            Program=$Program;Block=$Block;Reason=$Reason;Stage=$Stage;FirstSeen=$now;LastSeen=$now;Attempts=1
        }
    }
    Write-RecoveryQuarantine $Path $Map $QueueGeneration
}

function Write-ControllerHeartbeat([string]$AttemptDir,[int]$WorkerNo,[string]$Program,[string]$Stage,[string]$Current,[int]$ResultCount,[int]$Requested,[double]$ElapsedCurrent) {
    try {
        Write-Step7JsonAtomic ([PSCustomObject]@{
            At=(Get-Date).ToString('o');Worker=$WorkerNo;Program=$Program;Stage=$Stage;CurrentBlock=$Current;
            PersistedResults=$ResultCount;Requested=$Requested;CurrentElapsedSeconds=[Math]::Round($ElapsedCurrent,1)
        }) (Join-Path $AttemptDir 'CONTROLLER_HEARTBEAT.json') 5
    } catch {}
}

function Write-FinalMarker(
    [string]$Path,[int]$ExitCode,[string]$Status,[int]$Expected,[int]$Ok,[int]$Failed,
    [double]$Coverage,[int]$Programs,[bool]$Reuse,[int]$Recovered,[string]$RecoveryStatus,
    [int]$ManualRequired=0,[int]$Protected=0,[int]$Unresolved=0,[int]$Classified=0,[double]$ClassifiedCoverage=0
) {
    $marker = [PSCustomObject]@{
        SchemaVersion = 3
        ExporterVersion = '0.8.2.5'
        Completed = $true
        CompletedAt = (Get-Date).ToString('o')
        ExitCode = $ExitCode
        Status = $Status
        ExpectedUserBlocks = $Expected
        BlocksOk = $Ok
        BlocksFailed = $Failed
        CoveragePercent = $Coverage
        ProgramsWithBlocks = $Programs
        ReuseExisting = $Reuse
        RecoveryPhase = 'PHASE2_COMPLETE'
        RecoveredBlocks = $Recovered
        RecoveryStatus = $RecoveryStatus
        RecoveryQueueCount = 0
        BlocksManualRequired = $ManualRequired
        BlocksProtected = $Protected
        BlocksUnresolved = $Unresolved
        ClassifiedBlocks = $Classified
        ClassifiedCoveragePercent = $ClassifiedCoverage
        QuarantinedBlocks = $(if ($null -ne $script:Quarantine) { $script:Quarantine.Count } else { 0 })
    }
    Write-Step7RunCompletion $marker $OutDir $script:RunContext $projectPath
}

$OutDir = ConvertTo-Step7FullPath $OutDir

# Mandatory current-source proof and full target identity gate BEFORE COM target discovery/probes.
if ([string]::IsNullOrWhiteSpace($SourceRunId)) { throw 'FATAL_SOURCE_RUN_ID_REQUIRED: select a committed phase1 or offline migration generation explicitly.' }
$script:RunContext = New-Step7RunContext -RunId $RunId -RunStartedUtc $RunStartedUtc -SourceRunId $SourceRunId
$preflight = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\python\RecoveryPreflight.py'
$preflightArgs = @('--out-dir',$OutDir,'--source-run-id',$SourceRunId,'--report',(Join-Path $OutDir 'STEP7_TARGETED_DRY_RUN.json'))
if ($SelectionFile) { $preflightArgs += @('--selection-file',$SelectionFile) }
if ($ProbeControllerId) { $preflightArgs += @('--probe-controller-id',$ProbeControllerId) }
if ($ProbeProgramInstanceId) { $preflightArgs += @('--probe-program-instance-id',$ProbeProgramInstanceId) }
if ($ProbeBlock) { $preflightArgs += @('--probe-block',$ProbeBlock) }
if ($ProbeProgram) { $preflightArgs += @('--probe-program',$ProbeProgram) }
$script:RecoveryPlan = Invoke-Step7SafetyJson $preflight $preflightArgs
if (-not $script:RecoveryPlan.allowed) { throw ('FATAL_TARGETED_PREFLIGHT: ' + $script:RecoveryPlan.run_safety.reason + '. Full Phase1 fallback is forbidden. See STEP7_TARGETED_DRY_RUN.json.') }

$queuePath = Join-Path $OutDir 'STEP7_RECOVERY_QUEUE.json'
$statusPath = Join-Path $OutDir 'BLOCK_EXPORT_STATUS.csv'
$metaPath = Join-Path $OutDir 'BLOCK_METADATA.csv'
$summaryPath = Join-Path $OutDir 'EXPORT_SUMMARY.txt'
$finalMarker = Join-Path $OutDir 'STEP7_EXPORT_COMPLETE.json'
$recoveryMarker = Join-Path $OutDir 'STEP7_RECOVERY_COMPLETE.json'
$probeMarker = Join-Path $OutDir 'STEP7_RECOVERY_PROBE.json'
$script:LogFile = Join-Path $OutDir 'STEP7_RECOVERY_LOG.txt'
'' | Out-File -LiteralPath $script:LogFile -Encoding Unicode

if (-not (Test-Path -LiteralPath $queuePath)) {
    throw 'FATAL_QUEUE_DISAPPEARED_AFTER_PREFLIGHT'
}
$queue = ReadJsonSafe $queuePath
if ($null -eq $queue) { throw 'Recovery queue JSON is invalid.' }
if ($queue.RunId -cne $SourceRunId -or (Get-FileHash -Algorithm SHA256 -LiteralPath $queuePath).Hash.ToLowerInvariant() -ne $script:RecoveryPlan.run_safety.queue_sha256) { throw 'FATAL_QUEUE_CHANGED_AFTER_PREFLIGHT' }
if (-not (Test-Path -LiteralPath $statusPath)) { throw 'BLOCK_EXPORT_STATUS.csv is missing.' }
if (-not (Test-Path -LiteralPath $metaPath)) { throw 'BLOCK_METADATA.csv is missing.' }

if ($queue.Origin -eq 'OFFLINE_LEGACY_MIGRATION' -and -not $SelectionFile) { throw 'FATAL_MIGRATION_REQUIRES_EXPLICIT_TARGET_SELECTION' }
$items = @($script:RecoveryPlan.run_safety.selected_items)
if ($items.Count -eq 0) { Write-Host 'NO_TECHNICAL_TARGETS: no Siemens session started.'; return }
if ($queue.Origin -eq 'OFFLINE_LEGACY_MIGRATION') {
    . (Join-Path $PSScriptRoot 'Step7Readiness.ps1')
    Assert-Step7OfflineReadiness (Split-Path -Parent $PSScriptRoot)
}
$projectPath = '' + $queue.ProjectPath
$projectName = '' + $queue.ProjectName
Start-Step7RunArtifacts $OutDir $script:RunContext $projectPath 'PHASE2'
$queueGeneration = Get-RecoveryQueueGeneration $queue
$quarantinePath = Join-Path $OutDir 'STEP7_RECOVERY_QUARANTINE.json'
$script:Quarantine = Read-RecoveryQuarantine $quarantinePath $queueGeneration
$quarantineSkipped = @{}
$comTargetPath = Join-Path $OutDir 'STEP7_COM_TARGET.json'
$script:ComTarget = Get-InitialComTarget $queue $OutDir $projectPath $projectName $ProjectIndexHint
Write-Step7JsonAtomic $script:ComTarget $comTargetPath 6
$statusRows = @(Import-Csv -LiteralPath $statusPath -Encoding Unicode)
$metaRows = @(Import-Csv -LiteralPath $metaPath -Encoding Unicode)
$byKey = @{}
foreach ($r in $statusRows) {
    $byKey[(Get-Step7ItemKey $r)] = $r
}

$pending = [System.Collections.Generic.List[object]]::new()
foreach ($it in $items) {
    $key = Get-Step7ItemKey $it
    $file = '' + $it.File
    if (Test-Step7StandaloneSourceFile $file ('' + $it.Block)) {
        if ($byKey.ContainsKey($key)) {
            Update-StatusRow $byKey[$key] 'OK_RECOVERY_CACHE' ([int](Get-Item -LiteralPath $file).Length) 'Validated complete block source already exists in canonical cache.'
        }
    } elseif ($script:Quarantine.ContainsKey($key)) {
        $quarantineSkipped[$key] = $script:Quarantine[$key]
    } else {
        [void]$pending.Add($it)
    }
}

$phaseRoot = Join-Path $OutDir 'recovery_phase2'
New-Item -ItemType Directory -Force -Path $phaseRoot | Out-Null
$runDir = Join-Path $phaseRoot $script:RunContext.RunId
New-Item -ItemType Directory -Force -Path $runDir | Out-Null
$worker = Join-Path $PSScriptRoot 'ExportStep7BatchWorker.ps1'
$ps32 = Get-PS32Path
$success = @{}
$fail = @{}
foreach ($qk in $quarantineSkipped.Keys) {
    $qi = $quarantineSkipped[$qk]
    $fail[$qk] = [PSCustomObject]@{
        Status='RECOVERY_QUARANTINED';Bytes=0;
        Message=('Skipped because this block already triggered the recovery watchdog for the same recovery queue. Reason=' + (''+$qi.Reason) + '; LastSeen=' + (''+$qi.LastSeen))
    }
}
$programWorkerFailures = @{}
$script:attemptNo = 0

function Invoke-WorkerAttempt([string]$Program,$Batch,[string]$Label='batch',[string]$RequiredBlock='') {
    $script:attemptNo++
    $attemptDir = Join-Path $runDir (('{0:D4}_' -f $script:attemptNo) + (SafeName $Program) + '_' + $Label + '_n' + @($Batch).Count)
    New-Item -ItemType Directory -Force -Path $attemptDir | Out-Null

    $input = Join-Path $attemptDir 'INPUT.json'
    $entries = @($Batch | ForEach-Object { [PSCustomObject]@{Block=('' + $_.Block);File=('' + $_.File)} })
    $firstItem = @($Batch)[0]
    $programName = '' + $firstItem.Program
    $programIndex = 0; try { $programIndex = [int]$firstItem.ProgramIndex } catch {}
    $programInstanceId = '' + $firstItem.ProgramInstanceId
    $programLogPath = '' + $firstItem.ProgramLogPath
    $expected = Get-ExpectedProgramCount $firstItem $metaRows
    Write-Step7JsonAtomic ([PSCustomObject]@{
        RunId = $script:RunContext.RunId
        SourceRunId = $SourceRunId
        ProjectPath = $projectPath
        ProjectName = $projectName
        ProjectIndex = [int]$script:ComTarget.ProjectIndex
        ProjectLogPath = '' + $script:ComTarget.ProjectLogPath
        AllowFullScanFallback = $true
        ProgramName = $programName
        ProgramIndex = $programIndex
        ProgramInstanceId = $programInstanceId
        ControllerId = ('' + $firstItem.ControllerId)
        ProgramLogPath = $programLogPath
        ExpectedBlockCount = $expected
        RequiredBlock = $RequiredBlock
        Entries = $entries
    }) $input 7

    $stdout = Join-Path $attemptDir 'STDOUT.txt'
    $stderr = Join-Path $attemptDir 'STDERR.txt'
    $args = '-NoProfile -NonInteractive -STA -ExecutionPolicy Bypass -File "' + $worker + '" -InputJson "' + $input + '" -TempDir "' + $attemptDir + '"'
    AddLog ('  worker ' + $script:attemptNo + ' ' + $programName + ' [' + $Program + '] blocks=' + @($Batch).Count + ' label=' + $Label + ' expected=' + $expected + ' required=' + $RequiredBlock + ' projectIndex=' + $script:ComTarget.ProjectIndex + ' targetSource=' + $script:ComTarget.Source)

    $proc = $null
    try {
        $proc = Start-Process -FilePath $ps32 -ArgumentList $args -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    } catch {
        return [PSCustomObject]@{Dir=$attemptDir;Finished=$false;TimedOut=$false;StartFailed=$true;ShutdownKilled=$false;Current='';Stage='';Results=@{}}
    }

    $started = [DateTime]::UtcNow
    $finished = $false
    $timedOut = $false
    $shutdownKilled = $false
    $lastStage = ''
    $stageSince = [DateTime]::UtcNow
    $completeSeen = $null
    $lastResultCount = 0
    $lastCurrent = ''
    $lastProgressAt = [DateTime]::UtcNow
    $lastHeartbeatAt = [DateTime]::UtcNow
    $lastCurrentStarted = $null

    while ($true) {
        try {
            if ($proc.WaitForExit(500)) { $finished = $true; break }
        } catch {}

        $stageObj = Read-WorkerStageObject $attemptDir
        $stage = ''
        if ($null -ne $stageObj) { $stage = '' + $stageObj.Stage }
        if ($stage -ne $lastStage) {
            $lastStage = $stage
            $stageSince = [DateTime]::UtcNow
            $lastProgressAt = [DateTime]::UtcNow
            if (-not [string]::IsNullOrWhiteSpace($stage)) {
                $detail = if ($null -ne $stageObj) { '' + $stageObj.Detail } else { '' }
                AddLog ('    stage=' + $stage + $(if(-not [string]::IsNullOrWhiteSpace($detail)){(' | ' + $detail)}else{''}))
            }
        }
        $progressMap = Read-ResultsMap $attemptDir
        if ($progressMap.Count -ne $lastResultCount) {
            $lastResultCount = $progressMap.Count
            $lastProgressAt = [DateTime]::UtcNow
            AddLog ('    persisted results=' + $lastResultCount + '/' + @($Batch).Count)
        }

        $completePath = Join-Path $attemptDir 'WORKER_COMPLETE.json'
        if (Test-Path -LiteralPath $completePath) {
            if ($null -eq $completeSeen) { $completeSeen = [DateTime]::UtcNow }
            if (([DateTime]::UtcNow - $completeSeen).TotalSeconds -ge $ShutdownTimeoutSeconds) {
                $shutdownKilled = $true
                AddLog ('    shutdown grace expired; terminating worker without blocking controller')
                Stop-WorkerProcessFast $proc $attemptDir 'SHUTDOWN_GRACE_EXPIRED' (Read-CurrentBlock $attemptDir) $stage
                Start-Sleep -Milliseconds 300
                break
            }
            continue
        }

        $current = Read-CurrentBlock $attemptDir
        if (-not [string]::IsNullOrWhiteSpace($current) -and $current -ne $lastCurrent) {
            $lastCurrent = $current
            $lastCurrentStarted = $null
            AddLog ('    current=' + $Program + ' ' + $current)
        }
        $currentElapsed = 0.0
        if (-not [string]::IsNullOrWhiteSpace($current)) {
            $cp = Join-Path $attemptDir 'CURRENT_BLOCK.json'
            $blockStarted = $null
            try {
                $co = ReadJsonSafe $cp
                if ($null -ne $co) { $blockStarted = [DateTime]::Parse('' + $co.StartedAt).ToUniversalTime() }
            } catch {}
            if ($null -eq $blockStarted) {
                try { $blockStarted = (Get-Item -LiteralPath $cp).LastWriteTimeUtc }
                catch { $blockStarted = [DateTime]::UtcNow }
            }
            $lastCurrentStarted = $blockStarted
            $currentElapsed = ([DateTime]::UtcNow - $blockStarted).TotalSeconds
            $rm = Read-ResultsMap $attemptDir
            if (-not $rm.ContainsKey($current) -and $currentElapsed -ge $BlockTimeoutSeconds) {
                $timedOut = $true
                AddLog ('    WATCHDOG FIRE block=' + $Program + ' ' + $current + ' elapsed=' + [Math]::Round($currentElapsed,1) + 's stage=' + $stage)
                # Persist quarantine before process termination. Even if Windows/COM teardown misbehaves,
                # a restart of the controller will not hit the same poison block again for this queue.
                Add-RecoveryQuarantine $quarantinePath $script:Quarantine $queueGeneration $Program $current 'BLOCK_TIMEOUT' $stage
                Stop-WorkerProcessFast $proc $attemptDir 'BLOCK_TIMEOUT' $current $stage
                # Give the out-of-proc Siemens COM server a short chance to release the abandoned call
                # before a fresh worker reconnects. This does not block on any process teardown.
                Start-Sleep -Milliseconds 2000
                break
            }
            if ($rm.ContainsKey($current) -and ([DateTime]::UtcNow - $lastProgressAt).TotalSeconds -ge $ResultGraceSeconds) {
                # A structured result was persisted but the worker never advanced to the next block/completion.
                # Keep that result, terminate this worker, and let the controller continue unresolved items elsewhere.
                $timedOut = $true
                AddLog ('    WATCHDOG FIRE post-result current=' + $Program + ' ' + $current + ' grace=' + $ResultGraceSeconds + 's stage=' + $stage)
                Stop-WorkerProcessFast $proc $attemptDir 'POST_RESULT_STALL' $current $stage
                Start-Sleep -Milliseconds 300
                break
            }
        } else {
            $limit = $ProjectTimeoutSeconds
            if ([string]::IsNullOrWhiteSpace($stage) -or $stage -match '^COM_CREATE') { $limit = $StartupTimeoutSeconds }
            if (([DateTime]::UtcNow - $stageSince).TotalSeconds -ge $limit) {
                $timedOut = $true
                AddLog ('    WATCHDOG FIRE stage=' + $stage + ' elapsed=' + [Math]::Round(([DateTime]::UtcNow - $stageSince).TotalSeconds,1) + 's limit=' + $limit + 's')
                Stop-WorkerProcessFast $proc $attemptDir 'STAGE_TIMEOUT' '' $stage
                Start-Sleep -Milliseconds 300
                break
            }
        }

        if (([DateTime]::UtcNow - $lastHeartbeatAt).TotalSeconds -ge 15) {
            Write-ControllerHeartbeat $attemptDir $script:attemptNo $Program $stage $current $lastResultCount (@($Batch).Count) $currentElapsed
            AddLog ('    heartbeat worker=' + $script:attemptNo + ' stage=' + $stage + ' current=' + $current + ' elapsed=' + [Math]::Round($currentElapsed,1) + 's results=' + $lastResultCount + '/' + @($Batch).Count)
            $lastHeartbeatAt = [DateTime]::UtcNow
        }

        if (([DateTime]::UtcNow - $started).TotalMinutes -ge 25) {
            $timedOut = $true
            AddLog ('    WATCHDOG FIRE hard-worker-ceiling current=' + $current + ' stage=' + $stage)
            Stop-WorkerProcessFast $proc $attemptDir 'HARD_WORKER_CEILING' $current $stage
            Start-Sleep -Milliseconds 300
            break
        }
    }

    $resolvedTarget = ReadJsonSafe (Join-Path $attemptDir 'RESOLVED_COM_TARGET.json')
    if ($null -ne $resolvedTarget) {
        $rix=0;try{$rix=[int]$resolvedTarget.ProjectIndex}catch{}
        if($rix -gt 0){
            $script:ComTarget = New-ComTargetDescriptor $rix (''+$resolvedTarget.ProjectName) (''+$resolvedTarget.ProjectLogPath) $projectPath ('WORKER_' + (''+$resolvedTarget.ResolutionMode))
            Write-Step7JsonAtomic $script:ComTarget $comTargetPath 6
            AddLog ('    COM target refreshed: index=' + $rix + ' mode=' + $resolvedTarget.ResolutionMode)
        }
    }
    return [PSCustomObject]@{
        Dir=$attemptDir
        Finished=$finished
        TimedOut=$timedOut
        StartFailed=$false
        ShutdownKilled=$shutdownKilled
        Current=(Read-CurrentBlock $attemptDir)
        Stage=$lastStage
        Results=(Read-ResultsMap $attemptDir)
    }
}

function Get-GenericProbeCandidates {
    # The production Python preflight resolves both explicit and generic candidates with full identity.
    return @($script:RecoveryPlan.probe_candidates)
}

function Get-RecoveryFailureClassification($Item,$Result) {
    $lang = ('' + $Item.Language).Trim()
    $raw = ('' + $Result.Status).Trim().ToUpperInvariant()
    $message = ('' + $Result.Message).Trim()

    if ($raw -eq 'TRUNCATED') {
        return [PSCustomObject]@{
            Status='MANUAL_REQUIRED_TRUNCATED_SOURCE';Bytes=0;
            Message=('STEP7 generated an incomplete standalone source. Automatic retries are stopped for this unchanged project; manual export/review is required. ' + $message)
        }
    }
    if ($lang -match '(?i)^SCL$' -and $raw -in @('MISSING','EMPTY','GENERATE_ERROR')) {
        return [PSCustomObject]@{
            Status='MANUAL_REQUIRED_SCL_SOURCE_UNAVAILABLE';Bytes=0;
            Message=('SCL block could not be exported as a standalone source on this host. Install/use S7-SCL or export the source manually if needed. ' + $message)
        }
    }
    return [PSCustomObject]@{
        Status=('RECOVERY_' + $raw);Bytes=0;
        Message=('Individual GenerateSource: ' + $raw + '. ' + $message)
    }
}

function Write-TargetedRecoveryCheckpoint {
    $checkpoint=[PSCustomObject]@{SchemaVersion=1;RunId=$script:RunContext.RunId;SourceRunId=$SourceRunId;
        UpdatedAt=[DateTime]::UtcNow.ToString('o');QueueSha256=$script:RecoveryPlan.run_safety.queue_sha256;
        SelectedTargets=@($items);Succeeded=@($success.Keys);ClassifiedFailures=@($fail.Keys);FullPhase1Calls=0}
    Write-Step7RunJsonAtomic $checkpoint (Join-Path $runDir 'TARGETED_CHECKPOINT.json')
}

function Harvest-Attempt($Attempt,$Batch) {
    # Worker is the isolation boundary and validates the canonical file before emitting Status=OK.
    # The controller therefore consumes only structured RESULTS.json + a cheap existence/size check;
    # it must not re-parse every AWL again outside the watchdog-protected worker process.
    $unresolved = [System.Collections.Generic.List[object]]::new()
    foreach ($it in @($Batch)) {
        $key = Get-Step7ItemKey $it
        $canonical = '' + $it.File
        if ($Attempt.Results.ContainsKey('' + $it.Block)) {
            $rr = $Attempt.Results['' + $it.Block]
            $raw = ('' + $rr.Status).Trim().ToUpperInvariant()
            if ($raw -eq 'OK') {
                $bytes = 0
                try { if (Test-Path -LiteralPath $canonical) { $bytes = [int](Get-Item -LiteralPath $canonical).Length } } catch {}
                if ($bytes -gt 8) {
                    $success[$key] = [PSCustomObject]@{
                        Status='OK_RECOVERY_INDIVIDUAL'
                        Bytes=$bytes
                        Message='Recovered by isolated individual COM GenerateSource; worker validated and committed the canonical source.'
                    }
                    AddLog ('    OK ' + $it.Program + ' ' + $it.Block + ' bytes=' + $bytes)
                    continue
                }
                $fail[$key] = [PSCustomObject]@{
                    Status='RECOVERY_COMMIT_MISSING';Bytes=0;
                    Message='Worker reported OK, but the committed canonical source is missing or empty. Kept unresolved for review.'
                }
                AddLog ('    RECOVERY_COMMIT_MISSING ' + $it.Program + ' ' + $it.Block)
                continue
            }
            $classified = Get-RecoveryFailureClassification $it $rr
            $fail[$key] = $classified
            AddLog ('    ' + $classified.Status + ' ' + $it.Program + ' ' + $it.Block + ' raw=' + $rr.Status)
            continue
        }
        [void]$unresolved.Add($it)
    }
    Write-TargetedRecoveryCheckpoint
    return @($unresolved)
}

AddLog 'Factory Exporter v0.8.2.5 STEP7 STABLE'
AddLog ('Queued=' + $items.Count + ' Pending=' + $pending.Count + ' Startup=' + $StartupTimeoutSeconds + 's Project=' + $ProjectTimeoutSeconds + 's Block=' + $BlockTimeoutSeconds + 's Shutdown=' + $ShutdownTimeoutSeconds + 's ResultGrace=' + $ResultGraceSeconds + 's Batch=' + $BatchSize + ' ProbeOnly=' + [bool]$ProbeOnly)
AddLog ('COM target: index=' + $script:ComTarget.ProjectIndex + ' name=' + $script:ComTarget.ProjectName + ' logPath=' + $script:ComTarget.ProjectLogPath + ' source=' + $script:ComTarget.Source)
if ($quarantineSkipped.Count -gt 0) { AddLog ('Persistent quarantine: skipped=' + $quarantineSkipped.Count + ' block(s) for this unchanged recovery queue.') }

# Capability gate: production mode is project-agnostic and never hard-codes a machine/block.
# Try up to three safe ordinary candidates. Every probe writes to a fresh scratch AWL; an existing
# canonical cache can therefore never fake support for individual GenerateSource.
$probeCandidates = @(Get-GenericProbeCandidates)
$probeEvidence = [System.Collections.Generic.List[object]]::new()
$capability = if ($pending.Count -gt 0 -or $ProbeOnly) { 'PROBE_NO_CANDIDATE' } else { 'NOT_NEEDED' }

if ($pending.Count -gt 0 -or $ProbeOnly) {
    foreach ($probeItem in $probeCandidates) {
        AddLog ('Capability probe: ' + $probeItem.Program + ' ' + $probeItem.Block + ' rank=' + $probeItem.Rank)
        $probeScratch = Join-Path $runDir ('PROBE_' + (SafeName (''+$probeItem.Program)) + '_' + (SafeName (''+$probeItem.Block)) + '.awl')
        Remove-Item -LiteralPath $probeScratch -Force -ErrorAction SilentlyContinue
        $probeWorkItem = [PSCustomObject]@{
            Program=(''+$probeItem.Program);ProgramIndex=(''+$probeItem.ProgramIndex);ProgramInstanceId=(''+$probeItem.ProgramInstanceId);ProgramLogPath=(''+$probeItem.ProgramLogPath);ControllerId=(''+$probeItem.ControllerId);Block=(''+$probeItem.Block);Language=(''+$probeItem.Language);File=$probeScratch
        }
        $probeAttempt = Invoke-WorkerAttempt (Get-Step7ProgramIdentityKey $probeWorkItem) @($probeWorkItem) 'probe' (''+$probeItem.Block)
        $probeValidation = Get-Step7BlockSourceValidation $probeScratch (''+$probeItem.Block)
        $attemptCapability = 'PROBE_NO_STRUCTURED_RESULT'

        if ($probeValidation.Ok) {
            $attemptCapability = 'SUPPORTED_PROBE_OK'
            $capability = 'SUPPORTED_PROBE_OK'
            AddLog 'Capability probe: SUCCESS - fresh individual GenerateSource produced a validated source.'
        } elseif ($probeAttempt.TimedOut) {
            $attemptCapability = 'PROBE_TIMEOUT'
            $capability = 'PROBE_TIMEOUT'
            AddLog ('Capability probe: timeout stage=' + $probeAttempt.Stage + ' current=' + $probeAttempt.Current + '; trying another candidate if available.')
        } elseif ($probeAttempt.Results.ContainsKey(''+$probeItem.Block)) {
            $rr = $probeAttempt.Results[''+$probeItem.Block]
            $attemptCapability = 'PROBE_STRUCTURED_FAILURE_' + (''+$rr.Status)
            $capability = 'PROBE_STRUCTURED_FAILURE'
            AddLog ('Capability probe: structured failure=' + $rr.Status + '; trying another candidate if available.')
        } elseif ($probeAttempt.StartFailed) {
            $attemptCapability = 'PROBE_WORKER_START_FAILED'
            $capability = 'PROBE_WORKER_START_FAILED'
            AddLog 'Capability probe: worker failed to start.'
        } else {
            $attemptCapability = 'PROBE_NO_STRUCTURED_RESULT'
            $capability = 'PROBE_NO_STRUCTURED_RESULT'
            AddLog ('Capability probe: no structured result stage=' + $probeAttempt.Stage + '; trying another candidate if available.')
        }

        [void]$probeEvidence.Add([PSCustomObject]@{
            Program=(''+$probeItem.Program);ProgramIndex=(''+$probeItem.ProgramIndex);ProgramInstanceId=(''+$probeItem.ProgramInstanceId);ProgramLogPath=(''+$probeItem.ProgramLogPath);ControllerId=(''+$probeItem.ControllerId);Block=(''+$probeItem.Block);Language=(''+$probeItem.Language);
            Capability=$attemptCapability;Evidence=$probeAttempt.Dir;FreshProbeFile=$probeScratch;
            FreshProbeValid=$probeValidation.Ok;FreshProbeValidation=$probeValidation.Status
        })
        if ($capability -eq 'SUPPORTED_PROBE_OK') { break }
        if ($ProbeOnly) { break }
    }

    Write-Step7JsonAtomic ([PSCustomObject]@{
        Completed=$true;At=[DateTimeOffset]::UtcNow.ToString('o');Capability=$capability;
        RunId=$script:RunContext.RunId;RunStartedUtc=$script:RunContext.RunStartedUtc;SourceRunId=$SourceRunId;
        GenericProbe=(-not $ProbeControllerId -and -not $ProbeProgramInstanceId -and -not $ProbeProgram -and -not $ProbeBlock);
        Attempts=@($probeEvidence)
    }) $probeMarker 8
}

$capabilityAllowsMass = ($capability -in @('NOT_NEEDED','SUPPORTED_PROBE_OK'))

if ($ProbeOnly) {
    AddLog ('Probe-only finished: ' + $capability)
    if ($capability -eq 'SUPPORTED_PROBE_OK') { exit 0 }
    exit 23
}

if ($pending.Count -gt 0 -and -not $capabilityAllowsMass) {
    AddLog ('Mass recovery STOPPED: shared COM core capability gate failed: ' + $capability)
} elseif ($pending.Count -gt 0) {
    $remaining = @($pending | Where-Object {
        $k = Get-Step7ItemKey $_
        (-not $success.ContainsKey($k)) -and (-not $fail.ContainsKey($k))
    })

    foreach ($grp in @($remaining | Group-Object { Get-Step7ProgramIdentityKey $_ })) {
        $todo = [System.Collections.Generic.List[object]]::new()
        foreach ($x in @($grp.Group)) { [void]$todo.Add($x) }

        while ($todo.Count -gt 0) {
            $take = [Math]::Min($BatchSize,$todo.Count)
            $batch = @()
            for ($i=0; $i -lt $take; $i++) {
                $batch += $todo[0]
                $todo.RemoveAt(0)
            }
            $a = Invoke-WorkerAttempt $grp.Name $batch 'batch' ''
            $unresolved = Harvest-Attempt $a $batch

            if ($a.TimedOut) {
                $bad = '' + $a.Current
                if (-not [string]::IsNullOrWhiteSpace($bad)) {
                    $badKey = $grp.Name + '|' + $bad
                    if (-not $success.ContainsKey($badKey) -and -not $fail.ContainsKey($badKey)) {
                        $wd = ReadJsonSafe (Join-Path $a.Dir 'WATCHDOG_FIRE.json')
                        $wdReason = 'WORKER_WATCHDOG_TIMEOUT'
                        if ($null -ne $wd -and -not [string]::IsNullOrWhiteSpace(('' + $wd.Reason))) { $wdReason = '' + $wd.Reason }
                        if (-not $script:Quarantine.ContainsKey($badKey)) {
                            Add-RecoveryQuarantine $quarantinePath $script:Quarantine $queueGeneration $grp.Name $bad $wdReason $a.Stage
                        }
                        $fail[$badKey] = [PSCustomObject]@{
                            Status='RECOVERY_TIMEOUT_QUARANTINED'
                            Bytes=0
                            Message=('Worker watchdog fired while this block was current. GenerateSource limit=' + $BlockTimeoutSeconds + 's; post-result grace=' + $ResultGraceSeconds + 's. Block was persisted to STEP7_RECOVERY_QUARANTINE.json and will not be retried for this same recovery queue.')
                        }
                        AddLog ('    timeout quarantined at ' + $grp.Name + ' ' + $bad + ' reason=' + $wdReason + '; continuing with later blocks')
                    }
                    # The current block is quarantined; every later unresolved item is still virgin work.
                    # Requeue it regardless of how many earlier worker batches it happened to be carried in.
                    for ($ri=$unresolved.Count-1; $ri -ge 0; $ri--) {
                        $it = $unresolved[$ri]
                        if (('' + $it.Block) -ne $bad) { [void]$todo.Insert(0,$it) }
                    }
                } else {
                    # Startup/project/container timeout before any block became current. Retry this program once.
                    $pfKey = '' + $grp.Name
                    if (-not $programWorkerFailures.ContainsKey($pfKey)) { $programWorkerFailures[$pfKey] = 0 }
                    $programWorkerFailures[$pfKey] = [int]$programWorkerFailures[$pfKey] + 1
                    if ([int]$programWorkerFailures[$pfKey] -le 1) {
                        for ($ri=$unresolved.Count-1; $ri -ge 0; $ri--) { [void]$todo.Insert(0,$unresolved[$ri]) }
                    } else {
                        foreach ($it in $unresolved) {
                            $k = Get-Step7ItemKey $it
                            if (-not $fail.ContainsKey($k)) { $fail[$k] = [PSCustomObject]@{Status='RECOVERY_WORKER_STAGE_TIMEOUT';Bytes=0;Message=('Worker timed out before a block became current; last stage=' + $a.Stage)} }
                        }
                    }
                }
            } elseif ($a.StartFailed) {
                foreach ($it in $unresolved) {
                    $k = Get-Step7ItemKey $it
                    $fail[$k] = [PSCustomObject]@{Status='RECOVERY_WORKER_START_FAILED';Bytes=0;Message='Could not start isolated recovery worker.'}
                }
            } else {
                # A cleanly completed worker must emit one structured result per requested entry.
                # Do not loop forever on an impossible silent omission.
                foreach ($it in $unresolved) {
                    $k = Get-Step7ItemKey $it
                    if (-not $fail.ContainsKey($k)) {
                        $fail[$k] = [PSCustomObject]@{Status='RECOVERY_NOT_COMPLETED';Bytes=0;Message='Worker completed without a structured result for this block.'}
                    }
                }
            }
        }
    }
}

foreach ($it in $items) {
    $key = Get-Step7ItemKey $it
    if (-not $byKey.ContainsKey($key)) { continue }
    $r = $byKey[$key]
    if ($success.ContainsKey($key)) {
        $x = $success[$key]
        Update-StatusRow $r $x.Status $x.Bytes $x.Message
    } elseif ($fail.ContainsKey($key)) {
        $x = $fail[$key]
        Update-StatusRow $r $x.Status 0 $x.Message
    } elseif (Test-Step7StandaloneSourceFile ('' + $it.File) ('' + $it.Block)) {
        Update-StatusRow $r 'OK_RECOVERY_CACHE' ([int](Get-Item -LiteralPath ('' + $it.File)).Length) 'Validated complete source exists after phase 2.'
    } elseif (-not $capabilityAllowsMass) {
        Update-StatusRow $r 'RECOVERY_NOT_ATTEMPTED_PROBE_FAILED' 0 ('Capability gate failed: ' + $capability)
    } else {
        Update-StatusRow $r 'RECOVERY_NOT_COMPLETED' 0 'Phase 2 ended without a validated complete source.'
    }
}

$statusRows | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
    Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $statusPath

$manualCsv = Join-Path $OutDir 'STEP7_MANUAL_REQUIRED.csv'
$protectedCsv = Join-Path $OutDir 'STEP7_PROTECTED.csv'
$exceptionsCsv = Join-Path $OutDir 'STEP7_EXCEPTIONS.csv'
$manualRows = @($statusRows | Where-Object { ('' + $_.Status) -match '^MANUAL_REQUIRED' })
$protectedRows = @($statusRows | Where-Object { ('' + $_.Status) -eq 'PROTECTED' })
$exceptionRows = @($statusRows | Where-Object { ('' + $_.Status) -notmatch '^OK_' })
if ($manualRows.Count -gt 0) {
    $manualRows | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
        Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $manualCsv
} else { Remove-Item -LiteralPath $manualCsv -Force -ErrorAction SilentlyContinue }
if ($protectedRows.Count -gt 0) {
    $protectedRows | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
        Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $protectedCsv
} else { Remove-Item -LiteralPath $protectedCsv -Force -ErrorAction SilentlyContinue }
if ($exceptionRows.Count -gt 0) {
    $exceptionRows | Select-Object Project,Program,ProgramIndex,ProgramInstanceId,ProgramLogPath,ControllerId,ControllerDisplay,Block,Language,Status,Bytes,KnowHowProtection,File,Message |
        Export-Csv -NoTypeInformation -Encoding Unicode -LiteralPath $exceptionsCsv
} else { Remove-Item -LiteralPath $exceptionsCsv -Force -ErrorAction SilentlyContinue }

$expected = $statusRows.Count
$ok = 0
$manualRequired = 0
$protected = 0
$unresolved = 0
foreach ($r in $statusRows) {
    $st = '' + $r.Status
    if ($st -match '^OK_') {
        $bytes = 0
        try { if (Test-Path -LiteralPath (''+$r.File)) { $bytes = [int](Get-Item -LiteralPath (''+$r.File)).Length } } catch {}
        if ($bytes -gt 8) { $ok++; continue }
    }
    if ($st -match '^MANUAL_REQUIRED') { $manualRequired++; continue }
    if ($st -eq 'PROTECTED') { $protected++; continue }
    $unresolved++
}
$classified = $ok + $manualRequired + $protected
$automaticCoverage = 0
$classifiedCoverage = 0
if ($expected -gt 0) {
    $automaticCoverage = [Math]::Round(100.0 * $ok / $expected,2)
    $classifiedCoverage = [Math]::Round(100.0 * $classified / $expected,2)
}
$programs = @($statusRows | Group-Object { Get-Step7ProgramIdentityKey $_ }).Count
$recovered = $success.Count
$finalStatus = 'DONE_STEP7'
$exitCode = 0
if ($expected -le 0) { $finalStatus='FAILED_STEP7_NO_BLOCKS'; $exitCode=20 }
elseif ($unresolved -gt 0) { $finalStatus='PARTIAL_STEP7'; $exitCode=22 }
elseif (($manualRequired + $protected) -gt 0) { $finalStatus='DONE_STEP7_CLASSIFIED'; $exitCode=0 }
elseif ($ok -eq 0) { $finalStatus='FAILED_STEP7_NO_EXPORT'; $exitCode=21 }

@(
    'Factory Exporter v0.8.2.5 STEP7 STABLE',
    ('RunId=' + $script:RunContext.RunId),('SourceRunId=' + $SourceRunId),
    ('Project=' + $projectName),('ProjectPath=' + $projectPath),
    ('ExpectedUserBlocks=' + $expected),('BlocksOk=' + $ok),('BlocksRecoveredPhase2=' + $recovered),
    ('BlocksManualRequired=' + $manualRequired),('BlocksProtected=' + $protected),('BlocksUnresolved=' + $unresolved),
    ('BlocksFailed=' + $unresolved),('ClassifiedBlocks=' + $classified),
    ('CoveragePercent=' + $automaticCoverage),('AutomaticCoveragePercent=' + $automaticCoverage),('ClassifiedCoveragePercent=' + $classifiedCoverage),
    ('RecoveryCapability=' + $capability),('QuarantinedBlocks=' + $script:Quarantine.Count),
    ('RecoveryEvidence=' + $runDir),('Output=' + $OutDir),'',
    'Strategy: shared Step7ComCommon.ps1 owns project/program/Blocks navigation and validation. Phase 1 performs cache/bulk harvest and exits before phase 2. Phase 2 uses isolated workers, commits every validated source immediately, and classifies deterministic protected/manual exceptions instead of retrying them forever.'
) | Out-File -LiteralPath $summaryPath -Encoding Unicode

$classSummaryPath = Join-Path $OutDir 'STEP7_CLASSIFICATION_SUMMARY.json'
Write-Step7JsonAtomic ([PSCustomObject]@{
    SchemaVersion=1;ExporterVersion='0.8.2.5';GeneratedAt=(Get-Date).ToString('o');Project=$projectName;
    Expected=$expected;AutomaticSource=$ok;ManualRequired=$manualRequired;Protected=$protected;Unresolved=$unresolved;
    Classified=$classified;AutomaticCoveragePercent=$automaticCoverage;ClassifiedCoveragePercent=$classifiedCoverage;
    Status=$finalStatus;RecoveryCapability=$capability
}) $classSummaryPath 5

if ([string]::IsNullOrWhiteSpace($BuilderScript)) { $BuilderScript = Join-Path $PSScriptRoot 'BuildDerivedIndexes.ps1' }
if (Test-Path -LiteralPath $BuilderScript) {
    try { & $BuilderScript -ExportRoot (Join-Path $OutDir 'source') -OutDir $OutDir }
    catch { AddLog ('Derived builder failed: ' + $_.Exception.Message) }
}

# Recheck the committed source generation before publishing this attempt's completion.
$finalPreflight = Invoke-Step7SafetyJson $preflight $preflightArgs
if (-not $finalPreflight.allowed) { throw ('FATAL_RECOVERY_INPUTS_CHANGED: ' + $finalPreflight.run_safety.reason) }

Write-Step7JsonAtomic ([PSCustomObject]@{
    SchemaVersion=4;Completed=$true;CompletedAt=[DateTimeOffset]::UtcNow.ToString('o');Status=$finalStatus;ExitCode=$exitCode;
    RunId=$script:RunContext.RunId;RunStartedUtc=$script:RunContext.RunStartedUtc;SourceRunId=$SourceRunId;
    Capability=$capability;Queued=$items.Count;Recovered=$recovered;BlocksOk=$ok;BlocksManualRequired=$manualRequired;
    BlocksProtected=$protected;BlocksUnresolved=$unresolved;BlocksFailed=$unresolved;ClassifiedBlocks=$classified;
    QuarantinedBlocks=$script:Quarantine.Count;CoveragePercent=$automaticCoverage;AutomaticCoveragePercent=$automaticCoverage;
    ClassifiedCoveragePercent=$classifiedCoverage;Evidence=$runDir
}) $recoveryMarker 6
Write-FinalMarker $finalMarker $exitCode $finalStatus $expected $ok $unresolved $automaticCoverage $programs $true $recovered $capability $manualRequired $protected $unresolved $classified $classifiedCoverage
AddLog ('Phase 2 complete: ' + $finalStatus + ' source=' + $ok + '/' + $expected + ' automatic=' + $automaticCoverage + '% classified=' + $classifiedCoverage + '% manual=' + $manualRequired + ' protected=' + $protected + ' unresolved=' + $unresolved + ' recovered=' + $recovered)
exit $exitCode
