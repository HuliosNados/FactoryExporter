param(
    [Parameter(Mandatory=$true)][string]$OutputRoot,
    [Parameter(Mandatory=$true)][string]$ExporterHome,
    [string]$RunDir=''
)
$ErrorActionPreference='Stop'
function CopyIf([string]$src,[string]$dst) { if(Test-Path -LiteralPath $src){ New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst)|Out-Null; Copy-Item -LiteralPath $src -Destination $dst -Force } }
function CountStatus($rows,[string]$s){ return @($rows|Where-Object{$_.LastStatus -eq $s}).Count }
$OutputRoot=[IO.Path]::GetFullPath($OutputRoot); $ExporterHome=[IO.Path]::GetFullPath($ExporterHome)
if([string]::IsNullOrWhiteSpace($RunDir)) { $lp=Join-Path $OutputRoot 'LATEST_RUN.txt'; if(Test-Path -LiteralPath $lp){$RunDir=(''+(Get-Content -LiteralPath $lp -Raw)).Trim()} }
$handRoot=Join-Path $OutputRoot 'handoff'; New-Item -ItemType Directory -Force -Path $handRoot|Out-Null
$stamp=Get-Date -Format 'yyyyMMdd_HHmmss'
$stage=Join-Path $env:TEMP ('FactoryHandoff_'+$stamp+'_'+$PID)
if(Test-Path -LiteralPath $stage){Remove-Item -LiteralPath $stage -Recurse -Force}
New-Item -ItemType Directory -Force -Path $stage | Out-Null

# static handoff docs
$tpl=Join-Path $ExporterHome 'handoff_templates'
if(Test-Path -LiteralPath $tpl){ Copy-Item -Path (Join-Path $tpl '*') -Destination $stage -Recurse -Force }

$stateFile=Join-Path $OutputRoot 'state.csv'; $states=@(); if(Test-Path -LiteralPath $stateFile){$states=@(Import-Csv -LiteralPath $stateFile); Copy-Item -LiteralPath $stateFile -Destination (Join-Path $stage 'state.csv') -Force}
$counts=@{}; foreach($s in $states){$k=''+$s.LastStatus;if(-not $counts.ContainsKey($k)){$counts[$k]=0};$counts[$k]++}
$version='0.6.7.2'; $vf=Join-Path $ExporterHome 'config\version.json'; if(Test-Path -LiteralPath $vf){try{$version=''+((Get-Content -LiteralPath $vf -Raw|ConvertFrom-Json).version)}catch{}}
$lines=[System.Collections.Generic.List[string]]::new()
$lines.Add('# CURRENT STATE')
$lines.Add('')
$lines.Add('- Generated: '+(Get-Date))
$lines.Add('- Exporter version: '+$version)
$lines.Add('- Persistent state rows: '+$states.Count)
$lines.Add('- Output root: `'+$OutputRoot+'`')
if(-not [string]::IsNullOrWhiteSpace($RunDir)){$lines.Add('- Latest run: `'+$RunDir+'`')}
$lines.Add('')
$lines.Add('## Persistent status counts')
foreach($k in ($counts.Keys|Sort-Object)){$lines.Add('- '+$k+': '+$counts[$k])}
if(-not [string]::IsNullOrWhiteSpace($RunDir)) {
    $cov=Join-Path $RunDir 'COVERAGE_SUMMARY.txt'
    if(Test-Path -LiteralPath $cov){$lines.Add('');$lines.Add('## Latest PLC / HMI coverage');foreach($l in @(Get-Content -LiteralPath $cov)){$lines.Add($l)}}
}
$lines.Add('')
$lines.Add('## Known current gaps')
$lines.Add('- WinCC Flexible still lacks a structured automatic exporter.')
$lines.Add('- STEP7 COM inventory misses are classified by the optional v0.2 diagnostic when Python is available. Inventory absence alone is not treated as project corruption; GUI auto-open remains disabled.')
$lines.Add('- TIA V13/V14 depend on exact installed PublicAPI; do not borrow an older API hosted by a newer Portal unless field-tested.')
$lines.Add('- Stable PARTIAL results may represent inconsistent/unexportable Siemens objects rather than an exporter defect; inspect per-project summaries before changing adapters.')
$lines.Add('- Openness firewall must be prepared interactively before unattended TIA runs.')
$lines | Set-Content -LiteralPath (Join-Path $stage 'CURRENT_STATE.md') -Encoding UTF8

# last-run reports
if(-not [string]::IsNullOrWhiteSpace($RunDir) -and (Test-Path -LiteralPath $RunDir)) {
    $lr=Join-Path $stage 'LAST_RUN'; New-Item -ItemType Directory -Force -Path $lr|Out-Null
    foreach($n in @('MORNING_REPORT.txt','COVERAGE_SUMMARY.txt','COVERAGE_PROJECTS.csv','PROJECT_RESULTS.csv','MACHINE_SUMMARY.csv','RETRY_PLAN.csv','MANUAL_TODO.csv','RUN_LOG.txt','STEP7_VISIBLE_PROJECTS.csv')){CopyIf (Join-Path $RunDir $n) (Join-Path $lr $n)}
    foreach($n in @('ASSETS.csv','PROJECTS.csv','DISCOVERY_SUMMARY.json')){CopyIf (Join-Path (Join-Path $RunDir 'discovery') $n) (Join-Path (Join-Path $lr 'discovery') $n)}
    $step7Diag=Join-Path $RunDir 'STEP7_DIAGNOSTIC'
    if(Test-Path -LiteralPath $step7Diag){Copy-Item -LiteralPath $step7Diag -Destination (Join-Path $lr 'STEP7_DIAGNOSTIC') -Recurse -Force}
}
# catalog/maintenance summaries
foreach($n in @('PROJECT_CATALOG.csv','README.txt')){CopyIf (Join-Path (Join-Path $OutputRoot 'catalog') $n) (Join-Path (Join-Path $stage 'CATALOG') $n)}
foreach($n in @('STORAGE_ANALYSIS.txt','STORAGE_GENERATIONS.csv','DUPLICATE_FINGERPRINTS.csv','STATE_PATH_MISSING.csv')){CopyIf (Join-Path (Join-Path $OutputRoot 'maintenance') $n) (Join-Path (Join-Path $stage 'MAINTENANCE') $n)}

# exact exporter source
$exdst=Join-Path $stage 'exporter'; New-Item -ItemType Directory -Force -Path $exdst|Out-Null
foreach($f in @(Get-ChildItem -LiteralPath $ExporterHome -Recurse -File -ErrorAction SilentlyContinue)) {
    if($f.FullName -like (Join-Path $OutputRoot '*')){continue}
    if($f.Extension -eq '.zip'){continue}
    $rel=$f.FullName.Substring($ExporterHome.Length).TrimStart('\\')
    $target=Join-Path $exdst $rel; New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target)|Out-Null; Copy-Item -LiteralPath $f.FullName -Destination $target -Force
}
# manifest hashes
$manifest=@();foreach($f in @(Get-ChildItem -LiteralPath $stage -Recurse -File)){try{$h=Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256;$rel=$f.FullName.Substring($stage.Length).TrimStart('\\');$manifest += ($h.Hash.ToLowerInvariant()+'  '+$rel)}catch{}}
$manifest|Set-Content -LiteralPath (Join-Path $stage 'MANIFEST_SHA256.txt') -Encoding UTF8

Add-Type -AssemblyName System.IO.Compression.FileSystem
$versioned=Join-Path $handRoot ('Factory_Handoff_'+$stamp+'.zip'); $current=Join-Path $handRoot 'Factory_Handoff_CURRENT.zip'
if(Test-Path -LiteralPath $versioned){Remove-Item -LiteralPath $versioned -Force}
[IO.Compression.ZipFile]::CreateFromDirectory($stage,$versioned,[IO.Compression.CompressionLevel]::Optimal,$false)
Copy-Item -LiteralPath $versioned -Destination $current -Force
$current | Set-Content -LiteralPath (Join-Path $OutputRoot 'LATEST_HANDOFF.txt') -Encoding UTF8
# retain at most ten timestamped handoffs
$old=@(Get-ChildItem -LiteralPath $handRoot -Filter 'Factory_Handoff_20*.zip' -File|Sort-Object LastWriteTime -Descending);if($old.Count -gt 10){$old|Select-Object -Skip 10|Remove-Item -Force -ErrorAction SilentlyContinue}
Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
Write-Host ('Handoff built: '+$current) -ForegroundColor Green
