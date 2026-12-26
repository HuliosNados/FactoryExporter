param(
    [Parameter(Mandatory=$true)][string]$OutputRoot,
    [switch]$Apply,
    [int]$MinAgeDays=7,
    [string]$ReportDir=''
)
$ErrorActionPreference='Stop'
function DirSize([string]$p) {
    $sum=0L
    try { foreach($f in [IO.Directory]::EnumerateFiles($p,'*',[IO.SearchOption]::AllDirectories)) { try{$sum += (Get-Item -LiteralPath $f).Length}catch{} } } catch {}
    return $sum
}
function Norm([string]$p) { try{return [IO.Path]::GetFullPath($p).TrimEnd('\\').ToLowerInvariant()}catch{return (''+$p).TrimEnd('\\').ToLowerInvariant()} }
$OutputRoot=[IO.Path]::GetFullPath($OutputRoot)
$stateFile=Join-Path $OutputRoot 'state.csv'
$assets=Join-Path $OutputRoot 'assets'
if (-not (Test-Path -LiteralPath $stateFile)) { throw 'state.csv not found.' }
if (-not (Test-Path -LiteralPath $assets)) { throw 'assets folder not found.' }
if ([string]::IsNullOrWhiteSpace($ReportDir)) { $ReportDir=Join-Path $OutputRoot 'maintenance' }
New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null
$refs=@{}
$states=@(Import-Csv -LiteralPath $stateFile)
foreach($s in $states) { if (-not [string]::IsNullOrWhiteSpace(''+$s.LastExportPath)) { $refs[(Norm $s.LastExportPath)]=$true } }
$items=[System.Collections.Generic.List[object]]::new()
$stale=[System.Collections.Generic.List[object]]::new()
foreach($asset in @(Get-ChildItem -LiteralPath $assets -Directory -ErrorAction SilentlyContinue)) {
    $projects=Join-Path $asset.FullName 'projects'; if(-not(Test-Path -LiteralPath $projects)){continue}
    foreach($pd in @(Get-ChildItem -LiteralPath $projects -Directory -ErrorAction SilentlyContinue)) {
        foreach($gen in @(Get-ChildItem -LiteralPath $pd.FullName -Directory -ErrorAction SilentlyContinue)) {
            # Generation dirs in current layout are fingerprint prefixes. Ignore non-generation maintenance dirs.
            if ($gen.Name -notmatch '^[0-9a-fA-F]{8,64}$') { continue }
            $n=Norm $gen.FullName; $current=$refs.ContainsKey($n); $size=DirSize $gen.FullName
            $ageDays=[math]::Floor(((Get-Date)-$gen.LastWriteTime).TotalDays); $safe=((-not $current) -and $ageDays -ge $MinAgeDays)
            $o=[PSCustomObject]@{Asset=$asset.Name;ProjectDir=$pd.Name;Generation=$gen.Name;Path=$gen.FullName;ReferencedByState=$current;AgeDays=$ageDays;SafeToDelete=$safe;Bytes=$size;MB=[math]::Round($size/1MB,2)}
            $items.Add($o); if(-not $current){$stale.Add($o)}
        }
    }
}
$items | Export-Csv -LiteralPath (Join-Path $ReportDir 'STORAGE_GENERATIONS.csv') -NoTypeInformation -Encoding UTF8
$dup=@($states | Group-Object Fingerprint | Where-Object {$_.Name -and $_.Count -gt 1} | ForEach-Object {
    [PSCustomObject]@{Fingerprint=$_.Name;Count=$_.Count;Projects=(($_.Group | ForEach-Object {$_.ProjectPath}) -join ' | ')}
})
$dup | Export-Csv -LiteralPath (Join-Path $ReportDir 'DUPLICATE_FINGERPRINTS.csv') -NoTypeInformation -Encoding UTF8
$missing=@($states | Where-Object {-not [string]::IsNullOrWhiteSpace(''+$_.LastExportPath) -and -not (Test-Path -LiteralPath $_.LastExportPath)} | Select-Object ProjectKey,AssetId,ProjectType,LastStatus,Fingerprint,LastExportPath,ProjectPath)
$missing | Export-Csv -LiteralPath (Join-Path $ReportDir 'STATE_PATH_MISSING.csv') -NoTypeInformation -Encoding UTF8
$staleBytes=0L; foreach($x in $stale){$staleBytes += [int64]$x.Bytes}
$safeDelete=@($stale|Where-Object{$_.SafeToDelete}); $safeBytes=0L; foreach($x in $safeDelete){$safeBytes += [int64]$x.Bytes}
@(
'STORAGE ANALYSIS',
('Generated: '+(Get-Date)),
('Current state rows: '+$states.Count),
('Generation folders found: '+$items.Count),
('Unreferenced stale generations: '+$stale.Count),
('Potential reclaim (all unreferenced): '+[math]::Round($staleBytes/1MB,1)+' MB'),
('Safe-to-delete now (age >= '+$MinAgeDays+' days): '+$safeDelete.Count+' generations / '+[math]::Round($safeBytes/1MB,1)+' MB'),
('Duplicate fingerprints in state: '+$dup.Count),
('State output paths currently missing: '+$missing.Count),
('Mode: '+$(if($Apply){'APPLY'}else{'DRY RUN'}))
) | Set-Content -LiteralPath (Join-Path $ReportDir 'STORAGE_ANALYSIS.txt') -Encoding UTF8
if($Apply) {
    $lock=Join-Path $OutputRoot 'NIGHTLY.lock'
    if(Test-Path -LiteralPath $lock){ throw 'Refusing cleanup while NIGHTLY.lock exists.' }
    foreach($x in $safeDelete) {
        $p=''+$x.Path
        if($refs.ContainsKey((Norm $p))){continue}
        if(-not (Norm $p).StartsWith((Norm $assets)+'\\')){throw 'Safety stop: path escaped assets: '+$p}
        Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction Stop
    }
    Write-Host ('Cleanup complete. Removed safe stale generations='+$safeDelete.Count+' estimated='+[math]::Round($safeBytes/1MB,1)+' MB') -ForegroundColor Green
} else {
    Write-Host ('Dry run only. Stale generations='+$stale.Count+'; safe now='+$safeDelete.Count+'; potential all='+[math]::Round($staleBytes/1MB,1)+' MB') -ForegroundColor Cyan
}
Write-Host ('Report: '+(Join-Path $ReportDir 'STORAGE_ANALYSIS.txt'))
