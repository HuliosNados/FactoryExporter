param(
    [Parameter(Mandatory=$true)][string]$DryRunDir,
    [Parameter(Mandatory=$true)][string]$OutDir
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}
$DryRunDir=FP $DryRunDir;$OutDir=FP $OutDir
if(-not(Test-Path -LiteralPath $DryRunDir)){throw "DryRunDir not found: $DryRunDir"}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null
$py=$null;$prefix=@()
try{$cmd=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source;$prefix=@('-3')}}catch{}
if($null-eq$py){try{$cmd=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source}}catch{}}
if($null-eq$py){throw 'Python 3 not found'}
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetReview.py'
$args=@($prefix)+@($tool,'build','--dryrun-dir',$DryRunDir,'--out-dir',$OutDir)
& $py @args
$code=$LASTEXITCODE
if($code-ne 0){throw "Physical asset review-pack build failed, ExitCode=$code"}
Write-Host ('DONE REVIEW PACK: '+$OutDir) -ForegroundColor Green
