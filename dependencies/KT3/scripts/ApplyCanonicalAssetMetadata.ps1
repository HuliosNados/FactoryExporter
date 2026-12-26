param(
    [Parameter(Mandatory=$true)][string]$RegistryCsv,
    [Parameter(Mandatory=$true)][string]$MetadataCsv,
    [Parameter(Mandatory=$true)][string]$OutDir
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}
$RegistryCsv=FP $RegistryCsv;$MetadataCsv=FP $MetadataCsv;$OutDir=FP $OutDir
foreach($p in @($RegistryCsv,$MetadataCsv)){if(-not(Test-Path -LiteralPath $p)){throw "Input not found: $p"}}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null
$py=$null;$prefix=@()
try{$cmd=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source;$prefix=@('-3')}}catch{}
if($null-eq$py){try{$cmd=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source}}catch{}}
if($null-eq$py){throw 'Python 3 not found'}
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetContinuity.py'
$args=@($prefix)+@($tool,'canonicalize','--registry',$RegistryCsv,'--metadata',$MetadataCsv,'--out-dir',$OutDir)
& $py @args
$code=$LASTEXITCODE
if($code-ne 0){throw "Canonical metadata apply failed, ExitCode=$code"}
Write-Host ('DONE CANONICAL ASSET METADATA: '+$OutDir) -ForegroundColor Green
