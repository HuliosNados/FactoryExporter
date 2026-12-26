# Windows PowerShell 5.1. SQL sees only files created by the engine in a fresh directory.
param([string]$SpecPath)
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

function Write-Document($Path,$Value) {
    $tmp = "$Path.$PID.tmp"
    [IO.File]::WriteAllText($tmp,(ConvertTo-Json -InputObject $Value -Depth 12 -Compress),[Text.UTF8Encoding]::new($false))
    if ([IO.File]::Exists($Path)) { [IO.File]::Replace($tmp,$Path,"$tmp.old"); [IO.File]::Delete("$tmp.old") }
    else { [IO.File]::Move($tmp,$Path) }
}

function Write-ProgressFile($Phase) {
    Write-Document (Join-Path $workRoot 'worker_progress.json') @{
        phase="WINCCFLEX_$Phase"; processed=$index; total=$spec.panels.Count; current_object=$currentPanel.slug
    }
}

function Open-LocalSql($Instance) {
    if (![Environment]::Is64BitProcess -or $Instance -notmatch '^[A-Za-z_][\w$]{0,15}$') { throw 'WINCCFLEX_LOCAL_INSTANCE_REQUIRED' }
    $server = 'lpc:.'
    if ($Instance -ne 'MSSQLSERVER') { $server += '\' + $Instance }
    $db = [System.Data.SqlClient.SqlConnection]::new("Server=$server;Database=master;Integrated Security=SSPI;Pooling=false;Connect Timeout=8")
    $db.Open()
    return $db
}

function Invoke-Ddl($Db,$Sql) {
    $cmd = $Db.CreateCommand()
    try {
        $cmd.CommandTimeout=90
        $cmd.CommandText=$Sql
        [void]$cmd.ExecuteNonQuery()
    } catch [System.Data.SqlClient.SqlException] {
        $codes=@($_.Exception.Errors | ForEach-Object { "WINCCFLEX_SQL_"+$_.Number })
        throw (($codes -join ' ')+' '+$_.Exception.Message)
    } finally { $cmd.Dispose() }
}

function Read-SqlRows($Db,$Sql) {
    $cmd=$Db.CreateCommand()
    $reader=$null
    try {
        $cmd.CommandText=$Sql
        $reader=$cmd.ExecuteReader()
        while ($reader.Read()) {
            $row=@{}
            for ($col=0; $col -lt $reader.FieldCount; $col++) {
                $row[$reader.GetName($col)]=$reader.GetValue($col)
            }
            $row
        }
    } finally {
        if ($reader) { $reader.Dispose() }
        $cmd.Dispose()
    }
}

function Grant-CopyAccess($Dir,$Instance) {
    if (Test-Path -LiteralPath $Dir) { throw 'WINCCFLEX_COPY_EXISTS' }
    [void][IO.Directory]::CreateDirectory($Dir)
    $service='MSSQLSERVER'
    if ($Instance -ne 'MSSQLSERVER') { $service='MSSQL$'+$Instance }
    $acl=Get-Acl -LiteralPath $Dir
    $rule=[Security.AccessControl.FileSystemAccessRule]::new("NT SERVICE\$service",'Modify','ContainerInherit,ObjectInherit','None','Allow')
    $acl.AddAccessRule($rule)
    Set-Acl -LiteralPath $Dir -AclObject $acl
}

function Get-DbFiles($Db,$Name,$Dir) {
    $prefix = ($Dir+'\').Replace("'","''")
    $sql = "SELECT d.name,f.physical_name FROM sys.databases d FULL JOIN sys.master_files f ON d.database_id=f.database_id WHERE d.name=N'$Name' OR LEFT(f.physical_name,LEN(N'$prefix'))=N'$prefix'"
    foreach ($row in (Read-SqlRows $Db $sql)) {
        if ($row.name -ne $Name) { throw 'WINCCFLEX_FOREIGN_DATABASE' }
        [string]$row.physical_name
    }
}

function Disconnect-Copy($Db,$Name,$Dir,$Mdf,$Ldf) {
    $Db.ChangeDatabase('master')
    $paths=@(Get-DbFiles $Db $Name $Dir)
    if ($paths.Count) {
        # An occupied name cannot authorize ALTER against someone else's database.
        if ($paths.Count -ne 2 -or $paths -notcontains $Mdf -or $paths -notcontains $Ldf) {
            throw 'WINCCFLEX_SQL_PATH_MISMATCH'
        }
        Invoke-Ddl $Db "ALTER DATABASE [$Name] SET SINGLE_USER WITH ROLLBACK IMMEDIATE"
        Invoke-Ddl $Db "EXEC master.dbo.sp_detach_db N'$Name'"
    }
    if (@(Get-DbFiles $Db $Name $Dir).Count) { throw 'WINCCFLEX_DETACH_UNPROVEN' }
}

function Copy-IntoDetachedFile($Source,$Target,$Expected) {
    if (([IO.File]::GetAttributes($Target) -band [IO.FileAttributes]::ReparsePoint) -or
        ([IO.File]::GetAttributes($Source) -band [IO.FileAttributes]::ReparsePoint)) { throw 'REPARSE_PATH' }
    $inputFile=[IO.File]::Open($Source,'Open','Read','ReadWrite,Delete')
    try {
        $outputFile=[IO.File]::Open($Target,[IO.FileMode]::Truncate,'Write','None')
        try { $inputFile.CopyTo($outputFile) } finally { $outputFile.Dispose() }
    } finally { $inputFile.Dispose() }
    if ((Get-FileHash -LiteralPath $Target -Algorithm SHA256).Hash -ne $Expected) { throw 'WINCCFLEX_COPY_CHANGED' }
}

function New-DetachedPair($Db,$Name,$Dir,$Instance) {
    if ($Name -cnotmatch '^FE_WCF_[a-f0-9_]+$' -or @(Get-DbFiles $Db $Name $Dir).Count) { throw 'WINCCFLEX_SQL_BUSY' }
    Grant-CopyAccess $Dir $Instance
    $prefix=$Dir.Replace("'","''")
    Invoke-Ddl $Db "CREATE DATABASE [$Name] ON (NAME=N'testdata',FILENAME=N'$prefix\copy.hmi') LOG ON (NAME=N'testlog',FILENAME=N'$prefix\copy_log.ldf')"
    Invoke-Ddl $Db "ALTER DATABASE [$Name] SET READ_ONLY WITH ROLLBACK IMMEDIATE"
    Disconnect-Copy $Db $Name $Dir "$Dir\copy.hmi" "$Dir\copy_log.ldf"
}

function Assert-MissingLog($Files) {
    if ($Files.Count -ne 2) { throw 'WINCCFLEX_UNEXPECTED_FILE_SET' }
    $log=@($Files | Where-Object { $_.FileId -eq 2 })
    if ($log.Count -ne 1) { throw 'WINCCFLEX_LOG_UNRESOLVED' }
    $path=([string]$log[0].FilePath).Trim()
    if (!$path) { $path=([string]$log[0].FileName).Trim() }
    if ($path -notmatch '^[A-Za-z]:\\[^:]*\.ldf$' -or (Test-Path -LiteralPath $path -ErrorAction Stop)) {
        throw 'WINCCFLEX_LIVE_OR_UNKNOWN_LOG'
    }
}

function Invoke-Panel($Db,$Name,$Dir,$Panel,$State,$Instance) {
    $mdf="$Dir\copy.hmi"
    $ldf="$Dir\copy_log.ldf"
    $expectedLdf=$ldf
    $deleteRebuiltLdf=$false
    $State.cleanup_proven=$false
    if ($Name -cnotmatch '^FE_WCF_[a-f0-9_]+$' -or @(Get-DbFiles $Db $Name $Dir).Count) { throw 'WINCCFLEX_SQL_BUSY' }
    try {
        Write-ProgressFile 'COPY'
        New-DetachedPair $Db $Name $Dir $Instance
        Copy-IntoDetachedFile $Panel.path $mdf $Panel.sha256
        $files="(FILENAME=N'"+$mdf.Replace("'","''")+"')"
        # Refuse extra data files before SQL can try their original recorded paths.
        $check="DBCC CHECKPRIMARYFILE (N'"+$mdf.Replace("'","''")+"', 3)"
        $listed=@(Read-SqlRows $Db $check)
        if ($listed.Count -ne 2 -or $listed.FileId -notcontains 1 -or $listed.FileId -notcontains 2) {
            throw 'WINCCFLEX_UNEXPECTED_FILE_SET'
        }
        $State.attach_mode='ATTACH'
        if ($Panel.log_path) {
            Copy-IntoDetachedFile $Panel.log_path $ldf $Panel.log_sha256
            $files+=",(FILENAME=N'"+$ldf.Replace("'","''")+"')"
        } else {
            Assert-MissingLog $listed
            [IO.File]::Delete($ldf)
            $State.attach_mode='ATTACH_REBUILD_LOG'
        }
        Write-ProgressFile 'SQL_ATTACH'
        Invoke-Ddl $Db "CREATE DATABASE [$Name] ON $files FOR $($State.attach_mode)"
        if ($State.attach_mode -eq 'ATTACH_REBUILD_LOG') {
            # SQL Server may create the rebuilt log under a different filename or in the instance DATA folder.
            # Resolve its actual path before Read-Panel and Disconnect-Copy so detach and cleanup never orphan the DB.
            $attached=@(Get-DbFiles $Db $Name $Dir)
            $other=@($attached | Where-Object { $_ -ne $mdf })
            if ($attached.Count -ne 2 -or $attached -notcontains $mdf -or $other.Count -ne 1 -or $other[0] -notmatch '^[A-Za-z]:\\[^:]*\.ldf$') {
                throw 'WINCCFLEX_SQL_PATH_MISMATCH'
            }
            $expectedLdf=$other[0]
            $State.rebuilt_log_path=$expectedLdf
            $srcPrefix=(Split-Path -Parent $Panel.path).TrimEnd('\')+'\'
            if ($expectedLdf.StartsWith($srcPrefix,[StringComparison]::OrdinalIgnoreCase)) {
                # Allow finally to detach safely without deleting anything inside the source directory.
                throw 'WINCCFLEX_LIVE_OR_UNKNOWN_LOG'
            }
            $deleteRebuiltLdf=$true
        }
        # Disable auto-statistics alongside READ_ONLY: SQL Server 2014 can otherwise create
        # temporary *_readonly_database_statistics in tempdb and fail multi-join queries (Q18)
        # with Error 9105 ("The provided statistics stream is corrupt.").
        Invoke-Ddl $Db "ALTER DATABASE [$Name] SET AUTO_CREATE_STATISTICS OFF, AUTO_UPDATE_STATISTICS OFF, READ_ONLY WITH ROLLBACK IMMEDIATE"
        $Db.ChangeDatabase($Name)
        Write-ProgressFile 'EXTRACT'
        Read-Panel $Db $Dir $State $expectedLdf
    } finally {
        try { Write-ProgressFile 'SQL_DETACH' } catch {}
        Disconnect-Copy $Db $Name $Dir $mdf $expectedLdf
        if ($deleteRebuiltLdf -and $expectedLdf -and [IO.File]::Exists($expectedLdf)) {
            if (([IO.File]::GetAttributes($expectedLdf) -band [IO.FileAttributes]::ReparsePoint)) { throw 'REPARSE_PATH' }
            [IO.File]::Delete($expectedLdf)
        }
        if ($State.attach_mode -eq 'ATTACH_REBUILD_LOG' -and $expectedLdf -ne $ldf -and [IO.File]::Exists($ldf)) {
            if (-not (([IO.File]::GetAttributes($ldf) -band [IO.FileAttributes]::ReparsePoint))) { [IO.File]::Delete($ldf) }
        }
        $State.cleanup_proven=$true
    }
}

function Get-PanelQueries($Schema) {
    $live=@'
;WITH live AS (
 SELECT * FROM dbo.HmiBasicTable
 WHERE SessionId=-1 AND Deleted=0 AND Destroyed=0 AND Prototype=0
)
'@
    $queries=@{}
    $queries['Q01']=@'
SELECT b.ObjName,d.Id,d.DeviceType,d.ScreenSizeWidth,d.ScreenSizeHeight,
 d.StartScreenId,d.CompilerBuildNumber,d.UserVersion,d.OnlineLanguageId{CODEPAGE}
FROM dbo.HmiDeviceTable d JOIN live b ON d.Id=b.ObjId AND d.FkColSessionId=b.SessionId;
'@
    $queries['Q02']=@'
SELECT b.ObjName,p.Id,p.ProjectType,p.ProjectTarget,p.ProjectMetaVersion
FROM dbo.HmiProjectTable p JOIN live b ON p.Id=b.ObjId AND p.FkColSessionId=b.SessionId;
'@
    $queries['Q03']=@'
SELECT Id,ValueName,[Value] FROM dbo.HmiSystemTable
WHERE ValueName LIKE '%Version%' ORDER BY ValueName;
'@
    $queries['Q04']=@'
SELECT l.LanguageNumber,b.ObjName AS culture,l.Id
FROM dbo.HmiProjectLanguageTable l JOIN live b ON l.Id=b.ObjId AND l.FkColSessionId=b.SessionId
WHERE l.LanguageNumber>=0 ORDER BY l.LanguageNumber;
'@
    $queries['Q05']=@'
SELECT l.ReferenceLanguageName,l.EditingLanguageName
FROM dbo.HmiProjectLanguageSettingsTable l JOIN live b ON l.Id=b.ObjId AND l.FkColSessionId=b.SessionId;
'@
    $queries['Q06']=@'
SELECT b.ParentId,b.ObjName,t.Id,t.TextType,t.IsFormattedText,
 {TEXTS},
 t.TextHashtable,t.MiscellaneousHashtable
FROM dbo.HmiTextTable t JOIN live b ON b.ObjId=t.Id AND t.FkColSessionId=b.SessionId;
'@
    $queries['Q07']=@'
SELECT c.Id,b.ObjName,c.Active,c.Visible,c.IsProxy,c.OnlyRouting,
 c.Driver,x.Driver AS refDriver,c.DeviceIfId,i.InterfaceId,i.InterfaceTypeId,
 i.PhysicId,c.ProtocolId,c.Station,c.Partner,c.Node,c.NetName,c.ReferredConnectionId,
 s.Id AS s7id,s.RemRack,s.RemSlot,s.RemBusAddressType,
 s.RemBusAddressHigh,s.RemBusAddressLow,p.FullS7Name,p.Rack,p.Slot,
 n.BusAddressHigh,n.BusAddressLow,n.Type AS nodeType,sn.Type AS netType,
 sn.FullS7Name AS Subnet,c.PhysicByteBlob,c.ProtocolByteBlob,
 c.PhysicBinaryString,c.ProtocolBinaryString
FROM dbo.HmiConnectionTable c JOIN live b ON b.ObjId=c.Id AND c.FkColSessionId=b.SessionId
LEFT JOIN dbo.HmiConnectionTable x ON x.Id=c.ReferredConnectionId AND x.FkColSessionId=-1
LEFT JOIN dbo.HmiDeviceIfTable i ON i.Id=COALESCE(c.DeviceIfId,x.DeviceIfId) AND i.FkColSessionId=-1
LEFT JOIN dbo.S7HmiConnectionTable s ON s.CorrHmiConnectionId=COALESCE(x.Id,c.Id) AND s.FkColSessionId=-1
LEFT JOIN dbo.S7HmiPartnerTable p ON p.Id=s.RemoteCpuId AND p.FkColSessionId=-1
LEFT JOIN dbo.S7HmiNodeTable n ON n.Id=s.RemoteNodeId AND n.FkColSessionId=-1
LEFT JOIN dbo.S7HmiSubnetTable sn ON sn.Id=n.SubnetId AND sn.FkColSessionId=-1;
'@
    $queries['Q08']=@'
SELECT t.TagId,b.ObjName,b.ParentId,folder.ObjName AS folderName,
 t.Comment,t.DataTypeType,t.DataTypeId,dt.ObjName AS dataType,d.ByteCount,
 t.Length,t.ArrayCount,t.IsArray,t.IsStructure,t.ConnectionId,c.ObjName AS connectionName,
 t.AddressId,a.Address,a.AddressBinaryString,a.MultiplexListBinaryString,a.ByteBlob,
 t.SymbolType,t.SymbolId,t.ConnectableSymbolId,s.NsName,s.FullNsName,s.S7OD,
 s.NsDataType,s.NsAddr,s.Address AS symAddress,s.NsOffset,s.FullOffset,s.IsUpToDate,
 t.AcquisitionTriggerMode,t.AcquisitionCycleId,cy.CycleTime,cy.CycleUnit,
 t.LimitLowMessage,t.LimitLowHighMessage,t.LimitHighLowMessage,t.LimitHighMessage,
 t.StartValue,t.LinearScaling,t.ScalingASLow,t.ScalingASHigh,t.ScalingOSLow,t.ScalingOSHigh,
 t.UseMultiplexing,t.MultiplexIndexId,t.MultiplexArrayId,t.MultiplexTagsId
FROM dbo.HmiTagTable t JOIN live b ON t.TagId=b.ObjId AND t.FkColSessionId=b.SessionId
LEFT JOIN live folder ON folder.ObjId=b.ParentId
LEFT JOIN live dt ON dt.ObjId=t.DataTypeId
LEFT JOIN dbo.HmiDataTypeTable d ON d.Id=t.DataTypeId AND d.FkColSessionId=-1
LEFT JOIN live c ON c.ObjId=t.ConnectionId
LEFT JOIN dbo.HmiAddressTable a ON a.Id=t.AddressId AND a.FkColSessionId=-1
LEFT JOIN dbo.S7HmiSymbolTable s ON s.Id=t.SymbolId AND s.FkColSessionId=-1
LEFT JOIN dbo.HmiCycleTable cy ON cy.CycleId=t.AcquisitionCycleId AND cy.FkColSessionId=-1;
'@
    $queries['Q09']=@'
SELECT t.TagId,k.sideName,k.kind,k.ref,k.msg,v.InternalValue,r.ObjName,r.ObjTypeCode
FROM dbo.HmiTagTable t JOIN live b ON b.ObjId=t.TagId AND t.FkColSessionId=b.SessionId
CROSS APPLY (VALUES
 ('Low',t.LimitLowType,t.LimitLowId,t.LimitLowMessageHandleId),
 ('LowHigh',t.LimitLowHighType,t.LimitLowHighId,t.LimitLowHighMessageHandleId),
 ('HighLow',t.LimitHighLowType,t.LimitHighLowId,t.LimitHighLowMessageHandleId),
 ('High',t.LimitHighType,t.LimitHighId,t.LimitHighMessageHandleId)
) k(sideName,kind,ref,msg)
LEFT JOIN dbo.HmiConstValueTable v ON v.Id=k.ref AND v.FkColSessionId=-1
LEFT JOIN live r ON r.ObjId=k.ref WHERE k.ref IS NOT NULL;
'@
    $queries['Q10']=@'
SELECT b.ParentId AS ownerTag,t.MultiplexIndexId,e.ListIndex,e.HmiTagId,x.ObjName
FROM dbo.HmiMultiplexEntryTable e JOIN live b ON b.ObjId=e.Id AND e.FkColSessionId=b.SessionId
JOIN dbo.HmiTagTable t ON t.TagId=b.ParentId AND t.FkColSessionId=-1
LEFT JOIN live x ON x.ObjId=e.HmiTagId ORDER BY b.ParentId,e.ListIndex;
'@
    $queries['Q11']=@'
SELECT m.Id,m.MessageNumber,m.MessageClassId,c.ObjName,cl.AcknowledgeOnArrive,
 m.MessageGroupId,m.TriggerTagId,m.TriggerBitNumber,
 m.AcknowledgementReadTagId,m.AcknowledgementReadBitNumber,
 m.AcknowledgementWriteTagId,m.AcknowledgementWriteBitNumber,
 m.DefaultTextId,m.InfoTextId,m.Reported
FROM dbo.HmiBitMessageTable m JOIN live b ON b.ObjId=m.Id AND m.FkColSessionId=b.SessionId
LEFT JOIN live c ON c.ObjId=m.MessageClassId
LEFT JOIN dbo.HmiMessageClassTable cl ON cl.Id=m.MessageClassId AND cl.FkColSessionId=-1;
'@
    $queries['Q12']=@'
SELECT m.Id,m.MessageNumber,m.MessageClassId,c.ObjName,cl.AcknowledgeOnArrive,
 m.TriggerTagId,m.LimitType,m.LimitId,v.InternalValue,m.LowerLimit,
 m.HysteresisType,m.HysteresisId,m.HysteresisOnArrive,m.HysteresisOnDepart,
 m.HysteresisInPercent,m.Delay,m.DefaultTextId,m.InfoTextId
FROM dbo.HmiAnalogMessageTable m JOIN live b ON b.ObjId=m.Id AND m.FkColSessionId=b.SessionId
LEFT JOIN live c ON c.ObjId=m.MessageClassId
LEFT JOIN dbo.HmiMessageClassTable cl ON cl.Id=m.MessageClassId AND cl.FkColSessionId=-1
LEFT JOIN dbo.HmiConstValueTable v ON v.Id=m.LimitId AND v.FkColSessionId=-1;
'@
    $queries['Q13']=@'
SELECT l.kind,l.Id,b.ObjName,l.ListType,l.ListRange,l.EntriesCount,
 r.Id AS rangeId,r.RangeFrom,r.RangeTo,r.RangeType,r.EntryHandleType,
 r.EntryHandleId,t.Id AS textId,i.basicId AS imageId,i.DefaultInternalImageHandle,
 {IMAGES}
FROM (SELECT 'text' kind,Id,ListType,ListRange,EntriesCount FROM dbo.HmiTextListTable WHERE FkColSessionId=-1
 UNION ALL SELECT 'image',Id,ListType,ListRange,EntriesCount FROM dbo.HmiImageListTable WHERE FkColSessionId=-1) l
JOIN live b ON l.Id=b.ObjId
LEFT JOIN (SELECT r.*,x.ParentId FROM dbo.HmiTextImageRangeTable r
 JOIN live x ON x.ObjId=r.Id AND r.FkColSessionId=x.SessionId) r ON r.ParentId=l.Id
LEFT JOIN dbo.HmiTextTable t ON t.Id=r.EntryHandleId AND t.FkColSessionId=-1
LEFT JOIN dbo.HmiImageDataTable i ON i.basicId=r.EntryHandleId AND i.FkColSessionId=-1;
'@
    $queries['Q14']=@'
SELECT u.Id,b.ObjName,u.ScriptType,u.ScriptLanguage,u.CompileState,
 CONVERT(nvarchar(max),u.IdCode) AS body,DATALENGTH(u.IdCode) AS bytes,
 p.Position,p.ParameterName,p.Direction
FROM dbo.HmiUserScriptTable u JOIN live b ON b.ObjId=u.Id AND u.FkColSessionId=b.SessionId
LEFT JOIN dbo.HmiUserScriptParameterTable p ON p.UserScriptIdent=u.Id
 AND p.FkColFkColSessionId=-1 AND p.UtahInternalNDeleted=0 ORDER BY u.Id,p.Position;
'@
    $queries['Q15']=@'
SELECT s.Id,b.ObjName,b.ParentId,s.Number,s.ScreenDeviceType,s.ByteBlob,s.LayerBlob
FROM dbo.HmiScreenTable s JOIN live b ON s.Id=b.ObjId AND s.FkColSessionId=b.SessionId ORDER BY s.Number;
'@
    $queries['Q16']=@'
, tree AS (
 SELECT s.Id AS screenId,s.Id AS oid,0 AS depth,CAST('/'+CONVERT(varchar(36),s.Id)+'/' AS varchar(max)) AS visited FROM dbo.HmiScreenTable s
 JOIN live b ON s.Id=b.ObjId AND s.FkColSessionId=b.SessionId
 UNION ALL
 SELECT t.screenId,i.Id,t.depth+1,t.visited+CONVERT(varchar(36),i.Id)+'/' FROM tree t JOIN live b ON b.ParentId=t.oid
 JOIN dbo.HmiScreenItemTable i ON b.ObjId=i.Id AND i.FkColSessionId=-1
 WHERE t.depth<120 AND CHARINDEX('/'+CONVERT(varchar(36),i.Id)+'/',t.visited)=0
)
SELECT t.screenId,t.depth,b.ParentId,i.Id,b.ObjName,i.HmiSubType,i.Layer,
 i.LocationX,i.LocationY,i.SizeX,i.SizeY,i.ByteBlob
FROM tree t JOIN dbo.HmiScreenItemTable i ON i.Id=t.oid AND i.FkColSessionId=-1
JOIN live b ON b.ObjId=i.Id OPTION (MAXRECURSION 128);
'@
    $queries['Q17']=@'
SELECT b.ParentId AS ownerId,d.Id,d.DynamicType,d.HmiSubType,d.ScriptHmiObjectId,
 d.InputHmiObjectId,d.OutputHmiObjectId,d.ByteBlob,r.ObjSource AS tagId,x.ObjName
FROM dbo.HmiDynamicTable d JOIN live b ON b.ObjId=d.Id AND d.FkColSessionId=b.SessionId
LEFT JOIN (SELECT r.ObjSource,r.ObjDest FROM dbo.HmiBackReferenceTable r
 JOIN dbo.HmiTagTable t ON r.ObjSource=t.TagId AND t.FkColSessionId=-1
 JOIN live src ON src.ObjId=r.ObjSource WHERE r.Deleted=0) r ON r.ObjDest=d.Id
LEFT JOIN live x ON x.ObjId=r.ObjSource;
'@
    $queries['Q18']=@'
SELECT b.ParentId AS ownerId,d.Id AS dynamicId,d.ScriptHmiObjectId,
 f.Id AS listId,e.Id AS entryId,e.Position AS callPos,e.FunctionType,
 e.FunctionId,fn.ObjName AS functionName,sf.HmiSystemFunctionNumber,
 u.Id AS userScriptId,p.Position AS argPos,p.HmiObjectValueType,
 p.HmiObjectValueId,p.NativeValueByteBlob
FROM dbo.HmiDynamicTable d JOIN live b ON b.ObjId=d.Id AND d.FkColSessionId=b.SessionId
LEFT JOIN (SELECT l.Id,x.ParentId FROM dbo.HmiFunctionListTable l
 JOIN live x ON x.ObjId=l.Id AND l.FkColSessionId=x.SessionId) f ON f.ParentId=d.Id
LEFT JOIN (SELECT e.*,x.ParentId FROM dbo.HmiFunctionListEntryTable e
 JOIN live x ON x.ObjId=e.Id AND e.FkColSessionId=x.SessionId) e ON e.ParentId=f.Id
LEFT JOIN live fn ON fn.ObjId=e.FunctionId
LEFT JOIN dbo.HmiSystemFunctionTable sf ON sf.Id=e.FunctionId AND sf.FkColSessionId=-1
LEFT JOIN dbo.HmiUserScriptTable u ON u.Id=e.FunctionId AND u.FkColSessionId=-1
LEFT JOIN (SELECT p.*,x.ParentId FROM dbo.HmiParameterInstanceTable p
 JOIN live x ON x.ObjId=p.Id AND p.FkColSessionId=x.SessionId) p ON p.ParentId=e.Id
WHERE d.HmiSubType LIKE '%.EventScript'
ORDER BY d.Id,f.Id,e.Position,p.Position;
'@
    $queries['Q19']=@'
SELECT b.ObjId,b.ObjName,b.ParentId,b.ObjParentTypeCode,b.ObjTypeCode,t.TypeName,
 b.Internal,b.DeviceNumber,b.ContainerId FROM live b
LEFT JOIN dbo.HmiTypeTable t ON t.TypeCode=b.ObjTypeCode;
'@
    $queries['Q20']=@'
SELECT r.ObjDest AS consumer,r.ObjSource AS referenced,x.ObjTypeCode,
 r.ObjDestTypeCode FROM dbo.HmiBackReferenceTable r
JOIN live b ON r.ObjDest=b.ObjId JOIN live x ON r.ObjSource=x.ObjId WHERE r.Deleted=0;
'@
    $queries['Q21']=@'
SELECT b.ObjName,l.DownloadOrder FROM dbo.HmiOnlineLanguageTable l
JOIN live b ON b.ObjId=l.Id AND l.FkColSessionId=b.SessionId ORDER BY l.DownloadOrder;
'@
    $queries['Q22']=@'
SELECT i.basicId,b.ParentId,i.ImageType,i.FileExtension,i.OleStream,i.Image
FROM dbo.HmiInternalImageTable i JOIN live b ON i.basicId=b.ObjId AND i.FkColSessionId=b.SessionId;
'@
    $cp=''
    if ($Schema['HmiDeviceTable'] -contains 'CodePageInternal') { $cp=',d.CodePageInternal' }
    $queries.Q01=$queries.Q01.Replace('{CODEPAGE}',$cp)
    $texts=@()
    $images=@()
    foreach ($n in 0..31) {
        if ($Schema.HmiTextTable -contains "Language$n") { $texts+="t.Language$n" }
        if ($Schema.HmiImageDataTable -contains "Language$n") { $images+="i.Language$n" }
    }
    if (!$texts.Count) { throw 'WINCCFLEX_LANGUAGE_COLUMNS' }
    if (!$images.Count) { $images=@('NULL AS Language0') }
    $queries.Q06=$queries.Q06.Replace('{TEXTS}',($texts -join ','))
    $queries.Q13=$queries.Q13.Replace('{IMAGES}',($images -join ','))
    # The standalone editor may omit the entire STEP 7 domain.
    if (!$Schema.S7HmiConnectionTable -or !$Schema.S7HmiNodeTable -or !$Schema.S7HmiPartnerTable -or !$Schema.S7HmiSubnetTable) {
        $queries.Q07=$queries.Q07 -replace '(?s)s.Id AS s7id,.*?AS Subnet,','' -replace '(?s)LEFT JOIN dbo.S7HmiConnectionTable.*$',';'
    }
    if (!$Schema.S7HmiSymbolTable) {
        $queries.Q08=$queries.Q08 -replace '(?s)s.NsName,.*?s.IsUpToDate,','' -replace 'LEFT JOIN dbo.S7HmiSymbolTable[^\n]*',''
    }
    foreach ($key in @($queries.Keys)) { $queries[$key]=$live+"`n"+$queries[$key] }
    return $queries
}

function Read-Panel($Db,$Dir,$State,$ExpectedLdf="$Dir\copy_log.ldf") {
    $paths=@(Read-SqlRows $Db 'SELECT physical_name FROM sys.database_files' | ForEach-Object { $_.physical_name })
    if ($paths.Count -ne 2 -or $paths -notcontains "$Dir\copy.hmi" -or $paths -notcontains $ExpectedLdf) {
        throw 'WINCCFLEX_SQL_PATH_MISMATCH'
    }
    $meta=Read-SqlRows $Db "SELECT DATABASEPROPERTYEX(DB_NAME(),'Version') AS ver, DATABASEPROPERTYEX(DB_NAME(),'Updateability') AS mode"
    if ($meta.mode -ne 'READ_ONLY') { throw 'WINCCFLEX_SQL_NOT_READ_ONLY' }
    $State.attached_version=[int]$meta.ver
    $schema=@{}
    foreach ($c in (Read-SqlRows $Db "SELECT t.name AS tbl,c.name AS col FROM sys.tables t JOIN sys.columns c ON t.object_id=c.object_id WHERE t.schema_id=SCHEMA_ID('dbo')")) {
        $schema[$c.tbl]+= @($c.col)
    }
    $State.table_count=$schema.Count
    foreach ($t in 'HmiBasicTable','HmiTypeTable','HmiDeviceTable','HmiProjectTable') {
        if (!$schema[$t]) { throw "WINCCFLEX_FOREIGN_MDF $t" }
    }
    $device=Read-SqlRows $Db "SELECT COUNT(*) AS n FROM dbo.HmiDeviceTable WHERE FkColSessionId=-1 AND DeviceType LIKE '%DeviceProxy[_]%'"
    if (!$device.n) { throw 'WINCCFLEX_FOREIGN_MDF DeviceProxy' }
    $State.sessions=@(Read-SqlRows $Db 'SELECT DISTINCT SessionId FROM dbo.HmiBasicTable WHERE Deleted=0 AND Destroyed=0 AND Prototype=0' | ForEach-Object { [int]$_.SessionId })
    if ($State.sessions -notcontains -1) { throw 'WINCCFLEX_SESSION_ID' }
    $State.expected_items=(Read-SqlRows $Db 'SELECT COUNT(*) AS n FROM dbo.HmiScreenItemTable i JOIN dbo.HmiBasicTable b ON i.Id=b.ObjId AND i.FkColSessionId=b.SessionId WHERE b.SessionId=-1 AND b.Deleted=0 AND b.Destroyed=0 AND b.Prototype=0').n
    $queries=Get-PanelQueries $schema
    $State.rows=@{}
    foreach ($key in ($queries.Keys | Sort-Object)) {
        if ([IO.File]::Exists($stopFile)) { throw 'WINCCFLEX_STOP' }
        try {
            $State.rows[$key]=[FlexReader]::Write($Db,$queries[$key],"$Dir\$key.jsonl",$stopFile)
        } catch { throw "$key $($_.Exception.Message)" }
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
$workRoot=Split-Path -Parent $SpecPath
$stopFile=Join-Path $workRoot 'stop.flag'
$db=$null
$result=@{panels=@();cleanup_proven=$true}
try {
    $spec=Get-Content -LiteralPath $SpecPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $job=([guid]$spec.job_id).ToString('N')
    if ((Split-Path -Leaf $workRoot) -ne $spec.job_id -or (Split-Path -Leaf (Split-Path -Parent $workRoot)) -ne 'winccflex') { throw 'WINCCFLEX_WORK_BOUNDARY' }
    $env:TEMP=$workRoot
    $env:TMP=$workRoot
    # Stream each query without retaining the project in PowerShell objects.
    Add-Type -ReferencedAssemblies System.Data,System.Xml,System.Web.Extensions -TypeDefinition @'
using System;
using System.IO;
using System.Text;
using System.Data.SqlClient;
using System.Collections.Generic;
using System.Web.Script.Serialization;
public static class FlexReader {
    public static int Write(SqlConnection db,string sql,string path,string stop) {
        var json = new JavaScriptSerializer { MaxJsonLength=128*1024*1024 };
        int n=0;
        using(var cmd = new SqlCommand(sql,db)) {
            cmd.CommandTimeout=120;
            using(var r=cmd.ExecuteReader())
            using(var output = new StreamWriter(path,false,new UTF8Encoding(false))) {
                while(r.Read()) {
                    if ((n++ % 256)==0 && File.Exists(stop)) throw new OperationCanceledException();
                    var row=new Dictionary<string,object>();
                    for(int i=0;i<r.FieldCount;i++) {
                        object value=r.IsDBNull(i)?null:r.GetValue(i);
                        if(value is byte[]) value="base64:"+Convert.ToBase64String((byte[])value);
                        row.Add(r.GetName(i),value);
                    }
                    output.WriteLine(json.Serialize(row));
                }
            }
        }
        return n;
    }
}
'@
    $db=Open-LocalSql $spec.instance
    $info=Read-SqlRows $db "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)) AS ver"
    if ($info.ver -ne $spec.version) { throw 'WINCCFLEX_SQL_VERSION_CHANGED' }
    if (@(Read-SqlRows $db "SELECT name FROM sys.databases WHERE name LIKE 'FE[_]WCF[_]%'").Count) {
        throw 'WINCCFLEX_SQL_BUSY'
    }
    $index=0
    foreach ($currentPanel in $spec.panels) {
        if ([IO.File]::Exists($stopFile)) { break }
        $state=@{slug=$currentPanel.slug;ok=$false}
        $result.panels+=$state
        $result.cleanup_proven=$false
        $dir=Join-Path $workRoot "copy\$index"
        $name='FE_WCF_'+$job+'_'+$index
        try {
            Invoke-Panel $db $name $dir $currentPanel $state $spec.instance
            $state.ok=$true
        } catch {
            $state.error=$_.Exception.Message
            if (!$state.cleanup_proven) { throw }
        }
        $result.cleanup_proven=$state.cleanup_proven
        $index++
    }
} catch { $result.error=$_.Exception.Message }
finally {
    if ($db) { $db.Dispose() }
    Write-Document (Join-Path $workRoot 'worker_status.json') $result
}
if ($result.error) { exit 1 }
