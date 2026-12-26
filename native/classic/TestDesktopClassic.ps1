param([Parameter(Mandatory=$true)][string]$OverlayPath,[Parameter(Mandatory=$true)][string]$OutDir)
$ErrorActionPreference='Stop'
$tokens=$null;$errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile($OverlayPath,[ref]$tokens,[ref]$errors)
if ($errors.Count -gt 0) {throw ('CLASSIC_OVERLAY_PARSE_FAILED: '+($errors|Out-String))}
. (Join-Path (Split-Path $OverlayPath -Parent) 'Step7RunSafety.ps1')
. (Join-Path (Split-Path $OverlayPath -Parent) 'Step7ComCommon.ps1')
. (Join-Path $PSScriptRoot 'Progress.ps1')
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$script:RunContext=[PSCustomObject]@{RunId='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'}
$script:programs=[PSCustomObject]@{Count=3};$script:pi=2;$script:progName='Synthetic PLC';$script:bn='FB1'
$script:status=@([PSCustomObject]@{Status='OK_BULK_SPLIT'},[PSCustomObject]@{Status='PROTECTED'},[PSCustomObject]@{Status='RECOVERY_QUEUED'})
Update-ClassicLog '[3/7] synthetic fixture'
$p=Get-Content -LiteralPath (Join-Path $OutDir 'DESKTOP_PROGRESS.json') -Raw -Encoding UTF8|ConvertFrom-Json
if ($p.ProgramsDone -ne 1 -or $p.ProgramsTotal -ne 3 -or $p.BlocksProcessed -ne 3 -or $p.BlocksExported -ne 1 -or $p.BlocksProtected -ne 1 -or $p.BlocksMissing -ne 1) {throw 'CLASSIC_PROGRESS_COUNTER_TEST_FAILED'}
Update-ClassicLog '[4/7] synthetic validation'
$p=Get-Content -LiteralPath (Join-Path $OutDir 'DESKTOP_PROGRESS.json') -Raw -Encoding UTF8|ConvertFrom-Json
if ($p.ProgramsDone -ne 3 -or $p.Phase -ne 'CLASSIC_VERIFYING') {throw 'CLASSIC_PROGRESS_PHASE_TEST_FAILED'}
# Load only the generated strict resolver, never execute the export script.
$resolver=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Resolve-Step7Project'},$true)
if ($null -eq $resolver) {throw 'CLASSIC_STRICT_RESOLVER_MISSING'}
. ([scriptblock]::Create($resolver.Extent.Text))
function Resolve-Step7ProjectCommon($sim,$projectPath,$projectName,$logCandidates) {
    return [PSCustomObject]@{Match=[PSCustomObject]@{LogPath=$script:CandidatePath}}
}
$copy='C:\Synthetic\copy\fixture.s7p'
$script:CandidatePath='C:\Original\fixture.s7p'
if ($null -ne (Resolve-Step7Project $null $copy 'fixture')) {throw 'CLASSIC_FOREIGN_COPY_ACCEPTED'}
$blocker=Get-Content -LiteralPath (Join-Path $OutDir 'DESKTOP_COPY_BLOCKER.json') -Raw -Encoding UTF8|ConvertFrom-Json
if ($blocker.Code -ne 'CLASSIC_EXACT_COPY_PATH_REQUIRED') {throw 'CLASSIC_COPY_BLOCKER_MISSING'}
$script:CandidatePath=$copy
if ($null -eq (Resolve-Step7Project $null $copy 'fixture')) {throw 'CLASSIC_EXACT_COPY_REJECTED'}
$script:CandidatePath=Split-Path $copy -Parent
if ($null -eq (Resolve-Step7Project $null $copy 'fixture')) {throw 'CLASSIC_EXACT_PARENT_REJECTED'}
Write-Step7RunJsonAtomic ([PSCustomObject]@{Completed=$true;NativeCalls=0;Assertions=12;Runtime='WindowsPowerShell5.1'}) (Join-Path $OutDir 'DESKTOP_CLASSIC_SELF_TEST.json')
