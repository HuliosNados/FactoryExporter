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
    foreach($c in $candidates){if(Test-Path -LiteralPath (Join-Path $c 'state.csv') -PathType Leaf){return [IO.Path]::GetFullPath($c)}}
    throw ('FactoryExport/state.csv not found. Checked: '+($candidates -join '; '))
}
function Ensure-IdentityState {
    $target=Join-Path $WorkspaceRoot 'state\physical_identity\current'
    $registry=Join-Path $target 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
    $bindings=Join-Path $target 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
    if(-not(Test-Path -LiteralPath $registry -PathType Leaf) -or -not(Test-Path -LiteralPath $bindings -PathType Leaf)){
        $prior=Join-Path $WorkspaceRoot 'state\physical_identity\authoritative_092'
        $priorRegistry=Join-Path $prior 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
        $priorBindings=Join-Path $prior 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
        if((Test-Path -LiteralPath $priorRegistry -PathType Leaf) -and (Test-Path -LiteralPath $priorBindings -PathType Leaf)){
            $seedRegistry=$priorRegistry;$seedBindings=$priorBindings
        }else{
            $seed=Join-Path $ExporterHome 'accepted_baselines\physical_identity_092'
            $seedRegistry=Join-Path $seed 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
            $seedBindings=Join-Path $seed 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
        }
        New-Item -ItemType Directory -Force -Path $target|Out-Null
        Copy-Item -LiteralPath $seedRegistry -Destination $registry -Force
        Copy-Item -LiteralPath $seedBindings -Destination $bindings -Force
    }
    return [PSCustomObject]@{Registry=$registry;Bindings=$bindings}
}

$factory=Resolve-FactoryExport -Requested $OutputRoot
$state=Join-Path $factory 'state.csv'
$identity=Ensure-IdentityState
$canonical=Join-Path $ExporterHome 'config\asset_canonical_metadata.csv'
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetBoundary.py'
$py=Find-Python3
if($null-eq$py){throw 'Python 3.9+ not found.'}
$outDir=Join-Path $WorkspaceRoot 'work\KT3\boundary_094'
New-Item -ItemType Directory -Force -Path $outDir|Out-Null
$out=Join-Path $outDir 'PHYSICAL_ASSET_BOUNDARY_AUDIT.json'
$args=@($py.Prefix)+@($tool,'--state',$state,'--registry',$identity.Registry,'--bindings',$identity.Bindings,'--out',$out)
if(Test-Path -LiteralPath $canonical -PathType Leaf){$args+=@('--canonical-metadata',$canonical)}
Write-Host '================================================================'
Write-Host 'FACTORY EXPORTER v0.9.4 - KT3.4 MACHINE PACK PHYSICAL BOUNDARY'
Write-Host ('Workspace:     '+$WorkspaceRoot)
Write-Host ('FactoryExport: '+$factory)
Write-Host 'Audit only. No Machine Pack publication and no Siemens processes.'
Write-Host '================================================================'
& $py.Exe @args
if($LASTEXITCODE-ne0){throw "Physical boundary audit failed, ExitCode=$LASTEXITCODE. Report: $out"}
$r=Get-Content -LiteralPath $out -Raw|ConvertFrom-Json
Write-Host ''
Write-Host ('Completed:            '+$r.Completed)
Write-Host ('AuthoritativeAssets:  '+$r.AuthoritativeAssets)
Write-Host ('AuthoritativeBindings:'+$r.AuthoritativeBindings)
Write-Host ('StateRows:            '+$r.StateRows)
Write-Host ('BoundStateRows:       '+$r.BoundStateRows)
Write-Host ('UnboundStateRows:     '+$r.UnboundStateRows)
Write-Host ('AssetsWithStateRows:  '+$r.AssetsWithStateRows)
Write-Host ('GroupingRule:         '+$r.GroupingRule)
Write-Host ('Report:               '+$out)
if(-not[bool]$r.Completed){throw 'KT3.4 boundary audit did not complete.'}
Write-Host 'DONE KT3.4 BOUNDARY AUDIT' -ForegroundColor Green
