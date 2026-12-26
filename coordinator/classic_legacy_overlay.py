"""Narrow runtime adaptations of the installed two-phase supervisor.

No Siemens API is called here and the installed engine is never modified. The
manifest selects one original project; fixture worker substitution exists only
in tests that edit their own generated scripts.
"""
import hashlib
import json
from pathlib import Path
from .files import within

PACKAGE=Path(__file__).resolve().parents[1]
ENGINE=PACKAGE/'dependencies/KT3'
SUPPORT=PACKAGE/'native/classic'
PINS=SUPPORT/'LEGACY_ENGINE_PINS.json'


def _digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_engine():
    """Read the engine inventory and current hashes without freezing source bytes.

    Resource presence remains required. These hashes are provenance only; source
    edits and newline conversions are not an environment failure.
    """
    pins=json.loads(PINS.read_text(encoding='utf-8-sig'))
    if pins.get('schema')!='factory-classic-legacy-engine-v1':raise ValueError('LEGACY_ENGINE_PINS_SCHEMA')
    return {name:_digest(within(ENGINE,name)) for name in pins['files']}


def _quote(value):return "'"+str(value).replace("'","''")+"'"


def _replace(source,old,new,count=1):
    if source.count(old)!=count:raise ValueError('LEGACY_OVERLAY_ANCHOR_CHANGED:'+old[:100])
    return source.replace(old,new,count)


def _span(source,start,end,replacement):
    if source.count(start)!=1 or source.count(end)!=1:raise ValueError('LEGACY_OVERLAY_SPAN_CHANGED')
    first=source.index(start);last=source.index(end,first)
    return source[:first]+replacement+source[last:]


def _preamble():
    """Load current helpers; generated jobs do not enforce historical code pins.

    Compatibility is checked while generating overlays. Source identity, output
    boundaries and cleanup checks in LegacyCommon remain active after dot-source.
    """
    common=SUPPORT/'LegacyCommon.ps1'
    return '\n'.join((
        '$legacyCommon='+_quote(common),
        '. $legacyCommon',''))


def _imports(source):
    # Retain installed library files at their original locations; PSScriptRoot of
    # an overlay is a job directory, never an alternative engineering root.
    source=source.replace('$PSScriptRoot',_quote(ENGINE/'scripts'))
    return source


def _phase1():
    source=_imports((ENGINE/'scripts/ExportStep7Fast.ps1').read_text(encoding='utf-8-sig'))
    source=_replace(source,"    [string]$RunStartedUtc = ''","    [string]$RunStartedUtc = '',\n    [Parameter(Mandatory=$true)][string]$ExpectedLogPath")
    anchor=". (Join-Path "+_quote(ENGINE/'scripts')+" 'Step7RunSafety.ps1')"
    source=_replace(source,anchor,anchor+'\n'+_preamble())
    source=_replace(source,'$ProjectPath = FullPath $ProjectPath','$ProjectPath = FullPath $ProjectPath\nInitialize-LegacyTarget $ProjectPath $ExpectedLogPath')
    source=_replace(source,'Get-Step7HierarchyInventory -Project $project','Get-Step7HierarchyInventory -Project $project -IdentityVersion 4')
    source=_replace(source,'Get-Step7ProgramIdentity -Program $program -ProgramIndex $pi -ProgramName $progName','Get-Step7ProgramIdentity -Program $program -ProgramIndex $pi -ProgramName $progName -IdentityVersion 4')
    source=_replace(source,'for ($pi=1; $pi -le $programs.Count; $pi++) {\n    try { $program = $programs.Item($pi) } catch {',
                    'for ($pi=1; $pi -le $programs.Count; $pi++) {\n    if (-not $identityByIndex.ContainsKey($pi)) {\n        AddLog ("  Program[" + $pi + "]: skipped colliding/pathless non-S7 object (NO_NUMERIC_BLOCK_CONTAINER)")\n        continue\n    }\n    try { $program = $programs.Item($pi) } catch {')
    source=_replace(source,"$sourceLayoutMode = 'CONTROLLER_AWARE_V3'","$sourceLayoutMode = 'CONTROLLER_AWARE_V4'")
    command='Export-Csv -NoTypeInformation -Encoding Unicode'
    for csv_path in ('$metaFile','$statusFile'):
        source=_replace(source,f'{command} -Path {csv_path}',f'{command} -LiteralPath {csv_path}')
    for cmd,paths in {
        'Test-Path':{'SymbolFile':1,'BulkFile':1,'symTmp':1,'symFile':2,'bulkTmp':1,'bulkFile':2,
                     'singleFile':1,'BuilderScript':1},
        'Get-Item':{'symTmp':1,'symFile':1,'bulkTmp':1,'bulkFile':2,'singleFile':3},
    }.items():
        for name,count in paths.items():
            source=_replace(source,f'{cmd} ${name}',f'{cmd} -LiteralPath ${name}',count)
    source=_replace(source,'Out-File -Encoding Unicode -FilePath $out','Out-File -Encoding Unicode -LiteralPath $out')
    # Siemens STEP 7 COM IS7SymbolTable.Export determines format from file extension
    # (.asc/.sdf/.seq/.dif) and rejects '.new' (or deep MAX_PATH paths) with E_FAIL.
    # Export through a short temp .asc file and move atomically to $symTmp.
    source=_replace(source,'            $sym.Export($symTmp)',r'''            $symScratch = Join-Path ([IO.Path]::GetTempPath()) ('s7sym_' + [Guid]::NewGuid().ToString('N').Substring(0,12) + '.asc')
            Remove-Item -LiteralPath $symScratch -Force -ErrorAction SilentlyContinue
            try {
                $sym.Export($symScratch)
                if ((Test-Path -LiteralPath $symScratch) -and ((Get-Item -LiteralPath $symScratch).Length -gt 0)) {
                    Move-Item -LiteralPath $symScratch -Destination $symTmp -Force
                }
            } finally {
                Remove-Item -LiteralPath $symScratch -Force -ErrorAction SilentlyContinue
            }''')
    # Export aggregate AWL through a short temp .awl file as well so deep output paths
    # never trip 32-bit STEP 7 COM path length limits.
    source=_replace(source,'        $blocks.GenerateSource($bulkTmp, 0)',r'''        $bulkScratch = Join-Path ([IO.Path]::GetTempPath()) ('s7blk_' + [Guid]::NewGuid().ToString('N').Substring(0,12) + '.awl')
        Remove-Item -LiteralPath $bulkScratch -Force -ErrorAction SilentlyContinue
        try {
            $blocks.GenerateSource($bulkScratch, 0)
            if ((Test-Path -LiteralPath $bulkScratch) -and ((Get-Item -LiteralPath $bulkScratch).Length -gt 0)) {
                Move-Item -LiteralPath $bulkScratch -Destination $bulkTmp -Force
            }
        } finally {
            Remove-Item -LiteralPath $bulkScratch -Force -ErrorAction SilentlyContinue
        }''')
    # Collect COM-reported block symbolic names as a fallback map for SplitAggregate
    # in case SymbolTable.Export is unavailable or omits a block symbol.
    source=_replace(source,'function SplitAggregate([string]$BulkFile,[string]$BlockDir,[string]$SymbolFile) {\n    $result = @{}\n    if (-not (Test-Path -LiteralPath $BulkFile)) { return $result }\n    $symMap = LoadSymbolBlockMap $SymbolFile',
                    r'''function SplitAggregate([string]$BulkFile,[string]$BlockDir,[string]$SymbolFile,$ExtraSymbolMap=$null) {
    $result = @{}
    if (-not (Test-Path -LiteralPath $BulkFile)) { return $result }
    $symMap = LoadSymbolBlockMap $SymbolFile
    if ($null -ne $ExtraSymbolMap) {
        foreach ($ek in @($ExtraSymbolMap.Keys)) {
            if (-not $symMap.ContainsKey($ek)) { $symMap[$ek] = $ExtraSymbolMap[$ek] }
        }
    }''')
    source=_replace(source,'    foreach ($bn in $programExpected) {\n        $b = $blockObjects[$bn]\n        $expectedBlocks++',
                    r'''    $comSymMap = @{}
    foreach ($bn in $programExpected) {
        $b = $blockObjects[$bn]
        $expectedBlocks++
        foreach ($symProp in @('SymbolName','SymbolicName','Symbol')) {
            $bSym = ('' + (TryGet $b $symProp '')).Trim()
            if (-not [string]::IsNullOrWhiteSpace($bSym) -and -not $comSymMap.ContainsKey($bSym)) {
                $comSymMap[$bSym] = $bn
                break
            }
        }''')
    source=_replace(source,'                $split = SplitAggregate $bulkFile $blockDir $symFile',
                    '                $split = SplitAggregate $bulkFile $blockDir $symFile $comSymMap')
    source=_replace(source,'# Phase boundary: do NOT start recovery workers from this process.',r'''# Phase 2 requires a unique controller. Keep unassigned blocks in the
# inventory as unresolved and submit the remaining controller-scoped targets.
foreach ($entry in $status) {
    if ($entry.Status -eq 'RECOVERY_QUEUED' -and -not $entry.ControllerId) {
        $entry.Status = 'RECOVERY_IDENTITY_UNRESOLVED'
        $entry.Message = 'Controller identity unavailable for individual recovery.'
    }
}
$fallbackQueue = @($fallbackQueue | Where-Object { $_.ControllerId })
# Phase boundary: do NOT start recovery workers from this process.''')
    source=_replace(source,"(''+$_.Status) -eq 'RECOVERY_QUEUED'",
                    "$_.Status -in @('RECOVERY_QUEUED','RECOVERY_IDENTITY_UNRESOLVED')")
    source=_replace(source,'        $e1252 = [Text.Encoding]::GetEncoding(1252)',r'''        try {
            $txt = [Text.UTF8Encoding]::new($false,$true).GetString($bytes)
            return [PSCustomObject]@{Text=$txt;Encoding="UTF-8";Lines=($txt -split "`r?`n")}
        } catch {
            if ($_.Exception.GetBaseException() -isnot [Text.DecoderFallbackException]) { throw }
        }
        $e1252 = [Text.Encoding]::GetEncoding(1252)''')
    return source


def _worker():
    source=_imports((ENGINE/'scripts/ExportStep7BatchWorker.ps1').read_text(encoding='utf-8-sig'))
    anchor=". (Join-Path "+_quote(ENGINE/'scripts')+" 'Step7ComCommon.ps1')"
    source=_replace(source,anchor,anchor+'\n'+_preamble())
    source=_replace(source,'if (-not [string]::IsNullOrWhiteSpace($parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }',
                    'if (-not [string]::IsNullOrWhiteSpace($parent)) { Ensure-LegacyDirectory $parent }')
    source=_replace(source,'New-Item -ItemType Directory -Force -Path $TempDir | Out-Null',
                    'Ensure-LegacyDirectory $TempDir')
    source=_replace(source,'Get-Content -LiteralPath $InputJson -Raw | ConvertFrom-Json','Read-LegacySharedJson $InputJson')
    source=_replace(source,'$entries = @()',"Initialize-LegacyTarget (''+$cfg.ProjectPath) (''+$cfg.ProjectLogPath)\n$entries = @()")
    return source


def _recovery(worker):
    source=_imports((ENGINE/'scripts/ExportStep7RecoveryController.ps1').read_text(encoding='utf-8-sig'))
    source=_replace(source,'    [int]$ProjectIndexHint = 0','    [int]$ProjectIndexHint = 0,\n    [Parameter(Mandatory=$true)][string]$ExpectedLogPath')
    anchor=". (Join-Path "+_quote(ENGINE/'scripts')+" 'Step7RunSafety.ps1')"
    source=_replace(source,anchor,anchor+'\n'+_preamble())
    source=_replace(source, "try { return (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json) }",
                    "try { return (Read-LegacySharedJson $path) }")
    source=_replace(source,"$projectName = '' + $queue.ProjectName","$projectName = '' + $queue.ProjectName\nInitialize-LegacyTarget $projectPath $ExpectedLogPath")
    source=_replace(source,"$worker = Join-Path "+_quote(ENGINE/'scripts')+" 'ExportStep7BatchWorker.ps1'",'$worker = '+_quote(worker))
    source=_replace(source,"ProjectLogPath = '' + $script:ComTarget.ProjectLogPath","ProjectLogPath = $ExpectedLogPath")
    # The Python gate proves the committed status inventory, including
    # unassigned programs. Keep those rows in statusRows, but never put
    # them in the map from which a CPU-scoped recovery target is updated.
    source=_replace(source,'$byKey[(Get-Step7ItemKey $r)] = $r',
                    'if ($r.ControllerId) { $byKey[(Get-Step7ItemKey $r)] = $r }')
    source=_replace(source,'Where-Object { (Get-Step7ProgramIdentityKey $_) -eq $pk }',
                    'Where-Object { $_.ControllerId -and (Get-Step7ProgramIdentityKey $_) -eq $pk }')
    source=_replace(source,'$statusRows | Group-Object { Get-Step7ProgramIdentityKey $_ }',
                    '$statusRows | Group-Object -Property ControllerId,ProgramInstanceId')
    # Keep recovery_phase2 attempt paths well under Windows MAX_PATH (260) for
    # both PowerShell 5.1 (.NET 4.x) and 32-bit STEP 7 COM GenerateSource calls.
    # Full program identity remains persisted in INPUT.json inside each attempt.
    source=_replace(source,'New-Item -ItemType Directory -Force -Path $phaseRoot | Out-Null',
                    'Ensure-LegacyDirectory $phaseRoot')
    source=_replace(source,'New-Item -ItemType Directory -Force -Path $runDir | Out-Null',
                    'Ensure-LegacyDirectory $runDir')
    source=_replace(
        source,
        "$attemptDir = Join-Path $runDir (('{0:D4}_' -f $script:attemptNo) + (SafeName $Program) + '_' + $Label + '_n' + @($Batch).Count)\n    New-Item -ItemType Directory -Force -Path $attemptDir | Out-Null",
        "$attemptDir = Join-Path $runDir (('{0:D4}_' -f $script:attemptNo) + $Label + '_n' + @($Batch).Count)\n    Ensure-LegacyDirectory $attemptDir",
    )
    source=_replace(
        source,
        "$probeScratch = Join-Path $runDir ('PROBE_' + (SafeName (''+$probeItem.Program)) + '_' + (SafeName (''+$probeItem.Block)) + '.awl')",
        "$probeScratch = Join-Path $runDir ('PROBE_' + ($probeEvidence.Count + 1) + '_' + (SafeName (''+$probeItem.Block)) + '.awl')",
    )
    return source


def _supervisor(phase1,recovery):
    source=_imports((ENGINE/'scripts/NightlyRoot.ps1').read_text(encoding='utf-8-sig'))
    source=_replace(source,"return 'STEP7_FAST_R13_STABLE_CLASSIFIED'","return 'STEP7_FAST_R14_CLASSIFIED'")
    source=_replace(source,'    [string]$OutputRoot = ""','    [string]$OutputRoot = "",\n    [Parameter(Mandatory=$true)][string]$GuiManifest')
    source=_replace(source,'$ErrorActionPreference = "Stop"','$ErrorActionPreference = "Stop"\n'+_preamble())
    source=_replace(source,'$ExporterHome = FullPath $ExporterHome',r'''try {
if ((Normalize-LegacyPath $ExporterHome) -cne (Normalize-LegacyPath ENGINE_PATH)) { throw 'LEGACY_EXPORTER_HOME_CHANGED' }
if ($Force -or $AssetFilter -or $ScanOnly) { throw 'LEGACY_UNSUPPORTED_SUPERVISOR_MODE' }
$script:LegacyManifest=Read-LegacyManifest $GuiManifest $Root $OutputRoot
if ($script:LegacyManifest.export_mode -ceq 'full') { $Force=$true }
Assert-LegacyNotStopped
$validatedState=Read-LegacyState $script:LegacyManifest.state_file $script:LegacyManifest.project
$ExporterHome = FullPath $ExporterHome'''.replace('ENGINE_PATH',_quote(ENGINE)))
    source=_replace(source,'try { return (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json) }',
                    'try { return (Read-LegacySharedJson $path) }')
    source=_replace(source,'$oldLock = Get-Content -LiteralPath $lockFile -Raw | ConvertFrom-Json',
                    '$oldLock = Read-LegacySharedJson $lockFile')
    source=_replace(source,'$Root = Resolve-FactoryRoot $Root $ExporterHome','$Root = FullPath $Root')
    source=_replace(source,'$config = LoadConfig (Join-Path $ExporterHome "config\\exporter.config.json")',"$config = [PSCustomObject]@{enable_step7_diagnostic=$false;build_machine_packs_after_run=$false}")
    source=_replace(source,'$stateFile = Join-Path $outBase "state.csv"','$stateFile = $script:LegacyManifest.state_file')
    source=_replace(source,'$runDir = Join-Path $runsDir $stamp',"$runDir = Join-Path $runsDir ($stamp+'_'+[Guid]::NewGuid().ToString('N').Substring(0,8))\n$script:LegacySupervisorRunDir=$runDir")
    source=_span(source,"$opennessMarker = Join-Path",'if ($ScanOnly) {',r'''$projects = @($script:LegacyManifest.project)
$projectsFile = Join-Path $discDir 'PROJECTS.csv'
Write-CsvAtomic $projects $projectsFile

''')
    source=_span(source,'$stateMap = @{}','$results = [System.Collections.Generic.List[object]]::new()', '$stateMap = $validatedState\n\n')
    source=_replace(source,'$step7Script = Join-Path $ExporterHome "scripts\\ExportStep7Fast.ps1"','$step7Script = '+_quote(phase1))
    source=_replace(source,'$step7RecoveryScript = Join-Path $ExporterHome "scripts\\ExportStep7RecoveryController.ps1"','$step7RecoveryScript = '+_quote(recovery))
    source=_span(source,'# Build the STEP7 COM-visible project list once per run.','# Process newer TIA HMI versions first.',r'''# The selected GUI snapshot is the only preflight catalog. Children revalidate
# exact unique live LogPath; no traversal, diagnostics, TIA or HMI selection.
$script:Step7InventoryRows=@([PSCustomObject]@{Name=$script:LegacyManifest.project.ProjectName;LogPath=$script:LegacyManifest.expected_log_path})
$script:Step7InventoryReady=$true

''')
    source=_replace(source,"    $elapsed = (Get-Date) - $Started","    Write-LegacyProgress -Phase $Phase -Status $Phase -Output $OutDir -Message $Extra\n    $elapsed = (Get-Date) - $Started")
    source=_replace(source,'    $index++','    Assert-LegacyNotStopped\n    $index++')
    source=_replace(source,'        if (Test-Path -LiteralPath $outDir) { Remove-Item -LiteralPath $outDir -Recurse -Force -ErrorAction SilentlyContinue }\n        New-Item -ItemType Directory -Force -Path $outDir | Out-Null',
                    '        $outDir = New-LegacyAttemptOutput $outDir')
    source=_replace(source,'            $null = Get-Step7SafetyPython', '            Assert-LegacyNotStopped\n            $null = Get-Step7SafetyPython')
    source=_replace(source,'            $step7AttemptRunId = $runContext.RunId','            $step7AttemptRunId = $runContext.RunId\n            if ($reuseExistingStep7) { Preserve-LegacyOutputHistory $outDir $runContext.RunId $row.ProjectPath }')
    source=_replace(source,'if (-not $Force -and $previous -ne $null -and $sameIdentity) {',
                    "if (-not $Force -and $script:LegacyManifest.export_mode -cne 'incremental' -and $previous -ne $null -and $sameIdentity) {")
    source=_replace(source,"if ($row.ProjectType -eq 'STEP7_CLASSIC' -and $previous -ne $null -and -not [string]::IsNullOrWhiteSpace",
                    "if (-not $Force -and $row.ProjectType -eq 'STEP7_CLASSIC' -and $previous -ne $null -and -not [string]::IsNullOrWhiteSpace")
    source=_replace(source,'-StartupTimeoutSeconds 240 -ProjectTimeoutSeconds 180',
                    '-StartupTimeoutSeconds 360 -ProjectTimeoutSeconds 360')
    source=_replace(source,"                    $recProc = Start-Process", "                    if ($script:LegacyManifest.export_mode) { $recArgs = $recArgs.Replace('-BatchSize 20', '-BatchSize 2147483647') }\n                    $recProc = Start-Process")
    source=_replace(source,'$recWait = Get-WaitPlan $Step7TimeoutMinutes',
                    "$recMinutes = if ($script:LegacyManifest.export_mode) { 120 } else { $Step7TimeoutMinutes }\n                    $recWait = Get-WaitPlan $recMinutes")
    source=_replace(source,"            if ($reuseExistingStep7) { $argLine += ' -ReuseExisting' }", "            $argLine += ' -ExpectedLogPath \"' + $script:LegacyManifest.expected_log_path + '\"'\n            if ($reuseExistingStep7) { $argLine += ' -ReuseExisting' }")
    source=_replace(source,'$proc = Start-Process -FilePath $ps32 -ArgumentList $argLine -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr',"Assert-LegacyNotStopped\n            $script:LegacyCurrentPhase='PHASE1'\n            Write-LegacyProgress -Phase 'PHASE1' -Status 'STARTING' -Output $outDir\n            $script:LegacyNativeAttempted=$true\n            $proc = Start-Process -FilePath $ps32 -ArgumentList $argLine -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr")
    source=_replace(source,"                    $recProc = Start-Process", "                    Assert-LegacyNotStopped\n                    $script:LegacyCurrentPhase='PHASE2'\n                    Write-LegacyProgress -Phase 'PHASE2' -Status 'STARTING' -Output $outDir\n                    $recArgs += ' -ExpectedLogPath \"' + $script:LegacyManifest.expected_log_path + '\"'\n                    $recProc = Start-Process")
    # Both wait loops (general and STEP7) honor stop; the latter retains fresh
    # marker handling and kills only the process object this supervisor started.
    source=source.replace('    while ((Get-Date) -lt $deadline) {',"    while ((Get-Date) -lt $deadline) {\n        if (Test-Path -LiteralPath $script:LegacyManifest.stop_file) { Stop-ProcessTree $Proc; Assert-LegacyNotStopped }")
    source=_span(source,'# Lightweight post-run maintenance: readable catalog + compact recovery handoff.','Write-Host ""\nWrite-Host "==============================================================="\nWrite-Host "NIGHTLY COMPLETE"','')
    if not source.endswith('exit 0\n'):raise ValueError('LEGACY_OVERLAY_END_CHANGED')
    source=source[:-len('exit 0\n')]+r'''$finalResult=@($results)[0]
Write-LegacyProgress -Phase 'COMPLETE' -Completed $true -Result $finalResult
} catch {
    try {
        $errPath = Join-Path (Split-Path $GuiManifest -Parent) 'SUPERVISOR_ERROR.txt'
        [IO.File]::WriteAllText($errPath, ('' + $_.Exception.Message + "`r`n" + $_.ScriptStackTrace), [Text.UTF8Encoding]::new($false))
    } catch {}
    if ($null -ne $script:LegacyManifest) { Write-LegacyProgress -Phase 'FAILED' -Status 'FAILED_STEP7' -Completed $true -Output (''+$outDir) -Message $_.Exception.Message }
    throw
} finally {
    if ($lockFile -and (Test-Path -LiteralPath $lockFile)) {
        try { $ownLock=Read-LegacySharedJson $lockFile; if ($ownLock.PID -eq $PID) { Remove-Item -LiteralPath $lockFile -Force } } catch {}
    }
}
exit 0
'''
    return source


def write_runtime_scripts(job_dir: Path) -> dict:
    """Write only small audited runtime overlays into a caller-owned job folder."""
    verify_engine()
    job=Path(job_dir).absolute()
    if not job.is_dir() or job.is_symlink():raise ValueError('LEGACY_OWNED_JOB_REQUIRED')
    paths={name:job/file for name,file in dict(supervisor='LegacySupervisor.ps1',phase1='LegacyPhase1.ps1',recovery='LegacyRecovery.ps1',worker='LegacyBatchWorker.ps1').items()}
    documents=dict(worker=_worker(),phase1=_phase1(),recovery=_recovery(paths['worker']),supervisor=_supervisor(paths['phase1'],paths['recovery']))
    for name,document in documents.items():paths[name].write_text(document,encoding='utf-8-sig')
    return {**paths,'pins_sha256':_digest(PINS)}
