param(
    [Parameter(Mandatory=$true)][string]$ProjectsRoot,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$RegistryCsv = '',
    [string]$BindingsCsv = '',
    [string]$PrefixConfigCsv = ''
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}
$ProjectsRoot=FP $ProjectsRoot;$OutDir=FP $OutDir
if(-not(Test-Path -LiteralPath $ProjectsRoot)){throw "ProjectsRoot not found: $ProjectsRoot"}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null
$discovery=Join-Path $OutDir 'discovery'
New-Item -ItemType Directory -Force -Path $discovery|Out-Null
$discover=Join-Path $PSScriptRoot 'DiscoverFactory.ps1'
$alias=Join-Path $ExporterHome 'config\asset_aliases.csv'
& $discover -Root $ProjectsRoot -OutDir $discovery -AliasCsv $alias
if($LASTEXITCODE -ne 0){throw "DiscoverFactory failed, ExitCode=$LASTEXITCODE"}
$projectsCsv=Join-Path $discovery 'PROJECTS.csv'
if(-not(Test-Path -LiteralPath $projectsCsv)){throw 'PROJECTS.csv was not produced'}
$py=$null;$prefix=@()
try{$cmd=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source;$prefix=@('-3')}}catch{}
if($null-eq$py){try{$cmd=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source}}catch{}}
if($null-eq$py){throw 'Python 3 not found'}
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetRegistry.py'
$args=@($prefix)+@($tool,'--projects',$projectsCsv,'--out-dir',$OutDir)
if([string]::IsNullOrWhiteSpace($RegistryCsv)){$RegistryCsv=Join-Path $ExporterHome 'config\physical_assets.csv'}
if([string]::IsNullOrWhiteSpace($BindingsCsv)){$BindingsCsv=Join-Path $ExporterHome 'config\project_asset_bindings.csv'}
if(Test-Path -LiteralPath $RegistryCsv){$args+=@('--registry',(FP $RegistryCsv))}
if(Test-Path -LiteralPath $BindingsCsv){$args+=@('--bindings',(FP $BindingsCsv))}
if([string]::IsNullOrWhiteSpace($PrefixConfigCsv)){$PrefixConfigCsv=Join-Path $ExporterHome 'config\physical_asset_prefixes.csv'}
if(Test-Path -LiteralPath $PrefixConfigCsv){$args+=@('--prefix-config',(FP $PrefixConfigCsv))}
& $py @args
$code=$LASTEXITCODE
if($code-ne 0){throw "Physical asset dry-run failed, ExitCode=$code"}
Write-Host ('DONE: '+$OutDir) -ForegroundColor Green
