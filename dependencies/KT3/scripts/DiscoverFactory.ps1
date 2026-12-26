param(
    [Parameter(Mandatory=$true)][string]$Root,
    [Parameter(Mandatory=$true)][string]$OutDir,
    [string]$AliasCsv = "",
    [string]$AssetFilter = ""
)

$ErrorActionPreference = "Stop"

function FullPath([string]$p) {
    $p = ("" + $p).Trim().Trim('"')
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\') }
    return [IO.Path]::GetFullPath($p)
}

function HashText([string]$Text) {
    $sha = [Security.Cryptography.SHA1]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Text)
        $hash = $sha.ComputeHash($bytes)
        return (($hash | ForEach-Object { $_.ToString("x2") }) -join "")
    } finally { $sha.Dispose() }
}

function Get-ProjectType([string]$Ext) {
    $e = $Ext.ToLowerInvariant()
    switch ($e) {
        ".s7p"    { return "STEP7_CLASSIC" }
        ".hmi"    { return "WINCC_FLEXIBLE" }
        ".ap13"   { return "TIA_V13" }
        ".ap14"   { return "TIA_V14" }
        ".ap15"   { return "TIA_V15" }
        ".ap15_1" { return "TIA_V15_1" }
        ".ap16"   { return "TIA_V16" }
        ".ap17"   { return "TIA_V17" }
        ".ap18"   { return "TIA_V18" }
        ".ap19"   { return "TIA_V19" }
        ".ap20"   { return "TIA_V20" }
        ".zap13"   { return "TIA_ARCHIVE_V13" }
        ".zap14"   { return "TIA_ARCHIVE_V14" }
        ".zap15"   { return "TIA_ARCHIVE_V15" }
        ".zap15_1" { return "TIA_ARCHIVE_V15_1" }
        ".zap16"   { return "TIA_ARCHIVE_V16" }
        ".zap17"   { return "TIA_ARCHIVE_V17" }
        ".zap18"   { return "TIA_ARCHIVE_V18" }
        ".zap19"   { return "TIA_ARCHIVE_V19" }
        ".zap20"   { return "TIA_ARCHIVE_V20" }
        default   { return "" }
    }
}

function Get-OemCode([string]$Text) {
    if ($Text -match '(?i)\bV[0-9]{6,}[A-Z]*\b') { return $matches[0].ToUpperInvariant() }
    if ($Text -match '\b[0-9]{4}_[0-9]{3}\b') { return $matches[0] }
    return ""
}

function Get-Role([string]$Rel, [string]$Type) {
    $u = $Rel.ToUpperInvariant()
    if ($u -match 'MFL HMI') { return "MFL_HMI" }
    if ($u -match 'MFL PLC') { return "MFL_PLC" }
    if ($u -match 'TUBE PLC AND HMI') { return "TUBE_PLC_HMI" }
    if ($Type -eq "STEP7_CLASSIC") { return "PLC" }
    if ($Type -eq "WINCC_FLEXIBLE") { return "HMI_WINCC_FLEX" }
    if ($Type -like "TIA_ARCHIVE_*") { return "TIA_ARCHIVE" }
    if ($Type -like "TIA_*") {
        if ($u -match '\\HMI\\| HMI\\|HMI ') { return "HMI_TIA" }
        return "TIA_PROJECT"
    }
    return "UNKNOWN"
}

function Is-ArchiveCandidate([string]$Rel) {
    if ($Rel -match '(?i)(\\|^)(previos|previous|old|backup|archive|bak|архив|копия)(\\|$)') { return $true }
    if ($Rel -match '(?i)(old version|previous version|previos version|\\[^\\]*backup[^\\]*\\|\\[^\\]*archive[^\\]*\\)') { return $true }
    if ($Rel -match '(?i)\.backup\.hmi$') { return $true }
    return $false
}

function Safe-AssetId([string]$s) {
    $x = $s.ToLowerInvariant()
    $x = [regex]::Replace($x, '[^a-z0-9]+', '_').Trim('_')
    if ([string]::IsNullOrEmpty($x)) { return "unknown" }
    if ($x.Length -gt 48) { $x = $x.Substring(0,48) }
    return $x
}

$Root = FullPath $Root
$OutDir = FullPath $OutDir
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$aliases = @{}
if (-not [string]::IsNullOrEmpty($AliasCsv) -and (Test-Path $AliasCsv)) {
    foreach ($r in (Import-Csv -Path $AliasCsv)) {
        if (-not [string]::IsNullOrEmpty($r.AssetId)) { $aliases[$r.AssetId.ToLowerInvariant()] = $r }
    }
}

# Project descriptors only. This prunes large generated/cache trees that cannot contain a project root descriptor.
$skipDirs = @{
    "FactoryExport"=$true; "exports"=$true; ".factory_exporter"=$true; ".git"=$true; ".svn"=$true;
    "SearchIndex"=$true; "Logs"=$true; "TMP"=$true; "Temp"=$true; "ApiLog"=$true; "AdditionalFiles"=$true;
    "IPI"=$true; "System"=$true; "Global"=$true; "CONN"=$true; "hOmSave7"=$true; "hrs"=$true;
    "ombstx"=$true; "omgd"=$true; "pgs"=$true; "LDBs"=$true; "meldeom"=$true
}

# Tooling/test folders can contain synthetic .s7p fixtures. They are not factory assets.
# Keep this list narrow and name-based; do not suppress ordinary dated/project folders.
function Is-IgnoredToolingDirectoryName([string]$Name) {
    if ([string]::IsNullOrWhiteSpace($Name)) { return $false }
    return ($Name -match '(?i)^(factory-copilot-astra-step7-diagnostic-task|astra_step7_diagnostic_task|step7_project_diagnostic(?:_|-|$)|diagnostic_tests(?:_|-|$)|factory_exporter_v[0-9])')
}

function Get-AssetFolderRegex([string]$filter) {
    if ([string]::IsNullOrWhiteSpace($filter)) { return $null }
    if ($filter -match '(?i)^km\s*([0-9]+)$') {
        return ('^(?:KM|КМ)\s*' + [regex]::Escape($matches[1]) + '\b')
    }
    if ($filter -match '(?i)^ns\s*([0-9]+)$') {
        return ('^(?:НС|HC|NS)\s*' + [regex]::Escape($matches[1]) + '\b')
    }
    return $null
}

function Find-ScopedAssetRoots([string]$root,[string]$filter,$skipDirs) {
    $rx = Get-AssetFolderRegex $filter
    if ($null -eq $rx) { return @((Get-Item -LiteralPath $root)) }

    $found = [System.Collections.Generic.List[object]]::new()
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    $todo = New-Object System.Collections.Stack
    $todo.Push((Get-Item -LiteralPath $root))

    while ($todo.Count -gt 0) {
        $d = $todo.Pop()
        try {
            foreach ($sub in $d.EnumerateDirectories()) {
                if (($sub.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
                if ($skipDirs.ContainsKey($sub.Name) -or (Is-IgnoredToolingDirectoryName $sub.Name)) { continue }
                if ($sub.Name -match $rx) {
                    if ($seen.Add($sub.FullName)) { $found.Add($sub) }
                    # Once the physical asset folder is found, the normal scanner will walk its subtree.
                    continue
                }
                $todo.Push($sub)
            }
        } catch {}
    }

    if ($found.Count -gt 0) {
        Write-Host ('AssetFilter=' + $filter + ': scoped discovery roots=' + $found.Count)
        foreach ($x in $found) { Write-Host ('  ' + $x.FullName) }
        return $found.ToArray()
    }

    Write-Host ('WARNING: no folder matched AssetFilter=' + $filter + '; falling back to full discovery.') -ForegroundColor Yellow
    return @((Get-Item -LiteralPath $root))
}

$rows = [System.Collections.Generic.List[object]]::new()
$errors = New-Object System.Collections.Generic.List[string]
$stack = New-Object System.Collections.Stack
$scanRoots = @(Find-ScopedAssetRoots $Root $AssetFilter $skipDirs)
foreach ($sr in $scanRoots) { $stack.Push($sr) }

while ($stack.Count -gt 0) {
    $dir = $stack.Pop()
    try {
        foreach ($sub in $dir.EnumerateDirectories()) {
            try {
                if (($sub.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
                if ($skipDirs.ContainsKey($sub.Name) -or (Is-IgnoredToolingDirectoryName $sub.Name)) { continue }
                $stack.Push($sub)
            } catch {}
        }

        foreach ($f in $dir.EnumerateFiles()) {
            $type = Get-ProjectType $f.Extension
            if ([string]::IsNullOrEmpty($type)) { continue }

            $rel = $f.FullName.Substring($Root.Length).TrimStart('\')
            $parts = $rel -split '\\'
            $shop = ""
            if ($parts.Count -gt 0) { $shop = $parts[0] }

            $assetId = ""
            $display = ""
            $vendor = ""
            $family = ""
            $confidence = "LOW"

            # Italian rewinder asset markers (НС14/НС 14/НС17...) have priority over package names such as "НС КМ130 ...".
            foreach ($part in $parts) {
                if ($part -match '^(?:НС|HC)\s*([0-9]+)\b') {
                    $n = [int]$matches[1]
                    $assetId = "ns" + $n
                    $display = "NS" + $n
                    $vendor = "MFL"
                    $family = "mfl_rewinder"
                    $confidence = "HIGH"
                    break
                }
            }

            if ([string]::IsNullOrEmpty($assetId)) {
                foreach ($part in $parts) {
                    if ($part -match '^(?:KM|КМ)\s*([0-9]+)\b') {
                        $n = [int]$matches[1]
                        $assetId = "km" + $n
                        $display = "KM" + $n
                        $confidence = "HIGH"
                        if ($n -eq 134) { $vendor = "SKET"; $family = "sket_rope_machine" }
                        elseif ($n -eq 68 -or $n -eq 69) { $family = "km68_69_multi_oem" }
                        break
                    }
                }
            }

            if ([string]::IsNullOrEmpty($assetId)) {
                $base = [IO.Path]::GetFileNameWithoutExtension($f.Name)
                $assetId = "project_" + (Safe-AssetId $base)
                $display = $base
                $family = "unresolved"
                $confidence = "LOW"
            }

            if ($aliases.ContainsKey($assetId.ToLowerInvariant())) {
                $a = $aliases[$assetId.ToLowerInvariant()]
                if (-not [string]::IsNullOrEmpty($a.DisplayName)) { $display = $a.DisplayName }
                if (-not [string]::IsNullOrEmpty($a.OEM)) { $vendor = $a.OEM }
                if (-not [string]::IsNullOrEmpty($a.Family)) { $family = $a.Family }
            }

            $package = ""
            if ($parts.Count -ge 2) { $package = $parts[1] }
            elseif ($parts.Count -eq 1) { $package = $parts[0] }

            $projectName = [IO.Path]::GetFileNameWithoutExtension($f.Name)
            $key = (HashText $rel.ToLowerInvariant()).Substring(0,16)
            $archive = Is-ArchiveCandidate $rel
            if ($type -like "TIA_ARCHIVE_*") { $archive = $true }
            $code = Get-OemCode $rel
            $role = Get-Role $rel $type

            $rows.Add([PSCustomObject]@{
                ProjectKey = $key
                AssetId = $assetId
                AssetDisplay = $display
                Shop = $shop
                SourcePackage = $package
                OEM = $vendor
                Family = $family
                Role = $role
                ProjectType = $type
                ProjectName = $projectName
                Extension = $f.Extension.ToLowerInvariant()
                OEMCode = $code
                ArchiveCandidate = $archive
                Confidence = $confidence
                ProjectPath = $f.FullName
                ProjectRoot = $f.DirectoryName
                RelativePath = $rel
                LastWriteTimeUtc = $f.LastWriteTimeUtc.ToString("o")
                Bytes = $f.Length
            })
        }
    } catch {
        $errors.Add(($dir.FullName + " | " + $_.Exception.Message))
    }
}

if (-not [string]::IsNullOrWhiteSpace($AssetFilter)) {
    $filteredRows = @($rows | Where-Object { $_.AssetId -ieq $AssetFilter -or $_.AssetDisplay -ieq $AssetFilter })
    $rows = [System.Collections.Generic.List[object]]::new()
    foreach ($fr in $filteredRows) { $rows.Add($fr) }
}

$projectCsv = Join-Path $OutDir "PROJECTS.csv"
$rows | Sort-Object Shop,AssetId,ProjectType,RelativePath | Export-Csv -NoTypeInformation -Encoding UTF8 -Path $projectCsv

$assetRows = [System.Collections.Generic.List[object]]::new()
foreach ($g in ($rows | Group-Object AssetId | Sort-Object Name)) {
    $first = $g.Group | Select-Object -First 1
    $types = @($g.Group | Select-Object -ExpandProperty ProjectType -Unique | Sort-Object)
    $roles = @($g.Group | Select-Object -ExpandProperty Role -Unique | Sort-Object)
    $codes = @($g.Group | Where-Object { -not [string]::IsNullOrEmpty($_.OEMCode) } | Select-Object -ExpandProperty OEMCode -Unique | Sort-Object)
    $assetRows.Add([PSCustomObject]@{
        AssetId = $g.Name
        DisplayName = $first.AssetDisplay
        Shop = $first.Shop
        OEM = $first.OEM
        Family = $first.Family
        ProjectCount = $g.Count
        ActiveCandidateCount = @($g.Group | Where-Object { $_.ArchiveCandidate -ne $true }).Count
        ProjectTypes = ($types -join ";")
        Roles = ($roles -join ";")
        OEMCodes = ($codes -join ";")
        Confidence = $first.Confidence
    })
}
$assetCsv = Join-Path $OutDir "ASSETS.csv"
$assetRows | Export-Csv -NoTypeInformation -Encoding UTF8 -Path $assetCsv

if ($errors.Count -gt 0) {
    $errors | Out-File -Encoding UTF8 -FilePath (Join-Path $OutDir "SCAN_ERRORS.txt")
}

$summary = [PSCustomObject]@{
    Generated = (Get-Date).ToString("o")
    Root = $Root
    Projects = $rows.Count
    Assets = $assetRows.Count
    Step7Classic = @($rows | Where-Object {$_.ProjectType -eq "STEP7_CLASSIC"}).Count
    WinCCFlexible = @($rows | Where-Object {$_.ProjectType -eq "WINCC_FLEXIBLE"}).Count
    TIA = @($rows | Where-Object {$_.ProjectType -like "TIA_*"}).Count
    ArchiveCandidates = @($rows | Where-Object {$_.ArchiveCandidate -eq $true}).Count
    ScanErrors = $errors.Count
}
$summary | ConvertTo-Json -Depth 4 | Out-File -Encoding UTF8 -FilePath (Join-Path $OutDir "DISCOVERY_SUMMARY.json")

Write-Host ("Discovery complete. Projects=" + $rows.Count + " Assets=" + $assetRows.Count)
Write-Host ("PROJECTS.csv: " + $projectCsv)
Write-Host ("ASSETS.csv:   " + $assetCsv)
exit 0
