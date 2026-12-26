param(
    [Parameter(Mandatory=$true)][string]$Root,
    [Parameter(Mandatory=$true)][string]$ExporterHome,
    [switch]$ScanOnly,
    [switch]$Force,
    [switch]$IncludeArchive,
    [string]$AssetFilter = "",
    [int]$Step7TimeoutMinutes = 20,
    [int]$TiaTimeoutMinutes = 20,
    [int]$WinCCTimeoutMinutes = 10,
    [int]$RunLimitMinutes = 0,
    [switch]$RetryIncomplete,
    [switch]$RetryPartialOnly,
    [switch]$KeepAwake,
    [string]$OutputRoot = ""
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'Step7RunSafety.ps1')

$step7IncrementalLib = Join-Path $PSScriptRoot "Step7Incremental.ps1"
if (Test-Path -LiteralPath $step7IncrementalLib) { . $step7IncrementalLib }

function FullPath([string]$p) {
    $p = ("" + $p).Trim().Trim('"')
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\') }
    return [IO.Path]::GetFullPath($p)
}

function Test-FactoryRoot([string]$p) {
    if ([string]::IsNullOrWhiteSpace($p)) { return $false }
    try {
        foreach ($d in [IO.Directory]::EnumerateDirectories($p)) {
            $n = [IO.Path]::GetFileName($d)
            if ($n -match '(?i)^(?:КЦ|KTS|KC)[-_ ]?1$') { return $true }
            if ($n -match '(?i)^(?:КЦ|KTS|KC)[-_ ]?2$') { return $true }
            if ($n -match '(?i)^(?:СПЦ|SPC)$') { return $true }
        }
    } catch {}
    return $false
}

function Resolve-FactoryRoot([string]$candidate,[string]$exporterHome) {
    $starts = @($candidate,$exporterHome)
    $visited = @{}

    # Pass 1: exact start folders and their parents.
    foreach ($start in $starts) {
        if ([string]::IsNullOrWhiteSpace($start)) { continue }
        $cur = FullPath $start
        for ($i=0; $i -lt 8; $i++) {
            if (-not $visited.ContainsKey($cur)) {
                $visited[$cur] = $true
                if (Test-FactoryRoot $cur) { return $cur }
            }
            $parent = [IO.Directory]::GetParent($cur)
            if ($null -eq $parent) { break }
            if ($parent.FullName -eq $cur) { break }
            $cur = $parent.FullName
        }
    }

    # Pass 2: immediate children of those ancestors. This covers the common
    # engineering-PC layout where the exporter lives in Desktop\\Agent while
    # the project root is the sibling Desktop\\АКТУАЛЬНЫЕ ПРОЕКТЫ.
    foreach ($start in $starts) {
        if ([string]::IsNullOrWhiteSpace($start)) { continue }
        $cur = FullPath $start
        for ($i=0; $i -lt 8; $i++) {
            try {
                foreach ($child in [IO.Directory]::EnumerateDirectories($cur)) {
                    if (Test-FactoryRoot $child) { return (FullPath $child) }
                }
            } catch {}
            $parent = [IO.Directory]::GetParent($cur)
            if ($null -eq $parent) { break }
            if ($parent.FullName -eq $cur) { break }
            $cur = $parent.FullName
        }
    }

    # Keep legacy fallback, but make the failure explicit in console output.
    $fallback = FullPath $candidate
    Write-Host ("WARNING: factory root markers КЦ/KTS/SPC were not found. Falling back to: " + $fallback) -ForegroundColor Yellow
    return $fallback
}

function SafeName([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return "unnamed" }
    foreach ($c in [IO.Path]::GetInvalidFileNameChars()) { $s = $s.Replace([string]$c, "_") }
    return $s.Trim()
}

function Get-AlgorithmRevision($row) {
    if ($null -eq $row) { return 'GENERIC_R1' }
    if ($row.ProjectType -eq 'STEP7_CLASSIC') { return 'STEP7_FAST_R13_STABLE_CLASSIFIED' }
    if ($row.ProjectType -like 'TIA_*' -and $row.ProjectType -notlike 'TIA_ARCHIVE_*') { return 'TIA_OPENNESS_R5_PRE17_DIRECT' }
    if ($row.ProjectType -eq 'WINCC_FLEXIBLE') { return 'WINCC_FLEX_R1' }
    return 'GENERIC_R1'
}

function Get-RecommendedAction([string]$status,[string]$previousStatus='') {
    $effective = $status
    if ($status -eq 'UNCHANGED' -and -not [string]::IsNullOrWhiteSpace($previousStatus)) { $effective = $previousStatus }
    if ($effective -eq 'DONE_STEP7_CLASSIFIED') { return 'No automatic action. Protected/Safety and manual-required STEP7 exceptions are fully classified; review BLOCK_EXPORT_STATUS.csv only if you want to export those sources manually.' }
    if ($effective -match '^DONE') { return 'No action.' }
    if ($effective -eq 'COVERED_BY_MIGRATED_TIA') { return 'No action for this older TIA copy. A newer migrated copy of the same HMI lineage was exported successfully.' }
    if ($effective -eq 'DEFERRED_TIME_LIMIT') { return 'Run stopped at the configured time limit. Start the exporter again; completed unchanged projects will be skipped and this project will continue automatically.' }
    if ($effective -eq 'RAW_HMI_SNAPSHOT_TODO_XML_EXPORT') { return 'Raw WinCC flexible snapshot is saved. Configure/manual XML export only if structured HMI data is required.' }
    if ($effective -eq 'PARTIAL_STEP7') { return 'Review BLOCK_EXPORT_STATUS.csv and STEP7_RECOVERY_LOG.txt. Protected/manual-required exceptions are not treated as failures; PARTIAL means at least one block is still genuinely unresolved (for example timeout, worker failure, or navigation mismatch).' }
    if ($effective -eq 'TODO_STEP7_LOCALE_REQUIRED') { return 'Confirmed locale-sensitive STEP7 case. Set Windows System Locale for non-Unicode programs to the required locale, reboot, verify the project manually, then retry. The exporter never changes locale automatically.' }
    if ($effective -eq 'TODO_STEP7_PATH_PROBLEM') { return 'The diagnostic could not read the exact .s7p path. Verify that the file still exists and is readable on this host, then retry.' }
    if ($effective -eq 'TODO_STEP7_NOT_VISIBLE') { return 'Project is absent from the current STEP7 COM inventory, but absence alone is not a project error. Review STEP7_DIAGNOSTIC evidence; no GUI auto-open is attempted.' }
    if ($effective -eq 'TODO_TIA_PUBLICAPI_MISSING') { return 'Install matching TIA Openness PublicAPI, or migrate a COPY to an installed TIA version and retry that copy.' }
    if ($effective -eq 'TODO_TIA_BROKEN_STRUCTURE') { return 'Project files/folders required by TIA are missing. Restore a complete project copy/archive; automatic retries are skipped until the project changes.' }
    if ($effective -eq 'TODO_TIA_MISSING_COMPONENT') { return 'TIA reports a missing GSD/GSDML/HSP/component. Install the required package, then retry this project.' }
    if ($effective -eq 'TODO_RESTORE_TIA_ARCHIVE') { return 'Restore this .zap archive only if it is the active source; otherwise leave it archived.' }
    if ($effective -match '^PARTIAL_TIA') { return 'Review TIA_OPENNESS_LOG.txt and EXPORT_SUMMARY.txt; retry only if the missing XML objects are needed.' }
    if ($effective -match '^TIMEOUT') { return 'Check Siemens modal/security/version dialog. The timed-out process tree was killed; retry only this project after fixing the cause.' }
    if ($effective -match '^FAILED') { return 'See the per-project logs and fix the concrete error before retrying.' }
    if ($effective -match '^FINGERPRINT') { return 'Check path/access permissions for this project.' }
    if ($effective -eq 'TODO_UNSUPPORTED') { return 'No automatic adapter exists for this project type; manual/adapter work is required.' }
    if ($effective -match '^SKIPPED_ADAPTER') { return 'Earlier project of this adapter/version blocked the queue. Fix that adapter/version, then use Retry incomplete.' }
    if ($effective -eq 'SKIPPED_ARCHIVE') { return 'No action unless this archive/backup is actually the active engineering source.' }
    if ($effective -eq 'SKIPPED_RETRY_PARTIAL_MODE') { return 'No action in partial-only retry mode.' }
    return 'Review the project status/log.'
}

function Get-TiaVersionNumber([string]$projectType) {
    if (("" + $projectType) -match '^TIA_V(\d+)$') {
        try { return [int]$Matches[1] } catch {}
    }
    return 0
}

function Get-HmiLineageKey($row) {
    if ($null -eq $row -or $row.Role -ne 'HMI_TIA' -or $row.ProjectType -notmatch '^TIA_V\d+$') { return '' }
    try {
        $parent = Split-Path -Parent $row.ProjectPath
        $leaf = Split-Path -Leaf $parent
        # Strip migration suffix chains such as _V13_SP1_V17, -V15.1, _SP2.
        $base = $leaf
        for ($i=0; $i -lt 5; $i++) {
            $next = $base -replace '(?i)(?:[_ -](?:V\d+(?:[._-]\d+)?|SP\d+))+$',''
            if ($next -eq $base) { break }
            $base = $next
        }
        if ([string]::IsNullOrWhiteSpace($base)) { $base = $leaf }
        return (("" + $row.AssetId).ToLowerInvariant() + '|' + $base.ToLowerInvariant())
    } catch {
        return ''
    }
}

function Register-MigrationCoverage($row,[string]$status,$coverageMap) {
    if ($null -eq $row -or $null -eq $coverageMap) { return }
    $effective = "" + $status
    if ($effective -notmatch '^DONE_TIA') { return }
    $ver = Get-TiaVersionNumber $row.ProjectType
    $key = Get-HmiLineageKey $row
    if ($ver -le 0 -or [string]::IsNullOrWhiteSpace($key)) { return }

    $replace = $true
    if ($coverageMap.ContainsKey($key)) {
        try { $replace = ([int]$coverageMap[$key].Version -lt $ver) } catch {}
    }
    if ($replace) {
        $coverageMap[$key] = [PSCustomObject]@{
            Version=$ver
            ProjectType=$row.ProjectType
            ProjectPath=$row.ProjectPath
            ProjectKey=$row.ProjectKey
        }
    }
}

function Get-WaitPlan([int]$defaultMinutes) {
    $defaultMs = [Math]::Max(1000, ($defaultMinutes * 60 * 1000))
    if ($script:RunDeadline -eq $null) {
        return [PSCustomObject]@{Milliseconds=[int]$defaultMs;LimitedByRun=$false;RemainingSeconds=$null}
    }

    $remaining = ($script:RunDeadline - (Get-Date)).TotalMilliseconds
    if ($remaining -le 0) {
        return [PSCustomObject]@{Milliseconds=1000;LimitedByRun=$true;RemainingSeconds=0}
    }

    $remainingMs = [int][Math]::Min([int]::MaxValue, [Math]::Max(1000,[Math]::Floor($remaining)))
    $waitMs = [int][Math]::Min($defaultMs,$remainingMs)
    return [PSCustomObject]@{
        Milliseconds=$waitMs
        LimitedByRun=($waitMs -lt $defaultMs)
        RemainingSeconds=[int][Math]::Ceiling($remaining / 1000.0)
    }
}

function Test-RunLimitReached {
    return ($script:RunDeadline -ne $null -and (Get-Date) -ge $script:RunDeadline)
}

function Stop-ProcessTree($proc) {
    if ($null -eq $proc) { return }
    try {
        & "$env:SystemRoot\System32\taskkill.exe" /PID $proc.Id /T /F 2>$null | Out-Null
    } catch {
        try { $proc.Kill() } catch {}
    }
}

function Get-ReliableExitCode($proc) {
    if ($null -eq $proc) { return $null }

    # With redirected stdout/stderr Windows PowerShell 5.1 can expose a blank
    # ExitCode immediately after WaitForExit(timeout). Complete the wait,
    # refresh the Process object and retry briefly.
    try { $proc.WaitForExit() } catch {}
    try { $proc.Refresh() } catch {}

    for ($i=0; $i -lt 10; $i++) {
        try {
            $v = $proc.ExitCode
            if ($null -ne $v -and ("" + $v).Length -gt 0) { return [int]$v }
        } catch {}
        Start-Sleep -Milliseconds 100
        try { $proc.Refresh() } catch {}
    }
    return $null
}

function Normalize-Step7InventoryPath([string]$p) {
    if ([string]::IsNullOrWhiteSpace($p)) { return '' }
    try { return ([IO.Path]::GetFullPath($p)).TrimEnd('\').ToLowerInvariant() }
    catch { return ('' + $p).Trim().TrimEnd('\').ToLowerInvariant() }
}

function Test-Step7InventoryMatch($row) {
    if (-not $script:Step7InventoryReady) { return $null }
    $targetDir = Normalize-Step7InventoryPath (Split-Path -Parent $row.ProjectPath)
    $targetPath = Normalize-Step7InventoryPath $row.ProjectPath
    $targetBase = [IO.Path]::GetFileNameWithoutExtension($row.ProjectPath)
    $projectName = '' + $row.ProjectName

    foreach ($p in $script:Step7InventoryRows) {
        $score = 0
        $name = '' + $p.Name
        $lp = Normalize-Step7InventoryPath ('' + $p.LogPath)
        if ($name -eq $projectName) { $score += 120 }
        if ($name -eq $targetBase) { $score += 100 }
        if (-not [string]::IsNullOrWhiteSpace($lp)) {
            if ($lp -eq $targetDir) { $score += 400 }
            if ($lp -eq $targetPath) { $score += 450 }
            if (-not [string]::IsNullOrWhiteSpace($targetDir) -and $lp.Contains($targetDir)) { $score += 80 }
        }
        if ($score -gt 0) { return $true }
    }
    return $false
}

function Get-Step7DiagnosticRow($row) {
    if (-not $script:Step7DiagnosticReady -or $null -eq $row) { return $null }
    $key = Normalize-Step7InventoryPath ('' + $row.ProjectPath)
    if ($script:Step7DiagnosticByPath.ContainsKey($key)) { return $script:Step7DiagnosticByPath[$key] }
    return $null
}

function Test-Step7DiagnosticVisible($row) {
    $d = Get-Step7DiagnosticRow $row
    if ($null -eq $d) { return $false }
    return (('' + $d.Issue_Details) -match 'InventoryStatus=VISIBLE')
}

function Test-TiaConnectionFailure([string]$OutDir,[string]$StdoutFile) {
    $paths = @((Join-Path $OutDir 'TIA_OPENNESS_LOG.txt'),$StdoutFile)
    foreach ($p in $paths) {
        if ([string]::IsNullOrWhiteSpace($p) -or -not (Test-Path -LiteralPath $p)) { continue }
        try {
            $txt = Get-Content -LiteralPath $p -Raw -ErrorAction Stop
            if ($txt -match '(?i)Connection to TiaPortal failed') { return $true }
        } catch {}
    }
    return $false
}

function Get-OutputActivity([string]$OutDir) {
    $count = 0
    $latestPath = ''
    $latestTime = [DateTime]::MinValue
    try {
        if (Test-Path -LiteralPath $OutDir) {
            foreach ($f in [IO.Directory]::EnumerateFiles($OutDir,'*',[IO.SearchOption]::AllDirectories)) {
                $count++
                try {
                    $t = [IO.File]::GetLastWriteTime($f)
                    if ($t -gt $latestTime) { $latestTime = $t; $latestPath = $f }
                } catch {}
            }
        }
    } catch {}
    $latestName = ''
    if (-not [string]::IsNullOrWhiteSpace($latestPath)) {
        try { $latestName = [IO.Path]::GetFileName($latestPath) } catch { $latestName = $latestPath }
    }
    return [PSCustomObject]@{Count=$count;Latest=$latestName;LatestTime=$latestTime}
}

function Set-LiveStatus([string]$Phase,[string]$Asset,[string]$ProjectType,[int]$Index,[int]$Total,[DateTime]$Started,[string]$OutDir,[string]$Extra='') {
    $elapsed = (Get-Date) - $Started
    $activity = Get-OutputActivity $OutDir
    $last = '-'
    if ($activity.LatestTime -gt [DateTime]::MinValue) { $last = $activity.LatestTime.ToString('HH:mm:ss') }
    $line = ('[{0}/{1}] {2} | {3} | {4} | elapsed {5:hh\:mm\:ss} | files {6} | last {7} | {8}' -f $Index,$Total,$Asset,$ProjectType,$Phase,$elapsed,$activity.Count,$last,$activity.Latest)
    if (-not [string]::IsNullOrWhiteSpace($Extra)) { $line += ' | ' + $Extra }
    try {
        @(
            ('Updated=' + (Get-Date).ToString('o')),
            ('Index=' + $Index),
            ('Total=' + $Total),
            ('Asset=' + $Asset),
            ('ProjectType=' + $ProjectType),
            ('Phase=' + $Phase),
            ('Elapsed=' + $elapsed.ToString('hh\:mm\:ss')),
            ('FilesWritten=' + $activity.Count),
            ('LastActivity=' + $last),
            ('LatestFile=' + $activity.Latest),
            ('Extra=' + $Extra)
        ) | Set-Content -Encoding UTF8 -LiteralPath $script:LiveStatusFile
    } catch {}
    try {
        $w = [Math]::Max(20,[Console]::WindowWidth - 1)
        if ($line.Length -gt $w) { $line = $line.Substring(0,$w) }
        Write-Host ("`r  " + $line.PadRight($w)) -NoNewline
    } catch { Write-Host ('  ' + $line) }
}

function Wait-ProcessWithLiveStatus($Proc,$Wait,[string]$OutDir,[string]$Asset,[string]$ProjectType,[int]$Index,[int]$Total,[DateTime]$Started,[string]$RunId,[string]$RunStartedUtc,[string]$Phase) {
    if ($null -eq $Proc) { return $false }
    $deadline = (Get-Date).AddMilliseconds([int]$Wait.Milliseconds)
    $nextUi = Get-Date
    while ((Get-Date) -lt $deadline) {
        try {
            if ($Proc.WaitForExit(1000)) {
                Set-LiveStatus 'FINISHING' $Asset $ProjectType $Index $Total $Started $OutDir
                Write-Host ''
                return $true
            }
        } catch {
            try { $Proc.Refresh() } catch {}
            try {
                if ($Proc.HasExited) {
                    Set-LiveStatus 'FINISHING' $Asset $ProjectType $Index $Total $Started $OutDir
                    Write-Host ''
                    return $true
                }
            } catch {}
            Start-Sleep -Milliseconds 500
        }
        if ((Get-Date) -ge $nextUi) {
            Set-LiveStatus 'EXPORTING' $Asset $ProjectType $Index $Total $Started $OutDir
            $nextUi = (Get-Date).AddSeconds(15)
        }
    }
    Set-LiveStatus 'TIMEOUT' $Asset $ProjectType $Index $Total $Started $OutDir
    Write-Host ''
    return $false
}

function Read-Step7CompletionMarker([string]$OutDir,[string]$RunId,[string]$RunStartedUtc,[string]$Phase) {
    return (Read-Step7CompletionHint $OutDir $RunId $RunStartedUtc $Phase)
}

function Wait-Step7ProcessWithCompletionMarker($Proc,$Wait,[string]$OutDir,[string]$Asset,[string]$ProjectType,[int]$Index,[int]$Total,[DateTime]$Started,[string]$RunId,[string]$RunStartedUtc,[string]$Phase) {
    if ($null -eq $Proc) { return [PSCustomObject]@{Finished=$false;Marker=$null;MarkerSeen=$false;ForcedCleanup=$false} }
    $deadline = (Get-Date).AddMilliseconds([int]$Wait.Milliseconds)
    $nextUi = Get-Date
    while ((Get-Date) -lt $deadline) {
        $marker = Read-Step7CompletionMarker $OutDir $RunId $RunStartedUtc $Phase
        if ($null -ne $marker) {
            Set-LiveStatus 'FINALIZING' $Asset $ProjectType $Index $Total $Started $OutDir 'completion marker received'
            $exited = $false
            try { $exited = $Proc.WaitForExit(5000) } catch {}
            if (-not $exited) {
                # Field evidence: Siemens COM work and all files were complete, but
                # Windows PowerShell remained alive in COM teardown for ~19 minutes.
                # The atomic marker is the source of truth; terminate only the stale host.
                Stop-ProcessTree $Proc
            }
            Write-Host ''
            return [PSCustomObject]@{Finished=$true;Marker=$marker;MarkerSeen=$true;ForcedCleanup=(-not $exited)}
        }

        try {
            if ($Proc.WaitForExit(1000)) {
                Set-LiveStatus 'FINISHING' $Asset $ProjectType $Index $Total $Started $OutDir
                Write-Host ''
                $marker = Read-Step7CompletionMarker $OutDir $RunId $RunStartedUtc $Phase
                return [PSCustomObject]@{Finished=$true;Marker=$marker;MarkerSeen=($null -ne $marker);ForcedCleanup=$false}
            }
        } catch {
            try { $Proc.Refresh() } catch {}
            try {
                if ($Proc.HasExited) {
                    Set-LiveStatus 'FINISHING' $Asset $ProjectType $Index $Total $Started $OutDir
                    Write-Host ''
                    $marker = Read-Step7CompletionMarker $OutDir $RunId $RunStartedUtc $Phase
                    return [PSCustomObject]@{Finished=$true;Marker=$marker;MarkerSeen=($null -ne $marker);ForcedCleanup=$false}
                }
            } catch {}
            Start-Sleep -Milliseconds 500
        }

        if ((Get-Date) -ge $nextUi) {
            Set-LiveStatus 'EXPORTING' $Asset $ProjectType $Index $Total $Started $OutDir
            $nextUi = (Get-Date).AddSeconds(15)
        }
    }

    # One last marker read closes a race where the child finished at the watchdog edge.
    $marker = Read-Step7CompletionMarker $OutDir $RunId $RunStartedUtc $Phase
    if ($null -ne $marker) {
        Stop-ProcessTree $Proc
        Write-Host ''
        return [PSCustomObject]@{Finished=$true;Marker=$marker;MarkerSeen=$true;ForcedCleanup=$true}
    }
    Set-LiveStatus 'TIMEOUT' $Asset $ProjectType $Index $Total $Started $OutDir
    Write-Host ''
    return [PSCustomObject]@{Finished=$false;Marker=$null;MarkerSeen=$false;ForcedCleanup=$false}
}

function Get-SummaryValue([string]$path,[string]$key) {
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        $pattern = '^' + [Regex]::Escape($key) + '=(.*)$'
        foreach ($line in (Get-Content -LiteralPath $path -ErrorAction Stop)) {
            if ($line -match $pattern) { return ("" + $Matches[1]).Trim() }
        }
    } catch {}
    return $null
}

function Infer-TiaStatus([string]$outDir) {
    $summary = Join-Path $outDir 'tia_openness\EXPORT_SUMMARY.txt'
    if (Test-Path -LiteralPath $summary) {
        $xml = Get-SummaryValue $summary 'XMLExported'
        $fail = Get-SummaryValue $summary 'ExportFailures'
        try {
            $x = [int]$xml
            $f = [int]$fail
            if ($x -gt 0 -and $f -eq 0) {
                return [PSCustomObject]@{Status='DONE_TIA_OPENNESS';Message=('ExitCode unavailable; inferred from TIA EXPORT_SUMMARY: XML=' + $x + ' failures=0')}
            }
            if ($x -gt 0) {
                return [PSCustomObject]@{Status='PARTIAL_TIA_OPENNESS';Message=('ExitCode unavailable; inferred from TIA EXPORT_SUMMARY: XML=' + $x + ' failures=' + $f)}
            }
            return [PSCustomObject]@{Status='PARTIAL_TIA_NO_XML';Message='ExitCode unavailable; TIA project opened but no XML was produced.'}
        } catch {}
    }

    $log = Join-Path $outDir 'TIA_OPENNESS_LOG.txt'
    if (Test-Path -LiteralPath $log) {
        try {
            $raw = Get-Content -LiteralPath $log -Raw
            if ($raw -match '(?i)PublicAPI.*not found|No matching.*PublicAPI|Siemens\.Engineering\.dll.*not found') {
                return [PSCustomObject]@{Status='TODO_TIA_PUBLICAPI_MISSING';Message='No matching TIA PublicAPI was found.'}
            }
            if ($raw -match '(?i)Required project folders are missing') {
                return [PSCustomObject]@{Status='TODO_TIA_BROKEN_STRUCTURE';Message='TIA reports that required project folders are missing.'}
            }
            if ($raw -match '(?i)(GSDML|GSD|HSP).*(missing|not installed|required)|required.*(GSDML|GSD|HSP|support package)') {
                return [PSCustomObject]@{Status='TODO_TIA_MISSING_COMPONENT';Message='TIA reports a missing engineering support component/GSD/HSP.'}
            }
            if ($raw -match '(?i)FATAL:') {
                $lastFatal = @($raw -split "`r?`n" | Where-Object { $_ -match '(?i)FATAL:' } | Select-Object -Last 1)
                return [PSCustomObject]@{Status='FAILED_TIA_OPENNESS';Message=('ExitCode unavailable; ' + ($lastFatal -join ' '))}
            }
        } catch {}
    }
    return $null
}

function Copy-DetailLogs([string]$outDir,[string]$runLogDir,[string]$Step7RunId='') {
    New-Item -ItemType Directory -Force -Path $runLogDir | Out-Null
    $names = @('EXPORT_LOG.txt','EXPORT_ERRORS.txt','EXPORT_SUMMARY.txt','STEP7_EXPORT_COMPLETE.json','STEP7_RECOVERY_QUEUE.json','STEP7_RECOVERY_COMPLETE.json','STEP7_RECOVERY_PROBE.json','STEP7_RECOVERY_LOG.txt','STEP7_COM_TARGET.json','STEP7_CLASSIFICATION_SUMMARY.json','STEP7_MANUAL_REQUIRED.csv','STEP7_PROTECTED.csv','STEP7_EXCEPTIONS.csv','STEP7_FINGERPRINT_CHECKPOINT.json','CONTENT_ID.txt','BLOCK_METADATA.csv','BLOCK_EXPORT_STATUS.csv','TIA_OPENNESS_LOG.txt','PROJECT_POINTER.json')
    foreach ($n in $names) {
        $src = Join-Path $outDir $n
        if ($n -eq 'EXPORT_SUMMARY.txt' -and $Step7RunId -and (Get-SummaryValue $src 'RunId') -cne $Step7RunId) { continue }
        if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $runLogDir $n) -Force -ErrorAction SilentlyContinue }
    }
    $tiaSummary = Join-Path $outDir 'tia_openness\EXPORT_SUMMARY.txt'
    if (Test-Path -LiteralPath $tiaSummary) { Copy-Item -LiteralPath $tiaSummary -Destination (Join-Path $runLogDir 'TIA_EXPORT_SUMMARY.txt') -Force -ErrorAction SilentlyContinue }
    $targets = Join-Path $outDir 'tia_openness\SOFTWARE_TARGETS.csv'
    if (Test-Path -LiteralPath $targets) { Copy-Item -LiteralPath $targets -Destination (Join-Path $runLogDir 'SOFTWARE_TARGETS.csv') -Force -ErrorAction SilentlyContinue }
    $derivedSummary = Join-Path $outDir 'derived\DERIVED_INDEX_SUMMARY.txt'
    if (Test-Path -LiteralPath $derivedSummary) { Copy-Item -LiteralPath $derivedSummary -Destination (Join-Path $runLogDir 'DERIVED_INDEX_SUMMARY.txt') -Force -ErrorAction SilentlyContinue }
    $sourceSignature = Join-Path $outDir 'derived\SOURCE_SIGNATURE.txt'
    if (Test-Path -LiteralPath $sourceSignature) { Copy-Item -LiteralPath $sourceSignature -Destination (Join-Path $runLogDir 'SOURCE_SIGNATURE.txt') -Force -ErrorAction SilentlyContinue }
}

function Write-CsvAtomic($items,[string]$file) {
    $tmp = $file + '.tmp'
    $bak = $file + '.swapbak'
    try {
        # Windows PowerShell 5.1 can behave badly when Generic.List objects are piped
        # directly into Export-Csv. Materialize to a plain Object[] first and use .NET
        # for the actual file write so checkpointing can never leave an open pipeline.
        $arr = @()
        if ($null -ne $items) {
            if ($items -is [System.Collections.IEnumerable] -and -not ($items -is [string])) {
                foreach ($item in $items) { $arr += $item }
            } else {
                $arr = @($items)
            }
        }
        $csv = @($arr | ConvertTo-Csv -NoTypeInformation)
        $enc = New-Object System.Text.UTF8Encoding($true)
        [System.IO.File]::WriteAllLines($tmp, [string[]]$csv, $enc)
        if ([System.IO.File]::Exists($file)) {
            try {
                [System.IO.File]::Replace($tmp, $file, $bak, $true)
                if ([System.IO.File]::Exists($bak)) { [System.IO.File]::Delete($bak) }
            } catch {
                # Replace can be unavailable on some redirected/virtual file systems.
                [System.IO.File]::Copy($tmp, $file, $true)
                [System.IO.File]::Delete($tmp)
            }
        } else {
            [System.IO.File]::Move($tmp, $file)
        }
    } finally {
        if ([System.IO.File]::Exists($tmp)) { try { [System.IO.File]::Delete($tmp) } catch {} }
        if ([System.IO.File]::Exists($bak)) { try { [System.IO.File]::Delete($bak) } catch {} }
    }
}

function Save-StateMap($map,[string]$file) {
    $rows = @()
    foreach ($k in ($map.Keys | Sort-Object)) {
        $x = $map[$k]
        $alg = ''
        $ver = ''
        try { $alg = '' + $x.AlgorithmRevision } catch {}
        try { $ver = '' + $x.ExporterVersion } catch {}
        $contentId = ''
        try { $contentId = '' + $x.ContentId } catch {}
        $rows += [PSCustomObject]@{
            ProjectKey=('' + $x.ProjectKey)
            Fingerprint=('' + $x.Fingerprint)
            ContentId=$contentId
            LastStatus=('' + $x.LastStatus)
            LastExportPath=('' + $x.LastExportPath)
            LastRun=('' + $x.LastRun)
            AssetId=('' + $x.AssetId)
            ProjectType=('' + $x.ProjectType)
            ProjectPath=('' + $x.ProjectPath)
            AlgorithmRevision=$alg
            ExporterVersion=$ver
        }
    }
    Write-CsvAtomic $rows $file
}

function Set-KeepAwake([bool]$enable) {
    try {
        if (-not ('FactoryPowerUtil' -as [type])) {
            Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class FactoryPowerUtil {
    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern uint SetThreadExecutionState(uint esFlags);
}
"@ -ErrorAction Stop
        }
        if ($enable) { [void][FactoryPowerUtil]::SetThreadExecutionState(0x80000001) }
        else { [void][FactoryPowerUtil]::SetThreadExecutionState(0x80000000) }
    } catch {}
}

function Sha256Text([string]$text) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($text)
        $hash = $sha.ComputeHash($bytes)
        return (($hash | ForEach-Object { $_.ToString("x2") }) -join "")
    } finally { $sha.Dispose() }
}

function Get-FileMetaLine([IO.FileInfo]$f,[string]$base) {
    $rel = $f.FullName
    try { $rel = $f.FullName.Substring($base.Length).TrimStart('\') } catch {}
    return ($rel + "|" + $f.Length + "|" + $f.LastWriteTimeUtc.Ticks)
}

function Get-Step7Fingerprint([string]$ProjectRoot,[string]$ProjectPath) {
    $lines = New-Object System.Collections.Generic.List[string]
    $stack = New-Object System.Collections.Stack
    $stack.Push((Get-Item -LiteralPath $ProjectRoot))

    $skip = @{"HmiEs"=$true;"ApiLog"=$true;"Logs"=$true;"TMP"=$true;"Temp"=$true}
    while ($stack.Count -gt 0) {
        $d = $stack.Pop()
        try {
            foreach ($sub in $d.EnumerateDirectories()) {
                if ($skip.ContainsKey($sub.Name)) { continue }
                if (($sub.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
                $stack.Push($sub)
            }
            foreach ($f in $d.EnumerateFiles()) {
                if ($f.Extension -ieq ".lck" -or $f.Extension -ieq ".tmp") { continue }
                $lines.Add((Get-FileMetaLine $f $ProjectRoot))
            }
        } catch {}
    }
    $arr = @($lines | Sort-Object)
    return Sha256Text ($arr -join "`n")
}

function Get-TiaFingerprint([string]$ProjectRoot,[string]$ProjectPath) {
    $lines = New-Object System.Collections.Generic.List[string]
    if (Test-Path -LiteralPath $ProjectPath) {
        $lines.Add((Get-FileMetaLine (Get-Item -LiteralPath $ProjectPath) $ProjectRoot))
    }

    $important = @(
        (Join-Path $ProjectRoot "System\PEData.idx"),
        (Join-Path $ProjectRoot "System\PEData.plf"),
        (Join-Path $ProjectRoot "XRef\XRef.db")
    )
    foreach ($p in $important) {
        if (Test-Path -LiteralPath $p) { $lines.Add((Get-FileMetaLine (Get-Item -LiteralPath $p) $ProjectRoot)) }
    }

    # If the expected core files are absent, use a shallow metadata signature rather than hashing project contents.
    if ($lines.Count -le 1) {
        try {
            foreach ($f in (Get-ChildItem -LiteralPath $ProjectRoot -File -ErrorAction SilentlyContinue)) {
                $lines.Add((Get-FileMetaLine $f $ProjectRoot))
            }
        } catch {}
    }
    return Sha256Text ((@($lines | Sort-Object)) -join "`n")
}

function Get-HmiFingerprint([string]$ProjectRoot,[string]$ProjectPath) {
    $lines = New-Object System.Collections.Generic.List[string]
    $f = Get-Item -LiteralPath $ProjectPath
    $lines.Add((Get-FileMetaLine $f $ProjectRoot))
    $base = [IO.Path]::GetFileNameWithoutExtension($f.Name)
    try {
        foreach ($x in (Get-ChildItem -LiteralPath $ProjectRoot -File -ErrorAction SilentlyContinue)) {
            if ($x.Name -like ($base + "*") -and $x.FullName -ne $f.FullName) {
                $lines.Add((Get-FileMetaLine $x $ProjectRoot))
            }
        }
    } catch {}
    return Sha256Text ((@($lines | Sort-Object)) -join "`n")
}

function Get-Fingerprint($row) {
    if ($row.ProjectType -eq "STEP7_CLASSIC") {
        return Get-Step7Fingerprint $row.ProjectRoot $row.ProjectPath
    }
    if ($row.ProjectType -like "TIA_*") {
        return Get-TiaFingerprint $row.ProjectRoot $row.ProjectPath
    }
    if ($row.ProjectType -eq "WINCC_FLEXIBLE") {
        return Get-HmiFingerprint $row.ProjectRoot $row.ProjectPath
    }
    return Sha256Text ($row.ProjectPath + "|" + $row.LastWriteTimeUtc + "|" + $row.Bytes)
}

function LoadConfig([string]$path) {
    if (-not (Test-Path $path)) {
        return [PSCustomObject]@{
            enable_builtin_tia_openness = $true
            tia_openness_command = ""
            wincc_flexible_command = ""
            snapshot_wincc_hmi = $true
            enable_step7_diagnostic = $true
            step7_diagnostic_timeout_seconds = 120
        }
    }
    try { return (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json) }
    catch {
        Write-Host ("Config parse failed: " + $_.Exception.Message) -ForegroundColor Yellow
        return [PSCustomObject]@{
            enable_builtin_tia_openness = $true
            tia_openness_command = ""
            wincc_flexible_command = ""
            snapshot_wincc_hmi = $true
            enable_step7_diagnostic = $true
            step7_diagnostic_timeout_seconds = 120
        }
    }
}

function RunExternalTemplate([string]$template,[string]$project,[string]$outdir,[int]$timeoutMinutes) {
    if ([string]::IsNullOrEmpty($template)) {
        return [PSCustomObject]@{Status="NOT_CONFIGURED";ExitCode=$null;Message=""}
    }
    $cmd = $template.Replace("{PROJECT}",$project).Replace("{OUT}",$outdir)
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $env:ComSpec
    $psi.Arguments = '/d /s /c "' + $cmd + '"'
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $p = New-Object Diagnostics.Process
    $p.StartInfo = $psi
    [void]$p.Start()

    $wait = Get-WaitPlan $timeoutMinutes
    $ok = $p.WaitForExit($wait.Milliseconds)
    if (-not $ok) {
        Stop-ProcessTree $p
        if ($wait.LimitedByRun) {
            return [PSCustomObject]@{Status="TIME_LIMIT";ExitCode=$null;Message=$cmd}
        }
        return [PSCustomObject]@{Status="TIMEOUT";ExitCode=$null;Message=$cmd}
    }
    $rc = Get-ReliableExitCode $p
    return [PSCustomObject]@{Status="DONE";ExitCode=$rc;Message=$cmd}
}

function SnapshotWinCCHmi([string]$ProjectPath,[string]$OutDir) {
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    $f = Get-Item -LiteralPath $ProjectPath
    $base = [IO.Path]::GetFileNameWithoutExtension($f.Name)
    Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $OutDir $f.Name) -Force
    try {
        foreach ($x in (Get-ChildItem -LiteralPath $f.DirectoryName -File -ErrorAction SilentlyContinue)) {
            if ($x.FullName -eq $f.FullName) { continue }
            if ($x.Name -match '(?i)\.backup(?:\.|_)') { continue }
            if ($x.Name -like ($base + "*") -and $x.Length -lt 1024MB) {
                Copy-Item -LiteralPath $x.FullName -Destination (Join-Path $OutDir $x.Name) -Force
            }
        }
    } catch {}
}

$ExporterHome = FullPath $ExporterHome
$Root = Resolve-FactoryRoot $Root $ExporterHome
$config = LoadConfig (Join-Path $ExporterHome "config\exporter.config.json")

if ([string]::IsNullOrWhiteSpace($OutputRoot)) { $outBase = Join-Path $Root "FactoryExport" }
else { $outBase = FullPath $OutputRoot }
$runsDir = Join-Path $outBase "runs"
$assetsDir = Join-Path $outBase "assets"
$cacheDir = Join-Path $outBase "cache"
$stateFile = Join-Path $outBase "state.csv"
$lockFile = Join-Path $outBase "NIGHTLY.lock"
New-Item -ItemType Directory -Force -Path $outBase,$runsDir,$assetsDir,$cacheDir | Out-Null

# Prevent overlapping unattended runs. Stale locks are replaced automatically.
# PID alone is not trusted because Windows can reuse PIDs after a reboot.
if (Test-Path -LiteralPath $lockFile) {
    $active = $false
    try {
        $oldLock = Get-Content -LiteralPath $lockFile -Raw | ConvertFrom-Json
        if ($oldLock.PID) {
            $candidate = Get-Process -Id ([int]$oldLock.PID) -ErrorAction SilentlyContinue
            if ($null -ne $candidate) {
                $active = $false
                $expectedStartText = $null
                if ($oldLock.ProcessStartUtc) { $expectedStartText = "" + $oldLock.ProcessStartUtc }
                elseif ($oldLock.Started) { $expectedStartText = "" + $oldLock.Started }
                if (-not [string]::IsNullOrWhiteSpace($expectedStartText)) {
                    try {
                        $oldStart = [DateTime]::Parse($expectedStartText).ToUniversalTime()
                        $currentStart = $candidate.StartTime.ToUniversalTime()
                        $active = ([Math]::Abs(($currentStart - $oldStart).TotalSeconds) -lt 15)
                    } catch { $active = $false }
                }
            }
        }
    } catch {}
    if ($active) { Write-Host ("Another Factory Exporter run is active: " + $lockFile) -ForegroundColor Red; exit 90 }
    try { Move-Item -LiteralPath $lockFile -Destination ($lockFile + '.stale_' + (Get-Date -Format 'yyyyMMdd_HHmmss')) -Force } catch {}
}
$procStartUtc = $null
try { $procStartUtc = (Get-Process -Id $PID).StartTime.ToUniversalTime().ToString('o') } catch {}
[PSCustomObject]@{PID=$PID;Started=(Get-Date).ToString('o');ProcessStartUtc=$procStartUtc;Root=$Root} | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath $lockFile
if ($KeepAwake) { Set-KeepAwake $true }

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$runDir = Join-Path $runsDir $stamp
$discDir = Join-Path $runDir "discovery"
$machinesRunDir = Join-Path $runDir "machines"
$runLog = Join-Path $runDir "RUN_LOG.txt"
$script:LiveStatusFile = Join-Path $runDir "LIVE_STATUS.txt"
New-Item -ItemType Directory -Force -Path $discDir,$machinesRunDir | Out-Null

$runStartedAt = Get-Date
$script:RunDeadline = $null
if ($RunLimitMinutes -gt 0) {
    $script:RunDeadline = $runStartedAt.AddMinutes($RunLimitMinutes)
}
$runLimitReached = $false

("{0:yyyy-MM-dd HH:mm:ss} RUN START root={1} output={2}" -f $runStartedAt,$Root,$outBase) | Set-Content -Encoding UTF8 -LiteralPath $runLog
if ($script:RunDeadline -ne $null) {
    ("{0:yyyy-MM-dd HH:mm:ss} RUN LIMIT {1} min deadline={2:o}" -f (Get-Date),$RunLimitMinutes,$script:RunDeadline) | Add-Content -Encoding UTF8 -LiteralPath $runLog
}
Set-Content -Encoding UTF8 -LiteralPath (Join-Path $outBase 'LATEST_RUN.txt') -Value $runDir

Write-Host "==============================================================="
Write-Host "FACTORY EXPORTER v0.8.2.5 STEP7 STABLE"
Write-Host ("Root: " + $Root)
Write-Host ("Run:  " + $runDir)
if ($script:RunDeadline -ne $null) {
    Write-Host ("Run limit: " + $RunLimitMinutes + " min | deadline: " + $script:RunDeadline.ToString("yyyy-MM-dd HH:mm:ss"))
}
Write-Host "==============================================================="

$opennessMarker = Join-Path (Join-Path $env:LOCALAPPDATA 'FactoryExporter') 'openness_preflight.json'
if (Test-Path -LiteralPath $opennessMarker) {
    try {
        $om = Get-Content -LiteralPath $opennessMarker -Raw | ConvertFrom-Json
        Write-Host ("Openness preflight marker: " + $om.Generated) -ForegroundColor DarkGray
    } catch {}
} else {
    Write-Host 'WARNING: no Openness preflight marker found. Before unattended TIA runs, use START_MENU option 8 (or tools\cmd\START_OPENNESS_PREPARE.cmd) and answer YES TO ALL.' -ForegroundColor Yellow
}

$discover = Join-Path $ExporterHome "scripts\DiscoverFactory.ps1"
$aliasCsv = Join-Path $ExporterHome "config\asset_aliases.csv"
& $discover -Root $Root -OutDir $discDir -AliasCsv $aliasCsv -AssetFilter $AssetFilter
if ($LASTEXITCODE -ne 0) { if ($KeepAwake) { Set-KeepAwake $false }; Remove-Item -LiteralPath $lockFile -Force -ErrorAction SilentlyContinue; exit $LASTEXITCODE }

$projectsFile = Join-Path $discDir "PROJECTS.csv"
if (-not (Test-Path $projectsFile)) {
    Write-Host "PROJECTS.csv missing." -ForegroundColor Red
    if ($KeepAwake) { Set-KeepAwake $false }
    Remove-Item -LiteralPath $lockFile -Force -ErrorAction SilentlyContinue
    exit 4
}

$projects = @(Import-Csv -Path $projectsFile)
if (-not [string]::IsNullOrEmpty($AssetFilter)) {
    $projects = @($projects | Where-Object { $_.AssetId -ieq $AssetFilter -or $_.AssetDisplay -ieq $AssetFilter })
    Write-Host ("Asset filter: " + $AssetFilter + " | projects=" + $projects.Count)
}

if ($ScanOnly) {
    @(
        "Factory Exporter v0.8.2.5 scan-only",
        ("Generated=" + (Get-Date)),
        ("Root=" + $Root),
        ("Projects=" + $projects.Count),
        ("Discovery=" + $discDir)
    ) | Out-File -Encoding UTF8 -FilePath (Join-Path $runDir "MORNING_REPORT.txt")
    Write-Host "Scan-only complete."
    if ($KeepAwake) { Set-KeepAwake $false }
    Remove-Item -LiteralPath $lockFile -Force -ErrorAction SilentlyContinue
    exit 0
}

$stateMap = @{}
if (Test-Path $stateFile) {
    try {
        foreach ($s in (Import-Csv -Path $stateFile)) { $stateMap[$s.ProjectKey] = $s }
    } catch {}
}

$results = [System.Collections.Generic.List[object]]::new()
$newState = @{}
foreach ($k in $stateMap.Keys) { $newState[$k] = $stateMap[$k] }
$adapterBlocked = @{}
$migrationCoverage = @{}
$step7Timeouts = 0

Write-Host ("Resume state: " + $stateMap.Count + " known project(s). DONE/DONE_STEP7_CLASSIFIED is skipped when unchanged; PARTIAL is retried automatically when its adapter revision changed.")
("{0:yyyy-MM-dd HH:mm:ss} RESUME STATE projects={1}" -f (Get-Date),$stateMap.Count) | Add-Content -Encoding UTF8 -LiteralPath $runLog

$ps32 = Join-Path $env:SystemRoot "SysWOW64\WindowsPowerShell\v1.0\powershell.exe"
if (-not (Test-Path $ps32)) { $ps32 = "powershell.exe" }
if ([Environment]::Is64BitProcess) {
    $ps64 = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
} else {
    $ps64 = Join-Path $env:SystemRoot "Sysnative\WindowsPowerShell\v1.0\powershell.exe"
}
if (-not (Test-Path $ps64)) { $ps64 = "powershell.exe" }
$step7Script = Join-Path $ExporterHome "scripts\ExportStep7Fast.ps1"
$step7RecoveryScript = Join-Path $ExporterHome "scripts\ExportStep7RecoveryController.ps1"
$tiaScript = Join-Path $ExporterHome "scripts\ExportTiaAuto.ps1"
$builderScript = Join-Path $ExporterHome "scripts\BuildDerivedIndexes.ps1"
$step7InventoryScript = Join-Path $ExporterHome "scripts\BuildStep7Inventory.ps1"
$step7InventoryFile = Join-Path $runDir 'STEP7_VISIBLE_PROJECTS.csv'
$script:Step7InventoryRows = @()
$script:Step7InventoryReady = $false
$script:Step7DiagnosticRows = @()
$script:Step7DiagnosticByPath = @{}
$script:Step7DiagnosticReady = $false
$step7DiagnosticScript = Join-Path $ExporterHome 'diagnostics\STEP7_Project_Diagnostic\diagnose.py'
$step7DiagnosticOut = Join-Path $runDir 'STEP7_DIAGNOSTIC'
$step7DiagnosticState = Join-Path $runDir 'STEP7_DIAGNOSTIC_STATE.csv'

# Offline preflight runs before the first Siemens helper. Completed unchanged
# projects cannot justify a COM inventory or live diagnostic of their own.
. (Join-Path $PSScriptRoot 'Step7Resume.ps1')
$step7ComCandidates = @()
$script:Step7OfflineFingerprints = @{}
foreach ($candidate in @($projects | Where-Object {$_.ProjectType -eq 'STEP7_CLASSIC'})) {
    if ((('' + $candidate.ArchiveCandidate).ToLowerInvariant() -eq 'true') -and -not $IncludeArchive) { continue }
    $prior = $null
    if ($stateMap.ContainsKey($candidate.ProjectKey)) { $prior = $stateMap[$candidate.ProjectKey] }
    if ($RetryPartialOnly -and ($null -eq $prior -or $prior.LastStatus -notmatch '^PARTIAL')) { continue }
    $candidateFingerprint = ''
    try {
        $candidateFingerprint = Get-Fingerprint $candidate
        $script:Step7OfflineFingerprints[$candidate.ProjectKey] = $candidateFingerprint
    } catch { continue } # Main loop reports the fingerprint failure; no COM needed.
    if (-not (Test-Step7UnchangedDone -Previous $prior -Fingerprint $candidateFingerprint -Force ([bool]$Force))) {
        $step7ComCandidates += $candidate
    }
}
if ($step7ComCandidates.Count -eq 0) {
    Write-Host 'STEP7 offline resume: no eligible changed/incomplete projects; Siemens inventory and diagnostic skipped.' -ForegroundColor DarkGray
}

# Build the STEP7 COM-visible project list once per run. The STEP7 COM host can
# finish writing the CSV and then hang while Windows PowerShell releases COM on exit.
# Never wait indefinitely for that host: the CSV + completion marker are the source
# of truth. Once they exist, import the inventory and kill any lingering helper.
if ($step7ComCandidates.Count -gt 0 -and (Test-Path -LiteralPath $step7InventoryScript)) {
    Write-Host 'Building STEP7 COM inventory once for fast pre-check...'
    try {
        $invOut = Join-Path $runDir 'STEP7_INVENTORY_STDOUT.txt'
        $invErr = Join-Path $runDir 'STEP7_INVENTORY_STDERR.txt'
        $invArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + $step7InventoryScript + '" -OutCsv "' + $step7InventoryFile + '"'
        $invProc = Start-Process -FilePath $ps32 -ArgumentList $invArgs -PassThru -RedirectStandardOutput $invOut -RedirectStandardError $invErr

        $invStarted = Get-Date
        $invDeadline = $invStarted.AddSeconds(120)
        $invReadyByMarker = $false
        $invExited = $false
        $nextInvUi = $invStarted

        while ((Get-Date) -lt $invDeadline) {
            # BuildStep7Inventory writes CSV first and then the completion line. If
            # PowerShell hangs during COM teardown afterwards, do not wait for exit.
            if ((Test-Path -LiteralPath $step7InventoryFile) -and (Test-Path -LiteralPath $invOut)) {
                try {
                    $outTail = Get-Content -LiteralPath $invOut -Tail 5 -ErrorAction Stop
                    if (($outTail -join "`n") -match 'STEP7 inventory complete:\s+\d+ project') {
                        $invReadyByMarker = $true
                        break
                    }
                } catch {}
            }

            try {
                $invProc.Refresh()
                if ($invProc.HasExited) { $invExited = $true; break }
            } catch {}

            if ((Get-Date) -ge $nextInvUi) {
                $secs = [int]((Get-Date) - $invStarted).TotalSeconds
                Write-Host ('  STEP7 inventory: waiting... ' + $secs + 's / 120s') -ForegroundColor DarkGray
                $nextInvUi = (Get-Date).AddSeconds(15)
            }
            Start-Sleep -Milliseconds 500
        }

        if ($invReadyByMarker) {
            # The useful work is complete. Do not let COM finalization hold the whole
            # unattended run hostage; terminate only the helper process tree.
            try { $invProc.Refresh() } catch {}
            try { if (-not $invProc.HasExited) { Stop-ProcessTree $invProc } } catch {}
            $script:Step7InventoryRows = @(Import-Csv -LiteralPath $step7InventoryFile)
            $script:Step7InventoryReady = ($script:Step7InventoryRows.Count -gt 0)
            if ($script:Step7InventoryReady) {
                Write-Host ('STEP7 inventory ready: ' + $script:Step7InventoryRows.Count + ' COM-visible project(s).') -ForegroundColor DarkGreen
                ("{0:yyyy-MM-dd HH:mm:ss} STEP7 INVENTORY projects={1} marker_ready=1" -f (Get-Date),$script:Step7InventoryRows.Count) | Add-Content -Encoding UTF8 -LiteralPath $runLog
                try { Copy-Item -LiteralPath $step7InventoryFile -Destination (Join-Path $OutputRoot 'STEP7_VISIBLE_PROJECTS_LAST_GOOD.csv') -Force -ErrorAction SilentlyContinue } catch {}
            }
        } elseif ($invExited) {
            $invRc = Get-ReliableExitCode $invProc
            if (($invRc -eq 0 -or $null -eq $invRc) -and (Test-Path -LiteralPath $step7InventoryFile)) {
                $script:Step7InventoryRows = @(Import-Csv -LiteralPath $step7InventoryFile)
                $script:Step7InventoryReady = ($script:Step7InventoryRows.Count -gt 0)
                if ($script:Step7InventoryReady) {
                    Write-Host ('STEP7 inventory ready: ' + $script:Step7InventoryRows.Count + ' COM-visible project(s).') -ForegroundColor DarkGreen
                    ("{0:yyyy-MM-dd HH:mm:ss} STEP7 INVENTORY projects={1} exited=1" -f (Get-Date),$script:Step7InventoryRows.Count) | Add-Content -Encoding UTF8 -LiteralPath $runLog
                    try { Copy-Item -LiteralPath $step7InventoryFile -Destination (Join-Path $OutputRoot 'STEP7_VISIBLE_PROJECTS_LAST_GOOD.csv') -Force -ErrorAction SilentlyContinue } catch {}
                }
            } else {
                Write-Host ('STEP7 inventory failed (ExitCode=' + $invRc + '); per-project fallback remains enabled.') -ForegroundColor Yellow
            }
        } else {
            Stop-ProcessTree $invProc
            Write-Host 'STEP7 inventory hard-timeout after 120s; per-project fallback remains enabled. Night run continues.' -ForegroundColor Yellow
            ("{0:yyyy-MM-dd HH:mm:ss} STEP7 INVENTORY TIMEOUT fallback=1" -f (Get-Date)) | Add-Content -Encoding UTF8 -LiteralPath $runLog
        }
    } catch {
        try { if ($null -ne $invProc) { Stop-ProcessTree $invProc } } catch {}
        Write-Host ('STEP7 inventory error: ' + $_.Exception.Message + '; per-project fallback remains enabled.') -ForegroundColor Yellow
    }
}

# STEP7 diagnostic v0.2: one evidence-only batch for projects absent from the
# once-per-run COM inventory. This is deliberately separate from the STEP7 exporter.
# It never opens a project through the GUI and never changes Windows System Locale.
$enableStep7Diagnostic = $true
$step7DiagnosticTimeout = 120
try {
    if ($null -ne $config.PSObject.Properties['enable_step7_diagnostic']) {
        $enableStep7Diagnostic = [bool]$config.enable_step7_diagnostic
    }
    if ($null -ne $config.PSObject.Properties['step7_diagnostic_timeout_seconds']) {
        $step7DiagnosticTimeout = [int]$config.step7_diagnostic_timeout_seconds
    }
} catch {}
$step7DiagnosticTimeout = [Math]::Max(5,[Math]::Min(120,$step7DiagnosticTimeout))

if ($enableStep7Diagnostic -and $script:Step7InventoryReady -and (Test-Path -LiteralPath $step7DiagnosticScript)) {
    $diagMissing = @($step7ComCandidates | Where-Object {
        $_.ProjectType -eq 'STEP7_CLASSIC' -and
        (('' + $_.ArchiveCandidate).ToLowerInvariant() -ne 'true') -and
        (Test-Step7InventoryMatch $_) -eq $false
    })
    if ($diagMissing.Count -gt 0) {
        $pyCommand = $null
        $pyPrefix = ''
        try { $pyCommand = Get-Command 'py.exe' -ErrorAction SilentlyContinue } catch {}
        if ($null -ne $pyCommand) { $pyExe = $pyCommand.Source; $pyPrefix = '-3 ' }
        else {
            try { $pyCommand = Get-Command 'python.exe' -ErrorAction SilentlyContinue } catch {}
            if ($null -ne $pyCommand) { $pyExe = $pyCommand.Source }
        }

        if ($null -eq $pyCommand) {
            Write-Host 'STEP7 diagnostic skipped: Python 3.9+ launcher not found. Legacy NOT_VISIBLE fallback remains active.' -ForegroundColor Yellow
            ("{0:yyyy-MM-dd HH:mm:ss} STEP7 DIAGNOSTIC SKIP reason=python_missing" -f (Get-Date)) | Add-Content -Encoding UTF8 -LiteralPath $runLog
        } else {
            try {
                $diagStateRows = [System.Collections.Generic.List[object]]::new()
                foreach ($p in $diagMissing) {
                    $prevDiag = $null
                    if ($stateMap.ContainsKey($p.ProjectKey)) { $prevDiag = $stateMap[$p.ProjectKey] }
                    $lastDiagStatus = 'DISCOVERED_STEP7'
                    $lastDiagFingerprint = ''
                    if ($null -ne $prevDiag) {
                        $lastDiagStatus = '' + $prevDiag.LastStatus
                        $lastDiagFingerprint = '' + $prevDiag.Fingerprint
                    }
                    $diagStateRows.Add([PSCustomObject]@{
                        ProjectKey=$p.ProjectKey;ProjectType=$p.ProjectType;ProjectPath=$p.ProjectPath;
                        LastStatus=$lastDiagStatus;Fingerprint=$lastDiagFingerprint
                    })
                }
                Write-CsvAtomic $diagStateRows $step7DiagnosticState

                $diagStdout = Join-Path $runDir 'STEP7_DIAGNOSTIC_PROCESS_STDOUT.txt'
                $diagStderr = Join-Path $runDir 'STEP7_DIAGNOSTIC_PROCESS_STDERR.txt'
                $diagArgLine = $pyPrefix + '"' + $step7DiagnosticScript + '"' +
                    ' --state "' + $step7DiagnosticState + '"' +
                    ' --out "' + $step7DiagnosticOut + '" --all-step7 --live --timeout ' + $step7DiagnosticTimeout
                Write-Host ('STEP7 diagnostic: probing ' + $diagMissing.Count + ' active non-archive inventory-missing project(s) in one batch...') -ForegroundColor Cyan
                $diagProc = Start-Process -FilePath $pyExe -ArgumentList $diagArgLine -PassThru -RedirectStandardOutput $diagStdout -RedirectStandardError $diagStderr
                $outerDiagTimeoutMs = ([Math]::Min(180,($step7DiagnosticTimeout + 30)) * 1000)
                $diagFinished = $diagProc.WaitForExit($outerDiagTimeoutMs)
                if (-not $diagFinished) {
                    Stop-ProcessTree $diagProc
                    Write-Host 'STEP7 diagnostic outer watchdog timeout; legacy NOT_VISIBLE fallback remains active.' -ForegroundColor Yellow
                    ("{0:yyyy-MM-dd HH:mm:ss} STEP7 DIAGNOSTIC TIMEOUT targets={1}" -f (Get-Date),$diagMissing.Count) | Add-Content -Encoding UTF8 -LiteralPath $runLog
                }

                $diagReport = Join-Path $step7DiagnosticOut 'STEP7_Diagnostic_Report.csv'
                if (Test-Path -LiteralPath $diagReport) {
                    $script:Step7DiagnosticRows = @(Import-Csv -LiteralPath $diagReport)
                    foreach ($d in $script:Step7DiagnosticRows) {
                        $dk = Normalize-Step7InventoryPath ('' + $d.Path)
                        if (-not [string]::IsNullOrWhiteSpace($dk)) { $script:Step7DiagnosticByPath[$dk] = $d }
                    }
                    $script:Step7DiagnosticReady = ($script:Step7DiagnosticRows.Count -gt 0)
                    if ($script:Step7DiagnosticReady) {
                        $localeCount = @($script:Step7DiagnosticRows | Where-Object {$_.Issue_Category -eq 'LOCALE_REQUIRED'}).Count
                        $pathCount = @($script:Step7DiagnosticRows | Where-Object {$_.Issue_Category -eq 'PATH_PROBLEM'}).Count
                        $visibleCount = @($script:Step7DiagnosticRows | Where-Object {(''+$_.Issue_Details) -match 'InventoryStatus=VISIBLE'}).Count
                        Write-Host ('STEP7 diagnostic ready: targets=' + $script:Step7DiagnosticRows.Count + ' locale=' + $localeCount + ' path=' + $pathCount + ' visible_refresh=' + $visibleCount) -ForegroundColor DarkGreen
                        ("{0:yyyy-MM-dd HH:mm:ss} STEP7 DIAGNOSTIC READY targets={1} locale={2} path={3} visible_refresh={4}" -f (Get-Date),$script:Step7DiagnosticRows.Count,$localeCount,$pathCount,$visibleCount) | Add-Content -Encoding UTF8 -LiteralPath $runLog
                    }
                } else {
                    Write-Host 'STEP7 diagnostic produced no report; legacy NOT_VISIBLE fallback remains active.' -ForegroundColor Yellow
                }
            } catch {
                try { if ($null -ne $diagProc) { Stop-ProcessTree $diagProc } } catch {}
                Write-Host ('STEP7 diagnostic error: ' + $_.Exception.Message + '; legacy NOT_VISIBLE fallback remains active.') -ForegroundColor Yellow
                ("{0:yyyy-MM-dd HH:mm:ss} STEP7 DIAGNOSTIC ERROR {1}" -f (Get-Date),$_.Exception.Message) | Add-Content -Encoding UTF8 -LiteralPath $runLog
            }
        }
    }
}


# Process newer TIA HMI versions first. If a migrated copy exports successfully,
# older copies of the same HMI lineage are reported as COVERED instead of false TODOs.
$tiaVersionSort = @{Expression={
    if ($_.Role -eq 'HMI_TIA' -and $_.ProjectType -match '^TIA_V(\d+)$') {
        return (1000 - [int]$Matches[1])
    }
    return 0
}}
$orderedProjects = @($projects | Sort-Object Shop,AssetId,$tiaVersionSort,RelativePath)

$index = 0
foreach ($row in $orderedProjects) {
    $index++
    $archive = (("" + $row.ArchiveCandidate).ToLowerInvariant() -eq "true")
    $previous = $null
    if ($stateMap.ContainsKey($row.ProjectKey)) { $previous = $stateMap[$row.ProjectKey] }
    $prevStatus = ""
    if ($previous -ne $null) { $prevStatus = "" + $previous.LastStatus }
    $algorithmRevision = Get-AlgorithmRevision $row
    $previousRevision = ''
    if ($previous -ne $null) {
        try { $previousRevision = '' + $previous.AlgorithmRevision } catch {}
    }

    Write-Host ""
    Write-Host ("[" + $index + "/" + $projects.Count + "] " + $row.AssetId + " | " + $row.ProjectType + " | " + $row.RelativePath)

    # A successfully exported newer migrated TIA project can cover older copies
    # of the same HMI lineage. This avoids false V13 TODOs after a V17 migration.
    if ($row.Role -eq 'HMI_TIA' -and $row.ProjectType -match '^TIA_V\d+$') {
        $lineageKey = Get-HmiLineageKey $row
        $rowTiaVersion = Get-TiaVersionNumber $row.ProjectType
        if (-not [string]::IsNullOrWhiteSpace($lineageKey) -and $migrationCoverage.ContainsKey($lineageKey)) {
            $cover = $migrationCoverage[$lineageKey]
            if ([int]$cover.Version -gt $rowTiaVersion) {
                $st = "COVERED_BY_MIGRATED_TIA"
                $msg = "Covered by successful migrated copy " + $cover.ProjectType + ": " + $cover.ProjectPath
                $results.Add([PSCustomObject]@{
                    ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
                    ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$prevStatus;
                    Fingerprint="";Output="";RunLogDir="";ProjectPath=$row.ProjectPath;Message=$msg;
                    RecommendedAction=(Get-RecommendedAction $st $prevStatus)
                })
                Write-Host ("  COVERED by " + $cover.ProjectType + " migrated copy; no export needed.") -ForegroundColor DarkGreen
                continue
            }
        }
    }

    # Hard wall-clock limit for trial runs. Deferred projects are not committed
    # to state, so the next launch resumes them automatically.
    if (Test-RunLimitReached) {
        $runLimitReached = $true
        $st = "DEFERRED_TIME_LIMIT"
        $results.Add([PSCustomObject]@{
            ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
            ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$prevStatus;
            Fingerprint="";Output="";RunLogDir="";ProjectPath=$row.ProjectPath;
            Message=("Run limit of " + $RunLimitMinutes + " minute(s) reached before this project started.");
            RecommendedAction=(Get-RecommendedAction $st $prevStatus)
        })
        continue
    }

    if ($archive -and -not $IncludeArchive) {
        $st = "SKIPPED_ARCHIVE"
        $results.Add([PSCustomObject]@{
            ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
            ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$prevStatus;
            Fingerprint="";Output="";RunLogDir="";ProjectPath=$row.ProjectPath;Message="Archive/backup candidate";
            RecommendedAction=(Get-RecommendedAction $st $prevStatus)
        })
        continue
    }

    if ($adapterBlocked.ContainsKey($row.ProjectType)) {
        $st = "SKIPPED_ADAPTER_BLOCKED"
        $results.Add([PSCustomObject]@{
            ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
            ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$prevStatus;
            Fingerprint="";Output="";RunLogDir="";ProjectPath=$row.ProjectPath;Message=$adapterBlocked[$row.ProjectType];
            RecommendedAction=(Get-RecommendedAction $st $prevStatus)
        })
        continue
    }

    $fingerprint = ""
    try {
        if ($row.ProjectType -eq 'STEP7_CLASSIC' -and $script:Step7OfflineFingerprints.ContainsKey($row.ProjectKey)) {
            $fingerprint = '' + $script:Step7OfflineFingerprints[$row.ProjectKey]
        } else { $fingerprint = Get-Fingerprint $row }
    }
    catch {
        $st = "FINGERPRINT_FAILED"
        $results.Add([PSCustomObject]@{
            ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
            ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$prevStatus;
            Fingerprint="";Output="";RunLogDir="";ProjectPath=$row.ProjectPath;Message=$_.Exception.Message;
            RecommendedAction=(Get-RecommendedAction $st $prevStatus)
        })
        continue
    }

    $contentId = ''
    $previousContentId = ''
    if ($previous -ne $null) {
        try { $previousContentId = '' + $previous.ContentId } catch {}
    }

    # v0.6.7.2: do not hash the raw STEP7 project tree before export.
    # Field evidence showed that the tree contains Previos/ZIP/RAR backups,
    # lock files and STEP7 housekeeping databases which change merely by opening the project.
    # The legacy fingerprint is only used for a cheap unchanged check. Logical ContentId is
    # calculated AFTER export from Siemens aggregate sources + symbols + block metadata.
    $sameIdentity = $false
    if ($previous -ne $null) {
        $sameIdentity = ($previous.Fingerprint -eq $fingerprint)
    }

    if ($RetryPartialOnly -and ($previous -eq $null -or $previous.LastStatus -notmatch '^PARTIAL')) {
        $st = 'SKIPPED_RETRY_PARTIAL_MODE'
        $priorOut = ''
        if ($previous -ne $null) { $priorOut = '' + $previous.LastExportPath }
        $results.Add([PSCustomObject]@{
            ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
            ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$prevStatus;Fingerprint=$fingerprint;
            Output=$priorOut;RunLogDir='';ProjectPath=$row.ProjectPath;Message='';AlgorithmRevision=$algorithmRevision;
            RecommendedAction=(Get-RecommendedAction $st $prevStatus)
        })
        Write-Host '  PARTIAL-ONLY mode -> skipped (not a prior PARTIAL).' -ForegroundColor DarkGray
        continue
    }

    $unchanged = $false
    if (-not $Force -and $previous -ne $null -and $sameIdentity) {
        # DONE is durable across exporter upgrades. A PARTIAL made by an older adapter
        # revision is retried automatically once, then checkpointed with the new revision.
        if ($previous.LastStatus -match '^PARTIAL' -and $previousRevision -ne $algorithmRevision) {
            Write-Host ('  PARTIAL from older adapter [' + $previousRevision + '] -> retry with [' + $algorithmRevision + ']') -ForegroundColor Cyan
        }
        elseif ($row.ProjectType -eq 'STEP7_CLASSIC' -and $previous.LastStatus -match '^TODO_STEP7_' -and
                ((($script:Step7InventoryReady) -and ((Test-Step7InventoryMatch $row) -eq $true)) -or (Test-Step7DiagnosticVisible $row))) {
            Write-Host ('  STEP7 previous TODO, but current COM/diagnostic evidence sees it -> retry exporter.') -ForegroundColor Cyan
        }
        elseif ($row.ProjectType -eq 'STEP7_CLASSIC' -and $previous.LastStatus -match '^TODO_STEP7_' -and
                $script:Step7DiagnosticReady -and $null -ne (Get-Step7DiagnosticRow $row)) {
            Write-Host '  STEP7 previous TODO -> refresh current diagnostic classification.' -ForegroundColor Cyan
        }
        elseif (($previous.LastStatus -notmatch '^(FAILED|TIMEOUT|FINGERPRINT)') -and ((-not $RetryIncomplete -and -not $RetryPartialOnly) -or ($previous.LastStatus -match '^DONE') -or ($previous.LastStatus -eq 'RAW_HMI_SNAPSHOT_TODO_XML_EXPORT'))) {
            $unchanged = $true
        }
    }

    if ($unchanged) {
        $st = "UNCHANGED"
        $results.Add([PSCustomObject]@{
            ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
            ProjectType=$row.ProjectType;Role=$row.Role;Status=$st;PreviousStatus=$previous.LastStatus;Fingerprint=$fingerprint;
            Output=$previous.LastExportPath;RunLogDir="";ProjectPath=$row.ProjectPath;Message="";AlgorithmRevision=$algorithmRevision;
            RecommendedAction=(Get-RecommendedAction $st $previous.LastStatus)
        })
        Register-MigrationCoverage $row $previous.LastStatus $migrationCoverage
        # v0.6.7.2 preserves semantic ContentId and refreshes the legacy metadata fingerprint
        # even when no Siemens export is required. This stops timestamp-only churn.
        $newState[$row.ProjectKey] = [PSCustomObject]@{
            ProjectKey=$row.ProjectKey
            Fingerprint=$fingerprint
            ContentId=$previousContentId
            LastStatus=$previous.LastStatus
            LastExportPath=$previous.LastExportPath
            LastRun=(Get-Date).ToString("o")
            AssetId=$row.AssetId
            ProjectType=$row.ProjectType
            ProjectPath=$row.ProjectPath
            AlgorithmRevision=$algorithmRevision
            ExporterVersion='0.8.2.5'
        }
        try { Save-StateMap $newState $stateFile } catch {}
        Write-Host ("  UNCHANGED CONTENT -> skipped (previous status: " + $previous.LastStatus + ")") -ForegroundColor DarkGray
        continue
    }

    $fp12 = $fingerprint.Substring(0,12)
    $assetRoot = Join-Path $assetsDir (SafeName $row.AssetId)
    $projectRoot = Join-Path (Join-Path $assetRoot 'projects') (SafeName ($row.ProjectKey + "_" + $row.ProjectType))
    $reuseExistingStep7 = $false
    $outDir = Join-Path $projectRoot $fp12
    if ($row.ProjectType -eq 'STEP7_CLASSIC' -and $previous -ne $null -and -not [string]::IsNullOrWhiteSpace(('' + $previous.LastExportPath)) -and (Test-Path -LiteralPath $previous.LastExportPath)) {
        # Canonical-per-ProjectKey working directory. Even when the metadata fingerprint
        # churns, refresh the Siemens aggregate inside the existing export and compare content.
        $outDir = '' + $previous.LastExportPath
        $reuseExistingStep7 = $true
    }
    $machineRun = Join-Path $machinesRunDir (SafeName $row.AssetId)
    $projectRunLog = Join-Path (Join-Path $machineRun 'project_logs') (SafeName ($row.ProjectKey + '_' + $row.ProjectType))
    # Ensure the persistent asset/project hierarchy exists before writing ASSET_INFO.json.
    New-Item -ItemType Directory -Force -Path $assetRoot,$projectRoot,$machineRun,$projectRunLog | Out-Null
    [PSCustomObject]@{AssetId=$row.AssetId;DisplayName=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;Family=$row.Family} |
        ConvertTo-Json -Depth 3 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $assetRoot 'ASSET_INFO.json')
    if ($reuseExistingStep7) {
        Write-Host ('  STEP7 incremental reuse: ' + $outDir) -ForegroundColor Cyan
    } else {
        # New content/new project keeps the historical fingerprint snapshot behavior.
        if (Test-Path -LiteralPath $outDir) { Remove-Item -LiteralPath $outDir -Recurse -Force -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    }
    $status = ""
    $message = ""
    $projectStartedAt = Get-Date
    $step7AttemptRunId = ''; $step7SourceRunId = ''; $step7MarkerValidated = $false
    Set-LiveStatus 'STARTING' $row.AssetId $row.ProjectType $index $projects.Count $projectStartedAt $outDir
    Write-Host ''

    if ($row.ProjectType -eq "STEP7_CLASSIC") {
        $inventoryMatch = Test-Step7InventoryMatch $row
        $step7Diag = Get-Step7DiagnosticRow $row
        $diagVisible = Test-Step7DiagnosticVisible $row
        if ($script:Step7InventoryReady -and $inventoryMatch -eq $false -and -not $diagVisible) {
            $status = "TODO_STEP7_NOT_VISIBLE"
            $message = "Fast pre-check: project is absent from the once-per-run STEP7 COM inventory. Absence alone is not treated as project corruption."
            if ($null -ne $step7Diag) {
                $diagCategory = '' + $step7Diag.Issue_Category
                if ($diagCategory -eq 'LOCALE_REQUIRED') { $status = 'TODO_STEP7_LOCALE_REQUIRED' }
                elseif ($diagCategory -eq 'PATH_PROBLEM') { $status = 'TODO_STEP7_PATH_PROBLEM' }
                $message += ' Diagnostic=' + $diagCategory + '. ' + ('' + $step7Diag.Recommendation)
            } else {
                $message += ' Diagnostic evidence unavailable; legacy UNKNOWN fallback used.'
            }
            Write-Host ('  STEP7 COM inventory: NOT VISIBLE -> ' + $status + ' (no child exporter).') -ForegroundColor DarkYellow
        } else {
            if ($inventoryMatch -eq $false -and $diagVisible) {
                Write-Host '  STEP7 diagnostic refresh now sees the exact project path -> child exporter allowed.' -ForegroundColor Cyan
            }
        try {
            $null = Get-Step7SafetyPython
            $runContext = New-Step7RunContext
            $step7AttemptRunId = $runContext.RunId
            $safetyScript = Join-Path $ExporterHome 'tools\python\Step7RunSafety.py'
            $argLine = '-NoProfile -ExecutionPolicy Bypass -File "' + $step7Script + '"' +
                       ' -ProjectPath "' + $row.ProjectPath + '" -ProjectName "' + $row.ProjectName + '"' +
                       ' -OutDir "' + $outDir + '" -BuilderScript "' + $builderScript + '"' +
                       ' -RunId "' + $runContext.RunId + '" -RunStartedUtc "' + $runContext.RunStartedUtc + '"'
            if ($reuseExistingStep7) { $argLine += ' -ReuseExisting' }
            $stdout = Join-Path $projectRunLog 'PROCESS_STDOUT.txt'
            $stderr = Join-Path $projectRunLog 'PROCESS_STDERR.txt'
            $proc = Start-Process -FilePath $ps32 -ArgumentList $argLine -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
            $wait = Get-WaitPlan $Step7TimeoutMinutes
            $step7Wait = Wait-Step7ProcessWithCompletionMarker $proc $wait $outDir $row.AssetId $row.ProjectType $index $projects.Count $projectStartedAt $runContext.RunId $runContext.RunStartedUtc 'PHASE1'
            if (-not $step7Wait.Finished) {
                Stop-ProcessTree $proc
                if ($wait.LimitedByRun) {
                    $status = 'DEFERRED_TIME_LIMIT'; $message = 'Current STEP7 attempt exceeded the run deadline without a fresh completion marker.'; $runLimitReached = $true
                } else {
                    $status = 'TIMEOUT_STEP7'; $message = 'Current STEP7 attempt has no fresh completion marker before watchdog deadline.'
                    $step7Timeouts++
                    if ($step7Timeouts -ge 2) { $adapterBlocked['STEP7_CLASSIC'] = 'Two STEP7 attempts timed out without a fresh completion marker.' }
                }
            } else {
                $gateArgs = @('completion','--out-dir',$outDir,'--run-id',$runContext.RunId,'--run-started-utc',$runContext.RunStartedUtc,'--project-path',$row.ProjectPath,'--phase','PHASE1')
                $verdict = Invoke-Step7SafetyJson $safetyScript $gateArgs
                $step7MarkerValidated = [bool]$verdict.allowed
                $status = '' + $verdict.status; $message = '' + $verdict.reason
                $verdict | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $projectRunLog 'PHASE1_RUN_VERDICT.json')
                if ($verdict.allowed -and $verdict.needs_recovery) {
                    if (-not (Test-Path -LiteralPath $step7RecoveryScript)) { throw 'Recovery controller is missing for the committed current queue.' }
                    # STEP7 phase 1 complete. Starting isolated recovery phase 2 only from its committed queue.
                    Write-Host '  STEP7 phase 1 complete. Starting isolated recovery phase 2 (current RunId verified)...' -ForegroundColor Cyan
                    $step7SourceRunId = $runContext.RunId
                    $recoveryContext = New-Step7RunContext -SourceRunId $step7SourceRunId
                    $step7AttemptRunId = $recoveryContext.RunId
                    $step7MarkerValidated = $false
                    $recStdout = Join-Path $projectRunLog 'RECOVERY_STDOUT.txt'
                    $recStderr = Join-Path $projectRunLog 'RECOVERY_STDERR.txt'
                    $recArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + $step7RecoveryScript + '"' +
                               ' -OutDir "' + $outDir + '" -BuilderScript "' + $builderScript + '"' +
                               ' -SourceRunId "' + $step7SourceRunId + '" -RunId "' + $recoveryContext.RunId + '"' +
                               ' -RunStartedUtc "' + $recoveryContext.RunStartedUtc + '"' +
                               ' -StartupTimeoutSeconds 240 -ProjectTimeoutSeconds 180 -BlockTimeoutSeconds 60 -ShutdownTimeoutSeconds 10 -BatchSize 20'
                    $recProc = Start-Process -FilePath $ps64 -ArgumentList $recArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput $recStdout -RedirectStandardError $recStderr
                    $recWait = Get-WaitPlan $Step7TimeoutMinutes
                    $recFinished = Wait-Step7ProcessWithCompletionMarker $recProc $recWait $outDir $row.AssetId $row.ProjectType $index $projects.Count $projectStartedAt $recoveryContext.RunId $recoveryContext.RunStartedUtc 'PHASE2'
                    if (-not $recFinished.Finished) {
                        Stop-ProcessTree $recProc
                        if ($recWait.LimitedByRun) { $status = 'DEFERRED_TIME_LIMIT'; $runLimitReached = $true }
                        else { $status = 'TIMEOUT_STEP7_RECOVERY' }
                        $message = 'Recovery attempt has no fresh completion marker; previously cached sources are retained.'
                    } else {
                        $gateArgs = @('completion','--out-dir',$outDir,'--run-id',$recoveryContext.RunId,'--run-started-utc',$recoveryContext.RunStartedUtc,'--project-path',$row.ProjectPath,'--phase','PHASE2','--source-run-id',$step7SourceRunId)
                        $verdict = Invoke-Step7SafetyJson $safetyScript $gateArgs
                        $step7MarkerValidated = [bool]$verdict.allowed
                        $status = '' + $verdict.status; $message = '' + $verdict.reason
                        $verdict | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $projectRunLog 'PHASE2_RUN_VERDICT.json')
                    }
                }
            }
        } catch {
            $step7MarkerValidated = $false
            $status = 'FAILED_STEP7'; $message = $_.Exception.Message
        }
        }
    }
    elseif ($row.ProjectType -like "TIA_ARCHIVE_*") {
        $pointer = [PSCustomObject]@{
            AssetId=$row.AssetId;ProjectType=$row.ProjectType;ProjectPath=$row.ProjectPath;
            ProjectRoot=$row.ProjectRoot;Fingerprint=$fingerprint;Role=$row.Role;OEMCode=$row.OEMCode
        }
        $pointer | ConvertTo-Json -Depth 4 | Out-File -Encoding UTF8 -FilePath (Join-Path $outDir "PROJECT_POINTER.json")
        $status = "TODO_RESTORE_TIA_ARCHIVE"
    }
    elseif ($row.ProjectType -like "TIA_*") {
        $pointer = [PSCustomObject]@{
            AssetId=$row.AssetId;ProjectType=$row.ProjectType;ProjectPath=$row.ProjectPath;
            ProjectRoot=$row.ProjectRoot;Fingerprint=$fingerprint;Role=$row.Role;OEMCode=$row.OEMCode
        }
        $pointer | ConvertTo-Json -Depth 4 | Out-File -Encoding UTF8 -FilePath (Join-Path $outDir "PROJECT_POINTER.json")

        $adapter = "" + $config.tia_openness_command
        if (-not [string]::IsNullOrEmpty($adapter)) {
            $r = RunExternalTemplate $adapter $row.ProjectPath $outDir $TiaTimeoutMinutes
            if ($r.Status -eq "TIME_LIMIT") {
                $status = "DEFERRED_TIME_LIMIT"
                $message = "Global run time limit reached while custom TIA adapter was running. Retry will resume this project."
                $runLimitReached = $true
            }
            elseif ($r.Status -eq "TIMEOUT") {
                $status = "TIMEOUT_TIA"
                $adapterBlocked[$row.ProjectType] = "TIA adapter timeout for this project version; remaining projects of the same TIA version were skipped this run."
            }
            elseif ($r.ExitCode -eq 0) { $status = "DONE_TIA_OPENNESS_CUSTOM" }
            else { $status = "FAILED_TIA_OPENNESS"; $message = "ExitCode=" + $r.ExitCode }
        }
        elseif ($config.enable_builtin_tia_openness -ne $false -and (Test-Path $tiaScript)) {
            $argLine = '-NoProfile -ExecutionPolicy Bypass -File "' + $tiaScript + '"' +
                       ' -ProjectPath "' + $row.ProjectPath + '"' +
                       ' -ProjectType "' + $row.ProjectType + '"' +
                       ' -OutDir "' + $outDir + '"'
            try {
                $tiaAttempt = 0
                $tiaFinished = $false
                while ($tiaAttempt -lt 2 -and -not $tiaFinished) {
                    $tiaAttempt++
                    $suffix = if ($tiaAttempt -eq 1) { '' } else { '_RETRY2' }
                    $stdout = Join-Path $projectRunLog ('PROCESS_STDOUT' + $suffix + '.txt')
                    $stderr = Join-Path $projectRunLog ('PROCESS_STDERR' + $suffix + '.txt')
                    if ($tiaAttempt -gt 1) {
                        Write-Host '  TIA connection retry 2/2 after 8-second cooldown...' -ForegroundColor Cyan
                        ("{0:yyyy-MM-dd HH:mm:ss} TIA RETRY connection failure project={1}" -f (Get-Date),$row.ProjectKey) | Add-Content -Encoding UTF8 -LiteralPath $runLog
                        if ($script:RunDeadline -ne $null -and (Get-Date).AddSeconds(8) -ge $script:RunDeadline) {
                            $status = 'DEFERRED_TIME_LIMIT'
                            $message = 'Run limit reached before TIA connection retry.'
                            $runLimitReached = $true
                            break
                        }
                        Start-Sleep -Seconds 8
                    }

                    $proc = Start-Process -FilePath $ps64 -ArgumentList $argLine -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
                    $wait = Get-WaitPlan $TiaTimeoutMinutes
                    $finished = Wait-ProcessWithLiveStatus $proc $wait $outDir $row.AssetId $row.ProjectType $index $projects.Count $projectStartedAt
                    if (-not $finished) {
                        Stop-ProcessTree $proc
                        if ($wait.LimitedByRun) {
                            $status = "DEFERRED_TIME_LIMIT"
                            $message = "Global run time limit reached while TIA Openness was running. The process tree was stopped safely; retry will resume this project."
                            $runLimitReached = $true
                        } else {
                            $status = "TIMEOUT_TIA"
                            $message = "Built-in TIA Openness exceeded " + $TiaTimeoutMinutes + " minutes; possible Siemens modal/security dialog."
                            $adapterBlocked[$row.ProjectType] = "TIA Openness timeout for this project version; remaining projects of the same TIA version were skipped this run."
                        }
                        $tiaFinished = $true
                        break
                    }

                    $rc = Get-ReliableExitCode $proc
                    $connectionFailure = Test-TiaConnectionFailure $outDir $stdout
                    if ($connectionFailure -and $tiaAttempt -eq 1) {
                        continue
                    }

                    if ($null -eq $rc) {
                        $inferred = Infer-TiaStatus $outDir
                        if ($null -ne $inferred) {
                            $status = $inferred.Status
                            $message = $inferred.Message
                            if ($status -eq "TODO_TIA_PUBLICAPI_MISSING") {
                                $adapterBlocked[$row.ProjectType] = "No matching TIA PublicAPI was found for this project version; remaining projects of the same version were skipped this run."
                            }
                        } else {
                            $status = "FAILED_TIA_OPENNESS"
                            $message = "Child process finished but ExitCode was unavailable and no conclusive TIA export summary/log was found."
                        }
                    }
                    elseif ($rc -eq 0) { $status = "DONE_TIA_OPENNESS" }
                    elseif ($rc -eq 31) {
                        $status = "TODO_TIA_PUBLICAPI_MISSING"
                        $adapterBlocked[$row.ProjectType] = "No matching TIA PublicAPI was found for this project version; remaining projects of the same version were skipped this run."
                    }
                    elseif ($rc -eq 35) { $status = "PARTIAL_TIA_OPENNESS"; $message = "Some TIA objects failed to export." }
                    elseif ($rc -eq 34) { $status = "PARTIAL_TIA_NO_XML"; $message = "TIA project opened but no exportable XML was produced." }
                    else { $status = "FAILED_TIA_OPENNESS"; $message = "ExitCode=" + $rc }

                    $tiaFinished = $true
                }
            } catch {
                $status = "FAILED_TIA_OPENNESS"
                $message = $_.Exception.Message
            }
        } else {
            $status = "TODO_TIA_OPENNESS"
        }
    }
    elseif ($row.ProjectType -eq "WINCC_FLEXIBLE") {
        try {
            if ($config.snapshot_wincc_hmi -ne $false) {
                SnapshotWinCCHmi $row.ProjectPath (Join-Path $outDir "raw_hmi")
            }
            $adapter = "" + $config.wincc_flexible_command
            $r = RunExternalTemplate $adapter $row.ProjectPath $outDir $WinCCTimeoutMinutes
            if ($r.Status -eq "NOT_CONFIGURED") {
                if ($config.snapshot_wincc_hmi -ne $false) { $status = "RAW_HMI_SNAPSHOT_TODO_XML_EXPORT" }
                else { $status = "TODO_WINCC_FLEX_XML_EXPORT" }
            }
            elseif ($r.Status -eq "TIME_LIMIT") {
                $status = "DEFERRED_TIME_LIMIT"
                $message = "Global run time limit reached while WinCC flexible adapter was running. Retry will resume this project."
                $runLimitReached = $true
            }
            elseif ($r.Status -eq "TIMEOUT") { $status = "TIMEOUT_WINCC_FLEX" }
            elseif ($r.ExitCode -eq 0) { $status = "DONE_WINCC_FLEX" }
            else { $status = "FAILED_WINCC_FLEX"; $message = "ExitCode=" + $r.ExitCode }
        } catch {
            $status = "FAILED_WINCC_FLEX"
            $message = $_.Exception.Message
        }
    }
    else {
        $status = "TODO_UNSUPPORTED"
    }

    if ($row.ProjectType -eq 'STEP7_CLASSIC' -and $status -notmatch '^(FAILED|TIMEOUT|DEFERRED|TODO_)' -and (Get-Command Get-Step7ExportContentSignature -ErrorAction SilentlyContinue)) {
        try {
            $contentId = Get-Step7ExportContentSignature -OutDir $outDir
            if (-not [string]::IsNullOrWhiteSpace($contentId)) {
                Set-Content -Encoding UTF8 -LiteralPath (Join-Path $outDir 'CONTENT_ID.txt') -Value $contentId
                Write-Host ('  STEP7 semantic content id: ' + $contentId.Substring(0,12)) -ForegroundColor DarkGray
            }
        } catch {
            Write-Host ('  WARNING: STEP7 semantic ContentId failed: ' + $_.Exception.Message) -ForegroundColor Yellow
        }
    }

    # v0.8.2: STEP7 COM/Siemens may mutate housekeeping DBF/metadata while a project is
    # merely opened for export. The pre-export metadata fingerprint is therefore unsuitable
    # as the durable resume checkpoint. Re-sample it only AFTER all STEP7 child processes have
    # finished and persist that post-export value. This keeps the cheap resume gate useful
    # without pretending that the metadata fingerprint is the semantic identity of the project.
    $checkpointFingerprint = $fingerprint
    if ($row.ProjectType -eq 'STEP7_CLASSIC' -and $status -notmatch '^(FAILED|TIMEOUT|DEFERRED|TODO_)') {
        $postFingerprint = ''
        $postFingerprintOk = $false
        try {
            # Give filesystem metadata a brief settling window after STEP7/COM process teardown.
            Start-Sleep -Milliseconds 750
            $postFingerprint = Get-Fingerprint $row
            if (-not [string]::IsNullOrWhiteSpace($postFingerprint)) {
                $checkpointFingerprint = $postFingerprint
                $postFingerprintOk = $true
            }
        } catch {
            Write-Host ('  WARNING: STEP7 post-export fingerprint refresh failed: ' + $_.Exception.Message) -ForegroundColor Yellow
        }

        $previousFingerprint = ''
        if ($previous -ne $null) { try { $previousFingerprint = '' + $previous.Fingerprint } catch {} }
        $semanticUnchanged = (-not [string]::IsNullOrWhiteSpace($previousContentId) -and -not [string]::IsNullOrWhiteSpace($contentId) -and $previousContentId -eq $contentId)
        $metadataChurnOnly = ($semanticUnchanged -and (($previousFingerprint -ne $fingerprint) -or ($postFingerprintOk -and $postFingerprint -ne $fingerprint)))

        if ($postFingerprintOk -and $postFingerprint -ne $fingerprint) {
            Write-Host ('  STEP7 post-export fingerprint refreshed: ' + $fingerprint.Substring(0,12) + ' -> ' + $postFingerprint.Substring(0,12)) -ForegroundColor DarkGray
        }
        if ($metadataChurnOnly) {
            Write-Host '  STEP7 METADATA_CHURN_ONLY: semantic ContentId unchanged; checkpointing post-export fingerprint.' -ForegroundColor DarkGray
        }

        try {
            [PSCustomObject]@{
                SchemaVersion=1
                ExporterVersion='0.8.2.5'
                GeneratedAt=(Get-Date).ToString('o')
                ProjectKey=$row.ProjectKey
                PreviousFingerprint=$previousFingerprint
                PreExportFingerprint=$fingerprint
                PostExportFingerprint=$postFingerprint
                CheckpointFingerprint=$checkpointFingerprint
                PostExportFingerprintOk=$postFingerprintOk
                PreviousContentId=$previousContentId
                CurrentContentId=$contentId
                SemanticContentUnchanged=$semanticUnchanged
                MetadataChurnOnly=$metadataChurnOnly
            } | ConvertTo-Json -Depth 5 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $outDir 'STEP7_FINGERPRINT_CHECKPOINT.json')
        } catch {}
    }

    Set-LiveStatus $status $row.AssetId $row.ProjectType $index $projects.Count $projectStartedAt $outDir $message
    Write-Host ''
    $action = Get-RecommendedAction $status $prevStatus
    Copy-DetailLogs $outDir $projectRunLog $step7AttemptRunId
    ("OUTPUT=" + $outDir + "`r`nSOURCE=" + $row.ProjectPath) | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $projectRunLog 'OUTPUT_POINTER.txt')

    $resultObject = [PSCustomObject]@{
        ProjectKey=$row.ProjectKey;AssetId=$row.AssetId;AssetDisplay=$row.AssetDisplay;Shop=$row.Shop;OEM=$row.OEM;
        ProjectType=$row.ProjectType;Role=$row.Role;Status=$status;PreviousStatus=$prevStatus;Fingerprint=$checkpointFingerprint;
        Output=$outDir;RunLogDir=$projectRunLog;ProjectPath=$row.ProjectPath;Message=$message;AlgorithmRevision=$algorithmRevision;RecommendedAction=$action;
        Step7RunId=$step7AttemptRunId;Step7SourceRunId=$step7SourceRunId;Step7MarkerValidated=$step7MarkerValidated
    }
    $results.Add($resultObject)
    Register-MigrationCoverage $row $status $migrationCoverage
    $resultObject | ConvertTo-Json -Depth 5 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $projectRunLog 'PROJECT_RESULT.json')
    (("{0:yyyy-MM-dd HH:mm:ss} {1} {2} {3}" -f (Get-Date),$row.AssetId,$row.ProjectType,$status)) | Add-Content -Encoding UTF8 -LiteralPath $runLog

    # Failed/timeouts/deferred-by-global-timer are intentionally not committed as current
    # state, so the next launch retries them. Completed/TODO/PARTIAL are checkpointed.
    if ($status -notmatch '^(FAILED|TIMEOUT|FINGERPRINT|DEFERRED)') {
        $newState[$row.ProjectKey] = [PSCustomObject]@{
            ProjectKey=$row.ProjectKey
            Fingerprint=$checkpointFingerprint
            ContentId=$contentId
            LastStatus=$status
            LastExportPath=$outDir
            LastRun=(Get-Date).ToString("o")
            AssetId=$row.AssetId
            ProjectType=$row.ProjectType
            ProjectPath=$row.ProjectPath
            AlgorithmRevision=$algorithmRevision
            ExporterVersion='0.8.2.5'
        }
        ("{0:yyyy-MM-dd HH:mm:ss} CHECKPOINT STATE BEGIN project={1}" -f (Get-Date),$row.ProjectKey) | Add-Content -Encoding UTF8 -LiteralPath $runLog
        try {
            Save-StateMap $newState $stateFile
            ("{0:yyyy-MM-dd HH:mm:ss} CHECKPOINT STATE END project={1}" -f (Get-Date),$row.ProjectKey) | Add-Content -Encoding UTF8 -LiteralPath $runLog
        } catch {
            ("{0:yyyy-MM-dd HH:mm:ss} CHECKPOINT STATE ERROR project={1} error={2}" -f (Get-Date),$row.ProjectKey,$_.Exception.Message) | Add-Content -Encoding UTF8 -LiteralPath $runLog
            Write-Host ("  WARNING: state checkpoint failed: " + $_.Exception.Message) -ForegroundColor Yellow
        }
    }
    # Checkpoint run results after every completed project so an interrupted night is still inspectable.
    ("{0:yyyy-MM-dd HH:mm:ss} CHECKPOINT RESULTS BEGIN project={1}" -f (Get-Date),$row.ProjectKey) | Add-Content -Encoding UTF8 -LiteralPath $runLog
    try {
        Write-CsvAtomic $results (Join-Path $runDir 'PROJECT_RESULTS_PARTIAL.csv')
        ("{0:yyyy-MM-dd HH:mm:ss} CHECKPOINT RESULTS END project={1}" -f (Get-Date),$row.ProjectKey) | Add-Content -Encoding UTF8 -LiteralPath $runLog
    } catch {
        ("{0:yyyy-MM-dd HH:mm:ss} CHECKPOINT RESULTS ERROR project={1} error={2}" -f (Get-Date),$row.ProjectKey,$_.Exception.Message) | Add-Content -Encoding UTF8 -LiteralPath $runLog
        Write-Host ("  WARNING: results checkpoint failed: " + $_.Exception.Message) -ForegroundColor Yellow
    }
}

$resultsFile = Join-Path $runDir "PROJECT_RESULTS.csv"
Write-CsvAtomic $results $resultsFile

Save-StateMap $newState $stateFile

$todo = @($results | Where-Object {
    $_.Status -match '^(TODO|FAILED|TIMEOUT|PARTIAL|FINGERPRINT|SKIPPED_ADAPTER|RAW_HMI|DEFERRED)' -or
    ($_.Status -eq "UNCHANGED" -and $_.PreviousStatus -match '^(TODO|FAILED|TIMEOUT|PARTIAL|RAW_HMI)')
})
Write-CsvAtomic $todo (Join-Path $runDir "MANUAL_TODO.csv")

# Per-machine folders and reports for unattended review.
$machineSummary = [System.Collections.Generic.List[object]]::new()
foreach ($g in ($results | Group-Object AssetId | Sort-Object Name)) {
    $machineDir = Join-Path $machinesRunDir (SafeName $g.Name)
    New-Item -ItemType Directory -Force -Path $machineDir | Out-Null
    $machineCsv = Join-Path $machineDir 'PROJECT_RESULTS.csv'
    Write-CsvAtomic $g.Group $machineCsv
    $machineTodo = @($g.Group | Where-Object {
        $_.Status -match '^(TODO|FAILED|TIMEOUT|PARTIAL|FINGERPRINT|SKIPPED_ADAPTER|RAW_HMI|DEFERRED)' -or
        ($_.Status -eq 'UNCHANGED' -and $_.PreviousStatus -match '^(TODO|FAILED|TIMEOUT|PARTIAL|RAW_HMI)')
    })
    Write-CsvAtomic $machineTodo (Join-Path $machineDir 'MANUAL_TODO.csv')

    $doneN = @($g.Group | Where-Object {$_.Status -match '^DONE'}).Count
    $unchN = @($g.Group | Where-Object {$_.Status -eq 'UNCHANGED'}).Count
    $coveredN = @($g.Group | Where-Object {$_.Status -eq 'COVERED_BY_MIGRATED_TIA'}).Count
    $deferredN = @($g.Group | Where-Object {$_.Status -eq 'DEFERRED_TIME_LIMIT'}).Count
    $partialN = @($g.Group | Where-Object {$_.Status -match '^PARTIAL' -or ($_.Status -eq 'UNCHANGED' -and $_.PreviousStatus -match '^PARTIAL')}).Count
    $failedN = @($g.Group | Where-Object {$_.Status -match '^(FAILED|TIMEOUT|FINGERPRINT)' -or ($_.Status -eq 'UNCHANGED' -and $_.PreviousStatus -match '^(FAILED|TIMEOUT|FINGERPRINT)')}).Count
    $todoN = @($g.Group | Where-Object {$_.Status -match '^TODO|^RAW_HMI' -or ($_.Status -eq 'UNCHANGED' -and $_.PreviousStatus -match '^TODO|^RAW_HMI')}).Count
    $skipN = @($g.Group | Where-Object {$_.Status -match '^SKIPPED'}).Count
    $overall = 'DONE'
    if ($failedN -gt 0) { $overall = 'FAILED_ATTENTION' }
    elseif ($deferredN -gt 0) { $overall = 'INCOMPLETE_TIME_LIMIT' }
    elseif ($partialN -gt 0 -or $todoN -gt 0 -or $machineTodo.Count -gt 0) { $overall = 'PARTIAL_ATTENTION' }
    elseif ($doneN -eq 0 -and $unchN -gt 0) { $overall = 'UNCHANGED_OK' }

    $first = $g.Group | Select-Object -First 1
    $actions = @($machineTodo | Select-Object -ExpandProperty RecommendedAction -Unique | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    $machineSummary.Add([PSCustomObject]@{
        AssetId=$g.Name;DisplayName=$first.AssetDisplay;Shop=$first.Shop;OEM=$first.OEM;OverallStatus=$overall;
        Projects=$g.Count;Done=$doneN;Unchanged=$unchN;Covered=$coveredN;Deferred=$deferredN;Partial=$partialN;Failed=$failedN;Todo=$todoN;Skipped=$skipN;
        WhatToDo=($actions -join ' | ');Folder=$machineDir
    })

    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add(('MACHINE: ' + $g.Name + ' / ' + $first.AssetDisplay))
    $lines.Add(('Shop: ' + $first.Shop + ' | OEM: ' + $first.OEM + ' | Overall: ' + $overall))
    $lines.Add(('Projects: ' + $g.Count + ' | DONE=' + $doneN + ' UNCHANGED=' + $unchN + ' COVERED=' + $coveredN + ' DEFERRED=' + $deferredN + ' PARTIAL=' + $partialN + ' FAILED=' + $failedN + ' TODO=' + $todoN + ' SKIPPED=' + $skipN))
    $lines.Add('')
    foreach ($r in $g.Group) {
        $lines.Add(($r.ProjectType + ' | ' + $r.Role + ' | ' + $r.Status))
        $lines.Add(('  Source: ' + $r.ProjectPath))
        if (-not [string]::IsNullOrWhiteSpace($r.Output)) { $lines.Add(('  Output: ' + $r.Output)) }
        if (-not [string]::IsNullOrWhiteSpace($r.Message)) { $lines.Add(('  Error: ' + $r.Message)) }
        if (-not [string]::IsNullOrWhiteSpace($r.RecommendedAction)) { $lines.Add(('  Next: ' + $r.RecommendedAction)) }
        $lines.Add('')
    }
    $lines | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $machineDir 'MACHINE_REPORT.txt')
}
Write-CsvAtomic $machineSummary (Join-Path $runDir 'MACHINE_SUMMARY.csv')

$retryPlan = @($results | Where-Object {
    $_.Status -match '^(TODO|FAILED|TIMEOUT|PARTIAL|FINGERPRINT|RAW_HMI|SKIPPED_ADAPTER|DEFERRED)' -or
    ($_.Status -eq 'UNCHANGED' -and $_.PreviousStatus -match '^(TODO|FAILED|TIMEOUT|PARTIAL|RAW_HMI)')
} | Select-Object AssetId,AssetDisplay,Shop,ProjectType,Role,Status,PreviousStatus,ProjectPath,RunLogDir,RecommendedAction)
$retryPlan | Export-Csv -NoTypeInformation -Encoding UTF8 -Path (Join-Path $runDir 'RETRY_PLAN.csv')

# Coverage view: split active engineering packages into PLC / HMI / BOTH / UNKNOWN.
# TIA_PROJECT packages are refined from persistent SOFTWARE_TARGETS.csv whenever available.
function Get-EffectiveResultStatus($r) {
    if ($r.Status -eq 'UNCHANGED' -and -not [string]::IsNullOrWhiteSpace(('' + $r.PreviousStatus))) { return ('' + $r.PreviousStatus) }
    return ('' + $r.Status)
}
function Get-CoverageClass($r) {
    $role = '' + $r.Role
    if ($role -eq 'PLC' -or $role -eq 'MFL_PLC') { return 'PLC' }
    if ($role -eq 'HMI_TIA' -or $role -eq 'HMI_WINCC_FLEX' -or $role -eq 'MFL_HMI') { return 'HMI' }
    if ($role -eq 'TUBE_PLC_HMI') { return 'BOTH' }
    if ($role -eq 'TIA_ARCHIVE') { return 'ARCHIVE' }
    if ($role -ne 'TIA_PROJECT') { return 'UNKNOWN' }

    $hasPlc = $false
    $hasHmi = $false
    try {
        $targets = Join-Path $r.Output 'tia_openness\SOFTWARE_TARGETS.csv'
        if (Test-Path -LiteralPath $targets) {
            foreach ($t in @(Import-Csv -LiteralPath $targets)) {
                $st = '' + $t.SoftwareType
                if ($st -match 'PlcSoftware') { $hasPlc = $true }
                if ($st -match '(?i)Hmi') { $hasHmi = $true }
            }
        }
    } catch {}
    if ($hasPlc -and $hasHmi) { return 'BOTH' }
    if ($hasPlc) { return 'PLC' }
    if ($hasHmi) { return 'HMI' }

    # Conservative path fallback only for very explicit names.
    $p = ('' + $r.ProjectPath).ToLowerInvariant()
    $pathHmi = ($p -match '\\hmi|hmies|op277|tp177|kp900|ktp400|anzeige|panel')
    $pathPlc = ($p -match '\\plc|plc program')
    if ($pathPlc -and $pathHmi) { return 'BOTH' }
    if ($pathPlc) { return 'PLC' }
    if ($pathHmi) { return 'HMI' }
    return 'UNKNOWN_TIA'
}

$coverageRows = [System.Collections.Generic.List[object]]::new()
foreach ($r in $results) {
    $eff = Get-EffectiveResultStatus $r
    if ($eff -eq 'SKIPPED_ARCHIVE' -or $r.Role -eq 'TIA_ARCHIVE') { continue }
    $class = Get-CoverageClass $r
    $ready = ($eff -match '^DONE' -or $eff -eq 'COVERED_BY_MIGRATED_TIA')
    $partial = ($eff -match '^PARTIAL')
    $coverageRows.Add([PSCustomObject]@{
        AssetId=$r.AssetId;ProjectType=$r.ProjectType;Role=$r.Role;CoverageClass=$class;
        EffectiveStatus=$eff;Ready=$ready;Partial=$partial;ProjectPath=$r.ProjectPath;Output=$r.Output
    })
}
Write-CsvAtomic $coverageRows (Join-Path $runDir 'COVERAGE_PROJECTS.csv')

$plcRows = @($coverageRows | Where-Object {$_.CoverageClass -eq 'PLC' -or $_.CoverageClass -eq 'BOTH'})
$hmiRows = @($coverageRows | Where-Object {$_.CoverageClass -eq 'HMI' -or $_.CoverageClass -eq 'BOTH'})
$unknownRows = @($coverageRows | Where-Object {$_.CoverageClass -match '^UNKNOWN'})
$plcReady = @($plcRows | Where-Object {$_.Ready}).Count
$plcPartial = @($plcRows | Where-Object {$_.Partial}).Count
$hmiReady = @($hmiRows | Where-Object {$_.Ready}).Count
$hmiPartial = @($hmiRows | Where-Object {$_.Partial}).Count
@(
    'COVERAGE SUMMARY (engineering project packages; archives/backups excluded)',
    ('PLC-bearing packages: total=' + $plcRows.Count + ' ready=' + $plcReady + ' partial=' + $plcPartial + ' remaining=' + ($plcRows.Count-$plcReady-$plcPartial)),
    ('HMI/panel-bearing packages: total=' + $hmiRows.Count + ' ready=' + $hmiReady + ' partial=' + $hmiPartial + ' remaining=' + ($hmiRows.Count-$hmiReady-$hmiPartial)),
    ('Unclassified generic TIA packages: ' + $unknownRows.Count),
    '',
    'BOTH packages are counted in both PLC and HMI totals because they contain both software targets.',
    'Ready = DONE_* or COVERED_BY_MIGRATED_TIA. Partial is shown separately.'
) | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $runDir 'COVERAGE_SUMMARY.txt')

$doneCount = @($results | Where-Object {$_.Status -match '^DONE'}).Count
$unchangedCount = @($results | Where-Object {$_.Status -eq 'UNCHANGED'}).Count
$coveredCount = @($results | Where-Object {$_.Status -eq 'COVERED_BY_MIGRATED_TIA'}).Count
$deferredCount = @($results | Where-Object {$_.Status -eq 'DEFERRED_TIME_LIMIT'}).Count
$todoCount = $todo.Count
$failedCount = @($results | Where-Object {$_.Status -match '^(FAILED|TIMEOUT|FINGERPRINT)'}).Count
$partialCount = @($results | Where-Object {$_.Status -match '^PARTIAL'}).Count
$skipCount = @($results | Where-Object {$_.Status -match '^SKIPPED'}).Count

$assetDone = @($machineSummary | Where-Object {$_.OverallStatus -match '^(DONE|UNCHANGED_OK)$'}).Count
$assetAttention = @($machineSummary | Where-Object {$_.OverallStatus -match 'ATTENTION|INCOMPLETE'}).Count
$reportLines = @(
    "FACTORY EXPORTER v0.8.2.5 STEP7 STABLE",
    ("Generated: " + (Get-Date)),
    ("Root: " + $Root),
    ("Output root: " + $outBase),
    ("Run: " + $runDir),
    ("Run limit minutes: " + $RunLimitMinutes),
    ("Stopped by run limit: " + $runLimitReached),
    "",
    ("Machines discovered in processed set: " + $machineSummary.Count),
    ("Machines OK/no action: " + $assetDone),
    ("Machines needing attention: " + $assetAttention),
    ("Projects processed: " + $results.Count),
    ("DONE: " + $doneCount),
    ("UNCHANGED: " + $unchangedCount),
    ("COVERED BY MIGRATED TIA: " + $coveredCount),
    ("DEFERRED BY TIME LIMIT: " + $deferredCount),
    ("PARTIAL: " + $partialCount),
    ("FAILED/TIMEOUT: " + $failedCount),
    ("SKIPPED: " + $skipCount),
    ("MANUAL TODO / RETRY: " + $todoCount),
    "",
    "HOW TO READ THE MORNING RESULT:",
    "  MACHINE_SUMMARY.csv = one row per physical machine.",
    "  RETRY_PLAN.csv      = only items that still need attention/re-export/manual work.",
    "  machines\\<asset>    = detailed report and per-project logs for that machine.",
    "  assets\\<asset>      = persistent exported engineering data grouped by machine.",
    "",
    "Night policy: one failed/TIA/STEP7 project does not stop the queue. Timed-out subprocess trees are killed.",
    "Resume policy: state.csv is checkpointed after every completed project. STEP7 uses a canonical per-ProjectKey output plus aggregate SHA-256 compare; retries reuse the existing export directory without raw-project-tree hashing.",
    "Failed, timed-out, interrupted and DEFERRED_TIME_LIMIT projects are not committed as finished and will be retried on the next launch.",
    "Use START_MENU option 6 (or tools\cmd\START_RETRY_PARTIAL.cmd) for prior PARTIAL only; option 5 retries unchanged TODO/PARTIAL intentionally.",
    "STEP7 strategy: phase 1 uses the shared STEP7 COM core for validated cache/bulk harvest and exits completely; phase 2 recovers ordinary misses in isolated workers. Complete sources are cached. Protected/Safety and deterministic manual-required exceptions are classified and do not keep an unchanged project in PARTIAL forever.",
    "TIA strategy: version-aware Openness + AssemblyResolve; exact duplicate XML payloads are removed.",
    "Process supervision: child ExitCode is refreshed after redirected output; if Windows PowerShell still returns blank, status is inferred from exporter summaries.",
    "WinCC flexible: raw snapshot is optional (config snapshot_wincc_hmi); TODO is recorded when no XML adapter is configured.",
    "",
    ("Results CSV: " + $resultsFile),
    ("Machine summary: " + (Join-Path $runDir 'MACHINE_SUMMARY.csv')),
    ("Retry plan: " + (Join-Path $runDir 'RETRY_PLAN.csv')),
    ("Manual TODO: " + (Join-Path $runDir "MANUAL_TODO.csv")),
    ("Coverage summary: " + (Join-Path $runDir "COVERAGE_SUMMARY.txt")),
    ("Readable catalog: " + (Join-Path $outBase "catalog")),
    ("Current handoff: " + (Join-Path $outBase "handoff\Factory_Handoff_CURRENT.zip")),
    ("Machine Packs: " + (Join-Path $outBase "machine_packs")),
    ("Discovery: " + $discDir),
    ("Per-machine reports: " + $machinesRunDir)
)
$reportLines | Out-File -Encoding UTF8 -FilePath (Join-Path $runDir "MORNING_REPORT.txt")

$style = @"
<style>
body{font-family:Segoe UI,Arial,sans-serif;margin:24px}
table{border-collapse:collapse;width:100%;font-size:12px}
th,td{border:1px solid #ddd;padding:6px;vertical-align:top}
th{background:#eee;position:sticky;top:0}
h1{font-size:22px}
.summary{font-size:14px;margin-bottom:18px}
</style>
"@
$safeRoot = $Root.Replace("&","&amp;").Replace("<","&lt;").Replace(">","&gt;").Replace('"',"&quot;")
$pre = "<h1>Factory Exporter v0.8.2.5 - Morning report</h1>" +
       "<div class='summary'>Root: " + $safeRoot +
       "<br>DONE=" + $doneCount +
       " | UNCHANGED=" + $unchangedCount +
       " | COVERED=" + $coveredCount +
       " | DEFERRED=" + $deferredCount +
       " | PARTIAL=" + $partialCount +
       " | FAILED/TIMEOUT=" + $failedCount +
       " | TODO=" + $todoCount + "</div>"
try {
    $html = $results | Select-Object AssetId,ProjectType,Role,Status,PreviousStatus,ProjectPath,Output,Message |
        ConvertTo-Html -Head $style -PreContent $pre -Title "Factory Exporter Morning Report"
    $html | Out-File -Encoding UTF8 -FilePath (Join-Path $runDir "MORNING_REPORT.html")
} catch {}

# Lightweight post-run maintenance: readable catalog + compact recovery handoff.
# Failures here never change the engineering export result.
$catalogScript = Join-Path $ExporterHome 'scripts\BuildStorageCatalog.ps1'
if (Test-Path -LiteralPath $catalogScript) {
    try { & $catalogScript -OutputRoot $outBase -RunDir $runDir }
    catch { Write-Host ('WARNING: catalog build failed: ' + $_.Exception.Message) -ForegroundColor Yellow }
}
$handoffScript = Join-Path $ExporterHome 'scripts\BuildHandoff.ps1'
if (Test-Path -LiteralPath $handoffScript) {
    try { & $handoffScript -OutputRoot $outBase -ExporterHome $ExporterHome -RunDir $runDir }
    catch { Write-Host ('WARNING: handoff build failed: ' + $_.Exception.Message) -ForegroundColor Yellow }
}

# v0.8.2 Machine Pack chassis: this is an OFFLINE derived-index stage only.
# It reads state/assets that already exist and MUST NOT open Siemens engineering tools.
$buildMachinePacks = $true
try {
    if ($null -ne $config.build_machine_packs_after_run) { $buildMachinePacks = [bool]$config.build_machine_packs_after_run }
} catch {}
if ($buildMachinePacks) {
    $machinePackScript = Join-Path $ExporterHome 'scripts\BuildMachinePacks.ps1'
    if (Test-Path -LiteralPath $machinePackScript) {
        try {
            Write-Host 'Refreshing Machine Packs from existing FactoryExport evidence (offline)...' -ForegroundColor Cyan
            & $machinePackScript -ExporterHome $ExporterHome -OutputRoot $outBase
        } catch {
            Write-Host ('WARNING: Machine Pack build failed; engineering export result is unchanged: ' + $_.Exception.Message) -ForegroundColor Yellow
        }
    }
}

Write-Host ""
Write-Host "==============================================================="
Write-Host "NIGHTLY COMPLETE"
Write-Host ("DONE=" + $doneCount + " UNCHANGED=" + $unchangedCount + " COVERED=" + $coveredCount + " DEFERRED=" + $deferredCount + " PARTIAL=" + $partialCount + " FAILED=" + $failedCount + " TODO=" + $todoCount)
Write-Host ("Morning report: " + (Join-Path $runDir "MORNING_REPORT.txt"))
Write-Host ("Machine summary: " + (Join-Path $runDir "MACHINE_SUMMARY.csv"))
Write-Host ("Retry plan: " + (Join-Path $runDir "RETRY_PLAN.csv"))
Write-Host ("Coverage summary: " + (Join-Path $runDir "COVERAGE_SUMMARY.txt"))
Write-Host ("Readable catalog: " + (Join-Path $outBase "catalog"))
Write-Host ("Current handoff: " + (Join-Path $outBase "handoff\Factory_Handoff_CURRENT.zip"))
Write-Host ("Machine Packs: " + (Join-Path $outBase "machine_packs"))
Write-Host "==============================================================="
if ($runLimitReached) {
    ("{0:yyyy-MM-dd HH:mm:ss} RUN COMPLETE TIME_LIMIT deferred={1}" -f (Get-Date),$deferredCount) | Add-Content -Encoding UTF8 -LiteralPath $runLog
} else {
    ("{0:yyyy-MM-dd HH:mm:ss} RUN COMPLETE" -f (Get-Date)) | Add-Content -Encoding UTF8 -LiteralPath $runLog
}
if ($KeepAwake) { Set-KeepAwake $false }
Remove-Item -LiteralPath $lockFile -Force -ErrorAction SilentlyContinue
exit 0
