param([string]$ExporterHome='')
$ErrorActionPreference='Stop'
if (-not $ExporterHome) { $ExporterHome = Split-Path -Parent $PSScriptRoot }
. (Join-Path $ExporterHome 'scripts\Step7ComCommon.ps1')
. (Join-Path $ExporterHome 'scripts\Step7Resume.ps1')
$script:IdentityTestCount=0
function Assert-Identity([bool]$Condition,[string]$Message) {
    if (-not $Condition) { throw ('IDENTITY SELF-TEST FAILED: ' + $Message) }
    $script:IdentityTestCount++
}
function New-MockProgram([string]$Cpu,[string]$Path,[string]$Guid='') {
    $module = $null
    if ($Cpu) { $module = [PSCustomObject]@{Name='CPU';LogPath=('Project\Station\'+$Cpu);OrderNumber='TEST_ONLY'} }
    return [PSCustomObject]@{Name='S7 Program';LogPath=$Path;Guid=$Guid;Module=$module;Parent=[PSCustomObject]@{Name='Project'}}
}
function New-MockProject($Values) {
    $collection=[PSCustomObject]@{Values=@($Values);Count=@($Values).Count}
    $collection | Add-Member -MemberType ScriptMethod -Name Item -Value {param($Index) return $this.Values[[int]$Index-1]}
    return [PSCustomObject]@{Name='Project';Programs=$collection}
}
$a=New-MockProgram 'CPU_A' 'Project\Station\CPU_A\S7 Program'
$b=New-MockProgram 'CPU_B' 'Project\Station\CPU_B\S7 Program'
$project=New-MockProject @($a,$b)
$items=@(Get-Step7HierarchyInventory $project)
Assert-Identity ($items.Count -eq 2) 'Two programs retained'
Assert-Identity ($items[0].ControllerId -ne $items[1].ControllerId) 'Two programmable modules in one station'
Assert-Identity ($items[0].ProgramInstanceId -ne $items[1].ProgramInstanceId) 'Identical display names are distinct'
Assert-Identity ($items[0].StationIdentityKey -eq $items[1].StationIdentityKey) 'Shared station is preserved'
$reversed=@(Get-Step7HierarchyInventory (New-MockProject @($b,$a)))
Assert-Identity ($items[0].ProgramInstanceId -eq $reversed[1].ProgramInstanceId) 'Reorder does not change program identity'
Assert-Identity ($items[0].ControllerId -eq $reversed[1].ControllerId) 'Reorder does not change controller identity'
$g1=New-MockProgram 'CPU_A' 'Project\Station\CPU_A\S7 Program' '11111111-1111-1111-1111-111111111111'
$g2=New-MockProgram 'CPU_A' 'Project\Station\CPU_A\S7 Program' '22222222-2222-2222-2222-222222222222'
$dups=@(Get-Step7HierarchyInventory (New-MockProject @($g1,$g2)))
Assert-Identity ($dups[0].ControllerId -eq $dups[1].ControllerId -and $dups[0].ProgramInstanceId -ne $dups[1].ProgramInstanceId) 'Same CPU/name uses distinct persistent GUIDs'
$unassigned=Get-Step7ProgramIdentity (New-MockProgram '' 'Project\S7 Program')
Assert-Identity ([string]::IsNullOrWhiteSpace($unassigned.ControllerId)) 'Unassigned program does not become a CPU'
$failed=$false
try {$null=Get-Step7HierarchyInventory (New-MockProject @($a,$a))}catch{$failed=$_.Exception.Message -match 'FATAL_IDENTITY_COLLISION'}
Assert-Identity $failed 'Duplicate indistinguishable hierarchy fails before export'
$failed=$false
try {$null=Get-Step7HierarchyInventory (New-MockProject @((New-MockProgram '' '')))}catch{$failed=$_.Exception.Message -match 'FATAL_IDENTITY_COLLISION'}
Assert-Identity $failed 'No ordinal identity fallback'
$resolved=Resolve-Step7ProgramCommon -project $project -ProgramName 'S7 Program' -ProgramIndex 2 -ExpectedProgramInstanceId $items[0].ProgramInstanceId -ControllerId $items[0].ControllerId
Assert-Identity ($resolved.LogPath -eq $a.LogPath) 'Wrong index hint cannot redirect recovery'
$resolved=Resolve-Step7ProgramCommon -project (New-MockProject @($b,$a)) -ProgramName 'S7 Program' -ProgramIndex 1 -ExpectedProgramInstanceId $items[0].ProgramInstanceId -ControllerId $items[0].ControllerId
Assert-Identity ($resolved.LogPath -eq $a.LogPath) 'Identity survives both collection reorder and stale index hint'
$resolved=Resolve-Step7ProgramCommon -project $project -ProgramName 'S7 Program' -ProgramIndex 1
Assert-Identity ($null -eq $resolved) 'Duplicate name plus index remains unresolved'
$resolved=Resolve-Step7ProgramCommon -project (New-MockProject @($a)) -ProgramName 'S7 Program' -ProgramLogPath 'Project\missing'
Assert-Identity ($null -eq $resolved) 'Stale exact path cannot fall back to a matching name'
foreach ($status in @('DONE_STEP7','DONE_STEP7_CLASSIFIED')) {
    $prior=[PSCustomObject]@{LastStatus=$status;Fingerprint='same';AlgorithmRevision='STEP7_FAST_R13_STABLE_CLASSIFIED'}
    $started=0
    if (-not (Test-Step7UnchangedDone $prior 'same')) { $started++;throw 'A Siemens helper would have been requested for unchanged DONE' }
    Assert-Identity ($started -eq 0) ('Offline unchanged guard: '+$status)
    Assert-Identity (-not (Test-Step7UnchangedDone $prior 'changed')) 'Changed source stays eligible'
    Assert-Identity (-not (Test-Step7UnchangedDone $prior 'same' $true)) 'Explicit Force stays eligible'
}
$blockCollection = (New-MockProject @([PSCustomObject]@{Name='DB100'},[PSCustomObject]@{Name='FC1'})).Programs
$blockInventory = Get-Step7NumericBlockInventory ([PSCustomObject]@{Next=$blockCollection})
Assert-Identity ($blockInventory.Complete -and $blockInventory.Map.Count -eq 2) 'Complete numeric block inventory'
$blockCollection | Add-Member -Force -MemberType ScriptMethod -Name Item -Value {param($Index) if ($Index -eq 2) { throw 'mock unreadable block' };return $this.Values[[int]$Index-1]}
$blockInventory = Get-Step7NumericBlockInventory ([PSCustomObject]@{Next=$blockCollection})
Assert-Identity (-not $blockInventory.Complete -and $blockInventory.Map.Count -eq 1) 'Unreadable block forbids complete inventory claim'
$failed=$false
try { & (Join-Path $ExporterHome 'scripts\ExportStep7Fast.ps1') -ProjectPath 'C:\never-open.s7p' -ProjectName 'NeverOpen' -OutDir 'C:\never-write' -Targeted }
catch {$failed=$_.Exception.Message -match 'FATAL_TARGETED_PHASE1'}
Assert-Identity $failed 'Targeted mode rejects Phase1 before any filesystem or COM work'
[PSCustomObject]@{Suite='ControllerIdentityAndResume';Passed=$script:IdentityTestCount;SiemensSessions=0;Runtime='PowerShell';LiveSiemensValidation=$false}
