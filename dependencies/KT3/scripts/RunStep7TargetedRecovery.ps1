param(
    [Parameter(Mandatory=$true)][string]$OutDir,
    [Parameter(Mandatory=$true)][string]$SourceRunId,
    [Parameter(Mandatory=$true)][string]$SelectionFile,
    [switch]$Execute,
    [ValidateRange(300,7200)][int]$TimeoutSeconds=1800
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')
$homeDir=Split-Path -Parent $PSScriptRoot
$preflight=Join-Path $homeDir 'tools\python\RecoveryPreflight.py'
$result=Invoke-Step7SafetyJson $preflight @('--out-dir',$OutDir,'--source-run-id',$SourceRunId,'--selection-file',$SelectionFile)
if (-not $result.allowed) {throw ('FATAL_TARGETED_PREFLIGHT: '+$result.run_safety.reason)}
if (-not $Execute -or @($result.run_safety.selected_items).Count -eq 0) {$result | ConvertTo-Json -Depth 12;return}
. (Join-Path $PSScriptRoot 'Step7Readiness.ps1')
Assert-Step7OfflineReadiness $homeDir
$context=New-Step7RunContext -SourceRunId $SourceRunId
$controller=Join-Path $PSScriptRoot 'ExportStep7RecoveryController.ps1'
$ps32=Join-Path $env:WINDIR 'SysWOW64\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Test-Path -LiteralPath $ps32)) {$ps32=Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'}
foreach($value in @($controller,$OutDir,$SelectionFile)){if($value.Contains('"')){throw 'UNSUPPORTED_QUOTE_IN_ARGUMENT'}}
$argsLine='-NoProfile -ExecutionPolicy Bypass -File "'+$controller+'" -OutDir "'+$OutDir.TrimEnd('\')+'" -SourceRunId '+$SourceRunId+' -SelectionFile "'+$SelectionFile+'" -RunId '+$context.RunId+' -RunStartedUtc '+$context.RunStartedUtc+' -BatchSize 3'
$process=Start-Process -FilePath $ps32 -ArgumentList $argsLine -PassThru
if (-not $process.WaitForExit($TimeoutSeconds*1000)) {
    try {$process.Kill()}catch{}
    throw 'TARGETED_TIMEOUT: current attempt is not accepted; inspect its worker artifacts before resuming.'
}
$gate=Join-Path $homeDir 'tools\python\Step7RunSafety.py'
$queue=Get-Content -LiteralPath (Join-Path $OutDir 'STEP7_RECOVERY_QUEUE.json') -Raw | ConvertFrom-Json
$final=Invoke-Step7SafetyJson $gate @('completion','--out-dir',$OutDir,'--run-id',$context.RunId,'--run-started-utc',$context.RunStartedUtc,'--project-path',(''+$queue.ProjectPath),'--phase','PHASE2','--source-run-id',$SourceRunId)
if (-not $final.allowed) {throw ('TARGETED_CURRENT_RUN_NOT_COMMITTED: '+$final.reason)}
$final | ConvertTo-Json -Depth 12
