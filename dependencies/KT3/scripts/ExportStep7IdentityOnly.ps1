param(
    [Parameter(Mandatory=$true)][string]$ProjectPath,
    [Parameter(Mandatory=$true)][string]$ProjectName,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [switch]$DryRun,
    [string]$RunId='', [string]$RunStartedUtc=''
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Step7ComCommon.ps1')
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')
. (Join-Path $PSScriptRoot 'Step7IdentityOnly.ps1')
if ($DryRun) {
    [PSCustomObject]@{Mode='STEP7_IDENTITY_ONLY_DRY_RUN';ProjectPath=$ProjectPath;ProjectName=$ProjectName;
        OutDir=$OutDir;SiemensSessions=0;GenerateSourceCalls=0;FullStep7Exports=0;Writes=0} | ConvertTo-Json
    return
}
. (Join-Path $PSScriptRoot 'Step7Readiness.ps1')
Assert-Step7OfflineReadiness (Split-Path -Parent $PSScriptRoot)
if ([Environment]::Is64BitProcess) { throw 'FATAL_IDENTITY_USE_32BIT_POWERSHELL_WRAPPER' }
if (-not (Test-Path -LiteralPath $ProjectPath -PathType Leaf)) { throw 'FATAL_IDENTITY_PROJECT_FILE_MISSING' }
$ProjectPath=ConvertTo-Step7FullPath $ProjectPath; $OutDir=ConvertTo-Step7FullPath $OutDir
if (Test-Path -LiteralPath (Join-Path $OutDir 'BLOCK_METADATA.csv')) { throw 'FATAL_IDENTITY_OUTPUT_MUST_BE_SEPARATE_FROM_CANONICAL_EXPORT' }
$context=New-Step7RunContext -RunId $RunId -RunStartedUtc $RunStartedUtc
Start-Step7RunArtifacts $OutDir $context $ProjectPath 'IDENTITY_ONLY'
$runDir=Join-Path (Join-Path $OutDir 'run_artifacts') $context.RunId
$sim=$null;$project=$null
try {
    $sim=New-Step7ComSession
    $resolved=Resolve-Step7IdentityProject $sim $ProjectPath $ProjectName
    $project=$resolved.Object
    $snapshot=Get-Step7IdentityOnlySnapshot $project
    $programFile=Join-Path $runDir 'STEP7_PROGRAM_INSTANCES.csv'
    if ($snapshot.Programs.Count) { $snapshot.Programs | Export-Csv -LiteralPath $programFile -NoTypeInformation -Encoding Unicode }
    else { '"ControllerId","ProgramInstanceId","ProgramName","ProgramLogPath"' | Out-File -LiteralPath $programFile -Encoding Unicode }
    $blockFile=Join-Path $runDir 'STEP7_IDENTITY_BLOCKS.csv'
    if ($snapshot.Blocks.Count) { $snapshot.Blocks | Export-Csv -LiteralPath $blockFile -NoTypeInformation -Encoding Unicode }
    else { '"ControllerId","ProgramInstanceId","Block"' | Out-File -LiteralPath $blockFile -Encoding Unicode }
    '"Code","ControllerId","ProgramInstanceId","Details"' | Out-File -LiteralPath (Join-Path $runDir 'STEP7_IDENTITY_CONFLICTS.csv') -Encoding Unicode
    $hierarchy=[PSCustomObject]@{SchemaVersion=4;Mode='STEP7_IDENTITY_ONLY';RunId=$context.RunId;Project=$ProjectName;
        ProjectPath=$ProjectPath;ProjectIndex=$resolved.ProjectIndex;ProjectLogPath=$resolved.ProjectLogPath;
        Complete=$snapshot.Complete;BlockInventoryComplete=$snapshot.BlockInventoryComplete;
        BlockInventoryRequiredPrograms=$snapshot.BlockInventoryRequiredPrograms;
        BlockInventoryNotRequiredPrograms=$snapshot.BlockInventoryNotRequiredPrograms;
        BlockInventoryUnknownPrograms=$snapshot.BlockInventoryUnknownPrograms;
        ExpectedUserBlocks=$snapshot.Blocks.Count;Programs=@($snapshot.Programs);
        GenerateSourceCalls=0;FullStep7Exports=0}
    Write-Step7RunJsonAtomic $hierarchy (Join-Path $runDir 'STEP7_HIERARCHY.json')
    $hashes=@{}
    foreach($name in @('STEP7_PROGRAM_INSTANCES.csv','STEP7_HIERARCHY.json','STEP7_IDENTITY_BLOCKS.csv','STEP7_IDENTITY_CONFLICTS.csv')) {
        $hashes[$name]=(Get-FileHash -LiteralPath (Join-Path $runDir $name) -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    $identityOwners=@($snapshot.Programs | Where-Object {$_.ControllerId} | Select-Object -ExpandProperty ControllerId -Unique).Count
    $blockInventoryOwners=@($snapshot.Programs | Where-Object {$_.ControllerId -and $_.BlockInventoryScope -eq 'REQUIRED'} | Select-Object -ExpandProperty ControllerId -Unique).Count
    $blockBearingOwners=@($snapshot.Blocks | Where-Object {$_.ControllerId} | Select-Object -ExpandProperty ControllerId -Unique).Count
    $marker=[PSCustomObject]@{SchemaVersion=4;Mode='STEP7_IDENTITY_ONLY';Status='DONE_STEP7_IDENTITY_ONLY';Completed=$true;
        RunId=$context.RunId;RunStartedUtc=$context.RunStartedUtc;CompletedAt=[DateTime]::UtcNow.ToString('o');
        ProjectPath=$ProjectPath;ProjectName=$ProjectName;InputHashes=$hashes;GenerateSourceCalls=0;FullStep7Exports=0;
        IdentityOwnersDetected=$identityOwners;BlockInventoryOwnersDetected=$blockInventoryOwners;BlockBearingOwnersDetected=$blockBearingOwners;
        ControllersDetected=$identityOwners;ControllersDetectedSemantics='IDENTITY_OWNER_COUNT_LEGACY';
        ProgramInstances=$snapshot.Programs.Count;BlockInventoryComplete=$snapshot.BlockInventoryComplete;
        BlockInventoryRequiredPrograms=$snapshot.BlockInventoryRequiredPrograms;
        BlockInventoryNotRequiredPrograms=$snapshot.BlockInventoryNotRequiredPrograms;
        BlockInventoryUnknownPrograms=$snapshot.BlockInventoryUnknownPrograms}
    Write-Step7RunJsonAtomic $marker (Join-Path $runDir 'STEP7_IDENTITY_COMPLETE.json')
    Write-Step7RunJsonAtomic $marker (Join-Path $OutDir 'STEP7_IDENTITY_COMPLETE.json')
    Write-Host ('IDENTITY COMMITTED: '+$runDir)
} finally {
    # Release only this script's references. Never save/close a shared GUI project or quit another session.
    foreach($reference in @($project,$sim)) {
        if ($null -ne $reference -and [Runtime.InteropServices.Marshal]::IsComObject($reference)) {
            [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($reference)
        }
    }
}
