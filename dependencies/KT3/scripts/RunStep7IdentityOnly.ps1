param(
    [Parameter(Mandatory=$true)][string]$ProjectPath,
    [Parameter(Mandatory=$true)][string]$ProjectName,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [switch]$Execute,
    [ValidateRange(30,1800)][int]$TimeoutSeconds=600,
    [ValidateRange(5,120)][int]$CleanupGraceSeconds=30
)
$ErrorActionPreference='Stop'
$scriptPath=Join-Path $PSScriptRoot 'ExportStep7IdentityOnly.ps1'
if (-not $Execute) {
    & $scriptPath -ProjectPath $ProjectPath -ProjectName $ProjectName -OutDir $OutDir -DryRun
    return
}
. (Join-Path $PSScriptRoot 'Step7Readiness.ps1')
Assert-Step7OfflineReadiness (Split-Path -Parent $PSScriptRoot)
# One explicit project, fresh attempt ID, bounded execution. No factory enumeration.
$contextId=[Guid]::NewGuid().ToString('N');$started=[DateTime]::UtcNow.ToString('o')
$ps32=Join-Path $env:WINDIR 'SysWOW64\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Test-Path -LiteralPath $ps32)) {$ps32=Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'}
foreach($value in @($scriptPath,$ProjectPath,$ProjectName,$OutDir)){if($value.Contains('"')){throw 'UNSUPPORTED_QUOTE_IN_ARGUMENT'}}
$argsLine='-NoProfile -ExecutionPolicy Bypass -File "'+$scriptPath+'" -ProjectPath "'+$ProjectPath+'" -ProjectName "'+$ProjectName+'" -OutDir "'+$OutDir.TrimEnd('\')+'" -RunId '+$contextId+' -RunStartedUtc '+$started
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')
$validator=Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\python\ValidateIdentitySnapshot.py'
$runDir=Join-Path (Join-Path $OutDir 'run_artifacts') $contextId
$runMarker=Join-Path $runDir 'STEP7_IDENTITY_COMPLETE.json'
$process=Start-Process -FilePath $ps32 -ArgumentList $argsLine -PassThru
$deadline=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
$result=$null;$lastValidationReason=''

# The committed, hash-validated current-run snapshot is the success boundary.
# COM teardown may hang after commit; do not discard a valid snapshot only because
# the child process did not exit cleanly.
while([DateTime]::UtcNow -lt $deadline) {
    if(Test-Path -LiteralPath $runMarker -PathType Leaf) {
        try {
            $candidate=Invoke-Step7SafetyJson $validator @('--identity-dir',$runDir,'--run-id',$contextId,'--project-path',$ProjectPath)
            if($candidate.allowed) {$result=$candidate;break}
            $lastValidationReason=''+$candidate.reason
        } catch {
            $lastValidationReason=$_.Exception.Message
        }
    }
    try {$process.Refresh()} catch {}
    if($process.HasExited) {break}
    Start-Sleep -Milliseconds 500
}

# One final validation closes the small race between child exit and marker observation.
if($null -eq $result -and (Test-Path -LiteralPath $runMarker -PathType Leaf)) {
    try {
        $candidate=Invoke-Step7SafetyJson $validator @('--identity-dir',$runDir,'--run-id',$contextId,'--project-path',$ProjectPath)
        if($candidate.allowed) {$result=$candidate} else {$lastValidationReason=''+$candidate.reason}
    } catch {$lastValidationReason=$_.Exception.Message}
}

if($null -ne $result) {
    $cleanupForced=$false
    try {$process.Refresh()} catch {}
    if(-not $process.HasExited) {
        if(-not $process.WaitForExit($CleanupGraceSeconds*1000)) {
            $cleanupForced=$true
            try {$process.Kill()} catch {}
            try {$process.WaitForExit()} catch {}
        }
    }
    $childExitCode=$null
    try {$process.Refresh();if($process.HasExited){$childExitCode=[int]$process.ExitCode}} catch {}
    $result | Add-Member -Force -NotePropertyName cleanup_forced -NotePropertyValue $cleanupForced
    $result | Add-Member -Force -NotePropertyName child_exit_code -NotePropertyValue $childExitCode
    $result | Add-Member -Force -NotePropertyName success_boundary -NotePropertyValue 'COMMITTED_VALIDATED_SNAPSHOT'
    $result | ConvertTo-Json -Depth 10
    return
}

try {$process.Refresh()} catch {}
if(-not $process.HasExited) {
    try {$process.Kill()} catch {}
    try {$process.WaitForExit()} catch {}
    throw 'IDENTITY_TIMEOUT: no committed current marker accepted'
}
$exitCode=$null
try {$exitCode=[int]$process.ExitCode} catch {}
if($null -ne $exitCode -and $exitCode -ne 0) {throw ('IDENTITY_CHILD_FAILED: '+$exitCode)}
if([string]::IsNullOrWhiteSpace($lastValidationReason)) {$lastValidationReason='current run exited without a valid committed marker'}
throw ('IDENTITY_CURRENT_RUN_NOT_COMMITTED: '+$lastValidationReason)
