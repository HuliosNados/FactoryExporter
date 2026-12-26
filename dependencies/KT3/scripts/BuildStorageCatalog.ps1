param(
    [Parameter(Mandatory=$true)][string]$OutputRoot,
    [string]$RunDir = ''
)
$ErrorActionPreference='Stop'

function SafeName([string]$s,[int]$max=100) {
    if ([string]::IsNullOrWhiteSpace($s)) { return 'unnamed' }
    foreach ($c in [IO.Path]::GetInvalidFileNameChars()) { $s=$s.Replace([string]$c,'_') }
    $s=[regex]::Replace($s,'\s+',' ').Trim().Trim('.')
    if ($s.Length -gt $max) { $s=$s.Substring(0,$max).Trim() }
    if ([string]::IsNullOrWhiteSpace($s)) { return 'unnamed' }
    return $s
}
function Category($role,$type) {
    $r=''+$role
    if ($r -eq 'TUBE_PLC_HMI') { return 'MIXED' }
    if ($r -match 'HMI') { return 'HMI' }
    if ($r -eq 'PLC' -or $r -eq 'MFL_PLC' -or $type -eq 'STEP7_CLASSIC') { return 'PLC' }
    return 'GENERIC'
}
function ResolveOutput($s,[string]$assetsRoot) {
    $p=''+$s.LastExportPath
    if (-not [string]::IsNullOrWhiteSpace($p) -and (Test-Path -LiteralPath $p)) { return $p }
    $fp=''+$s.Fingerprint
    if ($fp.Length -lt 12) { return $p }
    $fp12=$fp.Substring(0,12)
    $asset=Join-Path $assetsRoot (SafeName (''+$s.AssetId) 80)
    $projects=Join-Path $asset 'projects'
    if (-not (Test-Path -LiteralPath $projects)) { return $p }
    $hits=@()
    foreach($pd in @(Get-ChildItem -LiteralPath $projects -Directory -ErrorAction SilentlyContinue)) {
        $c=Join-Path $pd.FullName $fp12
        if (Test-Path -LiteralPath $c) { $hits += $c }
    }
    if ($hits.Count -eq 1) { return $hits[0] }
    return $p
}

$OutputRoot=[IO.Path]::GetFullPath($OutputRoot)
$stateFile=Join-Path $OutputRoot 'state.csv'
if (-not (Test-Path -LiteralPath $stateFile)) { throw 'state.csv not found: '+$stateFile }
if ([string]::IsNullOrWhiteSpace($RunDir)) {
    $lp=Join-Path $OutputRoot 'LATEST_RUN.txt'
    if (Test-Path -LiteralPath $lp) { $RunDir=(''+(Get-Content -LiteralPath $lp -Raw)).Trim() }
}
$resultsMap=@{}
if (-not [string]::IsNullOrWhiteSpace($RunDir)) {
    $rf=Join-Path $RunDir 'PROJECT_RESULTS.csv'
    if (Test-Path -LiteralPath $rf) {
        foreach($r in @(Import-Csv -LiteralPath $rf)) { $resultsMap[''+$r.ProjectKey]=$r }
    }
}
$catalog=Join-Path $OutputRoot 'catalog'
if (Test-Path -LiteralPath $catalog) { Remove-Item -LiteralPath $catalog -Recurse -Force -ErrorAction Stop }
New-Item -ItemType Directory -Force -Path $catalog | Out-Null
$assetsRoot=Join-Path $OutputRoot 'assets'
$rows=[System.Collections.Generic.List[object]]::new()
$used=@{}
foreach($s in @(Import-Csv -LiteralPath $stateFile)) {
    $key=''+$s.ProjectKey
    $r=$null
    if ($resultsMap.ContainsKey($key)) { $r=$resultsMap[$key] }
    $display=''+$s.AssetId; $role=''; $shop=''; $oem=''; $ptype=''+$s.ProjectType; $src=''+$s.ProjectPath
    if ($null -ne $r) {
        if (-not [string]::IsNullOrWhiteSpace(''+$r.AssetDisplay)) { $display=''+$r.AssetDisplay }
        $role=''+$r.Role; $shop=''+$r.Shop; $oem=''+$r.OEM
    }
    $assetLabel=SafeName (((''+$s.AssetId) + '__' + $display).Trim('_')) 55
    if ((''+$s.AssetId).ToLowerInvariant() -eq $display.ToLowerInvariant()) { $assetLabel=SafeName (''+$s.AssetId) 55 }
    $cat=Category $role $ptype
    $base=''
    try { $base=[IO.Path]::GetFileNameWithoutExtension($src) } catch {}
    if ([string]::IsNullOrWhiteSpace($base)) { $base=$key }
    $friendly=SafeName ($base+'__'+$ptype) 68
    $collisionKey=($assetLabel+'|'+$cat+'|'+$friendly).ToLowerInvariant()
    if ($used.ContainsKey($collisionKey)) {
        $suffix=$key
        if ($suffix.Length -gt 6) { $suffix=$suffix.Substring(0,6) }
        $friendly=SafeName ($friendly+'__p_'+$suffix) 76
    }
    $used[$collisionKey]=$true
    $dir=Join-Path (Join-Path (Join-Path $catalog $assetLabel) $cat) $friendly
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $resolved=ResolveOutput $s $assetsRoot
    $exists=(-not [string]::IsNullOrWhiteSpace($resolved) -and (Test-Path -LiteralPath $resolved))
    [PSCustomObject]@{
        AssetId=''+$s.AssetId;AssetDisplay=$display;Shop=$shop;OEM=$oem;Category=$cat;Role=$role;
        ProjectName=$base;ProjectType=$ptype;ProjectKey=$key;Fingerprint=''+$s.Fingerprint;
        LastStatus=''+$s.LastStatus;AlgorithmRevision=''+$s.AlgorithmRevision;ExporterVersion=''+$s.ExporterVersion;
        SourceProject=$src;StateOutputPath=''+$s.LastExportPath;ResolvedOutputPath=$resolved;OutputExists=$exists
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $dir 'PROJECT_INFO.json') -Encoding UTF8
    $resolved | Set-Content -LiteralPath (Join-Path $dir 'CURRENT_OUTPUT.txt') -Encoding UTF8
    $src | Set-Content -LiteralPath (Join-Path $dir 'SOURCE_PROJECT.txt') -Encoding UTF8
    $rows.Add([PSCustomObject]@{
        AssetId=''+$s.AssetId;AssetDisplay=$display;Category=$cat;ProjectName=$base;ProjectType=$ptype;
        Status=''+$s.LastStatus;ProjectKey=$key;Fingerprint=''+$s.Fingerprint;SourceProject=$src;
        CurrentOutput=$resolved;OutputExists=$exists;CatalogPath=$dir
    })
}
$rows | Export-Csv -LiteralPath (Join-Path $catalog 'PROJECT_CATALOG.csv') -NoTypeInformation -Encoding UTF8
@(
'FactoryExport readable catalog',
'',
'This tree is a lightweight navigation overlay. It does NOT duplicate exported XML/AWL payloads.',
'Open CURRENT_OUTPUT.txt to locate the authoritative payload under FactoryExport\\assets.',
'PROJECT_INFO.json contains ProjectKey/fingerprint/status/source path.',
'',
('Projects indexed: '+$rows.Count),
('Generated: '+(Get-Date))
) | Set-Content -LiteralPath (Join-Path $catalog 'README.txt') -Encoding UTF8
Write-Host ('Readable catalog built: '+$catalog+' | projects='+$rows.Count)
