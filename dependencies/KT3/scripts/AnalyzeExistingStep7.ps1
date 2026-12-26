param([string]$Root)
$ErrorActionPreference="Stop"
$target=Read-Host "Paste path to exported STEP7 project folder (folder that contains S7-Programm etc.)"
$target=(""+$target).Trim().Trim('"')
if(-not (Test-Path $target)){Write-Host "Path not found: $target" -ForegroundColor Red; exit 2}
$out=Join-Path $target "analysis_v0.5.1"
New-Item -ItemType Directory -Force -Path $out | Out-Null
& (Join-Path $Root "scripts\BuildDerivedIndexes.ps1") -ExportRoot $target -OutDir $out
exit $LASTEXITCODE
