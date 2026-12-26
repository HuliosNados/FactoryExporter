#requires -Version 5.1
param(
    [Parameter(Mandatory=$true)][string]$OutJson
)
$ErrorActionPreference='Stop'

function Release-Com($obj) {
    if ($null -ne $obj -and [Runtime.InteropServices.Marshal]::IsComObject($obj)) {
        try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($obj) } catch {}
    }
}
function Get-SystemLocaleName {
    try {
        $locale=Get-WinSystemLocale -ErrorAction Stop
        if ($locale -and -not [string]::IsNullOrWhiteSpace($locale.Name)) { return [string]$locale.Name }
    } catch {}
    return 'UNKNOWN'
}
function Write-JsonAtomic($Object,[string]$Path) {
    $full=[IO.Path]::GetFullPath($Path)
    $parent=Split-Path -Parent $full
    if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $tmp=$full+'.'+[Guid]::NewGuid().ToString('N')+'.tmp'
    try {
        [IO.File]::WriteAllText($tmp,($Object|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($true))
        if ([IO.File]::Exists($full)) { throw 'BULK_CATALOG_REFUSES_OVERWRITE' }
        [IO.File]::Move($tmp,$full)
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
    }
}

if ([Environment]::Is64BitProcess) { throw 'FATAL_BULK_CATALOG_USE_32BIT_POWERSHELL' }
if (Test-Path -LiteralPath $OutJson) { throw 'BULK_CATALOG_REFUSES_OVERWRITE' }

$result=[ordered]@{
    SchemaVersion=1
    Mode='STEP7_BULK_PROJECT_CATALOG'
    GeneratedAt=[DateTime]::UtcNow.ToString('o')
    Process64Bit=[Environment]::Is64BitProcess
    SystemLocale=(Get-SystemLocaleName)
    ComAccess='UNKNOWN'
    InventoryComplete=$false
    Inventory=@()
    Errors=@()
    Error=''
    GenerateSourceCalls=0
    FullStep7Exports=0
}
$sim=$null;$projects=$null
try {
    $sim=New-Object -ComObject 'Simatic.Simatic.1'
    $sim.UnattendedServerMode=$true
    $projects=$sim.Projects
    $count=[int]$projects.Count
    if ($count -lt 0 -or $count -gt 5000) { throw ('BULK_CATALOG_COUNT_OUT_OF_RANGE: '+$count) }
    $result.ComAccess='OK'
    $complete=$true
    for($i=1;$i -le $count;$i++) {
        $project=$null
        try {
            $project=$projects.Item($i)
            $name=''+$project.Name
            $logPath=''+$project.LogPath
            if ([string]::IsNullOrWhiteSpace($name) -or [string]::IsNullOrWhiteSpace($logPath)) {
                throw 'Name/LogPath empty'
            }
            $result.Inventory += [PSCustomObject]@{Index=$i;Name=$name;LogPath=$logPath}
        } catch {
            $complete=$false
            if ($result.Errors.Count -lt 200) {$result.Errors += ('Projects.Item('+$i+'): '+$_.Exception.Message)}
        } finally { Release-Com $project }
    }
    $result.InventoryComplete=$complete
} catch {
    $result.ComAccess='FAIL'
    $result.Error=$_.Exception.Message
} finally {
    Release-Com $projects
    Release-Com $sim
}
Write-JsonAtomic ([PSCustomObject]$result) $OutJson
