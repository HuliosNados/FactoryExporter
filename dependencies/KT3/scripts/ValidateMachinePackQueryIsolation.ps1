param(
    [string]$ExporterHome = '',
    [string]$WorkspaceRoot = '',
    [string]$OutputRoot = ''
)
$ErrorActionPreference='Stop'
if([string]::IsNullOrWhiteSpace($ExporterHome)){$ExporterHome=Split-Path -Parent $PSScriptRoot}
$ExporterHome=[IO.Path]::GetFullPath($ExporterHome.Trim().Trim('"'))
. (Join-Path $PSScriptRoot 'WorkspaceCommon.ps1')
$WorkspaceRoot=Resolve-FactoryExporterWorkspaceRoot -WorkspaceRoot $WorkspaceRoot -ExporterHome $ExporterHome
Initialize-FactoryExporterWorkspaceLayout -WorkspaceRoot $WorkspaceRoot

function Find-Python3 {
    try{$x=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$x){return [PSCustomObject]@{Exe=$x.Source;Prefix=@('-3')}}}catch{}
    try{$x=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$x){return [PSCustomObject]@{Exe=$x.Source;Prefix=@()}}}catch{}
    try{$x=Get-Command python -ErrorAction SilentlyContinue;if($null-ne$x){return [PSCustomObject]@{Exe=$x.Source;Prefix=@()}}}catch{}
    return $null
}
function Resolve-FactoryExport {
    param([string]$Requested)
    if(-not[string]::IsNullOrWhiteSpace($Requested)){return [IO.Path]::GetFullPath($Requested.Trim().Trim('"'))}
    $candidates=[System.Collections.Generic.List[string]]::new()
    [void]$candidates.Add((Join-Path $WorkspaceRoot 'FactoryExport'))
    try{$projects=Resolve-FactoryProjectsRoot -WorkspaceRoot $WorkspaceRoot;[void]$candidates.Add((Join-Path $projects 'FactoryExport'))}catch{}
    foreach($c in $candidates){
        if((Test-Path -LiteralPath (Join-Path $c 'state.csv') -PathType Leaf) -and (Test-Path -LiteralPath (Join-Path $c 'assets') -PathType Container)){return [IO.Path]::GetFullPath($c)}
    }
    throw ('FactoryExport not found. Checked: '+($candidates -join '; '))
}
function Ensure-IdentityState {
    $target=Join-Path $WorkspaceRoot 'state\physical_identity\current'
    $registry=Join-Path $target 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
    $bindings=Join-Path $target 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    if((Test-Path -LiteralPath $registry -PathType Leaf) -and (Test-Path -LiteralPath $bindings -PathType Leaf)){return [PSCustomObject]@{Registry=$registry;Bindings=$bindings}}
    $prior=Join-Path $WorkspaceRoot 'state\physical_identity\authoritative_092'
    $pr=Join-Path $prior 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv';$pb=Join-Path $prior 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    if((Test-Path -LiteralPath $pr -PathType Leaf) -and (Test-Path -LiteralPath $pb -PathType Leaf)){$sr=$pr;$sb=$pb}else{
        $seed=Join-Path $ExporterHome 'accepted_baselines\physical_identity_092';$sr=Join-Path $seed 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv';$sb=Join-Path $seed 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    }
    if(-not(Test-Path -LiteralPath $sr -PathType Leaf) -or -not(Test-Path -LiteralPath $sb -PathType Leaf)){throw 'Authoritative physical identity state is unavailable.'}
    New-Item -ItemType Directory -Force -Path $target|Out-Null
    Copy-Item -LiteralPath $sr -Destination $registry -Force;Copy-Item -LiteralPath $sb -Destination $bindings -Force
    return [PSCustomObject]@{Registry=$registry;Bindings=$bindings}
}

$factory=Resolve-FactoryExport -Requested $OutputRoot
$state=Join-Path $factory 'state.csv'
$identity=Ensure-IdentityState
$canonical=Join-Path $ExporterHome 'config\asset_canonical_metadata.csv'
$aliases=Join-Path $ExporterHome 'config\asset_aliases.csv'
$py=Find-Python3;if($null-eq$py){throw 'Python 3.9+ not found.'}

# Select two real authoritative assets with the smallest positive number of current state rows.
$stateKeys=@{}
foreach($row in (Import-Csv -LiteralPath $state)){if(-not[string]::IsNullOrWhiteSpace($row.ProjectKey)){$stateKeys[$row.ProjectKey]=$true}}
$counts=@{}
foreach($b in (Import-Csv -LiteralPath $identity.Bindings)){
    $status=(''+$b.BindingStatus).Trim().ToUpperInvariant()
    if(($status -eq 'REVIEWED' -or $status -eq 'PROVEN') -and $stateKeys.ContainsKey((''+$b.ProjectKey))){
        $au=(''+$b.AssetUuid).Trim();if(-not$counts.ContainsKey($au)){$counts[$au]=0};$counts[$au]++
    }
}
$selected=@($counts.GetEnumerator()|Where-Object{$_.Value -gt 0}|Sort-Object Value,Name|Select-Object -First 2)
if($selected.Count -lt 2){throw 'KT3.5 requires at least two authoritative assets with current state rows.'}
$assetA=''+$selected[0].Name;$assetB=''+$selected[1].Name

$outDir=Join-Path $WorkspaceRoot 'work\KT3\query_isolation_095'
$packs=Join-Path $outDir 'machine_packs'
if(Test-Path -LiteralPath $outDir){Remove-Item -LiteralPath $outDir -Recurse -Force}
New-Item -ItemType Directory -Force -Path $outDir|Out-Null

$builder=Join-Path $ExporterHome 'tools\python\BuildMachinePacks.py'
$boundary=Join-Path $outDir 'PHYSICAL_ASSET_BOUNDARY.json'
$buildArgs=@($py.Prefix)+@($builder,'--factory-export',$factory,'--state',$state,'--out-root',$packs,
    '--physical-registry',$identity.Registry,'--physical-bindings',$identity.Bindings,'--boundary-report',$boundary,
    '--asset',$assetA,'--asset',$assetB)
if(Test-Path -LiteralPath $canonical -PathType Leaf){$buildArgs+=@('--canonical-metadata',$canonical)}
if(Test-Path -LiteralPath $aliases -PathType Leaf){$buildArgs+=@('--aliases',$aliases)}

Write-Host '================================================================'
Write-Host 'FACTORY EXPORTER v0.9.5.1 - KT3.5 QUERY ISOLATION FIELD AUDIT'
Write-Host ('Workspace:     '+$WorkspaceRoot)
Write-Host ('FactoryExport: '+$factory)
Write-Host ('Asset A:       '+$assetA+' (state rows '+$selected[0].Value+')')
Write-Host ('Asset B:       '+$assetB+' (state rows '+$selected[1].Value+')')
Write-Host 'Offline only. Builds two temporary authoritative Machine Packs; Siemens is not started.'
Write-Host '================================================================'
& $py.Exe @buildArgs
if($LASTEXITCODE-ne0){throw "Two-asset Machine Pack build failed, ExitCode=$LASTEXITCODE"}

$audit=Join-Path $ExporterHome 'tools\python\QueryIsolationAudit.py'
$report=Join-Path $outDir 'QUERY_ISOLATION_AUDIT.json'
$auditArgs=@($py.Prefix)+@($audit,'--packs-root',$packs,'--asset',$assetA,'--asset',$assetB,'--out',$report)
& $py.Exe @auditArgs
if($LASTEXITCODE-ne0){throw "Query isolation audit failed, ExitCode=$LASTEXITCODE. Report: $report"}
$r=Get-Content -LiteralPath $report -Raw|ConvertFrom-Json
Write-Host ''
Write-Host ('Completed:                    '+$r.Completed)
Write-Host ('ScopesVerified:               '+$r.ScopesVerified)
Write-Host ('OwnEvidenceReadable:          '+$r.OwnEvidenceReadable)
Write-Host ('CrossAssetEvidenceBlocked:    '+$r.CrossAssetEvidenceBlocked)
Write-Host ('EvidenceProbeMode:              '+$r.EvidenceProbeMode)
Write-Host ('IndexHashSwapBlocked:         '+$r.IndexHashSwapBlocked)
Write-Host ('IndexAssetSwapBlocked:        '+$r.IndexAssetSwapBlocked)
Write-Host ('ManifestAssetMismatchBlocked: '+$r.ManifestAssetMismatchBlocked)
Write-Host ('ProjectSetMismatchBlocked:    '+$r.ProjectSetMismatchBlocked)
Write-Host ('DirectAliasAsScopeBlocked:    '+$r.DirectAliasAsScopeBlocked)
Write-Host ('ReaderScopeRule:              '+$r.ReaderScopeRule)
Write-Host ('Report:                       '+$report)
if(-not[bool]$r.Completed){throw 'KT3.5 query isolation audit did not complete.'}
Write-Host 'DONE KT3.5 QUERY ISOLATION AUDIT' -ForegroundColor Green
