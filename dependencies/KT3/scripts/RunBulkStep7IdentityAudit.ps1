#requires -Version 5.1
param(
    [Parameter(Mandatory=$true)][string]$ProjectsRoot,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [switch]$Execute,
    [ValidateRange(30,1800)][int]$TimeoutSeconds=600,
    [ValidateRange(10,300)][int]$CatalogTimeoutSeconds=90,
    [ValidateRange(1,5000)][int]$MaxProjects=1000,
    [ValidateRange(0,5000)][int]$TakeProjects=0,
    [switch]$SkipBaselineFreeze
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')
. (Join-Path $PSScriptRoot 'Step7Readiness.ps1')

function Normalize-BulkPath([string]$Path) {
    return [IO.Path]::GetFullPath($Path).TrimEnd('\')
}
function Test-BulkPathInside([string]$Child,[string]$Parent) {
    $c=(Normalize-BulkPath $Child)+'\'
    $p=(Normalize-BulkPath $Parent)+'\'
    return $c.StartsWith($p,[System.StringComparison]::OrdinalIgnoreCase)
}
function Get-BulkProjectKey([string]$Path) {
    $normalized=(Normalize-BulkPath $Path).ToLowerInvariant()
    $sha=[Security.Cryptography.SHA256]::Create()
    try {$hash=$sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($normalized))} finally {$sha.Dispose()}
    $hex=(($hash|ForEach-Object {$_.ToString('x2')}) -join '')
    return $hex.Substring(0,16)
}
function Test-BulkReadableFile([string]$Path) {
    $stream=$null
    try {
        $stream=[IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::ReadWrite)
        return [PSCustomObject]@{Readable=$true;Error=''}
    } catch {
        return [PSCustomObject]@{Readable=$false;Error=$_.Exception.Message}
    } finally {if($null -ne $stream){$stream.Dispose()}}
}
function Invoke-BulkPython([string[]]$ToolArgs) {
    $python=Get-Step7SafetyPython
    $prefix=@($python.Prefix)
    $output=@(& $python.Exe @prefix $bulkTool @ToolArgs)
    $code=$LASTEXITCODE
    if($code -ne 0){throw ('BULK_PYTHON_FAILED: ExitCode='+$code+'; '+($output -join ' '))}
    return ($output -join [Environment]::NewLine)
}
function Write-BulkFailureResult($Row,[string]$ProjectOut,[string]$Result,[string]$Reason) {
    $obj=[PSCustomObject]@{
        SchemaVersion=1;Mode='STEP7_BULK_IDENTITY_AUDIT_PROJECT';BulkRunId=$bulkRunId;
        ProjectKey=$Row.ProjectKey;ProjectPath=$Row.ProjectPath;ProjectName=$Row.ProjectName;Resolution=$Row.Resolution;ResolutionReason=$Row.ResolutionReason;
        Result=$Result;IdentityOwners=0;BlockInventoryOwners=0;BlockBearingOwners=0;Controllers=0;Programs=0;Blocks=0;BlockInventoryComplete=$false;
        RequiredScopes=0;NotRequiredScopes=0;ScopeUnknown=0;CleanupForced=$false;IdentityChildExitCode='';IdentitySuccessBoundary='';GenerateSourceCalls=0;FullStep7Exports=0;
        IdentityRunId='';FailureReason=$Reason;ProjectOutDir=$ProjectOut
    }
    Write-Step7RunJsonAtomic $obj (Join-Path $ProjectOut 'BULK_PROJECT_RESULT.json')
}

$ProjectsRoot=Normalize-BulkPath $ProjectsRoot
$OutDir=Normalize-BulkPath $OutDir
if(-not(Test-Path -LiteralPath $ProjectsRoot -PathType Container)){throw 'BULK_PROJECTS_ROOT_MISSING'}
if(Test-BulkPathInside $OutDir $ProjectsRoot){throw 'BULK_OUTPUT_MUST_BE_OUTSIDE_PROJECTS_ROOT'}

$scanErrors=@()
$files=@(Get-ChildItem -LiteralPath $ProjectsRoot -Recurse -Force -Filter '*.s7p' -File -ErrorAction Continue -ErrorVariable scanErrors | Sort-Object FullName)
$projectsDiscovered=$files.Count
if($projectsDiscovered -gt $MaxProjects){throw ('BULK_PROJECT_LIMIT_EXCEEDED: '+$projectsDiscovered+' > '+$MaxProjects)}
if($TakeProjects -gt 0 -and $TakeProjects -lt $files.Count){$files=@($files|Select-Object -First $TakeProjects)}
$projectsSelected=$files.Count

if(-not $Execute){
    [PSCustomObject]@{
        Mode='STEP7_BULK_IDENTITY_AUDIT_DRY_RUN';ProjectsRoot=$ProjectsRoot;OutDir=$OutDir;
        ProjectsDiscovered=$projectsDiscovered;ProjectsSelected=$projectsSelected;DiscoveryErrors=$scanErrors.Count;MaxProjects=$MaxProjects;TakeProjects=$TakeProjects;
        SiemensSessions=0;GenerateSourceCalls=0;FullStep7Exports=0;Writes=0;
        SamplePaths=@($files|Select-Object -First 20 -ExpandProperty FullName)
    }|ConvertTo-Json -Depth 5
    return
}
if($files.Count -eq 0){throw 'BULK_NO_STEP7_PROJECTS_FOUND'}
Assert-Step7OfflineReadiness (Split-Path -Parent $PSScriptRoot)

$bulkRunId=[Guid]::NewGuid().ToString('N')
$started=[DateTime]::UtcNow.ToString('o')
$runDir=Join-Path (Join-Path $OutDir 'runs') $bulkRunId
if(Test-Path -LiteralPath $runDir){throw 'BULK_RUN_ID_ALREADY_USED'}
New-Item -ItemType Directory -Force -Path (Join-Path $runDir 'projects') | Out-Null
Write-Step7RunJsonAtomic ([PSCustomObject]@{
    SchemaVersion=1;Mode='STEP7_BULK_IDENTITY_AUDIT';BulkRunId=$bulkRunId;StartedAt=$started;
    ProjectsRoot=$ProjectsRoot;Completed=$false;GenerateSourceCalls=0;FullStep7Exports=0
}) (Join-Path $runDir 'STARTED.json')

$discovered=@()
foreach($file in $files){
    $read=Test-BulkReadableFile $file.FullName
    $discovered += [PSCustomObject]@{ProjectKey=(Get-BulkProjectKey $file.FullName);ProjectPath=$file.FullName;
        PathReadable=$read.Readable;PathError=$read.Error}
}
$discoveredPath=Join-Path $runDir 'PROJECTS_DISCOVERED.csv'
$discovered|Export-Csv -LiteralPath $discoveredPath -NoTypeInformation -Encoding UTF8
$scanErrorPath=Join-Path $runDir 'DISCOVERY_ERRORS.txt'
[IO.File]::WriteAllText($scanErrorPath,(@($scanErrors|ForEach-Object {$_.ToString()}) -join [Environment]::NewLine),[Text.UTF8Encoding]::new($true))

$catalogWorker=Join-Path $PSScriptRoot 'GetStep7BulkProjectCatalog.ps1'
$catalogPath=Join-Path $runDir 'STEP7_COM_CATALOG.json'
$catalogStdout=Join-Path $runDir 'catalog_stdout.txt'
$catalogStderr=Join-Path $runDir 'catalog_stderr.txt'
$ps32=Join-Path $env:WINDIR 'SysWOW64\WindowsPowerShell\v1.0\powershell.exe'
if(-not(Test-Path -LiteralPath $ps32)){$ps32=Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'}
foreach($value in @($catalogWorker,$catalogPath)){if($value.Contains('"')){throw 'UNSUPPORTED_QUOTE_IN_ARGUMENT'}}
$catalogArgs='-NoProfile -NonInteractive -STA -ExecutionPolicy Bypass -File "'+$catalogWorker+'" -OutJson "'+$catalogPath+'"'
$catalogProc=Start-Process -FilePath $ps32 -ArgumentList $catalogArgs -PassThru -NoNewWindow -RedirectStandardOutput $catalogStdout -RedirectStandardError $catalogStderr
if(-not $catalogProc.WaitForExit($CatalogTimeoutSeconds*1000)){
    try{$catalogProc.Kill()}catch{}
    Write-Step7RunJsonAtomic ([PSCustomObject]@{SchemaVersion=1;Mode='STEP7_BULK_IDENTITY_AUDIT';BulkRunId=$bulkRunId;
        Completed=$false;FailureReason='COM_CATALOG_TIMEOUT';GenerateSourceCalls=0;FullStep7Exports=0}) (Join-Path $runDir 'BULK_IDENTITY_FAILED.json')
    throw 'BULK_COM_CATALOG_TIMEOUT'
}
# PowerShell 5.1 can leave Process.ExitCode unmaterialized after the timed WaitForExit overload.
# Complete the wait/refresh and fail closed on an explicit non-zero code or a missing catalog.
$catalogProc.WaitForExit()
$catalogProc.Refresh()
$catalogExitCode=$null
try{$catalogExitCode=[int]$catalogProc.ExitCode}catch{}
$catalogMissing=-not(Test-Path -LiteralPath $catalogPath)
$catalogExplicitFailure=(($null -ne $catalogExitCode) -and ($catalogExitCode -ne 0))
if($catalogExplicitFailure -or $catalogMissing){
    $catalogExitText=$(if($null -eq $catalogExitCode){'UNKNOWN'}else{''+$catalogExitCode})
    Write-Step7RunJsonAtomic ([PSCustomObject]@{SchemaVersion=1;Mode='STEP7_BULK_IDENTITY_AUDIT';BulkRunId=$bulkRunId;
        Completed=$false;FailureReason=('COM_CATALOG_FAILED: '+$catalogExitText);GenerateSourceCalls=0;FullStep7Exports=0}) (Join-Path $runDir 'BULK_IDENTITY_FAILED.json')
    throw ('BULK_COM_CATALOG_FAILED: '+$catalogExitText)
}

$bulkTool=Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\python\BulkIdentityAudit.py'
$resolvedPath=Join-Path $runDir 'PROJECTS_RESOLVED.csv'
$null=Invoke-BulkPython @('resolve','--discovered',$discoveredPath,'--catalog',$catalogPath,'--out',$resolvedPath)
$resolved=@(Import-Csv -LiteralPath $resolvedPath)
$identityRunner=Join-Path $PSScriptRoot 'RunStep7IdentityOnly.ps1'

$ordinal=0
foreach($row in $resolved){
    $ordinal++
    $projectOut=Join-Path (Join-Path $runDir 'projects') $row.ProjectKey
    New-Item -ItemType Directory -Force -Path $projectOut | Out-Null
    Write-Host ('[BULK '+$ordinal+'/'+$resolved.Count+'] '+$row.Resolution+' '+$row.ProjectPath)
    if($row.Resolution -ne 'VISIBLE'){
        Write-BulkFailureResult $row $projectOut $row.Resolution $row.Details
        continue
    }
    try {
        $identityOutput=@(& $identityRunner -ProjectPath $row.ProjectPath -ProjectName $row.ProjectName -OutDir $projectOut -Execute -TimeoutSeconds $TimeoutSeconds)
        $identityText=($identityOutput -join [Environment]::NewLine).Trim()
        $identityLifecycle=$null
        if(-not [string]::IsNullOrWhiteSpace($identityText)) {
            try {$identityLifecycle=$identityText|ConvertFrom-Json} catch {throw ('IDENTITY_WRAPPER_OUTPUT_INVALID: '+$identityText)}
        }
        $projectResult=Join-Path $projectOut 'BULK_PROJECT_RESULT.json'
        $null=Invoke-BulkPython @('inspect','--identity-out-dir',$projectOut,'--project-key',$row.ProjectKey,
            '--project-path',$row.ProjectPath,'--project-name',$row.ProjectName,'--bulk-run-id',$bulkRunId,'--out',$projectResult)
        $resultObj=Get-Content -LiteralPath $projectResult -Raw -Encoding UTF8|ConvertFrom-Json
        if($null -ne $identityLifecycle) {
            $resultObj | Add-Member -Force -NotePropertyName CleanupForced -NotePropertyValue ([bool]$identityLifecycle.cleanup_forced)
            $resultObj | Add-Member -Force -NotePropertyName IdentityChildExitCode -NotePropertyValue $identityLifecycle.child_exit_code
            $resultObj | Add-Member -Force -NotePropertyName IdentitySuccessBoundary -NotePropertyValue (''+$identityLifecycle.success_boundary)
            Write-Step7RunJsonAtomic $resultObj $projectResult
        }
        $cleanupText=$(if($resultObj.CleanupForced){' cleanupForced=true'}else{''})
        Write-Host ('  -> '+$resultObj.Result+' identityOwners='+$resultObj.IdentityOwners+' blockInventoryOwners='+$resultObj.BlockInventoryOwners+' blockBearingOwners='+$resultObj.BlockBearingOwners+' programs='+$resultObj.Programs+' blocks='+$resultObj.Blocks+$cleanupText)
    } catch {
        $message=$_.Exception.Message
        $result='IDENTITY_FAILED'
        if($message -match 'IDENTITY_TIMEOUT'){$result='TIMEOUT'}
        elseif($message -match 'PATH_NOT_UNIQUE_OR_NOT_VISIBLE'){$result='VISIBILITY_CHANGED'}
        elseif($message -match 'CURRENT_RUN_NOT_COMMITTED|BULK_PYTHON_FAILED|IDENTITY_INPUT_CHANGED|IDENTITY_'){$result='VALIDATION_FAILED'}
        Write-BulkFailureResult $row $projectOut $result $message
        Write-Host ('  -> '+$result+': '+$message) -ForegroundColor Yellow
    }
}

$summaryCsv=Join-Path $runDir 'BULK_IDENTITY_AUDIT.csv'
$summaryJson=Join-Path $runDir 'BULK_IDENTITY_AUDIT.json'
$null=Invoke-BulkPython @('summarize','--run-dir',$runDir,'--resolved',$resolvedPath,'--bulk-run-id',$bulkRunId,
    '--projects-root',$ProjectsRoot,'--out-csv',$summaryCsv,'--out-json',$summaryJson)
$summary=Get-Content -LiteralPath $summaryJson -Raw -Encoding UTF8|ConvertFrom-Json
if([int]$summary.GenerateSourceCalls -ne 0 -or [int]$summary.FullStep7Exports -ne 0){throw 'BULK_ZERO_EXPORT_INVARIANT_BROKEN'}

$inputHashes=@{}
foreach($name in @('PROJECTS_DISCOVERED.csv','PROJECTS_RESOLVED.csv','STEP7_COM_CATALOG.json','BULK_IDENTITY_AUDIT.csv','BULK_IDENTITY_AUDIT.json')){
    $inputHashes[$name]=(Get-FileHash -LiteralPath (Join-Path $runDir $name) -Algorithm SHA256).Hash.ToLowerInvariant()
}
$completion=[PSCustomObject]@{
    SchemaVersion=1;Mode='STEP7_BULK_IDENTITY_AUDIT';Status='DONE_STEP7_BULK_IDENTITY_AUDIT';Completed=$true;
    BulkRunId=$bulkRunId;StartedAt=$started;CompletedAt=[DateTime]::UtcNow.ToString('o');ProjectsRoot=$ProjectsRoot;
    ProjectsDiscovered=$projectsDiscovered;ProjectsSelected=$projectsSelected;TakeProjects=$TakeProjects;DiscoveryComplete=($scanErrors.Count -eq 0);DiscoveryErrors=$scanErrors.Count;
    Pass=[int]$summary.Pass;NonPass=[int]$summary.NonPass;ResultCounts=$summary.ResultCounts;
    IdentityOwnersTotal=[int]$summary.IdentityOwnersTotal;BlockInventoryOwnersTotal=[int]$summary.BlockInventoryOwnersTotal;
    BlockBearingOwnersTotal=[int]$summary.BlockBearingOwnersTotal;ProgramsTotal=[int]$summary.ProgramsTotal;
    BlocksTotal=[int]$summary.BlocksTotal;ScopeUnknownTotal=[int]$summary.ScopeUnknownTotal;
    GenerateSourceCalls=0;FullStep7Exports=0;InputHashes=$inputHashes
}
Write-Step7RunJsonAtomic $completion (Join-Path $runDir 'BULK_IDENTITY_COMPLETE.json')
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
[IO.File]::WriteAllText((Join-Path $OutDir 'LATEST_RUN.txt'),$bulkRunId,[Text.UTF8Encoding]::new($true))

$baselineObj=$null
$baselineStatus='SKIPPED_BY_SWITCH'
$shouldFreezeBaseline=(-not $SkipBaselineFreeze) -and ($projectsSelected -eq $projectsDiscovered)
if($shouldFreezeBaseline){
    $baselineRunner=Join-Path $PSScriptRoot 'FreezeStep7IdentityBaseline.ps1'
    $baselineOutput=@(& $baselineRunner -BulkRunDir $runDir)
    $baselineText=($baselineOutput -join [Environment]::NewLine).Trim()
    if([string]::IsNullOrWhiteSpace($baselineText)){throw 'BULK_BASELINE_FREEZE_EMPTY_RESULT'}
    try {$baselineObj=$baselineText|ConvertFrom-Json} catch {throw ('BULK_BASELINE_FREEZE_OUTPUT_INVALID: '+$baselineText)}
    $baselineStatus=''+$baselineObj.Status
} elseif(-not $SkipBaselineFreeze) {
    $baselineStatus='NOT_APPLICABLE_PARTIAL_SELECTION'
}

[PSCustomObject]@{
    Mode='STEP7_BULK_IDENTITY_AUDIT';BulkRunId=$bulkRunId;RunDir=$runDir;Projects=$summary.Projects;
    Pass=$summary.Pass;NonPass=$summary.NonPass;ResultCounts=$summary.ResultCounts;
    IdentityOwnersTotal=$summary.IdentityOwnersTotal;BlockInventoryOwnersTotal=$summary.BlockInventoryOwnersTotal;
    BlockBearingOwnersTotal=$summary.BlockBearingOwnersTotal;ProgramsTotal=$summary.ProgramsTotal;BlocksTotal=$summary.BlocksTotal;ScopeUnknownTotal=$summary.ScopeUnknownTotal;
    DiscoveryComplete=($scanErrors.Count -eq 0);GenerateSourceCalls=0;FullStep7Exports=0;
    BaselineStatus=$baselineStatus;
    NotVisibleClassificationCounts=$(if($null -eq $baselineObj){@{}}else{$baselineObj.NotVisibleClassificationCounts});
    UnresolvedNotVisible=$(if($null -eq $baselineObj){0}else{[int]$baselineObj.UnresolvedNotVisible})
}|ConvertTo-Json -Depth 8
