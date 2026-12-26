param([string]$ExporterHome='')
$ErrorActionPreference='Stop'
if (-not $ExporterHome) { $ExporterHome = Split-Path -Parent $PSScriptRoot }
. (Join-Path $ExporterHome 'scripts\Step7RunSafety.ps1')
$script:RunSafetyAssertions = 0
function Assert-RunSafety([bool]$Condition,[string]$Message) {
    if (-not $Condition) { throw ('RUN SAFETY SELF-TEST FAILED: ' + $Message) }
    $script:RunSafetyAssertions++
}
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('rs_' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $fixture = Invoke-Step7SafetyJson (Join-Path $ExporterHome 'tests\run_safety_fixtures.py') @('--out-dir',$tmp)
    $out = '' + $fixture.out_dir
    $gate = Join-Path $ExporterHome 'tools\python\Step7RunSafety.py'
    $preflight = Join-Path $ExporterHome 'tools\python\RecoveryPreflight.py'
    $common = @('completion','--out-dir',$out,'--run-id',$fixture.run_id,'--run-started-utc',$fixture.run_started_utc,'--project-path',$fixture.project_path,'--phase','PHASE1')
    $result = Invoke-Step7SafetyJson $gate $common
    Assert-RunSafety ($result.allowed -and $result.needs_recovery) 'Current committed phase1 can schedule only its queue'
    $generic = Invoke-Step7SafetyJson $preflight @('--out-dir',$out,'--source-run-id',$fixture.run_id)
    Assert-RunSafety ($generic.allowed -and @($generic.probe_candidates).Count -eq 3) 'Generic capability probe returns at most three scoped candidates'
    $bad = Invoke-Step7SafetyJson $preflight @('--out-dir',$out,'--source-run-id',$fixture.run_id,'--probe-program','S7 Program','--probe-block','DB100')
    Assert-RunSafety (-not $bad.allowed) 'Display name plus DB100 never selects the first CPU'
    $good = Invoke-Step7SafetyJson $preflight @('--out-dir',$out,'--source-run-id',$fixture.run_id,'--probe-controller-id',$fixture.controller_id,'--probe-program-instance-id',$fixture.program_instance_id,'--probe-block','DB100')
    Assert-RunSafety ($good.allowed -and @($good.probe_candidates).Count -eq 1 -and $good.probe_candidates[0].ControllerId -eq $fixture.controller_id) 'Exact explicit probe survives duplicate names and a status-only target'

    # Exercise the real NightlyRoot wait functions without running its top-level orchestration.
    $tokens=$null; $parseErrors=$null
    $ast=[System.Management.Automation.Language.Parser]::ParseFile((Join-Path $ExporterHome 'scripts\NightlyRoot.ps1'),[ref]$tokens,[ref]$parseErrors)
    Assert-RunSafety (@($parseErrors).Count -eq 0) 'NightlyRoot parses on this PowerShell runtime'
    foreach ($name in @('Read-Step7CompletionMarker','Wait-Step7ProcessWithCompletionMarker')) {
        $fn=@($ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$false))
        Assert-RunSafety ($fn.Count -eq 1) ('One production function: '+$name)
        Invoke-Expression $fn[0].Extent.Text
    }
    function Set-LiveStatus { }
    function Stop-ProcessTree { throw 'The exited mock process must not be killed.' }
    $proc=[PSCustomObject]@{HasExited=$true;ExitCode=0}
    $proc | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value {param($Milliseconds) return $true}
    $new = New-Step7RunContext
    [IO.File]::WriteAllText((Join-Path $out 'EXPORT_SUMMARY.txt'),'ExpectedUserBlocks=6;BlocksFailed=0;Coverage=100')
    $wait=Wait-Step7ProcessWithCompletionMarker $proc ([PSCustomObject]@{Milliseconds=1000}) $out 'test' 'STEP7_CLASSIC' 1 1 (Get-Date) $new.RunId $new.RunStartedUtc 'PHASE1'
    Assert-RunSafety ($wait.Finished -and -not $wait.MarkerSeen) 'ExitCode=0 with an old marker is not a current completion'
    $rejected=Invoke-Step7SafetyJson $gate @('completion','--out-dir',$out,'--run-id',$new.RunId,'--run-started-utc',$new.RunStartedUtc,'--project-path',$fixture.project_path,'--phase','PHASE1')
    Assert-RunSafety (-not $rejected.allowed -and -not $rejected.needs_recovery -and $rejected.status -eq 'FAILED_STEP7') 'Old summary and queue cannot confirm the exited current child'
    $fresh=Wait-Step7ProcessWithCompletionMarker $proc ([PSCustomObject]@{Milliseconds=1000}) $out 'test' 'STEP7_CLASSIC' 1 1 (Get-Date) $fixture.run_id $fixture.run_started_utc 'PHASE1'
    Assert-RunSafety $fresh.MarkerSeen 'Current phase1 marker is observed'

    # Exercise the actual producer and atomic replacement, including the second write to an existing marker.
    Remove-Item -LiteralPath (Join-Path $out 'STEP7_RECOVERY_QUEUE.json')
    Start-Step7RunArtifacts $out $new $fixture.project_path 'PHASE1'
    $marker=[PSCustomObject]@{ExitCode=0;Status='DONE_STEP7';RecoveryPhase='FINAL_NO_RECOVERY';RecoveryQueueCount=0}
    Write-Step7RunCompletion $marker $out $new $fixture.project_path
    Write-Step7RunCompletion $marker $out $new $fixture.project_path
    Assert-RunSafety (@(Get-ChildItem -LiteralPath $out -Filter '*.bak' -File).Count -eq 0) 'Atomic replacement leaves no backup artifact'
    $accepted=Invoke-Step7SafetyJson $gate @('completion','--out-dir',$out,'--run-id',$new.RunId,'--run-started-utc',$new.RunStartedUtc,'--project-path',$fixture.project_path,'--phase','PHASE1')
    Assert-RunSafety ($accepted.allowed -and -not $accepted.needs_recovery) 'PowerShell-produced marker passes the production Python contract'
    $replayed=$false
    try { Start-Step7RunArtifacts $out $new $fixture.project_path 'PHASE1' } catch { $replayed=$_.Exception.Message -match 'RUN_ID_ALREADY_USED' }
    Assert-RunSafety $replayed 'Attempt ID cannot be reused'
    $mismatch=Read-Step7CompletionHint $out $new.RunId $new.RunStartedUtc 'PHASE2'
    Assert-RunSafety ($null -eq $mismatch) 'Phase1 marker cannot terminate a phase2 wait'
    foreach ($sample in @('$PID=1','$pid++','param($script:PID)')) {
        $t=$null;$e=$null;$tree=[System.Management.Automation.Language.Parser]::ParseInput($sample,[ref]$t,[ref]$e)
        Assert-RunSafety (@(Get-Step7AutomaticPidWrites $tree).Count -gt 0) 'AST guard catches PID writes/parameters without executing them'
    }
    $t=$null;$e=$null;$tree=[System.Management.Automation.Language.Parser]::ParseInput('$pidValue=1; Write-Output $PID',[ref]$t,[ref]$e)
    Assert-RunSafety (@(Get-Step7AutomaticPidWrites $tree).Count -eq 0) 'PID reads and longer variable names are allowed'
} finally { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
[PSCustomObject]@{Suite='RecoveryRunSafety';Passed=$script:RunSafetyAssertions;SiemensSessions=0;FullStep7Exports=0;Runtime=$PSVersionTable.PSVersion.ToString()}
