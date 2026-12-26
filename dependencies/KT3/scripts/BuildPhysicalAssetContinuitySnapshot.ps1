param(
    [Parameter(Mandatory=$true)][string]$ProjectsCsv,
    [Parameter(Mandatory=$true)][string]$BindingsCsv,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$PriorSnapshotCsv=''
)
$ErrorActionPreference='Stop'
$ExporterHome=Split-Path -Parent $PSScriptRoot
function FP([string]$p){$p=(''+$p).Trim().Trim('"');return [IO.Path]::GetFullPath($p)}
$ProjectsCsv=FP $ProjectsCsv;$BindingsCsv=FP $BindingsCsv;$OutDir=FP $OutDir
foreach($p in @($ProjectsCsv,$BindingsCsv)){if(-not(Test-Path -LiteralPath $p)){throw "Input not found: $p"}}
New-Item -ItemType Directory -Force -Path $OutDir|Out-Null
$py=$null;$prefix=@()
try{$cmd=Get-Command py.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source;$prefix=@('-3')}}catch{}
if($null-eq$py){try{$cmd=Get-Command python.exe -ErrorAction SilentlyContinue;if($null-ne$cmd){$py=$cmd.Source}}catch{}}
if($null-eq$py){throw 'Python 3 not found'}
$tool=Join-Path $ExporterHome 'tools\python\PhysicalAssetContinuity.py'
$seen=(Get-Date).ToUniversalTime().ToString('o')
$args=@($prefix)+@($tool,'snapshot','--projects',$ProjectsCsv,'--bindings',$BindingsCsv,'--out-dir',$OutDir,'--seen-utc',$seen)
if(-not[string]::IsNullOrWhiteSpace($PriorSnapshotCsv)){$PriorSnapshotCsv=FP $PriorSnapshotCsv;if(-not(Test-Path -LiteralPath $PriorSnapshotCsv)){throw "PriorSnapshotCsv not found: $PriorSnapshotCsv"};$args+=@('--prior-snapshot',$PriorSnapshotCsv)}
& $py @args
$code=$LASTEXITCODE
if($code-ne 0){throw "Physical asset continuity snapshot failed, ExitCode=$code"}
Write-Host ('DONE CONTINUITY SNAPSHOT: '+$OutDir) -ForegroundColor Green
