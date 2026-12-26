# Pure telemetry helpers. No COM/Siemens calls. Loaded into a per-attempt engine copy.
$script:DesktopPhase = 'CLASSIC_CONNECTING'
$script:DesktopLastWrite = [DateTimeOffset]::MinValue
$script:DesktopProcessed = 0
$script:DesktopExported = 0
$script:DesktopProtected = 0
$script:DesktopMissing = 0
function Update-ClassicLog([string]$Text) {
    if ($Text -match '^\[([1-7])(?:b)?/7\]') {
        $script:DesktopPhase = @{'1'='CLASSIC_CONNECTING';'2'='CLASSIC_RESOLVING';'3'='CLASSIC_EXPORTING';'4'='CLASSIC_VERIFYING';'5'='CLASSIC_SUMMARY';'6'='CLASSIC_INDEXING';'7'='CLASSIC_SUMMARY'}[$matches[1]]
    }
    Publish-ClassicProgress -Force
}
function Publish-ClassicProgress {
    param([switch]$Force)
    if ($null -eq $script:RunContext -or [string]::IsNullOrWhiteSpace($OutDir)) { return }
    $programTotal=$null; $programDone=0
    if ($null -ne $script:programs) {
        $programTotal=[int]$script:programs.Count
        if ($null -ne $script:pi) {$programDone=[Math]::Max(0,[Math]::Min($programTotal,[int]$script:pi-1))}
        if ($script:DesktopPhase -in @('CLASSIC_VERIFYING','CLASSIC_SUMMARY','CLASSIC_INDEXING')) {$programDone=$programTotal}
    }
    if ($null -ne $script:status) {
        for ($n=$script:DesktopProcessed; $n -lt $script:status.Count; $n++) {
            $item=$script:status[$n]
            if ((''+$item.Status) -like 'OK_*') {$script:DesktopExported++}
            elseif ($item.Status -eq 'PROTECTED') {$script:DesktopProtected++}
            else {$script:DesktopMissing++}
        }
        $script:DesktopProcessed=$script:status.Count
    }
    $now=[DateTimeOffset]::UtcNow
    if (-not $Force -and ($now-$script:DesktopLastWrite).TotalMilliseconds -lt 500) {return}
    $script:DesktopLastWrite=$now
    $block=''+$script:bn
    if ($script:DesktopBulkActive) {$block='ALL_BLOCKS (одна операция GenerateSource)'}
    $record=[PSCustomObject]@{
        Schema='factory-classic-progress-v1';RunId=$script:RunContext.RunId;
        Phase=$script:DesktopPhase;ProgramsDone=$programDone;ProgramsTotal=$programTotal;
        BlocksProcessed=$script:DesktopProcessed;BlocksExported=$script:DesktopExported;BlocksProtected=$script:DesktopProtected;BlocksMissing=$script:DesktopMissing;
        Program=(''+$script:progName);Block=$block;UpdatedUtc=$now.ToString('o')
    }
    Write-Step7RunJsonAtomic $record (Join-Path $OutDir 'DESKTOP_PROGRESS.json')
}
