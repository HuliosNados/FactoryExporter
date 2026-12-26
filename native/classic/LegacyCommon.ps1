# Narrow GUI contract and exact project identity. Dot-sourcing performs no COM call.
function Repair-LegacyPrivatePython {
    # Windows PowerShell 5.1 does not wait for GUI-subsystem pythonw.exe or capture
    # its stdout/$LASTEXITCODE when invoking the Python completion gate.
    if ([string]::IsNullOrWhiteSpace($env:FACTORY_PRIVATE_PYTHON)) { return }
    $fileName = [IO.Path]::GetFileName($env:FACTORY_PRIVATE_PYTHON)
    if ($fileName -match '^pythonw((?:\d+(?:\.\d+)*)?)\.exe$') {
        $parent = Split-Path $env:FACTORY_PRIVATE_PYTHON -Parent
        if ($parent) {
            $candidate = Join-Path $parent ('python' + $Matches[1] + '.exe')
            if ([IO.File]::Exists($candidate)) { $env:FACTORY_PRIVATE_PYTHON = $candidate }
        }
    }
}
Repair-LegacyPrivatePython

function Normalize-LegacyPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path) -or $Path -notmatch '^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+(?:[\\/]|$))') { throw 'LEGACY_ABSOLUTE_PATH_REQUIRED' }
    return ([IO.Path]::GetFullPath($Path)).TrimEnd('\').ToLowerInvariant()
}

function Assert-LegacyNoLinks([string]$Path) {
    $current=[IO.Path]::GetFullPath($Path)
    while ($current) {
        if (Test-Path -LiteralPath $current) {
            $item=Get-Item -LiteralPath $current -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'LEGACY_LINK_PATH_REFUSED' }
        }
        $parent=[IO.Directory]::GetParent($current)
        if ($null -eq $parent -or $parent.FullName -eq $current) { break }
        $current=$parent.FullName
    }
}

function ConvertTo-LegacyExtendedPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $Path }
    if ($Path.StartsWith('\\?\')) { return $Path }
    $normalized = $Path.Replace('/','\')
    if ($normalized -notmatch '^(?:[A-Za-z]:\\|\\\\)') {
        $normalized = [IO.Path]::GetFullPath($normalized)
    } elseif ($normalized.Length -lt 240 -and ($normalized.Contains('\.\') -or $normalized.Contains('\..\') -or $normalized.EndsWith('\.') -or $normalized.EndsWith('\..'))) {
        $normalized = [IO.Path]::GetFullPath($normalized)
    }
    if ($normalized.StartsWith('\\')) {
        $rest = $normalized.Substring(2) -replace '\\{2,}','\'
        return '\\?\UNC\' + $rest
    }
    $clean = $normalized.Substring(0,2) + ($normalized.Substring(2) -replace '\\{2,}','\')
    return '\\?\' + $clean
}

function Ensure-LegacyDirectory([string]$Path) {
    # Creates missing parent directories via the Win32 extended-length prefix so
    # Windows hosts with LongPathsEnabled=0 do not fail at 248 characters.
    if ([string]::IsNullOrWhiteSpace($Path)) { return }
    $extended = ConvertTo-LegacyExtendedPath $Path
    [IO.Directory]::CreateDirectory($extended) | Out-Null
}

function Write-Step7JsonAtomic($obj,[string]$path,[int]$depth=8) {
    $target=ConvertTo-LegacyExtendedPath $path
    $lastSlash=$target.LastIndexOf('\')
    $directory=if ($lastSlash -gt 4) { $target.Substring(0,$lastSlash) } else { '' }
    if ($directory) { [IO.Directory]::CreateDirectory($directory) | Out-Null }
    $tag=[Guid]::NewGuid().ToString('N').Substring(0,16)
    $tmp=$directory+'\'+$tag+'.tmp'
    $backup=$directory+'\'+$tag+'.bak'
    try {
        [IO.File]::WriteAllText($tmp,($obj | ConvertTo-Json -Depth $depth),[Text.UTF8Encoding]::new($true))
        for ($attempt=0; $attempt -lt 20; $attempt++) {
            try {
                if ([IO.File]::Exists($target)) { [IO.File]::Replace($tmp,$target,$backup,$true) }
                else { [IO.File]::Move($tmp,$target) }
                return
            } catch [IO.IOException] {
                $code=$_.Exception.GetBaseException().HResult -band 0xffff
                if ($code -notin (32,33) -or $attempt -eq 19) { throw }
                Start-Sleep -Milliseconds 50
            }
        }
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
        if ([IO.File]::Exists($backup)) { [IO.File]::Delete($backup) }
    }
}

function Write-Step7RunJsonAtomic($Object,[string]$Path) {
    # Long-path-safe atomic writer matching Step7RunSafety.ps1 depth=10 semantics.
    Write-Step7JsonAtomic $Object $Path 10
}

function Read-LegacySharedJson([string]$Path) {
    $extended=ConvertTo-LegacyExtendedPath $Path
    $stream=[IO.File]::Open($extended,[IO.FileMode]::Open,[IO.FileAccess]::Read,
        ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    try {
        # Default to UTF-8 (no BOM) while auto-detecting UTF-8 BOM and UTF-16 BOM so
        # paths in Cyrillic, German, Italian, CJK, etc. are never decoded as ANSI/CP1251.
        $reader=[IO.StreamReader]::new($stream,[Text.UTF8Encoding]::new($false),$true)
        try { return ($reader.ReadToEnd() | ConvertFrom-Json) }
        finally { $reader.Dispose() }
    } finally { $stream.Dispose() }
}

function Assert-LegacyOutputTree([string]$Path,[int]$MaxEntries=200000,[int]$MaxDepth=128) {
    # Inspect every existing descendant before supervisor bootstrap can write.
    # Enumerate one directory at a time; check attributes before queueing any
    # child, so junctions/symlinks (including files) are never followed.
    if ($MaxEntries -lt 1 -or $MaxDepth -lt 1) { throw 'LEGACY_OUTPUT_TREE_LIMIT' }
    Assert-LegacyNoLinks $Path
    $extendedPath=ConvertTo-LegacyExtendedPath ([IO.Path]::GetFullPath($Path))
    try { $attributes=[IO.File]::GetAttributes($extendedPath) }
    catch [IO.FileNotFoundException] { return }
    catch [IO.DirectoryNotFoundException] { return }
    if (($attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'LEGACY_OUTPUT_REPARSE_REFUSED' }
    if (($attributes -band [IO.FileAttributes]::Directory) -eq 0) { throw 'LEGACY_OUTPUT_DIRECTORY_REQUIRED' }
    $stack=[System.Collections.Generic.Stack[object]]::new()
    $stack.Push([PSCustomObject]@{Path=$extendedPath;Depth=0})
    $seen=0
    while ($stack.Count -gt 0) {
        $current=$stack.Pop()
        $directory=[IO.DirectoryInfo]::new($current.Path)
        if (([IO.File]::GetAttributes($current.Path) -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'LEGACY_OUTPUT_REPARSE_REFUSED' }
        foreach ($entry in $directory.EnumerateFileSystemInfos()) {
            $seen++
            if ($seen -gt $MaxEntries) { throw 'LEGACY_OUTPUT_TREE_LIMIT' }
            $entryAttributes=$entry.Attributes
            if (($entryAttributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'LEGACY_OUTPUT_REPARSE_REFUSED' }
            if (($entryAttributes -band [IO.FileAttributes]::Directory) -ne 0) {
                if ($current.Depth -ge $MaxDepth) { throw 'LEGACY_OUTPUT_TREE_LIMIT' }
                $stack.Push([PSCustomObject]@{Path=$entry.FullName;Depth=($current.Depth+1)})
            }
        }
    }
}

function Assert-LegacyEnginePins([string]$Engine,[string]$PinsFile) {
    $pins=Read-LegacySharedJson $PinsFile
    if ($pins.schema -cne 'factory-classic-legacy-engine-v1') { throw 'LEGACY_ENGINE_PINS_SCHEMA' }
    foreach ($p in $pins.files.PSObject.Properties) {
        $path=Join-Path $Engine $p.Name
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $p.Value) { throw ('LEGACY_ENGINE_PIN_CHANGED:'+ $p.Name) }
    }
}

function Initialize-LegacyTarget([string]$ProjectPath,[string]$ExpectedLogPath) {
    $source=Normalize-LegacyPath $ProjectPath
    $expected=Normalize-LegacyPath $ExpectedLogPath
    if ([IO.Path]::GetExtension($source) -ine '.s7p' -or ($expected -cne $source -and $expected -cne (Normalize-LegacyPath (Split-Path $source -Parent)))) { throw 'LEGACY_SOURCE_LOGPATH_MISMATCH' }
    if ($expected -cne $source) {
        # A directory COM alias identifies a source only when it contains one
        # immediate project file. Never search recursively or guess by name.
        $candidates=@()
        $directory=[IO.DirectoryInfo]::new((Split-Path $ProjectPath -Parent))
        foreach ($file in $directory.EnumerateFiles('*.s7p',[IO.SearchOption]::TopDirectoryOnly)) {
            if ($file.Extension -ine '.s7p') { continue }
            $candidates += Normalize-LegacyPath $file.FullName
            if ($candidates.Count -gt 1) { throw 'LEGACY_DIRECTORY_LOGPATH_AMBIGUOUS' }
        }
        if ($candidates.Count -ne 1 -or $candidates[0] -cne $source) { throw 'LEGACY_DIRECTORY_LOGPATH_SOURCE_MISMATCH' }
    }
    $script:LegacyExpectedLogPath=$expected
    $script:LegacyRequestedPath=$source
}

function Resolve-Step7ProjectCommon($sim,[string]$ProjectPath,[string]$ProjectName,[bool]$IncludeSample=$false) {
    if ((Normalize-LegacyPath $ProjectPath) -cne $script:LegacyRequestedPath) { throw 'LEGACY_RESOLVE_SOURCE_CHANGED' }
    $found=@();$sample=@();$complete=$true;$count=0
    try { $projects=$sim.Projects;$count=[int]$projects.Count } catch { $complete=$false }
    for ($index=1;$index -le $count;$index++) {
        try {
            $project=$projects.Item($index)
            $name=''+$project.Name;$logPath=''+$project.LogPath
            $normalized=Normalize-LegacyPath $logPath
            if ($IncludeSample -and $sample.Count -lt 12) { $sample += [PSCustomObject]@{Index=$index;Name=$name;LogPath=$logPath;Score=0} }
            if ($normalized -ceq $script:LegacyExpectedLogPath) { $found += [PSCustomObject]@{Index=$index;Name=$name;LogPath=$logPath;Score=1000;Object=$project;ResolutionMode='EXACT_UNIQUE_LOGPATH'} }
        } catch { $complete=$false }
    }
    $selected=$null
    if ($complete -and $found.Count -eq 1) { $selected=$found[0] }
    return [PSCustomObject]@{Match=$selected;Sample=@($sample);VisibleCount=$count;Complete=$complete;ExactCount=$found.Count}
}

function Resolve-Step7ProjectAtIndexCommon {
    param($sim,[int]$ProjectIndex,[string]$ProjectPath,[string]$ProjectName,[string]$ProjectLogPath='')
    if ($ProjectLogPath -and (Normalize-LegacyPath $ProjectLogPath) -cne $script:LegacyExpectedLogPath) { throw 'LEGACY_DIRECT_LOGPATH_CHANGED' }
    # An ordinal is only a hint. Scan again to detect changed order and duplicate paths.
    $resolved=Resolve-Step7ProjectCommon $sim $ProjectPath $ProjectName $true
    $valid=($null -ne $resolved.Match)
    $actualName='';$actualLog='';$actualIndex=0
    if ($valid) { $actualName=$resolved.Match.Name;$actualLog=$resolved.Match.LogPath;$actualIndex=$resolved.Match.Index }
    return [PSCustomObject]@{Valid=$valid;Reason=$(if($valid){'EXACT_UNIQUE_LOGPATH'}else{'EXACT_PROJECT_ABSENT_OR_AMBIGUOUS'});VisibleCount=$resolved.VisibleCount;
        Match=$resolved.Match;Index=$actualIndex;ActualName=$actualName;ActualLogPath=$actualLog;ExpectedName=$ProjectName;ExpectedLogPath=$script:LegacyExpectedLogPath;NameMatch=($actualName -eq $ProjectName);PathMatch=$valid}
}

function Get-Step7HierarchyInventory($Project,[ValidateSet(3,4)][int]$IdentityVersion=3) {
    $entries = @(); $programs = $Project.Programs
    if ($null -eq $programs) { throw 'FATAL_PROGRAM_COLLECTION_UNAVAILABLE' }
    $programObjects = @{}
    for ($index=1; $index -le $programs.Count; $index++) {
        $program = $programs.Item($index)
        $programObjects[$index] = $program
        $entries += Get-Step7ProgramIdentity -Program $program -ProgramIndex $index -IdentityVersion $IdentityVersion
    }
    $missing = @($entries | Where-Object {[string]::IsNullOrWhiteSpace($_.ProgramInstanceId)})
    $duplicateGroups = @($entries | Where-Object {-not [string]::IsNullOrWhiteSpace($_.ProgramInstanceId)} | Group-Object ProgramInstanceId | Where-Object {$_.Count -gt 1})
    if ($missing.Count -eq 0 -and $duplicateGroups.Count -eq 0) {
        return $entries
    }
    # Projects with multiple WinCC flexible HMI panels (e.g. two OP277 stations)
    # expose auxiliary non-PLC pseudo-programs (Stationmanager, HMI MPI/DP,
    # WinCC flexible RT) whose COM paths omit the station name and collide.
    # Exclude colliding/pathless entries ONLY when complete container traversal
    # proves NO_NUMERIC_BLOCK_CONTAINER. Any collision involving a real S7
    # program or an incomplete traversal remains FATAL.
    $problemIndices = @{}
    foreach ($entry in $missing) { $problemIndices[[int]$entry.ProgramIndex] = $true }
    foreach ($group in $duplicateGroups) {
        foreach ($entry in @($group.Group)) { $problemIndices[[int]$entry.ProgramIndex] = $true }
    }
    $excludedIndices = @{}
    foreach ($idx in @($problemIndices.Keys | Sort-Object)) {
        $resolution = Resolve-Step7BlocksContainer -Program $programObjects[$idx]
        if (-not $resolution.Valid -and $resolution.Reason -eq 'NO_NUMERIC_BLOCK_CONTAINER') {
            $excludedIndices[$idx] = $true
        } else {
            throw ('FATAL_IDENTITY_COLLISION: program objects have no distinct persistent identity/hierarchy (index=' + $idx + ', reason=' + $resolution.Reason + '). No block export is allowed.')
        }
    }
    $kept = @($entries | Where-Object { -not $excludedIndices.ContainsKey([int]$_.ProgramIndex) })
    if ($entries.Count -gt 0 -and $kept.Count -eq 0) {
        throw 'FATAL_IDENTITY_COLLISION: program objects have no distinct persistent identity/hierarchy. No block export is allowed.'
    }
    $stillMissing = @($kept | Where-Object {[string]::IsNullOrWhiteSpace($_.ProgramInstanceId)})
    $stillDuplicate = @($kept | Group-Object ProgramInstanceId | Where-Object {$_.Count -gt 1})
    if ($stillMissing.Count -gt 0 -or $stillDuplicate.Count -gt 0) {
        throw 'FATAL_IDENTITY_COLLISION: program objects have no distinct persistent identity/hierarchy. No block export is allowed.'
    }
    return $kept
}

function Assert-LegacyProperties($Object,[string[]]$Names,[string]$Code) {
    if ($null -eq $Object) { throw $Code }
    $actual=@($Object.PSObject.Properties.Name | Sort-Object)
    $wanted=@($Names | Sort-Object)
    if (($actual -join '|') -cne ($wanted -join '|')) { throw $Code }
}

function Read-LegacyManifest([string]$Path,[string]$Root,[string]$OutputRoot) {
    $null=Normalize-LegacyPath $Path
    Assert-LegacyNoLinks $Path
    $manifest=Read-LegacySharedJson $Path
    $fields = @('schema','project','expected_log_path','state_file','stop_file','progress_file')
    if ($null -ne $manifest.PSObject.Properties['export_mode']) {
        $fields += 'export_mode'
        if ($manifest.export_mode -cnotin @('full','incremental')) { throw 'LEGACY_EXPORT_MODE' }
    }
    Assert-LegacyProperties $manifest $fields 'LEGACY_MANIFEST_FIELDS'
    if ($manifest.schema -cne 'factory-classic-legacy-manifest-v1') { throw 'LEGACY_MANIFEST_SCHEMA' }
    $project=$manifest.project
    Assert-LegacyProperties $project @('ProjectKey','AssetId','AssetDisplay','Shop','SourcePackage','OEM','Family','Role','ProjectType','ProjectName','Extension','OEMCode','ArchiveCandidate','Confidence','ProjectPath','ProjectRoot','RelativePath','LastWriteTimeUtc','Bytes') 'LEGACY_PROJECT_FIELDS'
    if ($project.ProjectType -cne 'STEP7_CLASSIC' -or $project.Extension -ine '.s7p' -or $project.Role -cne 'PLC') { throw 'LEGACY_STEP7_ONLY' }
    if ((''+$project.ProjectKey) -notmatch '^[A-Za-z0-9_-]{1,96}$' -or (''+$project.AssetId) -notmatch '^[A-Za-z0-9_-]{1,96}$') { throw 'LEGACY_PROJECT_KEY_INVALID' }
    Initialize-LegacyTarget $project.ProjectPath $manifest.expected_log_path
    $source=Normalize-LegacyPath $project.ProjectPath;$parent=Normalize-LegacyPath (Split-Path $project.ProjectPath -Parent)
    if ((Normalize-LegacyPath $Root) -cne $parent -or (Normalize-LegacyPath $project.ProjectRoot) -cne $parent) { throw 'LEGACY_ROOT_SOURCE_MISMATCH' }
    if (-not (Test-Path -LiteralPath $project.ProjectPath -PathType Leaf)) { throw 'LEGACY_SOURCE_MISSING' }
    Assert-LegacyNoLinks $project.ProjectPath
    $destination=Normalize-LegacyPath $OutputRoot
    if ($destination -ceq $parent -or $destination.StartsWith($parent+'\') -or $parent.StartsWith($destination+'\')) { throw 'LEGACY_OUTPUT_OVERLAPS_SOURCE' }
    Assert-LegacyNoLinks $OutputRoot
    # Verify only the supervisor's own output paths and this project's asset subtree,
    # never recursively scanning unrelated folders or hundreds of thousands of other files.
    foreach ($sub in @('runs','assets','cache','NIGHTLY.lock','LATEST_RUN.txt')) {
        Assert-LegacyNoLinks (Join-Path $OutputRoot $sub)
    }
    Assert-LegacyOutputTree (Join-Path (Join-Path $OutputRoot 'assets') $project.AssetId)
    $controlled=@()
    foreach ($key in @('state_file','stop_file','progress_file')) {
        $value=Normalize-LegacyPath (''+$manifest.$key);Assert-LegacyNoLinks $manifest.$key
        if ($value -ceq $source -or $value.StartsWith($parent+'\') -or $value -ceq ($destination+'\state.csv')) { throw 'LEGACY_CONTROL_PATH_UNSAFE' }
        $controlled += $value
    }
    if (@($controlled | Select-Object -Unique).Count -ne 3) { throw 'LEGACY_CONTROL_PATH_COLLISION' }
    $script:LegacyManifest=$manifest;$script:LegacyStart=[DateTimeOffset]::UtcNow;$script:LegacyNativeAttempted=$false;$script:LegacyStopped=$false
    $script:LegacyFinalPath=Join-Path (Split-Path $Path -Parent) 'LEGACY_RESULT.json'
    return $manifest
}

function Assert-LegacyNotStopped {
    if ($null -ne $script:LegacyManifest -and (Test-Path -LiteralPath $script:LegacyManifest.stop_file)) { $script:LegacyStopped=$true;throw 'STOPPED_CLASSIC_LEGACY' }
}

function New-LegacyAttemptOutput([string]$Preferred) {
    # Interrupted first runs can leave useful RAW without a committed state
    # row. Keep that directory intact and give the new attempt its own path.
    Assert-LegacyNoLinks $Preferred
    $target=$Preferred
    if (Test-Path -LiteralPath $target) {
        $parent=Split-Path -Parent $Preferred
        do {
            $target=Join-Path $parent ([Guid]::NewGuid().ToString('N').Substring(0,12))
        } while (Test-Path -LiteralPath $target)
    }
    New-Item -ItemType Directory -Path $target -ErrorAction Stop | Out-Null
    return $target
}

function Assert-LegacyOutputOwner($Previous,$Project) {
    if ($Previous.ProjectType -cne 'STEP7_CLASSIC' -or (Normalize-LegacyPath $Previous.ProjectPath) -cne (Normalize-LegacyPath $Project.ProjectPath)) { throw 'LEGACY_STATE_SOURCE_MISMATCH' }
    $out=''+$Previous.LastExportPath
    if (-not $out -or -not (Test-Path -LiteralPath $out -PathType Container)) { throw 'LEGACY_STATE_OUTPUT_MISSING' }
    $outputKey=Normalize-LegacyPath $out;$sourceRoot=Normalize-LegacyPath (Split-Path $Project.ProjectPath -Parent)
    if ($outputKey -ceq $sourceRoot -or $outputKey.StartsWith($sourceRoot+'\') -or $sourceRoot.StartsWith($outputKey+'\')) { throw 'LEGACY_STATE_OUTPUT_OVERLAPS_SOURCE' }
    Assert-LegacyNoLinks $out
    Assert-LegacyOutputTree $out
    $proof=$false
    foreach ($name in @('STEP7_COM_TARGET.json','STEP7_EXPORT_COMPLETE.json')) {
        $path=Join-Path $out $name
        if (Test-Path -LiteralPath $path) {
            $document=Read-LegacySharedJson $path
            if ((Normalize-LegacyPath (''+$document.ProjectPath)) -cne (Normalize-LegacyPath $Project.ProjectPath)) { throw 'LEGACY_STATE_OUTPUT_FOREIGN' }
            if ($name -eq 'STEP7_COM_TARGET.json' -and (Normalize-LegacyPath (''+$document.ProjectLogPath)) -cne $script:LegacyExpectedLogPath) { throw 'LEGACY_STATE_COM_PATH_FOREIGN' }
            $proof=$true
        }
    }
    if (-not $proof) { throw 'LEGACY_STATE_OUTPUT_UNCONFIRMED' }
}

function Read-LegacyState([string]$Path,$Project) {
    $map=@{};$seenPaths=@{}
    if (-not (Test-Path -LiteralPath $Path)) { return $map }
    foreach ($row in @(Import-Csv -LiteralPath $Path -Encoding UTF8 -ErrorAction Stop)) {
        $key=''+$row.ProjectKey
        if (-not $key -or $map.ContainsKey($key)) { throw 'LEGACY_STATE_DUPLICATE_KEY' }
        $path=Normalize-LegacyPath (''+$row.ProjectPath)
        if ($seenPaths.ContainsKey($path)) { throw 'LEGACY_STATE_DUPLICATE_SOURCE' }
        $seenPaths[$path]=$key;$map[$key]=$row
        if ($key -ceq $Project.ProjectKey -or $path -ceq (Normalize-LegacyPath $Project.ProjectPath)) {
            if ($key -cne $Project.ProjectKey) { throw 'LEGACY_STATE_KEY_SOURCE_AMBIGUOUS' }
            Assert-LegacyOutputOwner $row $Project
        }
    }
    return $map
}

function Preserve-LegacyOutputHistory([string]$OutDir,[string]$RunId,[string]$ProjectPath) {
    # This snapshots export evidence, never the engineering project. Refuse the
    # refresh if a previous output cannot be copied and verified completely.
    $root=[IO.Path]::GetFullPath($OutDir).TrimEnd('\')
    Assert-LegacyNoLinks $root
    $history=Join-Path $root '.legacy_history';$owner=Join-Path $history 'HISTORY_OWNER.json'
    if (Test-Path -LiteralPath $history) {
        Assert-LegacyNoLinks $history
        if (-not (Test-Path -LiteralPath $owner)) { throw 'LEGACY_HISTORY_UNOWNED' }
        $identity=Read-LegacySharedJson $owner
        if ((Normalize-LegacyPath $identity.ProjectPath) -cne (Normalize-LegacyPath $ProjectPath)) { throw 'LEGACY_HISTORY_FOREIGN' }
    } else {
        New-Item -ItemType Directory -Path $history | Out-Null
        Write-Step7RunJsonAtomic ([PSCustomObject]@{schema='factory-classic-output-history-owner-v1';ProjectPath=$ProjectPath}) $owner
    }
    $target=Join-Path $history $RunId
    if (Test-Path -LiteralPath $target) { throw 'LEGACY_HISTORY_RUN_EXISTS' }
    New-Item -ItemType Directory -Path $target | Out-Null
    $stack=[System.Collections.Generic.Stack[string]]::new();$stack.Push($root)
    $rows=[System.Collections.Generic.List[object]]::new()
    while ($stack.Count -gt 0) {
        Assert-LegacyNotStopped
        $directory=$stack.Pop()
        foreach ($item in @(Get-ChildItem -LiteralPath $directory -Force -ErrorAction Stop)) {
            if ($directory -eq $root -and $item.Name -eq '.legacy_history') { continue }
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'LEGACY_HISTORY_LINK_REFUSED' }
            $relative=$item.FullName.Substring($root.Length).TrimStart('\')
            $copy=Join-Path $target $relative
            $extendedCopy=ConvertTo-LegacyExtendedPath $copy
            if ($item.PSIsContainer) { [IO.Directory]::CreateDirectory($extendedCopy) | Out-Null;$stack.Push($item.FullName);continue }
            $before=(Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            [IO.File]::Copy($item.FullName,$extendedCopy,$false)
            $stream=[IO.File]::OpenRead($extendedCopy)
            try { $copied=(Get-FileHash -InputStream $stream -Algorithm SHA256).Hash.ToLowerInvariant() }
            finally { $stream.Dispose() }
            $after=(Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($before -cne $copied -or $before -cne $after) { throw 'LEGACY_HISTORY_CHANGED_DURING_COPY' }
            $rows.Add([PSCustomObject]@{path=$relative.Replace('\','/');bytes=$item.Length;sha256=$before})
        }
    }
    Write-Step7RunJsonAtomic ([PSCustomObject]@{schema='factory-classic-output-history-v1';ProjectPath=$ProjectPath;RunId=$RunId;completed=$true;files=$rows.ToArray()}) (Join-Path $target 'HISTORY_MANIFEST.json')
    $script:LegacyHistoryPath=$target
}

function Write-LegacyProgress([string]$Phase,[string]$Status='',[string]$Output='',[bool]$Completed=$false,$Result=$null,[string]$Message='') {
    if ($null -eq $script:LegacyManifest) { return }
    $stage=$Phase
    if (-not $Completed -and $script:LegacyCurrentPhase) { $Phase=$script:LegacyCurrentPhase }
    $runId='';$sourceRun='';$runStart='';$validated=$false;$previous='';$exported=$null;$protected=$null;$remaining=$null;$classified=$null
    if ($null -ne $Result) {
        $Status=''+$Result.Status;$Output=''+$Result.Output;$previous=''+$Result.PreviousStatus;$validated=[bool]$Result.Step7MarkerValidated
        if (-not $Message) { $Message=''+$Result.Message }
    }
    if ($validated -and $Output) {
        $marker=Read-LegacySharedJson (Join-Path $Output 'STEP7_EXPORT_COMPLETE.json')
        if ($marker.RunId -cne $Result.Step7RunId) { throw 'LEGACY_FINAL_MARKER_CHANGED' }
        $runId=''+$marker.RunId;$runStart=''+$marker.RunStartedUtc;$sourceRun=''+$marker.SourceRunId
        $exported=$marker.BlocksOk;$protected=$marker.BlocksProtected;$remaining=$marker.BlocksUnresolved;$classified=$marker.ClassifiedBlocks
        $Phase=if ($sourceRun) {'PHASE2'} else {'PHASE1'}
    }
    $outcome=if($script:LegacyStopped){'STOPPED'}elseif($Status -eq 'UNCHANGED' -or $Status -like 'SKIPPED*'){'SKIPPED'}elseif($Status -like 'PARTIAL*'){'PARTIAL'}elseif($Status -like 'DONE*'){'EXPORTED'}elseif($Completed){'FAILED'}else{'RUNNING'}
    $doc=[PSCustomObject]@{schema='factory-classic-legacy-progress-v1';completed=$Completed;project=$script:LegacyManifest.project;requested_path=$script:LegacyManifest.project.ProjectPath;
        expected_log_path=$script:LegacyManifest.expected_log_path;supervisor_run_dir=(''+$script:LegacySupervisorRunDir);phase=$Phase;stage=$stage;status=$Status;legacy_status=$Status;previous_status=$previous;
        output=$Output;run_id=$runId;source_run_id=$sourceRun;run_started_utc=$runStart;marker_validated=$validated;native_attempted=[bool]$script:LegacyNativeAttempted;
        exported=$exported;protected=$protected;remaining=$remaining;classified=$classified;outcome=$outcome;message=$Message;history_path=(''+$script:LegacyHistoryPath);
        elapsed_seconds=[Math]::Round(([DateTimeOffset]::UtcNow-$script:LegacyStart).TotalSeconds,2);updated_utc=[DateTimeOffset]::UtcNow.ToString('o')}
    Write-Step7RunJsonAtomic $doc $script:LegacyManifest.progress_file
    if ($Completed) { Write-Step7RunJsonAtomic $doc $script:LegacyFinalPath }
}
