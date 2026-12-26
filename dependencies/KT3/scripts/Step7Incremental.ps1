function Get-Step7IncrementalFileHash([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = $null
    try {
        $stream = [IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::ReadWrite)
        $hash = $sha.ComputeHash($stream)
        return (($hash | ForEach-Object { $_.ToString('x2') }) -join '')
    } finally {
        if ($null -ne $stream) { $stream.Dispose() }
        $sha.Dispose()
    }
}

function Write-Step7IncrementalCsvAtomic($Rows,[string]$Path) {
    $dir = Split-Path -Parent $Path
    if (-not [string]::IsNullOrWhiteSpace($dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $tmp = $Path + '.tmp'
    try {
        $arr = @($Rows)
        $csv = @($arr | ConvertTo-Csv -NoTypeInformation)
        $enc = New-Object System.Text.UTF8Encoding($true)
        [IO.File]::WriteAllLines($tmp,[string[]]$csv,$enc)
        if (Test-Path -LiteralPath $Path) { [IO.File]::Copy($tmp,$Path,$true); [IO.File]::Delete($tmp) }
        else { [IO.File]::Move($tmp,$Path) }
    } finally {
        if (Test-Path -LiteralPath $tmp) { try { [IO.File]::Delete($tmp) } catch {} }
    }
}

# Deprecated compatibility helper. v0.6.7.2 deliberately does NOT use raw STEP7 project-tree
# hashes for resume identity because STEP7 housekeeping DBF/MDX files can change simply by opening
# a project. Runtime ContentId is derived from exported Siemens aggregate sources + symbols + block metadata.
function Get-Step7StableContentInfo {
    param(
        [Parameter(Mandatory=$true)][string]$ProjectRoot,
        [Parameter(Mandatory=$true)][string]$CacheFile,
        [switch]$ForceRehash
    )

    $ProjectRoot = [IO.Path]::GetFullPath($ProjectRoot.Trim().Trim('"'))
    if (-not (Test-Path -LiteralPath $ProjectRoot)) { throw 'STEP7 ProjectRoot not found: ' + $ProjectRoot }

    $old = @{}
    if (-not $ForceRehash -and (Test-Path -LiteralPath $CacheFile)) {
        try {
            foreach ($r in @(Import-Csv -LiteralPath $CacheFile)) {
                $old[('' + $r.RelativePath).ToLowerInvariant()] = $r
            }
        } catch {}
    }

    $skip = @{'hmies'=$true;'apilog'=$true;'logs'=$true;'tmp'=$true;'temp'=$true}
    $stack = New-Object System.Collections.Stack
    $stack.Push((Get-Item -LiteralPath $ProjectRoot))
    $rows = [System.Collections.Generic.List[object]]::new()
    $hashedNow = 0
    $reused = 0
    [Int64]$totalBytes = 0

    while ($stack.Count -gt 0) {
        $d = $stack.Pop()
        foreach ($sub in $d.EnumerateDirectories()) {
            if ($skip.ContainsKey($sub.Name.ToLowerInvariant())) { continue }
            if (($sub.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
            $stack.Push($sub)
        }
        foreach ($f in $d.EnumerateFiles()) {
            if ($f.Extension -ieq '.lck' -or $f.Extension -ieq '.tmp') { continue }
            $rel = $f.FullName
            try { $rel = $f.FullName.Substring($ProjectRoot.Length).TrimStart('\') } catch {}
            $key = $rel.ToLowerInvariant()
            $ticks = $f.LastWriteTimeUtc.Ticks
            $hash = ''
            if (-not $ForceRehash -and $old.ContainsKey($key)) {
                $o = $old[$key]
                $sameLen = (('' + $o.Length) -eq ('' + $f.Length))
                $sameTicks = (('' + $o.LastWriteTimeUtcTicks) -eq ('' + $ticks))
                if ($sameLen -and $sameTicks -and -not [string]::IsNullOrWhiteSpace(('' + $o.SHA256))) {
                    $hash = '' + $o.SHA256
                    $reused++
                }
            }
            if ([string]::IsNullOrWhiteSpace($hash)) {
                $hash = Get-Step7IncrementalFileHash $f.FullName
                $hashedNow++
            }
            $totalBytes += [Int64]$f.Length
            [void]$rows.Add([PSCustomObject]@{
                RelativePath=$rel
                Length=[Int64]$f.Length
                LastWriteTimeUtcTicks=[Int64]$ticks
                SHA256=$hash
            })
        }
    }

    $ordered = @($rows | Sort-Object RelativePath)
    if ($ordered.Count -eq 0) { throw 'STEP7 stable ContentId found no project files under: ' + $ProjectRoot }
    $identityLines = @($ordered | ForEach-Object { ('' + $_.RelativePath).ToLowerInvariant() + '|' + $_.Length + '|' + $_.SHA256 })
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($identityLines -join "`n"))
        $digest = $sha.ComputeHash($bytes)
        $contentId = (($digest | ForEach-Object { $_.ToString('x2') }) -join '')
    } finally { $sha.Dispose() }

    Write-Step7IncrementalCsvAtomic $ordered $CacheFile
    return [PSCustomObject]@{
        ContentId=$contentId
        Files=$ordered.Count
        Bytes=$totalBytes
        HashedNow=$hashedNow
        ReusedHashes=$reused
        CacheFile=$CacheFile
    }
}

function Get-Step7DerivedSourceSignature {
    param([Parameter(Mandatory=$true)][string]$ExportRoot)
    $ExportRoot = [IO.Path]::GetFullPath($ExportRoot.Trim().Trim('"'))
    $files = @()
    try {
        $files = @(Get-ChildItem -LiteralPath $ExportRoot -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
            ($_.Extension -ieq '.awl' -and $_.Name -ne 'ALL_BLOCKS.awl') -or $_.Name -eq 'SYMBOL_TABLE.asc'
        })
    } catch {}
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($f in ($files | Sort-Object FullName)) {
        $rel = $f.FullName
        try { $rel = $f.FullName.Substring($ExportRoot.Length).TrimStart('\') } catch {}
        $h = Get-Step7IncrementalFileHash $f.FullName
        [void]$lines.Add(($rel.ToLowerInvariant() + '|' + $f.Length + '|' + $h))
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $b = [Text.Encoding]::UTF8.GetBytes(("DERIVED_V0672_R2`n" + (@($lines) -join "`n")))
        $d = $sha.ComputeHash($b)
        return (($d | ForEach-Object { $_.ToString('x2') }) -join '')
    } finally { $sha.Dispose() }
}

function Get-Step7ExportContentSignature {
    param([Parameter(Mandatory=$true)][string]$OutDir)
    $OutDir = [IO.Path]::GetFullPath($OutDir.Trim().Trim('"'))
    $targets = [System.Collections.Generic.List[object]]::new()
    $sourceRoot = Join-Path $OutDir 'source'
    if (Test-Path -LiteralPath $sourceRoot) {
        foreach ($f in @(Get-ChildItem -LiteralPath $sourceRoot -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -eq 'ALL_BLOCKS.awl' -or $_.Name -eq 'SYMBOL_TABLE.asc'
        })) { [void]$targets.Add($f) }
    }
    $meta = Join-Path $OutDir 'BLOCK_METADATA.csv'
    if (Test-Path -LiteralPath $meta) { [void]$targets.Add((Get-Item -LiteralPath $meta)) }
    if ($targets.Count -eq 0) { return '' }
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($f in @($targets | Sort-Object FullName)) {
        $rel = $f.FullName
        try { $rel = $f.FullName.Substring($OutDir.Length).TrimStart('\') } catch {}
        $h = Get-Step7IncrementalFileHash $f.FullName
        [void]$lines.Add(($rel.ToLowerInvariant() + '|' + $f.Length + '|' + $h))
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $b = [Text.Encoding]::UTF8.GetBytes(("STEP7_SEMANTIC_CONTENT_V2`n" + (@($lines) -join "`n")))
        $d = $sha.ComputeHash($b)
        return (($d | ForEach-Object { $_.ToString('x2') }) -join '')
    } finally { $sha.Dispose() }
}
