# Pure capture functions; COM is supplied by caller. No source/symbol export methods.
function Get-Step7IdentityOnlyCollectionItems($Collection) {
    return Get-Step7CompleteCollectionItems $Collection
}

function ConvertTo-Step7IdentityOnlyBlockKey($Value) {
    $name=(''+$Value).Trim()
    if ($name -match '^(OB|FB|FC|DB|UDT)\s*([0-9]+)$') {
        return $matches[1].ToUpperInvariant()+$matches[2]
    }
    return ''
}

function Get-Step7IdentityOnlyDirectBlockInventory($Container) {
    $inventory=Get-Step7NumericBlockInventory $Container
    return [PSCustomObject]@{Complete=$inventory.Complete;Map=$inventory.Map;Reason=$inventory.Reason;
        Expected=$inventory.ExpectedChildren;Read=$inventory.ReadChildren;Method=$inventory.Method}
}

function Get-Step7IdentityOnlyBlockInventory($Program) {
    # Prefer exact COM type metadata when it is complete. STEP7 software containers
    # are language-independent even when their display names are localized.
    $direct=$null
    try {$direct=Get-Step7CompleteCollectionItems $Program.Next} catch {}
    if ($null -ne $direct -and $direct.Complete) {
        # A complete direct software-item collection with Count=0 is positive evidence
        # that this program instance exposes no block/source/plan container at all.
        # Do not guess a PLC/non-PLC device kind from display names or topology.
        if ($direct.Expected -eq 0) {
            return [PSCustomObject]@{Complete=$true;Map=@{};Reason='EMPTY_PROGRAM_NO_SOFTWARE_ITEMS';Expected=0;Read=0;Method='COM_EMPTY_PROGRAM_ITEMS';Path='';Resolution=$null}
        }
        $typedBlockContainers=@();$typedItems=0;$typeEvidenceComplete=$true
        foreach($item in @($direct.Items)) {
            $evidence=Get-Step7IdentityOnlySoftwareItemTypeEvidence $item
            if (-not $evidence.TypeKnown -or ($evidence.IsContainer -and -not $evidence.ConcreteTypeKnown)) {
                $typeEvidenceComplete=$false
                continue
            }
            $typedItems++
            if ($evidence.IsBlockContainer) {$typedBlockContainers += $item}
        }
        if ($typedBlockContainers.Count -gt 1) {
            return [PSCustomObject]@{Complete=$false;Map=@{};Reason='MULTIPLE_TYPED_BLOCK_CONTAINERS';Expected=0;Read=0;Method='COM_TYPE_METADATA';Path='';Resolution=$null}
        }
        if ($typedBlockContainers.Count -eq 1) {
            $container=$typedBlockContainers[0]
            $inventory=Get-Step7IdentityOnlyDirectBlockInventory $container
            if (-not $inventory.Complete) {
                return [PSCustomObject]@{Complete=$false;Map=@{};Reason=('TYPED_BLOCK_CONTAINER_'+$inventory.Reason);Expected=$inventory.Expected;Read=$inventory.Read;Method=('TYPED_'+$inventory.Method);Path=(''+(Get-Step7Prop $container 'Name' ''));Resolution=$null}
            }
            return [PSCustomObject]@{Complete=$true;Map=$inventory.Map;Reason='OK';Expected=$inventory.Expected;Read=$inventory.Read;Method=('TYPED_'+$inventory.Method);Path=(''+(Get-Step7Prop $container 'Name' ''));Resolution=$null}
        }
        if ($direct.Expected -gt 0 -and $typeEvidenceComplete -and $typedItems -eq $direct.Expected) {
            return [PSCustomObject]@{Complete=$false;Map=@{};Reason='NO_TYPED_BLOCK_CONTAINER';Expected=0;Read=0;Method='COM_TYPE_METADATA';Path='';Resolution=$null}
        }
    }

    # Fallback for older/partial COM adapters where type metadata is unavailable.
    $resolution=Resolve-Step7BlocksContainer -Program $Program -MaxDepth 3 -AllowEmptyContainer
    if (-not $resolution.Valid) {
        return [PSCustomObject]@{Complete=$false;Map=@{};Reason=$resolution.Reason;Expected=0;Read=0;Method='NONE';Path='';Resolution=$resolution}
    }
    $selected=$resolution.Selected
    return [PSCustomObject]@{Complete=$resolution.InventoryComplete;Map=$resolution.BlockMap;Reason=$resolution.Reason;
        Expected=$selected.ChildCount;Read=$selected.ChildCount;Method=$selected.InventoryMethod;Path=$selected.Path;Resolution=$resolution}
}

function Get-Step7IdentityOnlySoftwareItemTypeEvidence($Item) {
    # STEP7 command-interface container kinds are language-independent. Siemens
    # examples expose ConcreteType constants for block/source/plan containers.
    # Prefer ConcreteType; never infer a container kind from the localized Name.
    $typeRaw=Get-Step7Prop $Item 'Type' $null
    $concreteRaw=Get-Step7Prop $Item 'ConcreteType' $null
    $typeKnown=$false;$isContainer=$false;$concreteKnown=$false;$isBlockContainer=$false

    if ($null -ne $concreteRaw) {
        $concreteText=(''+$concreteRaw).Trim()
        $concreteCode=$null
        try {$concreteCode=[int64]$concreteRaw} catch {}
        if (($null -ne $concreteCode -and $concreteCode -eq 1138689) -or $concreteText -eq 'S7BlockContainer') {
            $typeKnown=$true;$isContainer=$true;$concreteKnown=$true;$isBlockContainer=$true
        } elseif (($null -ne $concreteCode -and $concreteCode -eq 1122308) -or $concreteText -eq 'S7SourceContainer') {
            $typeKnown=$true;$isContainer=$true;$concreteKnown=$true
        } elseif (($null -ne $concreteCode -and $concreteCode -eq 17829889) -or $concreteText -eq 'S7PlanContainer') {
            $typeKnown=$true;$isContainer=$true;$concreteKnown=$true
        }
    }

    if (-not $typeKnown -and $null -ne $typeRaw) {
        $typeText=(''+$typeRaw).Trim()
        if ($typeText -eq 'S7Container') {$typeKnown=$true;$isContainer=$true}
        elseif ($typeText -match '^(S7Block|S7Source|S7Plan)$') {$typeKnown=$true;$isContainer=$false;$concreteKnown=$true}
    }
    return [PSCustomObject]@{TypeKnown=$typeKnown;IsContainer=$isContainer;ConcreteTypeKnown=$concreteKnown;IsBlockContainer=$isBlockContainer}
}
function Get-Step7IdentityOnlyModuleTopology($Entry) {
    $station=Normalize-Step7HierarchyPath (''+$Entry.StationLogPath)
    $module=Normalize-Step7HierarchyPath (''+$Entry.ModuleLogPath)
    if ([string]::IsNullOrWhiteSpace($station) -or [string]::IsNullOrWhiteSpace($module)) {
        return [PSCustomObject]@{Known=$false;ModuleDepth=-1;NestedBelowStation=$false}
    }
    $prefix=$station+'\'
    if (-not $module.StartsWith($prefix,[System.StringComparison]::OrdinalIgnoreCase)) {
        return [PSCustomObject]@{Known=$false;ModuleDepth=-1;NestedBelowStation=$false}
    }
    $relative=$module.Substring($prefix.Length)
    $parts=@($relative.Split('\') | Where-Object {-not [string]::IsNullOrWhiteSpace($_)})
    return [PSCustomObject]@{Known=$true;ModuleDepth=$parts.Count;NestedBelowStation=($parts.Count -gt 1)}
}

function Get-Step7IdentityOnlyBlockScope($Program,$Entry,$Inventory) {
    # Scope is independent from localized display names. Prefer typed COM evidence;
    # use hierarchy only for a truly empty program attached below a station module.
    $direct=$null
    try {$direct=Get-Step7CompleteCollectionItems $Program.Next} catch {}
    if ($null -eq $direct -or -not $direct.Complete) {
        return [PSCustomObject]@{Scope='UNKNOWN';RequiresBlockInventory=$null;Reason='PROGRAM_ITEMS_PARTIAL';DirectItems=-1;TypedItems=0}
    }

    # Scope here means "does PLC block inventory need to be read?". If COM has
    # completely enumerated zero direct software items, there is no possible direct
    # BlockContainer to read, regardless of whether the program-like object belongs
    # to a PLC, HMI, drive, station manager, or an unassigned engineering object.
    if ($direct.Expected -eq 0) {
        return [PSCustomObject]@{Scope='NOT_REQUIRED';RequiresBlockInventory=$false;Reason='EMPTY_PROGRAM_NO_SOFTWARE_ITEMS';DirectItems=0;TypedItems=0}
    }

    $typedItems=0;$typeEvidenceComplete=$true;$typedBlockContainer=$false
    foreach($item in @($direct.Items)) {
        $evidence=Get-Step7IdentityOnlySoftwareItemTypeEvidence $item
        if (-not $evidence.TypeKnown -or ($evidence.IsContainer -and -not $evidence.ConcreteTypeKnown)) {
            $typeEvidenceComplete=$false
            continue
        }
        $typedItems++
        if ($evidence.IsBlockContainer) {$typedBlockContainer=$true}
    }

    if ($typedBlockContainer) {
        return [PSCustomObject]@{Scope='REQUIRED';RequiresBlockInventory=$true;Reason='COM_TYPED_BLOCK_CONTAINER';DirectItems=$direct.Expected;TypedItems=$typedItems}
    }
    if ($Inventory.Map.Count -gt 0) {
        return [PSCustomObject]@{Scope='REQUIRED';RequiresBlockInventory=$true;Reason='NUMERIC_BLOCKS_PRESENT';DirectItems=$direct.Expected;TypedItems=$typedItems}
    }
    if ($direct.Expected -gt 0 -and $typeEvidenceComplete -and $typedItems -eq $direct.Expected) {
        return [PSCustomObject]@{Scope='NOT_REQUIRED';RequiresBlockInventory=$false;Reason='COM_TYPED_NO_BLOCK_CONTAINER';DirectItems=$direct.Expected;TypedItems=$typedItems}
    }
    return [PSCustomObject]@{Scope='UNKNOWN';RequiresBlockInventory=$null;Reason='UNCLASSIFIED_PROGRAM_STRUCTURE';DirectItems=$direct.Expected;TypedItems=$typedItems}
}

function Get-Step7IdentityOnlySnapshot($Project) {
    $entries=@(Get-Step7HierarchyInventory $Project -IdentityVersion 4); $blocks=@(); $conflicts=@(); $allBlocks=$true
    $scopeRequired=0;$scopeNotRequired=0;$scopeUnknown=0
    foreach ($entry in $entries) {
        $program=Resolve-Step7ProgramCommon -project $Project -ProgramName $entry.ProgramName -ProgramLogPath $entry.ProgramLogPath -ExpectedProgramInstanceId $entry.ProgramInstanceId -ControllerId $entry.ControllerId
        if ($null -eq $program) { throw 'FATAL_IDENTITY_HIERARCHY_CHANGED' }
        $inventory=Get-Step7IdentityOnlyBlockInventory $program
        $scope=Get-Step7IdentityOnlyBlockScope $program $entry $inventory
        if ($scope.Scope -eq 'REQUIRED') {$scopeRequired++}
        elseif ($scope.Scope -eq 'NOT_REQUIRED') {$scopeNotRequired++}
        else {$scopeUnknown++}
        if ($scope.Scope -ne 'NOT_REQUIRED' -and -not $inventory.Complete) { $allBlocks=$false }
        $status=$(if($scope.Scope -eq 'NOT_REQUIRED'){'NOT_APPLICABLE'}elseif($inventory.Complete){'READ'}else{'READ_PARTIAL'})
        $entry | Add-Member -Force -NotePropertyName BlockInventoryStatus -NotePropertyValue $status
        $entry | Add-Member -Force -NotePropertyName ExpectedBlockCount -NotePropertyValue $inventory.Map.Count
        $entry | Add-Member -Force -NotePropertyName BlockInventoryReason -NotePropertyValue $inventory.Reason
        $entry | Add-Member -Force -NotePropertyName BlockInventoryReadMethod -NotePropertyValue $inventory.Method
        $entry | Add-Member -Force -NotePropertyName BlockInventoryPath -NotePropertyValue $inventory.Path
        $entry | Add-Member -Force -NotePropertyName BlockInventoryScope -NotePropertyValue $scope.Scope
        $entry | Add-Member -Force -NotePropertyName RequiresBlockInventory -NotePropertyValue $scope.RequiresBlockInventory
        $entry | Add-Member -Force -NotePropertyName BlockInventoryScopeReason -NotePropertyValue $scope.Reason
        $entry | Add-Member -Force -NotePropertyName BlockInventoryScopeDirectItems -NotePropertyValue $scope.DirectItems
        $entry | Add-Member -Force -NotePropertyName BlockInventoryScopeTypedItems -NotePropertyValue $scope.TypedItems
        foreach ($blockName in @($inventory.Map.Keys | Sort-Object)) {
            $blockObject=$inventory.Map[$blockName]
            $blocks += [PSCustomObject]@{Project=$entry.Project;Program=$entry.ProgramName;ControllerId=$entry.ControllerId;
                ProgramInstanceId=$entry.ProgramInstanceId;ProgramLogPath=$entry.ProgramLogPath;Block=$blockName;
                Language=(''+(Get-Step7Prop $blockObject 'Language' ''));Size=(''+(Get-Step7Prop $blockObject 'Size' ''));
                KnowHowProtection=(''+(Get-Step7Prop $blockObject 'KnowHowProtection' ''));
                IsEncrypted=(''+(Get-Step7Prop $blockObject 'IsEncrypted' ''))}
        }
    }
    # A second hierarchy capture detects reordering/additions/removal during acquisition.
    $second=@(Get-Step7HierarchyInventory $Project -IdentityVersion 4)
    $before=@($entries | ForEach-Object {$_.ControllerId+'|'+$_.ProgramInstanceId} | Sort-Object)
    $after=@($second | ForEach-Object {$_.ControllerId+'|'+$_.ProgramInstanceId} | Sort-Object)
    if (($before -join "`n") -cne ($after -join "`n")) { throw 'FATAL_IDENTITY_HIERARCHY_CHANGED' }
    return [PSCustomObject]@{Programs=@($entries);Blocks=@($blocks);Conflicts=@($conflicts);
        Complete=$true;BlockInventoryComplete=$allBlocks;BlockInventoryRequiredPrograms=$scopeRequired;
        BlockInventoryNotRequiredPrograms=$scopeNotRequired;BlockInventoryUnknownPrograms=$scopeUnknown;
        GenerateSourceCalls=0;FullStep7Exports=0}
}

function Resolve-Step7IdentityProject($Session,[string]$ProjectPath,[string]$ProjectName) {
    $matches=@();$projects=$Session.Projects
    $expected=Normalize-Step7Path $ProjectPath
    $expectedFolder=Normalize-Step7Path (Split-Path -Parent $ProjectPath)
    for($projectIndex=1;$projectIndex -le $projects.Count;$projectIndex++) {
        $candidate=$projects.Item($projectIndex)
        $actual=Normalize-Step7Path (''+(Get-Step7Prop $candidate 'LogPath' ''))
        if ($actual -and ($actual -eq $expected -or $actual -eq $expectedFolder) -and (''+$candidate.Name) -eq $ProjectName) {
            $matches += [PSCustomObject]@{Object=$candidate;ProjectIndex=$projectIndex;ProjectLogPath=(''+$candidate.LogPath)}
        }
    }
    if ($matches.Count -ne 1) { throw 'FATAL_IDENTITY_PROJECT_PATH_NOT_UNIQUE_OR_NOT_VISIBLE' }
    return $matches[0]
}
