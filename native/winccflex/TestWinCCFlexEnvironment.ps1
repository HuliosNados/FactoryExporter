# Explicit probe, or read-only recovery inspection of a single job.
param([string]$Instance,[string]$Root,[string]$Review,[string]$Work)
. (Join-Path $PSScriptRoot 'ExportWinCCFlexProject.ps1')
$result=@{ok=$false;cleanup_proven=$false}
$db=$null
try {
    $db=Open-LocalSql $Instance
    $info=Read-SqlRows $db "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)) AS ver, CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major, IS_SRVROLEMEMBER('sysadmin') AS sa, IS_SRVROLEMEMBER('dbcreator') AS creator, HAS_PERMS_BY_NAME(NULL,NULL,'VIEW ANY DATABASE') AS canSee"
    if ($info.canSee -ne 1 -or ($info.sa -ne 1 -and $info.creator -ne 1)) { throw 'WINCCFLEX_SQL_ROLES' }
    $result.version=$info.ver
    $result.major=[int]$info.major
    $result.sysadmin=$info.sa
    $result.dbcreator=$info.creator
    if ($result.major -lt 9) { throw 'WINCCFLEX_SQL_VERSION' }
    $pattern='FE[_]WCF[_]%'
    $extra=''
    if ($Review) {
        $pattern='FE[_]WCF[_]'+([guid]$Review).ToString('N')+'%'
        $prefix=($Work+'\').Replace("'","''")
        $extra=" OR LEFT(f.physical_name,LEN(N'$prefix'))=N'$prefix'"
    }
    $sql="SELECT d.name FROM sys.databases d FULL JOIN sys.master_files f ON d.database_id=f.database_id WHERE d.name LIKE '$pattern'$extra"
    if (@(Read-SqlRows $db $sql).Count) { throw 'WINCCFLEX_DETACH_UNPROVEN' }
    if (!$Review) {
        $name='FE_WCF_'+[guid]::NewGuid().ToString('N')
        $dir=Join-Path $Root 'copy'
        try { New-DetachedPair $db $name $dir $Instance }
        finally { Disconnect-Copy $db $name $dir "$dir\copy.hmi" "$dir\copy_log.ldf" }
        if (@(Read-SqlRows $db $sql).Count) { throw 'WINCCFLEX_DETACH_UNPROVEN' }
    }
    $result.cleanup_proven=$true
    $result.ok=$true
} catch { $result.error=$_.Exception.Message }
finally {
    if ($db) { $db.Dispose() }
    Write-Document (Join-Path $Root 'result.json') $result
}
if (!$result.ok) { exit 1 }
