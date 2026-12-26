<#
.SYNOPSIS
    32-bit (x86) Siemens STARTER Hybrid+ exporter running strictly on an isolated copy.
.DESCRIPTION
    Connects to Siemens STARTER via 32-bit COM (Simotion.Application), attaches to
    the isolated .s7p copy supplied in SpecPath, exports complete Device.Export() XML
    for every drive device, and performs targeted Hybrid+ COM enrichment of:
      1. Non-zero BICO connectors/binectors (human-readable ActValue strings),
      2. Modified writable p* parameters (where XML Value != VarInitDefVal),
      3. Curated passport parameters (motor nameplate, limits, telegrams, safety).
    Writes progress heartbeats, COM enrichment JSON, and worker status JSON atomically.
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$SpecPath
)

$ErrorActionPreference = 'Stop'
# Keep redirected worker output readable in the coordinator's UTF-8 job log.
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Write-JsonAtomic {
    param([string]$Path, [object]$Object, [int]$Depth = 10)
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $tmp = "$Path.tmp.$PID"
    $json = $Object | ConvertTo-Json -Depth $Depth
    [System.IO.File]::WriteAllText($tmp, $json, [System.Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}

function Write-WorkerProgress {
    param(
        [string]$Path,
        [string]$Phase,
        [string]$CurrentObject = '',
        [int]$Processed = 0,
        [int]$Total = 0
    )
    if (-not $Path) { return }
    $doc = [ordered]@{
        phase          = $Phase
        current_object = $CurrentObject
        processed      = $Processed
        total          = $Total
        updated_utc    = [DateTime]::UtcNow.ToString('o')
    }
    try { Write-JsonAtomic -Path $Path -Object $doc -Depth 4 } catch {}
}

function Test-StopRequested {
    param([string]$StopFile)
    return ($StopFile -and (Test-Path -LiteralPath $StopFile))
}

function Get-SafeName {
    param([string]$Value, [string]$Fallback = 'Device')
    $clean = ([string]$Value) -replace '[^A-Za-z0-9._-]', '_'
    $clean = $clean.Trim('_')
    if (-not $clean) { return $Fallback }
    if ($clean.Length -gt 64) { return $clean.Substring(0, 64) }
    return $clean
}

function Test-ValuesDiffer {
    param([string]$Left, [string]$Right)
    $a = $Left.Trim()
    $b = $Right.Trim()
    if ($a -eq $b) { return $false }
    $da = 0.0; $db = 0.0
    $inv = [System.Globalization.CultureInfo]::InvariantCulture
    $style = [System.Globalization.NumberStyles]::Float
    if ([double]::TryParse($a, $style, $inv, [ref]$da) -and [double]::TryParse($b, $style, $inv, [ref]$db)) {
        return ($da -ne $db)
    }
    return $true
}

function Get-DriveNameKey {
    # Use the coordinator's Unicode casefold table for non-ASCII characters.
    # .NET ToLowerInvariant does not implement casefold expansions such as ss.
    param([string]$Value)
    if ($Value -cmatch '^[\x00-\x7F]*$') { return $Value.ToLowerInvariant() }
    $key = [System.Text.StringBuilder]::new()
    for ($i = 0; $i -lt $Value.Length; $i++) {
        $code = [char]::ConvertToUtf32($Value, $i)
        if ($code -lt 128) {
            [void]$key.Append([char]::ToLowerInvariant($Value[$i]))
        }
        else {
            $fold = if ($null -ne $script:driveNameCasefold) {
                $script:driveNameCasefold.PSObject.Properties[$code.ToString('x')]
            } else { $null }
            if ($null -ne $fold) { [void]$key.Append([string]$fold.Value) }
            elseif ($code -le 65535) { [void]$key.Append([char]::ToLowerInvariant([char]$code)) }
            else { [void]$key.Append([char]::ConvertFromUtf32($code)) }
            if ($code -gt 65535) { $i++ }
        }
    }
    return $key.ToString()
}

function Get-DriveIdKey {
    param([string]$Value)
    $key = Get-DriveNameKey $Value.Trim()
    if ($key -cmatch '^[0-9]+$') {
        $key = $key.TrimStart('0')
        if ($key -eq '') { return '0' }
    }
    return $key
}

function Test-DriveTokenBoundary {
    # UnicodeCategory values 0..4 are letters and 8..10 are numbers.
    param([string]$Value, [int]$Offset)
    if ($Offset -lt 0 -or $Offset -ge $Value.Length) { return $true }
    if ([char]::IsLowSurrogate($Value[$Offset])) { $Offset-- }
    $category = [int][System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($Value, $Offset)
    return ($category -gt 4 -and ($category -lt 8 -or $category -gt 10))
}

function Resolve-XmlDriveObject {
    <#
    .SYNOPSIS
        Return the single COM owner of an XML symbol on this device, if known.
    .DESCRIPTION
        Resolve explicit IDs and names first, then compare the full path hint
        before searching for bounded name occurrences. A tier with multiple
        matches ends resolution. Python records the ambiguous XML location.
        Keep precedence and token boundaries in sync with _resolve_drive_object.
    #>
    param([string]$Hint, [string]$XmlName, [string]$XmlId, [object[]]$DriveObjects)
    $explicitKey = Get-DriveNameKey $XmlName
    $nameIsId = $explicitKey -cmatch '^[0-9]+$'
    if (-not $XmlId -and $nameIsId) { $XmlId = $XmlName }
    $idKey = Get-DriveIdKey $XmlId
    $owners = @(if ($idKey) { $DriveObjects | Where-Object { $_.id_key.Equals($idKey, [StringComparison]::Ordinal) } })
    if ($owners.Count -eq 0 -and $explicitKey) {
        $owners = @($DriveObjects | Where-Object { $_.name_key.Equals($explicitKey, [StringComparison]::Ordinal) })
        if ($owners.Count -eq 0 -and -not $nameIsId) { return }
    }
    $hintKey = Get-DriveNameKey $Hint
    if ($owners.Count -eq 0) {
        $owners = @($DriveObjects | Where-Object { $_.name_key.Equals($hintKey, [StringComparison]::Ordinal) })
    }
    if ($owners.Count -eq 0) {
        $owners = @(foreach ($drive in $DriveObjects) {
            $offset = $hintKey.IndexOf($drive.name_key, [StringComparison]::Ordinal)
            while ($offset -ge 0) {
                if ((Test-DriveTokenBoundary $hintKey ($offset - 1)) -and
                    (Test-DriveTokenBoundary $hintKey ($offset + $drive.name_key.Length))) {
                    $drive
                    break
                }
                $offset = $hintKey.IndexOf($drive.name_key, $offset + 1, [StringComparison]::Ordinal)
            }
        })
    }
    if ($owners.Count -eq 1) { return $owners[0] }
}

function Get-XmlDriveIdentity {
    # Read the same attributes and DriveObject scope as Python's XML parser.
    param([System.Xml.XmlReader]$Reader)
    $isDrive = $Reader.LocalName -ieq 'DriveObject'
    $attrs = @{}
    while ($Reader.MoveToNextAttribute()) {
        $attrs[$Reader.LocalName] = $Reader.Value.Trim()
    }
    [void]$Reader.MoveToElement()
    $name = [string]$attrs.DriveObject
    $driveId = [string]$attrs.DriveId
    if (-not $driveId) { $driveId = [string]$attrs.DriveObjectId }
    if ($isDrive) {
        if (-not $name) { $name = [string]$attrs.Name }
        if (-not $driveId) { $driveId = [string]$attrs.Id }
    }
    return @{ name = $name; id = $driveId }
}

function Get-XmlEnrichmentCandidates {
    <#
    .SYNOPSIS
        Fast XmlReader pass over Device.Export() ISymbol.xml files to locate changed
        BICO connectors/binectors, other non-zero BICO links, and modified p* params.
    .DESCRIPTION
        Real Siemens STARTER ISymbol.xml stores each parameter as:
          <Symbol Name="p840[0]">
            <Value Type="VT_UI4" Value="137034752"/>
            <ESSymbolDescr ...>
              <VarInitDefVal Type="VT_UI4" Value="0"/>
            </ESSymbolDescr>
          </Symbol>
        Each ISymbol.xml lives directly inside its owning Drive Object directory
        (e.g. XML_<Device>\<DO_Name>\ISymbol.xml).
    .PARAMETER Status
        Optional worker status dictionary to receive XML reader warnings with the file path.
    #>
    param(
        [string]$DeviceXmlDir,
        [object[]]$DriveObjects,
        [System.Collections.IDictionary]$Status = $null
    )
    $bicoChanged = [System.Collections.Generic.List[object]]::new()
    $bicoOther = [System.Collections.Generic.List[object]]::new()
    $changedParams = [System.Collections.Generic.List[object]]::new()
    if (-not (Test-Path -LiteralPath $DeviceXmlDir)) {
        return @{ bico_changed = $bicoChanged; bico_other = $bicoOther; changed = $changedParams }
    }
    $xmlFiles = Get-ChildItem -LiteralPath $DeviceXmlDir -Recurse -Filter 'ISymbol.xml' -File -ErrorAction SilentlyContinue |
        Sort-Object FullName
    foreach ($file in $xmlFiles) {
        $doHint = if ($file.DirectoryName -eq $DeviceXmlDir) { $file.BaseName } else { $file.Directory.Name }
        $ownerCache = [System.Collections.Generic.Dictionary[string,object]]::new([StringComparer]::Ordinal)
        $reader = $null
        try {
            $settings = [System.Xml.XmlReaderSettings]::new()
            $settings.DtdProcessing = [System.Xml.DtdProcessing]::Prohibit
            $settings.IgnoreWhitespace = $true
            $settings.IgnoreComments = $true
            $reader = [System.Xml.XmlReader]::Create($file.FullName, $settings)

            $curName = $null
            $curVal = $null
            $curType = $null
            $curDef = $null
            $symbolDepth = -1
            $ownerAtDepth = @{}

            $flushSymbol = {
                if (-not $curName -or $null -eq $curVal) { return }
                if ($curName -notmatch '(?i)^([pr])(\d+)(?:\[(\d+)\])?$') { return }
                $isWritable = ($Matches[1].ToLowerInvariant() -eq 'p')
                $paramNum = [int]$Matches[2]
                $paramIdx = if ($Matches[3]) { [int]$Matches[3] } else { 0 }
                $valStr = [string]$curVal
                $defStr = if ($null -ne $curDef) { [string]$curDef } else { $null }
                $differs = ($null -ne $defStr -and (Test-ValuesDiffer $valStr $defStr))
                $isPackedBico = $false
                # SINAMICS BICO sinks are always writable p* parameters packed as VT_UI4.
                if ($isWritable -and ($curType -eq '19' -or $curType -ieq 'VT_UI4') -and ($valStr -match '^\d+$')) {
                    if ([uint64]$valStr -ge 65536) {
                        $isPackedBico = $true
                    }
                }
                if (-not $isPackedBico -and -not ($isWritable -and $differs)) { return }
                $ownerHint = $curOwner.name + [char]0 + $curOwner.id
                if (-not $ownerCache.ContainsKey($ownerHint)) {
                    $ownerCache[$ownerHint] = Resolve-XmlDriveObject $doHint $curOwner.name $curOwner.id $DriveObjects
                }
                $owner = $ownerCache[$ownerHint]
                if ($null -eq $owner) { return }
                $candidate = @{ owner_key = $owner.key; num = $paramNum; idx = $paramIdx }
                if ($isPackedBico) {
                    if ($differs) {
                        $bicoChanged.Add($candidate)
                    }
                    else {
                        $bicoOther.Add($candidate)
                    }
                }
                else {
                    $changedParams.Add($candidate)
                }
            }

            while ($reader.Read()) {
                if ($reader.NodeType -eq [System.Xml.XmlNodeType]::Element) {
                    $elName = $reader.LocalName
                    $localOwner = Get-XmlDriveIdentity $reader
                    $hasLocalOwner = [bool]($localOwner.name -or $localOwner.id)
                    $ownerAtDepth[$reader.Depth] = if ($hasLocalOwner -or $reader.Depth -eq 0) {
                        $localOwner
                    } else { $ownerAtDepth[$reader.Depth - 1] }
                    if ($elName -eq 'Symbol') {
                        $symName = $reader.GetAttribute('Name')
                        if ($symName -and ($symName -match '(?i)^[pr]\d+(?:\[\d+\])?$')) {
                            if ($null -ne $curName) { & $flushSymbol }
                            $curName = $symName
                            $curVal = $reader.GetAttribute('Value')
                            $curType = $reader.GetAttribute('VarType')
                            $curDef = $reader.GetAttribute('VarInitDefVal')
                            $curOwner = $ownerAtDepth[$reader.Depth]
                            $symbolHasLocalOwner = $hasLocalOwner
                            $symbolDepth = $reader.Depth
                            if ($reader.IsEmptyElement) {
                                & $flushSymbol
                                $curName = $null
                                $symbolDepth = -1
                            }
                        }
                    }
                    elseif ($null -ne $curName) {
                        if ($elName -eq 'ESSymbolDescr' -and $reader.Depth -eq ($symbolDepth + 1) -and
                            -not $symbolHasLocalOwner -and $hasLocalOwner) {
                            $curOwner = $localOwner
                        }
                        elseif ($elName -eq 'Value') {
                            $curVal = $reader.GetAttribute('Value')
                            $curType = $reader.GetAttribute('Type')
                        }
                        elseif ($elName -eq 'VarInitDefVal') {
                            $curDef = $reader.GetAttribute('Value')
                        }
                    }
                }
                elseif ($reader.NodeType -eq [System.Xml.XmlNodeType]::EndElement) {
                    if ($reader.LocalName -eq 'Symbol' -and $reader.Depth -eq $symbolDepth) {
                        & $flushSymbol
                        $curName = $null
                        $curVal = $null
                        $curType = $null
                        $curDef = $null
                        $symbolDepth = -1
                    }
                }
            }
            if ($null -ne $curName) { & $flushSymbol }
        }
        catch {
            if ($null -ne $Status) {
                $Status.warnings += "Cannot read ISymbol.xml '$($file.FullName)': $($_.Exception.Message)"
            }
        }
        finally {
            if ($null -ne $reader) { $reader.Dispose() }
        }
    }
    return @{ bico_changed = $bicoChanged; bico_other = $bicoOther; changed = $changedParams }
}

function Read-ComParameter {
    <#
    .SYNOPSIS
        Read only the minimal COM properties needed for each enrichment reason
        to minimize cross-process DCOM round-trips.
    #>
    param([object]$ParamsCollection, [int]$Number, [int]$Index, [string]$Reason = 'passport')
    $paramObj = $null
    try {
        try {
            $paramObj = $ParamsCollection.Item($Number, $Index)
        }
        catch {
            if ($Index -eq 0) {
                $paramObj = $ParamsCollection.Item($Number)
            }
            else {
                return $null
            }
        }
        if ($null -eq $paramObj) { return $null }
        $row = [ordered]@{
            number          = $Number
            index           = $Index
            name            = ''
            prefix          = ''
            act_value       = ''
            init_value      = ''
            enum_value_text = ''
            dimension       = ''
            comment         = ''
            reason          = $Reason
        }
        # The numeric COM lookup does not establish the p/r kind. Let Python
        # use an untyped response only where the XML has a single kind.
        try { $row.name = [string]$paramObj.Name } catch {}
        if ($row.name.Trim() -match '^([pr])\d+(?:\[\d+\])?$') {
            $row.prefix = $Matches[1].ToLowerInvariant()
        }
        try { $row.act_value = [string]$paramObj.ActValue } catch {}
        try { $row.comment = [string]$paramObj.Comment } catch {}
        if ($Reason -ne 'bico') {
            try { $row.dimension = [string]$paramObj.Dimension } catch {}
            try { $row.enum_value_text = [string]$paramObj.EnumValueText } catch {}
        }
        return $row
    }
    catch {
        return $null
    }
    finally {
        if ($null -ne $paramObj) {
            try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($paramObj) } catch {}
        }
    }
}

$spec = Get-Content -LiteralPath $SpecPath -Raw -Encoding UTF8 | ConvertFrom-Json
$script:driveNameCasefold = $spec.drive_name_casefold
$status = [ordered]@{
    schema          = 'factory-starter-worker-status-v1'
    ok              = $false
    stopped         = $false
    started_utc     = [DateTime]::UtcNow.ToString('o')
    finished_utc    = $null
    starter_version = ''
    project_name    = ''
    devices         = @()
    errors          = @()
    warnings        = @()
}
$enrichment = [ordered]@{
    schema  = 'factory-starter-com-enrichment-v1'
    devices = @()
}

$app = $null
$proj = $null
$attached = $false

try {
    if ([Environment]::Is64BitProcess) {
        throw 'STARTER_X86_REQUIRED: ExportStarterProject.ps1 must run in 32-bit SysWOW64 PowerShell.'
    }
    if (-not (Test-Path -LiteralPath $spec.copy_s7p)) {
        throw "STARTER_COPY_MISSING: $($spec.copy_s7p)"
    }
    if (-not (Test-Path -LiteralPath $spec.raw_xml_dir)) {
        New-Item -ItemType Directory -Path $spec.raw_xml_dir -Force | Out-Null
    }

    Write-WorkerProgress -Path $spec.progress_json -Phase 'STARTER_CONNECTING'
    $app = New-Object -ComObject 'Simotion.Application'
    try { $status.starter_version = [string]$app.Installation.Version } catch {}

    if (Test-StopRequested $spec.stop_file) {
        $status.stopped = $true
        throw 'STOP_REQUESTED'
    }

    Write-WorkerProgress -Path $spec.progress_json -Phase 'STARTER_OPENING' -CurrentObject (Split-Path -Leaf $spec.copy_s7p)
    $proj = $app.AttachToProject([string]$spec.copy_s7p)
    $attached = $true
    try { $status.project_name = [string]$proj.Name } catch {}

    # Always iterate STARTER collections via _NewEnum (foreach), never numeric .Item(1).
    $deviceList = @()
    foreach ($d in $proj.Devices) {
        $deviceList += $d
    }
    $totalDevices = $deviceList.Count
    $maxPerDo = if ($spec.max_com_params_per_do) { [int]$spec.max_com_params_per_do } else { 150 }
    $passportNums = @()
    if ($spec.passport_params) {
        foreach ($pn in $spec.passport_params) { $passportNums += [int]$pn }
    }

    $devIndex = 0
    foreach ($device in $deviceList) {
        $devIndex++
        if (Test-StopRequested $spec.stop_file) {
            $status.stopped = $true
            throw 'STOP_REQUESTED'
        }
        $devName = "Device_$devIndex"
        $devType = ''
        $devExtType = ''
        try { $devName = [string]$device.Name } catch {}
        try { $devType = [string]$device.TypeName } catch {}
        try { $devExtType = [string]$device.ExternalTypeName } catch {}

        $devFolder = "{0:D2}_{1}" -f $devIndex, (Get-SafeName $devName "Device_$devIndex")
        $devXmlDir = Join-Path $spec.raw_xml_dir $devFolder
        New-Item -ItemType Directory -Path $devXmlDir -Force | Out-Null

        Write-WorkerProgress -Path $spec.progress_json -Phase 'STARTER_XML_EXPORT' -CurrentObject $devName -Processed ($devIndex - 1) -Total $totalDevices
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $devErrors = @()
        $xmlFileCount = 0
        try {
            $device.Export($devXmlDir, '')
            $xmlFileCount = (Get-ChildItem -LiteralPath $devXmlDir -Recurse -File -Filter '*.xml' -ErrorAction Stop | Measure-Object).Count
            if ($xmlFileCount -eq 0) {
                # The coordinator can still seal the remaining devices as a partial export.
                $status.warnings += "Device.Export produced no XML for '$devName' in '$devXmlDir'."
            }
        }
        catch {
            $devErrors += "Device.Export failed for ${devName}: $($_.Exception.Message)"
        }
        $exportSeconds = [Math]::Round($sw.Elapsed.TotalSeconds, 2)

        # Collect DCC / ST unit metadata exposed by the device.
        $dccUnits = @()
        try {
            foreach ($unit in $device.Units) {
                $uRow = [ordered]@{ name = ''; type_name = ''; assigned_do = ''; param_base = $null }
                try { $uRow.name = [string]$unit.Name } catch {}
                try { $uRow.type_name = [string]$unit.TypeName } catch {}
                try { $uRow.assigned_do = [string]$unit.AssignedDOName() } catch {}
                try { $uRow.param_base = [int]$unit.DCCParameterNumberBase } catch {}
                $dccUnits += $uRow
                try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($unit) } catch {}
            }
        } catch {}

        # Collect the complete device catalog before assigning XML candidates.
        # TOs and SubObjects may both expose the same name/DriveId pair.
        $doObjects = @()
        $seenDoKeys = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
        foreach ($colName in @('TOs', 'SubObjects')) {
            try {
                $col = $device.$colName
                if ($null -eq $col) { continue }
                foreach ($item in $col) {
                    $itemName = ''
                    try { $itemName = ([string]$item.Name).Trim() } catch {}
                    if (-not $itemName) { continue }
                    $driveId = $null
                    try {
                        $id = $item.DriveId
                        if ($null -ne $id) { $driveId = [int]$id }
                    } catch {}
                    $idKey = Get-DriveIdKey ([string]$driveId)
                    $key = $itemName + [char]0 + $idKey
                    if ($seenDoKeys.Add($key)) {
                        $doObjects += @{
                            object = $item
                            name = $itemName
                            name_key = Get-DriveNameKey $itemName
                            drive_id = $driveId
                            id_key = $idKey
                            key = $key
                        }
                    }
                }
            } catch {}
        }

        Write-WorkerProgress -Path $spec.progress_json -Phase 'STARTER_COM_ENRICH' -CurrentObject $devName -Processed ($devIndex - 1) -Total $totalDevices
        $candidates = Get-XmlEnrichmentCandidates -DeviceXmlDir $devXmlDir -DriveObjects $doObjects -Status $status
        $devEnrich = [ordered]@{
            device_name        = $devName
            device_folder      = $devFolder
            type_name          = $devType
            external_type_name = $devExtType
            dcc_units          = $dccUnits
            drive_objects      = @()
        }

        $swCom = [System.Diagnostics.Stopwatch]::StartNew()
        foreach ($drive in $doObjects) {
            if (Test-StopRequested $spec.stop_file) {
                $status.stopped = $true
                throw 'STOP_REQUESTED'
            }
            $doObj = $drive.object
            $doName = $drive.name
            $doType = ''
            $doExtType = ''
            try { $doType = [string]$doObj.TypeName } catch {}
            try { $doExtType = [string]$doObj.ExternalTypeName } catch {}

            # Build prioritized unique (num, idx) queue for this DO:
            # 1. Changed non-zero BICO links, 2. Curated passport params,
            # 3. Remaining non-zero BICO links, 4. Changed writable p* params.
            Write-WorkerProgress -Path $spec.progress_json -Phase 'STARTER_COM_ENRICH' -CurrentObject "$devName · $doName" -Processed ($devIndex - 1) -Total $totalDevices
            $queue = [System.Collections.Generic.List[object]]::new()
            $seenPair = @{}
            $doKey = $drive.key
            $addCandidate = {
                param([int]$num, [int]$idx, [string]$reason)
                $pairKey = "$num`:$idx"
                if (-not $seenPair.ContainsKey($pairKey)) {
                    $seenPair[$pairKey] = $true
                    $queue.Add(@{ num = $num; idx = $idx; reason = $reason })
                }
            }
            foreach ($cand in $candidates.bico_changed) {
                if ($cand.owner_key.Equals($doKey, [StringComparison]::Ordinal)) {
                    & $addCandidate $cand.num $cand.idx 'bico'
                }
            }
            foreach ($pn in $passportNums) {
                & $addCandidate $pn 0 'passport'
            }
            foreach ($cand in $candidates.bico_other) {
                if ($cand.owner_key.Equals($doKey, [StringComparison]::Ordinal)) {
                    & $addCandidate $cand.num $cand.idx 'bico'
                }
            }
            foreach ($cand in $candidates.changed) {
                if ($cand.owner_key.Equals($doKey, [StringComparison]::Ordinal)) {
                    & $addCandidate $cand.num $cand.idx 'changed'
                }
            }

            $enrichedParams = @()
            $capped = $false
            $readCount = 0
            $paramsCol = $null
            try { $paramsCol = $doObj.Parameters } catch {}
            if ($null -ne $paramsCol) {
                foreach ($entry in $queue) {
                    if ($readCount -ge $maxPerDo) {
                        $capped = $true
                        break
                    }
                    if (($readCount % 25) -eq 0 -and (Test-StopRequested $spec.stop_file)) {
                        $status.stopped = $true
                        throw 'STOP_REQUESTED'
                    }
                    $readCount++
                    $paramRow = Read-ComParameter -ParamsCollection $paramsCol -Number $entry.num -Index $entry.idx -Reason $entry.reason
                    if ($null -ne $paramRow) {
                        $enrichedParams += $paramRow
                    }
                }
                try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($paramsCol) } catch {}
                $paramsCol = $null
            }
            try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($doObj) } catch {}

            $devEnrich.drive_objects += [ordered]@{
                name               = $doName
                type_name          = $doType
                external_type_name = $doExtType
                drive_id           = $drive.drive_id
                com_probed         = $readCount
                com_enriched       = $enrichedParams.Count
                com_capped         = $capped
                parameters         = $enrichedParams
            }
        }
        $comSeconds = [Math]::Round($swCom.Elapsed.TotalSeconds, 2)

        $enrichment.devices += $devEnrich
        $status.devices += [ordered]@{
            name               = $devName
            folder             = $devFolder
            type_name          = $devType
            external_type_name = $devExtType
            xml_files          = $xmlFileCount
            drive_object_count = $doObjects.Count
            drive_objects      = @($devEnrich.drive_objects | ForEach-Object { $_.name })
            dcc_unit_count     = $dccUnits.Count
            xml_export_seconds = $exportSeconds
            com_enrich_seconds = $comSeconds
            errors             = $devErrors
        }
        if ($devErrors.Count -gt 0) {
            $status.errors += $devErrors
        }
        $doObjects = @()
        try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($device) } catch {}
    }
    $deviceList = @()

    Write-WorkerProgress -Path $spec.progress_json -Phase 'STARTER_CLOSING' -Processed $totalDevices -Total $totalDevices
    # A completed device loop is usable even with per-device export errors.
    # The coordinator evaluates each device and seals the output with its coverage.
    $status.ok = ($status.devices.Count -gt 0)
    if ($status.devices.Count -eq 0) {
        $status.errors += 'STARTER_NO_DEVICES_EXPORTED'
    }
}
catch {
    if (-not $status.stopped) {
        $status.errors += $_.Exception.Message
    }
    $status.ok = $false
}
finally {
    if ($null -ne $proj) {
        try { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($proj) } catch {}
        $proj = $null
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
    if ($attached -and $null -ne $app) {
        try { $app.DetachFromProject() } catch {}
    }
    if ($null -ne $app) {
        try { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($app) } catch {}
        $app = $null
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
    [GC]::Collect()
    $status.finished_utc = [DateTime]::UtcNow.ToString('o')
    try { Write-JsonAtomic -Path $spec.com_enrichment_json -Object $enrichment -Depth 10 } catch {}
    try { Write-JsonAtomic -Path $spec.status_json -Object $status -Depth 8 } catch {}
}

foreach ($message in $status.warnings) { Write-Warning $message }
foreach ($message in $status.errors) { [Console]::Error.WriteLine($message) }
if ($status.stopped) { exit 2 }
if (-not $status.ok) { exit 1 }
exit 0
