# Pure run contracts and Python gate bridge. Dot-sourcing starts no Siemens process.
function New-Step7RunContext([string]$RunId='', [string]$RunStartedUtc='', [string]$SourceRunId='') {
    if (-not $RunId -and -not $RunStartedUtc) {
        $RunId = [Guid]::NewGuid().ToString('N')
        $RunStartedUtc = [DateTimeOffset]::UtcNow.ToString('o')
    }
    $parsed = [Guid]::Empty; $begin = [DateTimeOffset]::MinValue
    if (-not [Guid]::TryParse($RunId,[ref]$parsed) -or $parsed -eq [Guid]::Empty -or $parsed.ToString('N') -cne $RunId) { throw 'FATAL_INVALID_RUN_ID' }
    if (-not [DateTimeOffset]::TryParse($RunStartedUtc,[ref]$begin) -or $begin.Offset -ne [TimeSpan]::Zero) { throw 'FATAL_INVALID_RUN_START_UTC' }
    if ($SourceRunId) {
        $source = [Guid]::Empty
        if (-not [Guid]::TryParse($SourceRunId,[ref]$source) -or $source -eq [Guid]::Empty -or $source.ToString('N') -cne $SourceRunId) { throw 'FATAL_INVALID_SOURCE_RUN_ID' }
        if ($RunId -eq $SourceRunId) { throw 'FATAL_RECOVERY_NEEDS_NEW_ATTEMPT_ID' }
    }
    return [PSCustomObject]@{RunId=$RunId;RunStartedUtc=$begin.ToString('o');SourceRunId=$SourceRunId}
}

function Write-Step7RunJsonAtomic($Object,[string]$Path) {
    $tmp = $Path + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    $backup = $Path + '.' + [Guid]::NewGuid().ToString('N') + '.bak'
    try {
        [IO.File]::WriteAllText($tmp,($Object | ConvertTo-Json -Depth 10),[Text.UTF8Encoding]::new($true))
        # Windows PowerShell 5.1/.NET Framework rejects $null as backupFileName.
        # A sibling backup keeps File.Replace atomic and on the same volume.
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($tmp,$Path,$backup,$true) }
        else { [IO.File]::Move($tmp,$Path) }
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
        if ([IO.File]::Exists($backup)) { [IO.File]::Delete($backup) }
    }
}

function Start-Step7RunArtifacts([string]$OutDir,$Context,[string]$ProjectPath,[string]$Phase) {
    $root = Join-Path (Join-Path $OutDir 'run_artifacts') $Context.RunId
    if (Test-Path -LiteralPath $root) { throw 'FATAL_RUN_ID_ALREADY_USED' }
    New-Item -ItemType Directory -Path $root -Force | Out-Null
    Write-Step7RunJsonAtomic ([PSCustomObject]@{
        RunId=$Context.RunId;RunStartedUtc=$Context.RunStartedUtc;SourceRunId=$Context.SourceRunId;
        ProjectPath=$ProjectPath;Phase=$Phase;Completed=$false
    }) (Join-Path $root 'STARTED.json')
}

function Write-Step7RunCompletion($Marker,[string]$OutDir,$Context,[string]$ProjectPath) {
    $fields = @{
        SchemaVersion=4;RunId=$Context.RunId;RunStartedUtc=$Context.RunStartedUtc;SourceRunId=$Context.SourceRunId;
        ProjectPath=$ProjectPath;Completed=$true;CompletedAt=[DateTimeOffset]::UtcNow.ToString('o')
    }
    $hashes = @{}
    if ([int]$Marker.ExitCode -in @(0,22)) {
        foreach ($name in @('BLOCK_METADATA.csv','BLOCK_EXPORT_STATUS.csv','STEP7_PROGRAM_INSTANCES.csv')) {
            $hashes[$name] = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $OutDir $name)).Hash.ToLowerInvariant()
        }
    }
    $fields['InputHashes'] = $hashes
    $fields['RecoveryQueueSha256'] = ''
    if (('' + $Marker.RecoveryPhase) -like 'PHASE1*' -and [int]$Marker.RecoveryQueueCount -gt 0) {
        $fields['RecoveryQueueSha256'] = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $OutDir 'STEP7_RECOVERY_QUEUE.json')).Hash.ToLowerInvariant()
    }
    foreach ($key in $fields.Keys) { $Marker | Add-Member -Force -NotePropertyName $key -NotePropertyValue $fields[$key] }
    $archive = Join-Path (Join-Path (Join-Path $OutDir 'run_artifacts') $Context.RunId) 'STEP7_EXPORT_COMPLETE.json'
    Write-Step7RunJsonAtomic $Marker $archive
    Write-Step7RunJsonAtomic $Marker (Join-Path $OutDir 'STEP7_EXPORT_COMPLETE.json')
}

function Read-Step7CompletionHint([string]$OutDir,[string]$RunId,[string]$RunStartedUtc,[string]$Phase) {
    # Polling hint only. The supervisor must call the complete Python gate before trusting a result/queue.
    if (-not $RunId -or -not $RunStartedUtc) { return $null }
    try {
        $marker = Get-Content -LiteralPath (Join-Path $OutDir 'STEP7_EXPORT_COMPLETE.json') -Raw -ErrorAction Stop | ConvertFrom-Json
        if ($marker.Completed -isnot [bool] -or -not $marker.Completed -or $marker.RunId -cne $RunId) { return $null }
        if ([DateTimeOffset]::Parse($marker.RunStartedUtc) -ne [DateTimeOffset]::Parse($RunStartedUtc)) { return $null }
        $completed = [DateTimeOffset]::Parse($marker.CompletedAt)
        if ($completed -lt [DateTimeOffset]::Parse($RunStartedUtc) -or $completed -gt [DateTimeOffset]::UtcNow.AddSeconds(5)) { return $null }
        if ($Phase -eq 'PHASE1' -and $marker.RecoveryPhase -notin @('PHASE1_COMPLETE_RECOVERY_PENDING','FINAL_NO_RECOVERY','PHASE1_FAILED')) { return $null }
        if ($Phase -eq 'PHASE2' -and $marker.RecoveryPhase -ne 'PHASE2_COMPLETE') { return $null }
        return $marker
    } catch { return $null }
}

function Get-Step7SafetyPython {
    if ($env:FACTORY_PRIVATE_PYTHON) {
        if (-not [IO.File]::Exists($env:FACTORY_PRIVATE_PYTHON)) { throw 'FATAL_RUN_SAFETY: packaged Python missing.' }
        return [PSCustomObject]@{Exe=$env:FACTORY_PRIVATE_PYTHON;Prefix=@()}
    }
    $python = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($null -ne $python) { return [PSCustomObject]@{Exe=$python.Source;Prefix=@('-3')} }
    foreach ($name in @('python.exe','python')) {
        $python = Get-Command $name -ErrorAction SilentlyContinue
        if ($null -ne $python) { return [PSCustomObject]@{Exe=$python.Source;Prefix=@()} }
    }
    throw 'FATAL_RUN_SAFETY: Python 3.9+ is required; no STEP7 child may start without the gate.'
}

function Invoke-Step7SafetyJson([string]$ScriptPath,[string[]]$Arguments) {
    $python = Get-Step7SafetyPython
    $prefix = @($python.Prefix)
    # The Python side emits ASCII-escaped JSON to avoid native-pipe encoding loss on PowerShell 5.1.
    $output = @(& $python.Exe @prefix $ScriptPath @Arguments)
    $code = $LASTEXITCODE
    if ($code -notin @(0,20)) { throw ('FATAL_RUN_SAFETY: gate process failed, ExitCode=' + $code) }
    try {
        # PS 5.1 ConvertFrom-Json rejects empty property names, which are legal
        # JSON and occur in the counts for programs without an assigned CPU.
        Add-Type -AssemblyName System.Web.Extensions
        $parser = New-Object System.Web.Script.Serialization.JavaScriptSerializer
        $parser.MaxJsonLength = 16777216
        $result = $parser.DeserializeObject(($output -join [Environment]::NewLine))
    }
    catch { throw ('FATAL_RUN_SAFETY: gate did not return valid JSON: ' + $_.Exception.Message) }
    if ($null -eq $result -or $result.allowed -isnot [bool]) { throw 'FATAL_RUN_SAFETY: gate result has no boolean allowed field.' }
    if (($code -eq 0) -ne $result.allowed) { throw 'FATAL_RUN_SAFETY: contradictory gate result.' }
    return $result
}

function Get-Step7AutomaticPidWrites($Ast) {
    return @($Ast.FindAll({
        param($node)
        if ($node -is [System.Management.Automation.Language.ParameterAst]) {
            return ($node.Name.VariablePath.UserPath -match '(^|:)PID$')
        }
        $target = $null
        if ($node -is [System.Management.Automation.Language.AssignmentStatementAst]) { $target = $node.Left }
        if ($node -is [System.Management.Automation.Language.UnaryExpressionAst] -and (''+$node.TokenKind) -match 'PlusPlus|MinusMinus') { $target = $node.Child }
        if ($null -ne $target) {
            return (@($target.FindAll({param($v) $v -is [System.Management.Automation.Language.VariableExpressionAst] -and $v.VariablePath.UserPath -match '(^|:)PID$'},$true)).Count -gt 0)
        }
        return $false
    },$true))
}
