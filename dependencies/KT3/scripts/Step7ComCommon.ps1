# Shared STEP7 Classic COM core for phase 1 and phase 2.
# Windows PowerShell 5.1 compatible. Keep COM navigation in this file only.

function Get-Step7Prop($obj,[string]$prop,$default) {
    try { return $obj.$prop } catch { return $default }
}

function ConvertTo-Step7FullPath([string]$p) {
    $p = ('' + $p).Trim().Trim('"')
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\\') }
    try { return [IO.Path]::GetFullPath($p) } catch { return $p }
}

function Normalize-Step7Path([string]$p) {
    if ([string]::IsNullOrWhiteSpace($p)) { return '' }
    try { return (ConvertTo-Step7FullPath $p).TrimEnd('\\').ToLowerInvariant() }
    catch { return $p.TrimEnd('\\').ToLowerInvariant() }
}

function Write-Step7JsonAtomic($obj,[string]$path,[int]$depth=8) {
    $tmp = $path + '.tmp'
    $json = $obj | ConvertTo-Json -Depth $depth
    $enc = New-Object System.Text.UTF8Encoding($true)
    [IO.File]::WriteAllText($tmp,$json,$enc)
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
    Move-Item -LiteralPath $tmp -Destination $path -Force
}

function Read-Step7TextAuto([string]$path) {
    $bytes = [IO.File]::ReadAllBytes($path)
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
        return [Text.Encoding]::Unicode.GetString($bytes,2,$bytes.Length-2)
    }
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
        return [Text.Encoding]::UTF8.GetString($bytes,3,$bytes.Length-3)
    }
    $e1252 = [Text.Encoding]::GetEncoding(1252)
    $e1251 = [Text.Encoding]::GetEncoding(1251)
    $a = $e1252.GetString($bytes)
    $b = $e1251.GetString($bytes)
    if ([regex]::Matches($b,'[\u0400-\u04FF]{3,}').Count -ge 3) { return $b }
    return $a
}

function New-Step7ComSession {
    $sim = New-Object -ComObject 'Simatic.Simatic.1'
    try { $sim.UnattendedServerMode = $true } catch {}
    return $sim
}

function Resolve-Step7ProjectCommon($sim,[string]$ProjectPath,[string]$ProjectName,[bool]$IncludeSample=$false) {
    $targetDir = Normalize-Step7Path (Split-Path $ProjectPath -Parent)
    $targetPath = Normalize-Step7Path $ProjectPath
    $targetBase = [IO.Path]::GetFileNameWithoutExtension($ProjectPath)
    $best = $null
    $bestScore = -1
    $sample = @()
    $projects = $sim.Projects
    for ($i=1; $i -le $projects.Count; $i++) {
        try {
            $p = $projects.Item($i)
            $name = '' + (Get-Step7Prop $p 'Name' '')
            $lp = '' + (Get-Step7Prop $p 'LogPath' '')
            $lpn = Normalize-Step7Path $lp
            $score = 0
            if ($name -eq $ProjectName) { $score += 120 }
            if ($name -eq $targetBase) { $score += 100 }
            if (-not [string]::IsNullOrWhiteSpace($lpn)) {
                if ($lpn -eq $targetDir) { $score += 400 }
                if ($lpn -eq $targetPath) { $score += 450 }
                if (-not [string]::IsNullOrWhiteSpace($targetDir) -and $lpn.Contains($targetDir)) { $score += 80 }
            }
            if ($score -gt $bestScore) {
                $bestScore = $score
                $best = [PSCustomObject]@{Index=$i;Score=$score;Name=$name;LogPath=$lp;Object=$p}
            }
            if ($IncludeSample -and $sample.Count -lt 12) {
                $sample += [PSCustomObject]@{Index=$i;Name=$name;LogPath=$lp;Score=$score}
            }
        } catch {}
    }
    if ($bestScore -le 0) { return [PSCustomObject]@{Match=$null;Sample=@($sample);VisibleCount=$projects.Count} }
    return [PSCustomObject]@{Match=$best;Sample=@($sample);VisibleCount=$projects.Count}
}

function Resolve-Step7ProjectAtIndexCommon {
    param(
        [Parameter(Mandatory=$true)]$sim,
        [int]$ProjectIndex,
        [string]$ProjectPath,
        [string]$ProjectName,
        [string]$ProjectLogPath = ''
    )
    $projects = $sim.Projects
    $visibleCount = 0
    try { $visibleCount = [int]$projects.Count } catch {}
    if ($ProjectIndex -le 0) {
        return [PSCustomObject]@{Valid=$false;Reason='NO_INDEX';VisibleCount=$visibleCount;Match=$null;Index=$ProjectIndex;ActualName='';ActualLogPath='';NameMatch=$false;PathMatch=$false}
    }
    if ($visibleCount -gt 0 -and $ProjectIndex -gt $visibleCount) {
        return [PSCustomObject]@{Valid=$false;Reason='INDEX_OUT_OF_RANGE';VisibleCount=$visibleCount;Match=$null;Index=$ProjectIndex;ActualName='';ActualLogPath='';NameMatch=$false;PathMatch=$false}
    }
    try { $p = $projects.Item($ProjectIndex) }
    catch {
        return [PSCustomObject]@{Valid=$false;Reason='ITEM_FAILED';VisibleCount=$visibleCount;Match=$null;Index=$ProjectIndex;ActualName='';ActualLogPath='';NameMatch=$false;PathMatch=$false;Error=$_.Exception.Message}
    }
    $actualName = '' + (Get-Step7Prop $p 'Name' '')
    $actualLogPath = '' + (Get-Step7Prop $p 'LogPath' '')
    $expectedLogPath = '' + $ProjectLogPath
    if ([string]::IsNullOrWhiteSpace($expectedLogPath) -and -not [string]::IsNullOrWhiteSpace($ProjectPath)) {
        try { $expectedLogPath = Split-Path $ProjectPath -Parent } catch {}
    }
    $nameMatch = ([string]::IsNullOrWhiteSpace($ProjectName) -or $actualName -eq $ProjectName)
    $pathMatch = $true
    if (-not [string]::IsNullOrWhiteSpace($expectedLogPath)) {
        $pathMatch = ((Normalize-Step7Path $actualLogPath) -eq (Normalize-Step7Path $expectedLogPath))
    }
    $valid = ($nameMatch -and $pathMatch)
    $reason = 'OK'
    if (-not $nameMatch -and -not $pathMatch) { $reason = 'NAME_AND_PATH_MISMATCH' }
    elseif (-not $nameMatch) { $reason = 'NAME_MISMATCH' }
    elseif (-not $pathMatch) { $reason = 'PATH_MISMATCH' }
    $match = $null
    if ($valid) {
        $match = [PSCustomObject]@{Index=$ProjectIndex;Score=1000;Name=$actualName;LogPath=$actualLogPath;Object=$p;ResolutionMode='DIRECT_INDEX'}
    }
    return [PSCustomObject]@{
        Valid=$valid;Reason=$reason;VisibleCount=$visibleCount;Match=$match;Index=$ProjectIndex;
        ActualName=$actualName;ActualLogPath=$actualLogPath;ExpectedName=$ProjectName;ExpectedLogPath=$expectedLogPath;
        NameMatch=$nameMatch;PathMatch=$pathMatch
    }
}

function Get-Step7IdentityHash([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) { return '' }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Value)
        return (($sha.ComputeHash($bytes) | ForEach-Object {$_.ToString('x2')}) -join '').Substring(0,24)
    } finally { $sha.Dispose() }
}

function Get-Step7PersistentGuid($Object) {
    foreach ($property in @('Guid','GUID','ObjectId','PersistentId')) {
        $value = '' + (Get-Step7Prop $Object $property '')
        if ($value -match '^\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}?$') {
            return ($value.Trim('{}').ToLowerInvariant())
        }
    }
    return ''
}

function Normalize-Step7HierarchyPath([string]$Value) {
    # COM hierarchy is not a filesystem-relative path. Never prepend the process CWD.
    return (($Value.Trim().Replace('/','\') -replace '\\+','\').Trim('\').ToLowerInvariant())
}

function Get-Step7ProgramIdentity {
    param($Program,[int]$ProgramIndex=0,[string]$ProgramName='',[ValidateSet(3,4)][int]$IdentityVersion=3)
    if ([string]::IsNullOrWhiteSpace($ProgramName)) { $ProgramName = '' + (Get-Step7Prop $Program 'Name' '') }
    $programLogPath = '' + (Get-Step7Prop $Program 'LogPath' '')
    $programGuid = Get-Step7PersistentGuid $Program
    $project = Get-Step7Prop $Program 'Parent' $null
    $projectName = '' + (Get-Step7Prop $project 'Name' '')
    $module = $null; $moduleReadStatus = 'NULL_OR_UNASSIGNED'
    try { $module = $Program.Module; if ($null -ne $module) { $moduleReadStatus = 'PRESENT' } }
    catch { $moduleReadStatus = 'PROPERTY_UNAVAILABLE' }
    $moduleName = ''; $moduleLogPath = ''; $moduleGuid = ''; $orderNumber = ''
    if ($null -ne $module) {
        $moduleName = '' + (Get-Step7Prop $module 'Name' '')
        $moduleLogPath = '' + (Get-Step7Prop $module 'LogPath' '')
        $moduleGuid = Get-Step7PersistentGuid $module
        $orderNumber = '' + (Get-Step7Prop $module 'OrderNumber' '')
    }
    $pathParts = @($programLogPath.Replace('/','\').Trim('\').Split('\') | Where-Object {$_ -ne ''})
    $hierarchyRecognized = ($pathParts.Count -ge 4 -and -not [string]::IsNullOrWhiteSpace($projectName) -and $pathParts[0] -eq $projectName -and $pathParts[-1] -eq $ProgramName)
    $cpuKey = ''; $quality = 'CONTROLLER_UNRESOLVED'; $stationPath = ''; $stationName = ''
    if ($null -ne $module) {
        if ($moduleGuid) { $cpuKey = 'guid:' + $moduleGuid; $quality = 'COM_MODULE_GUID' }
        elseif ($moduleLogPath) { $cpuKey = 'path:' + $(if($IdentityVersion -eq 4){Normalize-Step7HierarchyPath $moduleLogPath}else{Normalize-Step7Path $moduleLogPath}); $quality = 'COM_MODULE_LOGPATH' }
        elseif ($hierarchyRecognized) {
            $cpuKey = 'path:' + $(if($IdentityVersion -eq 4){Normalize-Step7HierarchyPath (($pathParts[0..($pathParts.Count-2)]) -join '\')}else{Normalize-Step7Path (($pathParts[0..($pathParts.Count-2)]) -join '\')})
            $quality = 'COM_ASSIGNED_MODULE_HIERARCHY'
        }
        if ($hierarchyRecognized) { $stationPath = $pathParts[0] + '\' + $pathParts[1]; $stationName = $pathParts[1] }
    }
    $programKey = ''
    if ($programGuid) { $programKey = 'guid:' + $programGuid }
    elseif ($programLogPath) { $programKey = 'path:' + $(if($IdentityVersion -eq 4){Normalize-Step7HierarchyPath $programLogPath}else{Normalize-Step7Path $programLogPath}) }
    $programInstance = ''; $controllerId = ''
    if ($programKey) { $programInstance = ('p'+$IdentityVersion+'_') + (Get-Step7IdentityHash ($cpuKey + '|' + $programKey)) }
    if ($cpuKey) { $controllerId = ('c'+$IdentityVersion+'_') + (Get-Step7IdentityHash $cpuKey) }
    # Collection ordinal is a navigation hint, never an identity input.
    return [PSCustomObject]@{
        Project=$projectName;ProgramIndex=$ProgramIndex;ProgramInstanceId=$programInstance;ProgramName=$ProgramName;
        ProgramLogPath=$programLogPath;ProgramIdentityKey=$programKey;ProgramGuid=$programGuid;
        ControllerId=$controllerId;ControllerDisplay=$moduleName;ControllerIdentityRaw=$cpuKey;
        CpuIdentityKey=$cpuKey;ModuleName=$moduleName;ModuleLogPath=$moduleLogPath;ModuleGuid=$moduleGuid;
        ModulePresent=($null -ne $module);ModuleReadStatus=$moduleReadStatus;
        StationName=$stationName;StationLogPath=$stationPath;StationIdentityKey=$stationPath;OrderNumber=$orderNumber;
        IdentityQuality=$quality;IdentityStatus=$(if($controllerId){'PROVEN'}else{'CONTROLLER_UNRESOLVED'});
        SourceLayoutMode=('CONTROLLER_AWARE_V'+$IdentityVersion);IdentityVersion=$IdentityVersion
    }
}

function Get-Step7HierarchyInventory($Project,[ValidateSet(3,4)][int]$IdentityVersion=3) {
    $entries = @(); $programs = $Project.Programs
    if ($null -eq $programs) { throw 'FATAL_PROGRAM_COLLECTION_UNAVAILABLE' }
    for ($index=1; $index -le $programs.Count; $index++) {
        $program = $programs.Item($index)
        $entries += Get-Step7ProgramIdentity -Program $program -ProgramIndex $index -IdentityVersion $IdentityVersion
    }
    $missing = @($entries | Where-Object {[string]::IsNullOrWhiteSpace($_.ProgramInstanceId)})
    $duplicate = @($entries | Group-Object ProgramInstanceId | Where-Object {$_.Count -gt 1})
    if ($missing.Count -gt 0 -or $duplicate.Count -gt 0) {
        throw 'FATAL_IDENTITY_COLLISION: program objects have no distinct persistent identity/hierarchy. No block export is allowed.'
    }
    return $entries
}

function Resolve-Step7ProgramCommon {
    param(
        [Parameter(Mandatory=$true)]$project,
        [Parameter(Mandatory=$true)][string]$ProgramName,
        [string]$ProgramLogPath = '',
        [int]$ProgramIndex = 0,
        [string]$ExpectedProgramInstanceId = '',
        [string]$ControllerId = ''
    )
    # Never use $matches here: PowerShell variable names are case-insensitive and
    # every -match expression overwrites the automatic $Matches hashtable.
    $programs = $project.Programs; $resolvedPrograms = @()
    for ($i=1; $i -le $programs.Count; $i++) {
        try {
            $program = $programs.Item($i)
            $name = '' + (Get-Step7Prop $program 'Name' '')
            $logPath = '' + (Get-Step7Prop $program 'LogPath' '')
            if ($ExpectedProgramInstanceId -match '^p[34]_') {
                $identityVersion = if($ExpectedProgramInstanceId -like 'p4_*'){4}else{3}
                $identity = Get-Step7ProgramIdentity -Program $program -ProgramIndex $i -IdentityVersion $identityVersion
                if ($identity.ProgramInstanceId -ne $ExpectedProgramInstanceId) { continue }
                if ($ControllerId -and $identity.ControllerId -ne $ControllerId) { continue }
                $resolvedPrograms += $program
            } elseif (-not [string]::IsNullOrWhiteSpace($ProgramLogPath)) {
                if ((Normalize-Step7Path $logPath) -eq (Normalize-Step7Path $ProgramLogPath)) { $resolvedPrograms += $program }
            } elseif ($name -eq $ProgramName) { $resolvedPrograms += $program }
        } catch {}
    }
    # Even an exact path must be unique. Never fall back to name after a failed identity.
    if ($resolvedPrograms.Count -eq 1) { return $resolvedPrograms[0] }
    return $null
}

function Get-Step7CompleteCollectionItems($Collection) {
    if ($null -eq $Collection) {
        return [PSCustomObject]@{Complete=$false;Items=@();Expected=0;Read=0;Method='NONE';Reason='NULL_COLLECTION'}
    }
    try { $expected=[int]$Collection.Count } catch {
        return [PSCustomObject]@{Complete=$false;Items=@();Expected=0;Read=0;Method='NONE';Reason='COUNT_UNAVAILABLE'}
    }
    if ($expected -lt 0) {
        return [PSCustomObject]@{Complete=$false;Items=@();Expected=$expected;Read=0;Method='NONE';Reason='INVALID_COUNT'}
    }

    $indexed=New-Object 'System.Collections.Generic.List[object]'
    $indexedComplete=$true
    for($index=1;$index -le $expected;$index++) {
        try {
            $value=$Collection.Item($index)
            if ($null -eq $value) { throw 'NULL_COLLECTION_ITEM' }
            [void]$indexed.Add($value)
        } catch {
            $indexedComplete=$false
            break
        }
    }
    if ($indexedComplete -and $indexed.Count -eq $expected) {
        return [PSCustomObject]@{Complete=$true;Items=[object[]]$indexed.ToArray();Expected=$expected;Read=$indexed.Count;Method='ONE_BASED_ITEM';Reason='OK'}
    }

    $enumerated=New-Object 'System.Collections.Generic.List[object]'
    $enumerationError=''
    try {
        foreach($value in $Collection) {
            if ($null -eq $value) { throw 'NULL_ENUMERATED_ITEM' }
            [void]$enumerated.Add($value)
        }
    } catch { $enumerationError=$_.Exception.Message }
    if ([string]::IsNullOrWhiteSpace($enumerationError) -and $enumerated.Count -eq $expected) {
        return [PSCustomObject]@{Complete=$true;Items=[object[]]$enumerated.ToArray();Expected=$expected;Read=$enumerated.Count;Method='ENUMERATOR_FALLBACK';Reason='OK'}
    }
    $reason='ITEM_AND_ENUMERATION_INCOMPLETE'
    if (-not [string]::IsNullOrWhiteSpace($enumerationError)) { $reason='ENUMERATION_FAILED' }
    $partialItems=[object[]]$enumerated.ToArray()
    if ($indexed.Count -gt 0) { $partialItems=[object[]]$indexed.ToArray() }
    return [PSCustomObject]@{Complete=$false;Items=$partialItems;Expected=$expected;Read=$partialItems.Count;Method='PARTIAL';Reason=$reason}
}

function Get-Step7NumericBlockInventory($Container) {
    $map=@{}
    try {
        if ($null -eq $Container) { throw 'NULL_BLOCK_CONTAINER' }
        $children=$Container.Next
    } catch {
        return [PSCustomObject]@{Map=$map;Complete=$false;ExpectedChildren=0;ReadChildren=0;Method='NONE';Reason='CHILD_COLLECTION_UNAVAILABLE'}
    }
    $read=Get-Step7CompleteCollectionItems $children
    $complete=$read.Complete
    foreach($b in @($read.Items)) {
        try {
            $bn=''+(Get-Step7Prop $b 'Name' '')
            if ([string]::IsNullOrWhiteSpace($bn)) { throw 'BLOCK_NAME_UNAVAILABLE' }
            if ($bn -match '^(OB|FB|FC|DB|UDT)\s*([0-9]+)$') {
                $norm=$matches[1].ToUpperInvariant()+$matches[2]
                if ($map.ContainsKey($norm)) { $complete=$false }
                $map[$norm]=$b
            }
        } catch { $complete=$false }
    }
    return [PSCustomObject]@{
        Map=$map;Complete=$complete;ExpectedChildren=$read.Expected;ReadChildren=$read.Read;
        Method=$read.Method;Reason=$read.Reason
    }
}

function Get-Step7NumericBlockMap($Container) {
    return (Get-Step7NumericBlockInventory $Container).Map
}

function Resolve-Step7BlocksContainer {
    param(
        [Parameter(Mandatory=$true)]$Program,
        [int]$ExpectedBlockCount = 0,
        [string]$RequiredBlock = '',
        [string]$DiagnosticsPath = '',
        [ValidateRange(1,3)][int]$MaxDepth = 1,
        [switch]$AllowEmptyContainer
    )

    $candidates = [System.Collections.Generic.List[object]]::new()
    $selected = $null
    $selectedMap = @{}
    $reason = 'BLOCK_CONTAINER_AMBIGUOUS_OR_MISSING'
    $partialTraversal = $false
    try {
        $rootRead=Get-Step7CompleteCollectionItems $Program.Next
        if (-not $rootRead.Complete) { $partialTraversal=$true }
        $pending=New-Object 'System.Collections.Generic.List[object]'
        $rootIndex=0
        foreach($rootItem in @($rootRead.Items)) {
            $rootIndex++
            [void]$pending.Add([PSCustomObject]@{Object=$rootItem;Depth=1;Index=$rootIndex;Path=(''+(Get-Step7Prop $rootItem 'Name' ''))})
        }
        for($cursor=0;$cursor -lt $pending.Count;$cursor++) {
            $node=$pending[$cursor]
            $it=$node.Object
            $name=''+(Get-Step7Prop $it 'Name' '')
            $inventory=Get-Step7NumericBlockInventory $it
            if ($inventory.Reason -eq 'CHILD_COLLECTION_UNAVAILABLE') { continue }
            $map=$inventory.Map
            $numeric=[int]$map.Count
            $childCount=[int]$inventory.ExpectedChildren
            $containsRequired=$false
            if (-not [string]::IsNullOrWhiteSpace($RequiredBlock)) { $containsRequired=$map.ContainsKey($RequiredBlock) }
            $ratio=0.0
            if ($childCount -gt 0) { $ratio=[Math]::Round(($numeric/[double]$childCount),4) }
            $densityBand=0
            if ($ratio -ge 0.75) { $densityBand=3 }
            elseif ($ratio -ge 0.50) { $densityBand=2 }
            elseif ($ratio -ge 0.25 -and $numeric -ge 4) { $densityBand=1 }
            $hasGenerate=$false
            try { $hasGenerate=(@(Get-Member -InputObject $it -Name GenerateSource -MemberType Method -ErrorAction SilentlyContinue).Count -gt 0) } catch {}
            $delta=$null;$coverage=$null
            if ($ExpectedBlockCount -gt 0) {
                $delta=[Math]::Abs($numeric-$ExpectedBlockCount)
                $coverage=[Math]::Round(($numeric/[double]$ExpectedBlockCount),4)
            }
            $score=($densityBand*1000000)+[int]($ratio*10000)+$numeric
            $rec=[PSCustomObject]@{
                Index=$node.Index;Depth=$node.Depth;Path=$node.Path;Name=$name;ChildCount=$childCount;
                NumericBlockCount=$numeric;NumericRatio=$ratio;DensityBand=$densityBand;
                HasGenerateSource=$hasGenerate;ContainsRequired=$containsRequired;ExpectedBlockCount=$ExpectedBlockCount;
                CountDelta=$delta;CoverageVsExpected=$coverage;Score=$score;Sample=@($map.Keys|Sort-Object|Select-Object -First 20);
                Object=$it;Map=$map;InventoryComplete=$inventory.Complete;InventoryMethod=$inventory.Method;InventoryReason=$inventory.Reason
            }
            [void]$candidates.Add($rec)
            if (-not $inventory.Complete) { $partialTraversal=$true; continue }
            if ($numeric -gt 0 -or $node.Depth -ge $MaxDepth) { continue }
            $readItems=Get-Step7CompleteCollectionItems $it.Next
            foreach($child in @($readItems.Items)) {
                [void]$pending.Add([PSCustomObject]@{
                    Object=$child;Depth=($node.Depth+1);Index=0;
                    Path=($node.Path+'\'+(''+(Get-Step7Prop $child 'Name' '')))
                })
            }
            if (-not $readItems.Complete) { $partialTraversal=$true }
        }
    } catch { $partialTraversal=$true }

    $eligible=@($candidates|Where-Object {$_.InventoryComplete -and $_.NumericBlockCount -gt 0})
    $pool=@($eligible)
    $strong=@($pool|Where-Object {$_.DensityBand -ge 2})
    if ($strong.Count -gt 0) { $pool=$strong }
    if (-not [string]::IsNullOrWhiteSpace($RequiredBlock)) {
        $requiredMatches=@($pool|Where-Object {$_.ContainsRequired})
        if ($requiredMatches.Count -gt 0) { $pool=$requiredMatches }
    }
    if ($ExpectedBlockCount -gt 0 -and $pool.Count -gt 1) {
        $bestDelta=($pool|Measure-Object -Property CountDelta -Minimum).Minimum
        $closest=@($pool|Where-Object {$_.CountDelta -eq $bestDelta})
        if ($closest.Count -eq 1) { $pool=$closest }
    }

    if ($pool.Count -eq 1) {
        $only=$pool[0]
        # Some Classic projects include many SFC/SFB system objects in the real
        # blocks folder. Their presence must not hide a complete user inventory.
        # Restrict this fallback to a single eligible, named direct child that
        # supports GenerateSource; never choose between competing containers.
        $trusted=($only.DensityBand -ge 2 -or
            ($eligible.Count -eq 1 -and $only.Depth -eq 1 -and $only.HasGenerateSource -and
             $only.Name -in @('Blocks','Bausteine')))
        if ($trusted) { $selected=$only }
    } elseif ($pool.Count -gt 1) {
        $ranked=@($pool|Sort-Object -Property @{Expression={$_.DensityBand};Descending=$true},@{Expression={$_.NumericRatio};Descending=$true},@{Expression={$_.NumericBlockCount};Descending=$true})
        $first=$ranked[0];$second=$ranked[1]
        if ($first.DensityBand -ge 2 -and $first.DensityBand -gt $second.DensityBand) { $selected=$first }
        elseif ($first.DensityBand -ge 2 -and $first.DensityBand -eq $second.DensityBand) {
            $ratioLead=$first.NumericRatio-$second.NumericRatio
            $countDominates=($first.NumericBlockCount -ge 4 -and $first.NumericBlockCount -ge (4*$second.NumericBlockCount) -and $first.NumericRatio -ge $second.NumericRatio)
            if (($ratioLead -ge 0.20 -and $first.NumericBlockCount -ge $second.NumericBlockCount) -or $countDominates) { $selected=$first }
        }
    }

    if ($null -eq $selected -and $eligible.Count -eq 0 -and $AllowEmptyContainer) {
        $emptyLeaves=@($candidates|Where-Object {$_.InventoryComplete -and $_.ChildCount -eq 0})
        if ($emptyLeaves.Count -eq 1) { $selected=$emptyLeaves[0] }
    }

    if ($null -ne $selected) { $selectedMap=$selected.Map }
    $valid=($null -ne $selected -and -not $partialTraversal)
    if ($valid) { $reason='OK' }
    elseif ($partialTraversal) { $reason='BLOCK_CONTAINER_TRAVERSAL_PARTIAL' }
    elseif ($eligible.Count -eq 0 -and -not $AllowEmptyContainer) { $reason='NO_NUMERIC_BLOCK_CONTAINER' }
    if ($valid -and -not [string]::IsNullOrWhiteSpace($RequiredBlock) -and -not $selectedMap.ContainsKey($RequiredBlock)) {
        $valid=$false;$reason='REQUIRED_BLOCK_NOT_IN_SELECTED_CONTAINER'
    }
    if ($valid -and $ExpectedBlockCount -gt 0) {
        $minReasonable=[Math]::Max(1,[int][Math]::Floor($ExpectedBlockCount*0.50))
        if ($selectedMap.Count -lt $minReasonable) { $valid=$false;$reason='BLOCK_MAP_TOO_SMALL_VS_METADATA' }
    }

    if (-not [string]::IsNullOrWhiteSpace($DiagnosticsPath)) {
        $plainCandidates = @($candidates | ForEach-Object {
            [PSCustomObject]@{
                Index=$_.Index;Depth=$_.Depth;Path=$_.Path;Name=$_.Name;ChildCount=$_.ChildCount;NumericBlockCount=$_.NumericBlockCount;
                NumericRatio=$_.NumericRatio;DensityBand=$_.DensityBand;HasGenerateSource=$_.HasGenerateSource;ContainsRequired=$_.ContainsRequired;
                ExpectedBlockCount=$_.ExpectedBlockCount;CountDelta=$_.CountDelta;CoverageVsExpected=$_.CoverageVsExpected;
                Score=$_.Score;Sample=$_.Sample;InventoryComplete=$_.InventoryComplete;InventoryMethod=$_.InventoryMethod;InventoryReason=$_.InventoryReason
            }
        })
        $selPlain = $null
        if ($null -ne $selected) {
            $selPlain = [PSCustomObject]@{
                Index=$selected.Index;Depth=$selected.Depth;Path=$selected.Path;Name=$selected.Name;ChildCount=$selected.ChildCount;NumericBlockCount=$selected.NumericBlockCount;
                NumericRatio=$selected.NumericRatio;DensityBand=$selected.DensityBand;HasGenerateSource=$selected.HasGenerateSource;ContainsRequired=$selected.ContainsRequired;Score=$selected.Score
            }
        }
        Write-Step7JsonAtomic ([PSCustomObject]@{
            At=(Get-Date).ToString('o');Program=('' + (Get-Step7Prop $Program 'Name' ''));
            ExpectedBlockCount=$ExpectedBlockCount;RequiredBlock=$RequiredBlock;Valid=$valid;Reason=$reason;
            Selected=$selPlain;Candidates=$plainCandidates
        }) $DiagnosticsPath 8
    }

    $selectedContainer = $null
    $selectedName = ''
    if ($null -ne $selected) {
        $selectedContainer = $selected.Object
        $selectedName = $selected.Name
    }
    return [PSCustomObject]@{
        Valid=$valid;Reason=$reason;Container=$selectedContainer;Name=$selectedName;
        BlockMap=$selectedMap;BlockCount=$selectedMap.Count;ExpectedBlockCount=$ExpectedBlockCount;
        RequiredBlock=$RequiredBlock;Selected=$selected;Candidates=@($candidates);
        InventoryComplete=($valid -and $selected.InventoryComplete);PartialTraversal=$partialTraversal
    }
}

function Get-Step7SourceClassInfo([string]$BlockId) {
    if ($BlockId -match '^OB([0-9]+)$') { return [PSCustomObject]@{Class='OB';Number=$matches[1];Header='ORGANIZATION_BLOCK';End='END_ORGANIZATION_BLOCK'} }
    if ($BlockId -match '^FB([0-9]+)$') { return [PSCustomObject]@{Class='FB';Number=$matches[1];Header='FUNCTION_BLOCK';End='END_FUNCTION_BLOCK'} }
    if ($BlockId -match '^FC([0-9]+)$') { return [PSCustomObject]@{Class='FC';Number=$matches[1];Header='FUNCTION';End='END_FUNCTION'} }
    if ($BlockId -match '^DB([0-9]+)$') { return [PSCustomObject]@{Class='DB';Number=$matches[1];Header='DATA_BLOCK';End='END_DATA_BLOCK'} }
    if ($BlockId -match '^UDT([0-9]+)$') { return [PSCustomObject]@{Class='UDT';Number=$matches[1];Header='TYPE';End='END_TYPE'} }
    return $null
}

function Get-Step7BlockSourceValidation([string]$Path,[string]$BlockId) {
    if (-not (Test-Path -LiteralPath $Path)) {
        return [PSCustomObject]@{Status='MISSING';Ok=$false;Bytes=0;Identity='NONE';Message='Source file does not exist.'}
    }
    try {
        $bytes = [int64](Get-Item -LiteralPath $Path).Length
        if ($bytes -le 8) { return [PSCustomObject]@{Status='EMPTY';Ok=$false;Bytes=$bytes;Identity='NONE';Message='Source file is empty or too small.'} }
        $txt = Read-Step7TextAuto $Path
    } catch {
        return [PSCustomObject]@{Status='GENERATE_ERROR';Ok=$false;Bytes=0;Identity='NONE';Message=('Cannot read generated source: ' + $_.Exception.Message)}
    }
    $info = Get-Step7SourceClassInfo $BlockId
    if ($null -eq $info) { return [PSCustomObject]@{Status='GENERATE_ERROR';Ok=$false;Bytes=$bytes;Identity='NONE';Message='Unsupported block id.'} }

    $headerPattern = '(?im)^\s*' + [regex]::Escape($info.Header) + '\s+(.+?)\s*$'
    $headers = @([regex]::Matches($txt,$headerPattern))
    if ($headers.Count -eq 0) {
        return [PSCustomObject]@{Status='EMPTY';Ok=$false;Bytes=$bytes;Identity='NO_HEADER';Message=('No ' + $info.Header + ' declaration found.')}
    }
    $endPattern = '(?im)^\s*' + [regex]::Escape($info.End) + '\s*$'
    if (-not [regex]::IsMatch($txt,$endPattern)) {
        return [PSCustomObject]@{Status='TRUNCATED';Ok=$false;Bytes=$bytes;Identity='HEADER_ONLY';Message=('Block declaration exists but ' + $info.End + ' is missing.')}
    }

    $identity = 'SYMBOLIC_SINGLE_BLOCK'
    $wrongAbsolute = $false
    $exactAbsolute = $false
    foreach ($m in $headers) {
        $rest = ('' + $m.Groups[1].Value).Trim()
        if ($rest -match ('^' + [regex]::Escape($info.Class) + '\s*([0-9]+)\b')) {
            if ($matches[1] -eq $info.Number) { $exactAbsolute = $true }
            else { $wrongAbsolute = $true }
        }
    }
    if ($exactAbsolute) { $identity = 'ABSOLUTE_EXACT' }
    elseif ($wrongAbsolute) {
        return [PSCustomObject]@{Status='WRONG_BLOCK';Ok=$false;Bytes=$bytes;Identity='ABSOLUTE_MISMATCH';Message=('Generated source contains a different absolute ' + $info.Class + ' number.')}
    }
    $allDeclarations = @([regex]::Matches($txt,'(?im)^\s*(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|TYPE)\s+'))
    if ($allDeclarations.Count -ne 1) {
        return [PSCustomObject]@{Status='GENERATE_ERROR';Ok=$false;Bytes=$bytes;Identity='AMBIGUOUS_MULTI_BLOCK';Message='Generated source contains multiple declarations and target identity is ambiguous.'}
    }
    if ($info.Class -ne 'UDT' -and -not [regex]::IsMatch($txt,'(?im)^\s*BEGIN\s*$')) {
        return [PSCustomObject]@{Status='TRUNCATED';Ok=$false;Bytes=$bytes;Identity='NO_BODY';Message='Block has no BEGIN body.'}
    }
    return [PSCustomObject]@{Status='OK';Ok=$true;Bytes=$bytes;Identity=$identity;Message='Complete standalone block source.'}
}

function Test-Step7StandaloneSourceFile([string]$Path,[string]$BlockId) {
    $v = Get-Step7BlockSourceValidation $Path $BlockId
    return [bool]$v.Ok
}

function Invoke-Step7BlockGenerateSource {
    param(
        [Parameter(Mandatory=$true)]$BlockObject,
        [Parameter(Mandatory=$true)][string]$BlockId,
        [Parameter(Mandatory=$true)][string]$TempPath
    )
    $attempts = [System.Collections.Generic.List[object]]::new()
    foreach ($mode in @('ONE_ARG','TWO_ARG_ZERO')) {
        Remove-Item -LiteralPath $TempPath -Force -ErrorAction SilentlyContinue
        $err = ''
        try {
            if ($mode -eq 'ONE_ARG') { $BlockObject.GenerateSource($TempPath) }
            else { $BlockObject.GenerateSource($TempPath,0) }
        } catch { $err = $_.Exception.Message }
        $v = Get-Step7BlockSourceValidation $TempPath $BlockId
        [void]$attempts.Add([PSCustomObject]@{Mode=$mode;Error=$err;Validation=$v})
        if ($v.Ok) { return [PSCustomObject]@{Ok=$true;Mode=$mode;Validation=$v;Attempts=@($attempts)} }
    }
    $last = if ($attempts.Count -gt 0) { $attempts[$attempts.Count-1].Validation } else { [PSCustomObject]@{Status='GENERATE_ERROR';Ok=$false;Bytes=0;Identity='NONE';Message='No GenerateSource attempt executed.'} }
    return [PSCustomObject]@{Ok=$false;Mode='';Validation=$last;Attempts=@($attempts)}
}
