param([Parameter(Mandatory=$true)][string]$OverlayPath,[Parameter(Mandatory=$true)][string]$OutDir)
$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'TestDesktopClassic.ps1') -OverlayPath $OverlayPath -OutDir $OutDir
. (Join-Path (Split-Path $OverlayPath -Parent) 'Step7ComCommon.ps1')
. (Join-Path (Split-Path $OverlayPath -Parent) 'Step7RunSafety.ps1')
$source=[IO.File]::ReadAllText($OverlayPath)
if (-not $source.Contains('Get-Step7HierarchyInventory -Project $project -IdentityVersion 4') -or -not $source.Contains('Get-Step7ProgramIdentity -Program $program -ProgramIndex $pi -ProgramName $progName -IdentityVersion 4')) {throw 'CLASSIC_V4_CALLS_REQUIRED'}
$script:IdentityFixtureProgram=[PSCustomObject]@{Name='Program';LogPath='Project\Program';Module=$null;Parent=[PSCustomObject]@{Name='Project'}}
$collection=[PSCustomObject]@{Count=1}
$collection|Add-Member -MemberType ScriptMethod -Name Item -Value {param($index) if($index -ne 1){throw 'INDEX'};return $script:IdentityFixtureProgram}
$project=[PSCustomObject]@{Programs=$collection}
$beforeDirectory=[Environment]::CurrentDirectory
try {
    [Environment]::CurrentDirectory=$env:SystemRoot
    $inventory=@(Get-Step7HierarchyInventory -Project $project -IdentityVersion 4)
    [Environment]::CurrentDirectory=$OutDir
    $recheck=Get-Step7ProgramIdentity -Program $script:IdentityFixtureProgram -ProgramIndex 1 -ProgramName 'Program' -IdentityVersion 4
    if($inventory.Count -ne 1 -or $inventory[0].ProgramInstanceId -ne $recheck.ProgramInstanceId) {throw 'CLASSIC_V4_CWD_IDENTITY_CHANGED'}
    if($recheck.ProgramIdentityKey -ne 'path:project\program' -or $recheck.ProgramInstanceId -notlike 'p4_*') {throw 'CLASSIC_V4_LOGICAL_PATH_REQUIRED'}
    if($recheck.ControllerId -or $recheck.IdentityStatus -ne 'CONTROLLER_UNRESOLVED') {throw 'CLASSIC_V4_INVENTED_CONTROLLER'}
} finally {[Environment]::CurrentDirectory=$beforeDirectory}
Write-Step7RunJsonAtomic ([PSCustomObject]@{Completed=$true;NativeCalls=0;Assertions=16;Runtime='WindowsPowerShell5.1';ProgramIdentityVersion=4;CurrentDirectoryIndependent=$true}) (Join-Path $OutDir 'DESKTOP_CLASSIC_SELF_TEST.json')
