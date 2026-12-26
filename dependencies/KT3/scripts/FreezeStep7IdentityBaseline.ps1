#requires -Version 5.1
param(
    [Parameter(Mandatory=$true)][string]$BulkRunDir,
    [string]$OutDir=''
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')

function Normalize-BaselinePath([string]$Path) {
    return [IO.Path]::GetFullPath(($Path.ToString()).Trim().Trim('"'))
}

$BulkRunDir=Normalize-BaselinePath $BulkRunDir
if(-not(Test-Path -LiteralPath $BulkRunDir -PathType Container)){throw ('BASELINE_RUN_DIR_MISSING: '+$BulkRunDir)}
if([string]::IsNullOrWhiteSpace($OutDir)){$OutDir=$BulkRunDir}else{$OutDir=Normalize-BaselinePath $OutDir}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$tool=Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\python\Step7Baseline.py'
if(-not(Test-Path -LiteralPath $tool -PathType Leaf)){throw 'BASELINE_TOOL_MISSING'}
$python=Get-Step7SafetyPython
$prefix=@($python.Prefix)
$toolArgs=@($tool,'--run-dir',$BulkRunDir,'--out-dir',$OutDir)
$output=@(& $python.Exe @prefix @toolArgs)
$code=$LASTEXITCODE
$text=($output -join [Environment]::NewLine).Trim()
if($code -ne 0){
    if(-not [string]::IsNullOrWhiteSpace($text)){Write-Host $text}
    throw ('STEP7_BASELINE_FREEZE_FAILED: ExitCode='+$code)
}
if([string]::IsNullOrWhiteSpace($text)){throw 'STEP7_BASELINE_FREEZE_EMPTY_RESULT'}
# Keep stdout machine-readable so RunBulkStep7IdentityAudit can compose this result.
$text
