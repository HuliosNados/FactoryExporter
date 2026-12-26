param(
    [Parameter(Mandatory=$true)][string]$ProjectsCsv,
    [Parameter(Mandatory=$true)][string]$RegistryCsv,
    [Parameter(Mandatory=$true)][string]$BindingsCsv,
    [Parameter(Mandatory=$true)][string]$SnapshotCsv,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$DecisionsCsv=''
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}
$ProjectsCsv=FP $ProjectsCsv;$RegistryCsv=FP $RegistryCsv;$BindingsCsv=FP $BindingsCsv;$SnapshotCsv=FP $SnapshotCsv;$OutDir=FP $OutDir
foreach($p in @($ProjectsCsv,$RegistryCsv,$BindingsCsv,$SnapshotCsv)){if(-not(Test-Path -LiteralPath $p)){throw "Input not found: $p"}}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null
$py=$null;$prefix=@()
try{$cmd=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source;$prefix=@('-3')}}catch{}
if($null-eq$py){try{$cmd=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source}}catch{}}
if($null-eq$py){throw 'Python 3 not found'}
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetContinuity.py'
$seen=(Get-Date).ToUniversalTime().ToString('o')
$args=@($prefix)+@($tool,'reconcile','--projects',$ProjectsCsv,'--registry',$RegistryCsv,'--bindings',$BindingsCsv,'--snapshot',$SnapshotCsv,'--out-dir',$OutDir,'--seen-utc',$seen)
if(-not[string]::IsNullOrWhiteSpace($DecisionsCsv)){$DecisionsCsv=FP $DecisionsCsv;if(-not(Test-Path -LiteralPath $DecisionsCsv)){throw "DecisionsCsv not found: $DecisionsCsv"};$args+=@('--decisions',$DecisionsCsv)}
& $py @args
$code=$LASTEXITCODE
if($code-ne 0){throw "Physical asset continuity reconcile failed, ExitCode=$code"}
Write-Host ('DONE CONTINUITY RECONCILE: '+$OutDir) -ForegroundColor Green
