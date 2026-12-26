param(
    [Parameter(Mandatory=$true)][string]$ReviewPackDir,
    [Parameter(Mandatory=$true)][string]$DecisionsCsv,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$RegistryCsv = '',
    [string]$BindingsCsv = ''
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}
$ReviewPackDir=FP $ReviewPackDir;$DecisionsCsv=FP $DecisionsCsv;$OutDir=FP $OutDir
if(-not(Test-Path -LiteralPath $ReviewPackDir)){throw "ReviewPackDir not found: $ReviewPackDir"}
if(-not(Test-Path -LiteralPath $DecisionsCsv)){throw "DecisionsCsv not found: $DecisionsCsv"}
if([string]::IsNullOrWhiteSpace($RegistryCsv)){$RegistryCsv=Join-Path $ExporterHome 'config\physical_assets.csv'}
if([string]::IsNullOrWhiteSpace($BindingsCsv)){$BindingsCsv=Join-Path $ExporterHome 'config\project_asset_bindings.csv'}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null
$py=$null;$prefix=@()
try{$cmd=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source;$prefix=@('-3')}}catch{}
if($null-eq$py){try{$cmd=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source}}catch{}}
if($null-eq$py){throw 'Python 3 not found'}
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetReview.py'
$args=@($prefix)+@($tool,'apply','--review-pack-dir',$ReviewPackDir,'--decisions',$DecisionsCsv,'--out-dir',$OutDir)
if(Test-Path -LiteralPath $RegistryCsv){$args+=@('--registry',(FP $RegistryCsv))}
if(Test-Path -LiteralPath $BindingsCsv){$args+=@('--bindings',(FP $BindingsCsv))}
& $py @args
$code=$LASTEXITCODE
if($code-ne 0){throw "Physical asset review apply failed, ExitCode=$code"}
Write-Host ('DONE REVIEW APPLY: '+$OutDir) -ForegroundColor Green
