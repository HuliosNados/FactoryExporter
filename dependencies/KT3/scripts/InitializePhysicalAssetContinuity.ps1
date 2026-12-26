param(
    [string]$WorkspaceRoot = '',
    [string]$ProjectsRoot = '',
    [string]$ProjectsCsv = '',
    [string]$OutDir = ''
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'WorkspaceCommon.ps1')

function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}

$WorkspaceRoot=Resolve-FactoryExporterWorkspaceRoot -WorkspaceRoot $WorkspaceRoot -ExporterHome $ExporterHome
Initialize-FactoryExporterWorkspaceLayout -WorkspaceRoot $WorkspaceRoot

if([string]::IsNullOrWhiteSpace($OutDir)){
    $OutDir=Join-Path $WorkspaceRoot 'work\KT3\continuity_0931'
}else{$OutDir=FP $OutDir}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null

# Persist the accepted KT3.3a authoritative state inside the workspace so future
# exporter package upgrades do not depend on old Desktop dry-run folders.
$packageBaseline=Join-Path $ExporterHome 'accepted_baselines\physical_identity_092'
$stateBaseline=Join-Path $WorkspaceRoot 'state\physical_identity\authoritative_092'
$baselineNames=@(
    'BASELINE.json',
    'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv',
    'PROJECT_ASSET_BINDINGS_REVIEWED.csv',
    'ASSET_CANONICAL_METADATA_REVIEWED.csv'
)
foreach($name in $baselineNames){
    $src=Join-Path $packageBaseline $name
    if(-not(Test-Path -LiteralPath $src)){throw "Accepted package baseline input missing: $src"}
}
if(-not(Test-Path -LiteralPath $stateBaseline)){New-Item -ItemType Directory -Force -Path $stateBaseline|Out-Null}
foreach($name in $baselineNames){
    $src=Join-Path $packageBaseline $name
    $dst=Join-Path $stateBaseline $name
    if(-not(Test-Path -LiteralPath $dst)){Copy-Item -LiteralPath $src -Destination $dst -Force}
}

# Validate persistent workspace baseline against the accepted package manifest.
$baselineInfo=Get-Content -LiteralPath (Join-Path $packageBaseline 'BASELINE.json') -Raw|ConvertFrom-Json
foreach($prop in $baselineInfo.Files.PSObject.Properties){
    $p=Join-Path $stateBaseline $prop.Name
    if(-not(Test-Path -LiteralPath $p)){throw "Workspace authoritative baseline file missing: $p"}
    $actual=(Get-FileHash -Algorithm SHA256 -LiteralPath $p).Hash.ToLowerInvariant()
    $expected=(''+$prop.Value).ToLowerInvariant()
    if($actual -ne $expected){throw "Workspace authoritative baseline hash mismatch: $($prop.Name). Expected=$expected Actual=$actual"}
}

$registry=Join-Path $stateBaseline 'PHYSICAL_ASSET_REGISTRY_REVIEWED.csv'
$bindings=Join-Path $stateBaseline 'PROJECT_ASSET_BINDINGS_REVIEWED.csv'
$metadata=Join-Path $stateBaseline 'ASSET_CANONICAL_METADATA_REVIEWED.csv'

# ProjectsCsv is optional. When absent, build a fresh read-only discovery snapshot
# into Exporter_Folder\work so no historical dry-run folder is required.
$discoveryDir=''
if([string]::IsNullOrWhiteSpace($ProjectsCsv)){
    $ProjectsRoot=Resolve-FactoryProjectsRoot -ProjectsRoot $ProjectsRoot -WorkspaceRoot $WorkspaceRoot
    $discoveryDir=Join-Path $WorkspaceRoot 'work\KT3\discovery_current'
    if(Test-Path -LiteralPath $discoveryDir){Remove-Item -LiteralPath $discoveryDir -Recurse -Force}
    New-Item -ItemType Directory -Force -Path $discoveryDir|Out-Null
    $alias=Join-Path $ExporterHome 'config\asset_aliases.csv'
    & (Join-Path $PSScriptRoot 'DiscoverFactory.ps1') -Root $ProjectsRoot -OutDir $discoveryDir -AliasCsv $alias
    if($LASTEXITCODE -ne 0){throw "DiscoverFactory failed, ExitCode=$LASTEXITCODE"}
    $ProjectsCsv=Join-Path $discoveryDir 'PROJECTS.csv'
}else{$ProjectsCsv=FP $ProjectsCsv}

if(-not(Test-Path -LiteralPath $ProjectsCsv)){throw "ProjectsCsv not found: $ProjectsCsv"}

& (Join-Path $PSScriptRoot 'ApplyCanonicalAssetMetadata.ps1') -RegistryCsv $registry -MetadataCsv $metadata -OutDir $OutDir
if($LASTEXITCODE -ne 0){throw "Canonical metadata initialization failed, ExitCode=$LASTEXITCODE"}
& (Join-Path $PSScriptRoot 'BuildPhysicalAssetContinuitySnapshot.ps1') -ProjectsCsv $ProjectsCsv -BindingsCsv $bindings -OutDir $OutDir
if($LASTEXITCODE -ne 0){throw "Continuity snapshot initialization failed, ExitCode=$LASTEXITCODE"}

$canon=Get-Content -LiteralPath (Join-Path $OutDir 'PHYSICAL_ASSET_CANONICAL_METADATA_APPLY.json') -Raw|ConvertFrom-Json
$snap=Get-Content -LiteralPath (Join-Path $OutDir 'PROJECT_CONTINUITY_SNAPSHOT.json') -Raw|ConvertFrom-Json
$complete=([bool]$canon.Completed -and [bool]$snap.Completed)
$result=[ordered]@{
 Mode='PHYSICAL_ASSET_CONTINUITY_INIT';Completed=$complete;GeneratedUtc=(Get-Date).ToUniversalTime().ToString('o');
 WorkspaceRoot=$WorkspaceRoot;ProjectsRoot=$ProjectsRoot;ProjectsCsv=$ProjectsCsv;DiscoveryDir=$discoveryDir;OutDir=$OutDir;
 AuthoritativeBaselineDir=$stateBaseline;
 CanonicalRegistryRows=$canon.RegistryRows;CanonicalAssetsUpdated=$canon.AssetsUpdated;
 AuthoritativeBindings=$snap.AuthoritativeBindings;SnapshotRows=$snap.SnapshotRows;
 RowsWithFileSystemObjectId=$snap.RowsWithFileSystemObjectId;RowsWithDescriptorSha256=$snap.RowsWithDescriptorSha256;
 Warnings=@($snap.Warnings);SiemensRuns=0
}
$result|ConvertTo-Json -Depth 6|Out-File -Encoding UTF8 -FilePath (Join-Path $OutDir 'PHYSICAL_ASSET_CONTINUITY_INIT.json')
if(-not$complete){throw 'Physical asset continuity initialization did not complete.'}
Write-Host ''
Write-Host ('WORKSPACE: '+$WorkspaceRoot) -ForegroundColor Cyan
if(-not[string]::IsNullOrWhiteSpace($ProjectsRoot)){Write-Host ('PROJECTS:  '+$ProjectsRoot) -ForegroundColor Cyan}
Write-Host ('OUTPUT:    '+$OutDir) -ForegroundColor Cyan
Write-Host ('DONE KT3.3b INIT: '+$OutDir) -ForegroundColor Green
