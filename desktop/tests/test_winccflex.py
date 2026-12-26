"""Synthetic fixtures only. Header bytes cannot be mounted by SQL Server."""
import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coordinator import classic_project_kind as kind
from factory_desktop.services import project_browser as browser
from factory_desktop.ui.projects import project_environments
from test_starter_stage1_detection import _write_dbf, _create_plc_station_and_blocks, _create_starter_database
from struct import pack, pack_into
from uuid import UUID
import json

def header(version):
    data = bytearray(128 * 1024)
    for page, kind in [(0, 15), (9, 13)]:
        base = 8192 * page
        data[base:base+2] = bytes([1, kind])
        pack_into("<IH", data, base + 32, page, 1)
    pack_into("<H", data, 0x13ffe, 96)
    pack_into("<HH", data, 0x12064, version, 611)
    return bytes(data)

def i32(n):
    return pack("<i", n)

def string(s):
    raw = s.encode("utf-8")
    n, prefix = len(raw), bytearray()
    while n >= 128:
        prefix.append((n & 127) | 128)
        n >>= 7
    return bytes(prefix) + bytes([n]) + raw

def text(s):
    return b"\x0e" + string(s)

def frame(pairs, marker=5):
    body = string("Start") + bytes([marker]) + i32(len(pairs))
    body += b"".join(text(k) + v for k, v in pairs)
    return i32(16 + len(body)) + bytes(12) + body + string("TypeInfo")

def uid(i):
    return str(UUID(int=i))

def basic(i, parent, name, code):
    return dict(SessionId=-1, ObjId=uid(i), ObjName=name, ObjTypeCode=code,
                ParentId=uid(parent) if parent else None, Deleted=False,
                Destroyed=False, Prototype=False)

def obj(i, **fields):
    return dict(FkColSessionId=-1, Id=uid(i), **fields)

fixture = {
    "HmiBasicTable": [basic(1,None,"Demo",101), basic(2,1,"Button_A",102),
                      basic(3,2,"Caption",103), basic(4,2,"Event",104),
                      basic(5,4,"Actions",105), basic(6,5,"Entry",106),
                      basic(7,None,"SetBit",107), basic(8,None,"Flag_A",108),
                      basic(9,6,"Arg",109)],
    "HmiScreenTable": [obj(1, Number=1)],
    "HmiScreenItemTable": [obj(2,HmiSubType="Button",Layer=0,LocationX=4,
        LocationY=6,SizeX=80,SizeY=24,ByteBlob=frame([
        ("TextOn",b"\x13"+i32(103)+UUID(int=3).bytes_le)]).hex())],
    "HmiTextTable": [obj(3,Language0="Демо",TextHashtable=frame([
        ("ru-RU",text("<text>Демо</text>"))],17).hex())],
    "HmiDynamicTable": [obj(4,DynamicType=2,ScriptHmiObjectId=uid(5),
        HmiSubType="Siemens.Simatic.Hmi.Utah.Dynamics.EventScript",
        ByteBlob=frame([("ParentProperties",b"\x12"+i32(1)+text("OnButtonDown"))]).hex())],
    "HmiFunctionListTable": [obj(5)],
    "HmiFunctionListEntryTable": [obj(6,Position=0,FunctionId=uid(7))],
    "HmiSystemFunctionTable": [obj(7)],
    "HmiTagTable": [dict(FkColSessionId=-1,TagId=uid(8))],
    "HmiParameterInstanceTable": [obj(9,Position=0,HmiObjectValueId=uid(8))]
}


class Example(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = self.root / 'work area'
        self.src = self.root / 'input'
        self.dest = self.root / 'output'
        for folder in (self.ws, self.src, self.dest):
            folder.mkdir()
        self.hmi = self.src / 'Single.hmi'
        self.hmi.write_bytes(header(782))
        self.log = self.src / 'Single_log.LDF'
        self.log.write_bytes(b'log')


class Discovery(Example):
    def test_candidates(self):
        data = bytearray(header(782))
        pack_into('<H', data, 0x12066, 539)
        self.hmi.write_bytes(data)
        from factory_desktop.ui.sources_v05 import SIEMENS_PROJECT_FILE_FILTER
        self.assertIn('*.hmi',SIEMENS_PROJECT_FILE_FILTER)
        self.assertEqual(browser.classify(self.hmi), ('WINCC_FLEX', 'WINCC_FLEX_2008'))
        self.assertEqual(kind.mdf_candidate(data, len(data)), (782, 539))
        for bad in (data[:500], data[:-1], data[:0x13ffe]+bytes(8194)):
            self.hmi.write_bytes(bad)
            self.assertFalse(kind.is_wincc_flex_hmi(self.hmi))
        for name in ('x.backup.hmi', 'x.BACKUP.backup.hmi', 'x.backup_copy.hmi', 'x.backup_log.ldf'):
            f = self.src / name
            f.write_bytes(header(611))
            self.assertTrue(kind.is_backup_hmi(f))
            self.assertIsNone(browser.classify(f)[0])
        ole = self.src / 'other.mcp'
        ole.write_bytes(bytes.fromhex('d0cf11e0a1b11ae1'))
        self.assertIsNone(browser.classify(ole)[0])

    def test_integrated(self):
        path = self.src / 'Demo Project.s7p'
        path.write_bytes(b'project')
        _create_plc_station_and_blocks(self.src)
        _create_starter_database(self.src)
        es = self.src / 'HmiEs'
        for n in (1, 3, 4, 5, 6, 7):
            folder = es / f'PROJECT_{n}'
            folder.mkdir(parents=True)
            active = folder / (folder.name+'.hmi')
            active.write_bytes(header(611))
            (folder / (folder.name+'_log.LDF')).write_bytes(b'log')
            (folder / (folder.name+'.backup.backup.hmi')).write_bytes(header(782))
            self.assertIsNone(browser.classify(active)[0])
        def table(p, cols, row):
            _write_dbf(p, cols.split(), [(' ', row), ('*', row)])
        table(es/'S7UTAHS.DBF', 'PRONR TYPE INAME ID', ('007',19798128,'Device-Station',900))
        table(es/'S7LINKS.DBF', 'SOT SOI RID TOT TOI TUT TUI', (19798128,900,19798183,19798113,41,12,8))
        stax = self.src/'hOmSave7/wcf_stax'
        table(stax/'HOBJECT1.DBF','OBJTYP ID UNITTYP UNITID NAME',(19798113,41,12,8,'Station'))
        table(stax/'HATTRIB1.DBF','IDA ATTRIID STRINGVAL',(41,111313,'Panel'))
        meta = browser.classic_composition_metadata(path)
        self.assertEqual(meta['classic_kind'], 'PLC_AND_STARTER')
        panels = meta['wincc_flex_projects']
        self.assertEqual([p['number'] for p in panels], [1,3,4,5,6,7])
        self.assertEqual(panels[-1]['model'], 'Panel')
        self.assertEqual(panels[0]['errors'], ['missing_station_link'])
        row = dict(family='CLASSIC', metadata=meta, path=str(path))
        self.assertEqual(project_environments(row), ('Simatic Manager','STARTER','WinCC'))
        for major, ok in [(12, True), (13, False)]:
            cap = dict(static_ready=True, available=True, major=major)
            self.assertEqual(browser.winccflex_readiness(row, [], cap)['winccflex_ready'], ok)


class Decoding(unittest.TestCase):
    def test_blob(self):
        from coordinator.winccflex_blob import decode_blob, decode_texts
        flags = b'\x00'+i32(1)+i32(-1)+i32(1)+i32(0)+b'\x0f'+i32(1)+i32(32)+b'\x01'+b'\x01\x00'*16+b'\x0b'
        triggers = b'\x12'+i32(2)+b''.join(bytes(26)+UUID(int=i).bytes_le+bytes(16) for i in [3,4])
        blob = frame([('Triggers',triggers), ('LayerVisible',b'\xfe'+i32(len(flags))+flags),
                      ('ComponentInfoForScramble', b'\x18'+string('Siemens.Simatic.Hmi.Utah.GraphX.HmiScreenItem')),
                      ('Points', b'\xff\x0f'+i32(1)+b'\x1a'+i32(2)+i32(3)+i32(0)),
                      ('Startvalue', b'\x0b'+pack('<IIII',125,0,0,2<<16))])
        result = decode_blob(blob)
        self.assertEqual(result['Triggers'], [uid(3),uid(4)])
        self.assertEqual(result['LayerVisible'], [True,False]*16)
        self.assertEqual(result['ComponentInfoForScramble'], 'Siemens.Simatic.Hmi.Utah.GraphX.HmiScreenItem')
        self.assertEqual(float(result['Startvalue']), 1.25)
        for bad in (b'', blob[:-1], i32(28)+blob[4:], frame([('bad',b'\xf1')]),frame([('x',b'\xfe'+i32(30))]),
                    frame([('ComponentInfoForScramble', b'\x18'+bytes([10])+b'short')])):
            with self.assertRaises(ValueError):
                decode_blob(bad)
        xml = '<text>'+'я'*150+'<field id="2" /></text>'
        langs = decode_texts(frame([('ru-RU',text(xml)),('en-US',text('demo'))],17))
        self.assertIn('я'*150, langs['ru-RU']['text'])
        self.assertEqual(len(langs['ru-RU']['fields']),1)
        with self.assertRaises(ValueError):
            decode_texts(frame([('en',text('<!DOCTYPE text><text>bad</text>'))],17))

    def test_addresses(self):
        from coordinator.winccflex_catalog import normalize_address, resolve_vbs
        for raw, value in [('10-01-00-01-00-07-84-00-00-13','DB7.DBX2.3'),('DB 7 DBW 4','DB7.DBW4'),
                           ('I 1.0','I1.0'),('Q 0.0','Q0.0'),('M 3.1','M3.1')]:
            self.assertEqual(normalize_address(raw)['normalized'],value)
        for raw in ('DB [Tag] DBX 1.1','10-30-00-01-00-07-84-00-00-13','M 0.9'):
            self.assertEqual(normalize_address(raw)['status'],'unresolved')
        body = 'SmartTags("'+uid(7)+'")\r\n'
        self.assertEqual(resolve_vbs(body, {uid(7):'Тег'}), 'SmartTags("Тег")\r\n')
        flex_body = (
            f"If SmartTags(${uid(1)}$.Tag.HmiTag$4$12$Area\\OldName$) Then "
            f"Call ${uid(2)}$.Scripting.HmiSystemFunction$1$6$SetBit$(SmartTags(${uid(3)}$.Tag.HmiTag$4$10$Pump's_Tag$)): "
            f"Call ${uid(4)}$.Scripting.HmiSystemFunction$1$14$ActivateScreen$(${uid(5)}$.GraphX.HmiScreen$2$10$MainScreen$, 0)\r\n"
            f"${uid(6)}$.Scripting.HmiUserScript$1$9$RunHelper$\r\n"
            f"' comment ${uid(1)}$.Tag.HmiTag$4$12$Area\\OldName$\r\n"
        )
        resolved = resolve_vbs(flex_body, {
            uid(1): 'NewTag', uid(2): 'SetBit', uid(3): "Pump's_Tag",
            uid(4): 'ActivateScreen', uid(5): 'MainScreen', uid(6): 'RunHelper',
        })
        self.assertEqual(resolved, (
            'If SmartTags("Area\\NewTag") Then '
            'Call SetBit(SmartTags("Pump\'s_Tag")): '
            'Call ActivateScreen("MainScreen", 0)\r\n'
            'RunHelper\r\n'
            f"' comment ${uid(1)}$.Tag.HmiTag$4$12$Area\\OldName$\r\n"
        ))


class Pipeline(Example):
    def test_request_pins_only_pair(self):
        from coordinator.winccflex_export import winccflex_request
        from coordinator.contracts import validate_request
        def request():
            return winccflex_request(dict(path=self.hmi, metadata=dict(identity_scope='PROJECT_ONLY')), self.ws,self.dest)
        doc = request()
        self.assertEqual(doc['source']['format'],'WINCC_FLEXIBLE')
        before = doc['source']['container_manifest_sha256']
        (self.src/'Single.backup.hmi').write_bytes(b'other')
        self.assertEqual(request()['source']['container_manifest_sha256'],before)
        self.log.write_bytes(b'changed')
        self.assertNotEqual(request()['source']['container_manifest_sha256'],before)
        for key in ('delivery', 'selection'):
            with self.assertRaises(ValueError):
                validate_request({k:v for k,v in doc.items() if k != key})

    @unittest.skipUnless(__import__('os').name == 'nt', 'Local Windows SQL services')
    def test_passive_probe_skips_unrelated_services(self):
        from coordinator.winccflex_readiness import running_instances
        with patch('winreg.EnumKey',side_effect=AssertionError('unexpected service walk')), \
                patch('subprocess.run',side_effect=AssertionError):
            self.assertIsInstance(running_instances(),list)

    def test_passive(self):
        from coordinator import winccflex_readiness as env
        from coordinator.files import atomic_json
        with patch.object(env,'running_instances',return_value=['LOCAL']), patch('subprocess.run',side_effect=AssertionError):
            self.assertFalse(env.probe_winccflex_status(self.ws)['static_ready'])
            profile = dict(schema=env.SCHEMA, instance='LOCAL', major=12, ok=True, cleanup_proven=True,
                           bridge_pin=env.winccflex_bridge_pin(), machine_fingerprint=env.machine_fingerprint())
            atomic_json(self.ws/env.READINESS,profile)
            self.assertTrue(env.probe_winccflex_status(self.ws)['static_ready'])
            with patch.object(env,'winccflex_bridge_pin',return_value='new'):
                self.assertFalse(env.probe_winccflex_status(self.ws)['static_ready'])


class SqlLifecycle(Example):
    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows PowerShell')
    def test_fake_sql_client(self):
        import subprocess
        from coordinator.winccflex_readiness import powershell, PACKAGE_ROOT, BRIDGE
        # The fake substitutes only SQL, folder ACL and tabular extraction.
        script = self.root/'FakeSqlClient.ps1'
        script.write_text(r"""
param($Worker,$Root,$Source,$Log)
. $Worker
$ErrorActionPreference='Stop'
function Grant-CopyAccess($Dir,$Instance) { [void][IO.Directory]::CreateDirectory($Dir) }
function Get-DbFiles { if ($script:busy) { $script:mdf; $script:activeLdf } }
function Read-SqlRows($Db,$Sql) {
    if ($Sql -like '*CHECKPRIMARYFILE*') {
        @{FileId=1;FilePath=(Join-Path $Root 'data.mdf')}
        if ($case -eq 'live') { @{FileId=2;FileName=$Log} }
        else { @{FileId=2;FileName=(Join-Path $Root 'absent.ldf')} }
    } elseif ($Sql -like '*sys.database_files*') {
        @{physical_name=$script:mdf}
        @{physical_name=$script:activeLdf}
    } else { throw $Sql }
}
function Invoke-Ddl($Db,$Sql) {
    if ($Sql.Contains($Source) -or $Sql.Contains($Log)) { throw 'source leaked' }
    $script:ops += $Sql.Split(' ')[0]
    if ($script:attached -and $Sql -like 'ALTER*READ_ONLY*') {
        $script:attachedReadOnlySql = $Sql
    }
    if ($Sql -like 'CREATE*') {
        if ($Sql -like '*FOR ATTACH*') {
            if ($case -eq '5120') { throw 'SQL 5120' }
            if ((Get-FileHash -LiteralPath $script:mdf).Hash -ne $panel.sha256) { throw 'copy' }
            if ($Sql -like '*REBUILD*') {
                if (Test-Path -LiteralPath $script:ldf) { throw 'stale log' }
                if ($case -eq 'rebuild_alt') {
                    $altDir = Join-Path $Root 'sql_data_dir'
                    [void][IO.Directory]::CreateDirectory($altDir)
                    $script:activeLdf = Join-Path $altDir 'FE_WCF_abc123_log.ldf'
                } elseif ($case -eq 'rebuild_src') {
                    $script:activeLdf = Join-Path (Split-Path -Parent $Source) 'unexpected_rebuilt_log.ldf'
                } else {
                    $script:activeLdf = $script:ldf
                }
                [IO.File]::WriteAllText($script:activeLdf,'rebuilt')
            } else {
                $script:activeLdf = $script:ldf
            }
            $script:attached=$true
        } else {
            $script:activeLdf = $script:ldf
            [IO.File]::WriteAllText($script:mdf,'dummy')
            [IO.File]::WriteAllText($script:ldf,'dummy')
        }
        $script:busy=$true
    } elseif ($Sql -like 'EXEC*') {
        if ($script:attached -and $case -eq 'detach') { throw 'detach failed' }
        $script:busy=$false
    }
}
function Read-Panel($Db,$Dir,$State,$ExpectedLdf="$Dir\copy_log.ldf") {
    $paths=@(Read-SqlRows $Db 'SELECT physical_name FROM sys.database_files' | ForEach-Object { $_.physical_name })
    if ($paths.Count -ne 2 -or $paths -notcontains "$Dir\copy.hmi" -or $paths -notcontains $ExpectedLdf) {
        throw 'WINCCFLEX_SQL_PATH_MISMATCH'
    }
    if ($case -eq 'timeout') { throw 'timeout' }
}
function Write-ProgressFile {}
$db = New-Object PSObject
$db | Add-Member ScriptMethod ChangeDatabase {param($Name)}
foreach ($n in 110,122) {
    $schema=@{HmiDeviceTable=@('DeviceType');HmiTextTable=@('Language0','Language31');HmiImageDataTable=@('Language4')}
    if ($n -eq 122) {
        $schema.HmiDeviceTable+='CodePageInternal'
        foreach ($t in 'Connection','Partner','Node','Subnet','Symbol') { $schema["S7Hmi"+$t+"Table"]=@('Id') }
    }
    while ($schema.Count -lt $n) { $schema["Table"+$schema.Count]=@('Id') }
    $queries=Get-PanelQueries $schema
    if ($queries.Count -ne 22 -or $queries.Q06 -notmatch 't.Language31' -or
        ($queries.Q01.Contains('CodePageInternal') -ne ($n -eq 122)) -or
        ($queries.Q07.Contains('S7Hmi') -ne ($n -eq 122)) -or
        ($queries.Q08.Contains('S7Hmi') -ne ($n -eq 122))) { throw 'dynamic projection' }
}
foreach ($case in 'normal','timeout','detach','rebuild','rebuild_alt','rebuild_src','busy','5120','live') {
    $script:ops=@()
    $script:busy=$case -eq 'busy'
    $script:attached=$false
    $script:attachedReadOnlySql=''
    $dir=Join-Path $Root $case
    $script:mdf=Join-Path $dir 'copy.hmi'
    $script:ldf=Join-Path $dir 'copy_log.ldf'
    $script:activeLdf=$script:ldf
    $panel=@{path=$Source;log_path=$Log;sha256=(Get-FileHash -LiteralPath $Source).Hash;log_sha256=(Get-FileHash -LiteralPath $Log).Hash}
    if ($case -in 'rebuild','rebuild_alt','rebuild_src','live') { $panel.log_path=$null }
    $state=@{}
    $failure=''
    try { Invoke-Panel $db 'FE_WCF_abc123' $dir $panel $state 'LOCAL' }
    catch { $failure=$_.Exception.Message }
    if ($case -eq 'busy') {
        if (!$failure -or $script:ops.Count) { throw 'foreign DDL' }
        continue
    }
    if ($case -in '5120','live') {
        if (!$failure -or !$state.cleanup_proven -or $script:attached) { throw "unsafe $case" }
        continue
    }
    if ($case -eq 'rebuild_src') {
        # Must detach safely even when rejecting a source-dir log, and must never delete files inside source dir.
        if ($failure -ne 'WINCCFLEX_LIVE_OR_UNKNOWN_LOG' -or $script:busy -or !$state.cleanup_proven -or !(Test-Path -LiteralPath $script:activeLdf)) {
            throw "unsafe rebuild_src: fail=$failure busy=$($script:busy) clean=$($state.cleanup_proven)"
        }
        [IO.File]::Delete($script:activeLdf)
        continue
    }
    if (($script:ops -join ',') -ne 'CREATE,ALTER,ALTER,EXEC,CREATE,ALTER,ALTER,EXEC') { throw "$case $failure $script:ops" }
    if ($script:attachedReadOnlySql -notlike '*AUTO_CREATE_STATISTICS OFF*' -or
        $script:attachedReadOnlySql -notlike '*AUTO_UPDATE_STATISTICS OFF*' -or
        $script:attachedReadOnlySql -notlike '*READ_ONLY*') {
        throw "missing stats guard ($case): $($script:attachedReadOnlySql)"
    }
    if ($case -eq 'detach') {
        if (!$failure -or $state.cleanup_proven -or !(Test-Path -LiteralPath $script:mdf)) { throw 'lost files' }
    } elseif (!$state.cleanup_proven -or (($case -eq 'timeout') -ne [bool]$failure)) { throw "cleanup $case $failure" }
    if ($case -in 'rebuild','rebuild_alt' -and (Test-Path -LiteralPath $script:activeLdf)) { throw "log remained ($case)" }
}
""", encoding='utf-8-sig')
        proc = subprocess.run([powershell(),'-NoProfile','-ExecutionPolicy','Bypass','-File',script,
                               PACKAGE_ROOT/BRIDGE[0],self.ws,self.hmi,self.log],capture_output=True,timeout=30)
        self.assertEqual(proc.returncode,0,proc.stderr.decode('utf-8','replace'))


class Graph(Example):
    def test_event_on_another_owner_and_indexed_address(self):
        from coordinator.winccflex_catalog import export_panel,normalize_address
        q={f'Q{i:02}':[] for i in range(1,23)}
        q['Q01']=[dict(DeviceType='Demo.DeviceProxy_Test_V2')]
        q['Q08']=[dict(TagId=uid(2),ObjName='Signal',Address='DB [Index] DBW 4',AddressId=uid(3),
                      LinearScaling=True,ScalingASLow=0,ScalingASHigh=100,ScalingOSLow=1,ScalingOSHigh=21)]
        q['Q09']=[dict(TagId=uid(2),InternalValue=8)]
        q['Q10']=[dict(ownerTag=uid(2),ListIndex=1,HmiTagId=uid(77))]
        q['Q20']=[dict(consumer=uid(3),referenced=uid(55))]
        q['Q17']=[obj(40,ownerId=uid(42),HmiSubType='EventScript',ByteBlob=frame([]).hex())]
        q['Q18']=[dict(dynamicId=uid(40),entryId=uid(45),FunctionId=uid(7),HmiSystemFunctionNumber=9)]
        target=self.ws/'graph'
        result=export_panel(q,dict(slug='fixture',errors=[]),dict(expected_items=0,sessions=[-1],attach_mode='ATTACH'),target)
        self.assertIn('ParentProperties',[e['stage'] for e in result['parse_errors']])
        event=result['other_dynamics'][0]['events'][0]
        self.assertEqual(event['calls'][0]['HmiSystemFunctionNumber'],9)
        with (target/'HMI_TAGS.csv').open(encoding='utf-8-sig',newline='') as stream:
            tag,=csv.DictReader(stream)
        self.assertEqual(tag['NormalizedAddress'],'')
        self.assertEqual(json.loads(tag['AddressDetails'])['references'],[uid(55)])
        self.assertEqual(json.loads(tag['Multiplex'])[0]['ListIndex'],1)
        self.assertEqual(json.loads(tag['Limits'])[0]['InternalValue'],8)
        self.assertAlmostEqual(json.loads(tag['Scaling'])['slope'],.2)
        for blocks,fields,state in [([7],[],'block_candidate'),([7],['DB7.DBW4'],'verified_field'),
                                    ([7],['DB7.DBW4']*2,'ambiguous')]:
            self.assertEqual(normalize_address('DB 7 DBW 4',blocks=blocks,fields=fields)['status'],state)

    def test_graph_and_partial(self):
        from coordinator.winccflex_catalog import export_panel, winccflex_parse_completeness
        q = {f'Q{i:02}':[] for i in range(1,23)}
        q['Q01']=[dict(DeviceType='Demo.DeviceProxy_Test_V2')]
        q['Q06']=fixture['HmiTextTable']
        q['Q08']=[dict(TagId=uid(8),ObjName='Flag_A',Address='M 2.0')]
        q['Q11']=[obj(11, DefaultTextId=uid(3), TriggerTagId=uid(8),TriggerBitNumber=0)]
        q['Q12']=[obj(20+i, LowerLimit=bool(i),DefaultTextId=uid(3)) for i in (0,1)]
        q['Q14']=[obj(10,ObjName='Script',body='SmartTags("'+uid(8)+'")\r\n')]
        q['Q15']=[obj(1,ObjName='Demo',Number=-1,ByteBlob=frame([('HmiSubType',text('Template'))]).hex())]
        q['Q16']=[dict(**fixture['HmiScreenItemTable'][0],ObjName='Button_A',ParentId=uid(1),screenId=uid(1))]
        q['Q17']=[dict(**fixture['HmiDynamicTable'][0],ownerId=uid(2)),
                  obj(16,ownerId=uid(2),HmiSubType='Visibility',
                      ByteBlob=frame([('Triggers',b'\x12'+i32(1)+bytes(58))]).hex())]
        q['Q18']=[dict(dynamicId=uid(4),entryId=uid(6),FunctionId=uid(7),HmiObjectValueId=uid(8))]
        q['Q19']=fixture['HmiBasicTable']
        panel = dict(slug='demo',profile='Test',errors=[])
        meta = dict(expected_items=1,sessions=[-1],attach_mode='ATTACH')
        out = self.ws/'demo'
        result=export_panel(q,panel,meta,out)
        self.assertEqual(result['parse_errors'],[])
        self.assertEqual(winccflex_parse_completeness(result),'COMPLETE')
        screen=json.loads(next((out/'screens').glob('*.json')).read_bytes())
        btn=screen['controls'][0]
        self.assertEqual(btn['captions']['TextOn']['ru-RU']['text'],'Демо')
        event=btn['events'][0]
        self.assertEqual(event['events'],['Press'])
        self.assertEqual(event['calls'][0]['functionName'],'SetBit')
        self.assertEqual(event['calls'][0]['arguments'][0]['name'],'Flag_A')
        self.assertIn('Flag_A',next((out/'scripts').glob('*.vbs')).read_text(encoding='utf-8-sig'))
        self.assertEqual(json.loads((out/'SCRIPTS.json').read_bytes())[0]['IdCode'],q['Q14'][0]['body'])
        q['Q16'].extend([obj(15,ParentId=uid(15),ByteBlob='00'),obj(16,ParentId=uid(2),ByteBlob='01')])
        q['Q11'][0]['DefaultTextId']=uid(44)
        bad=self.ws/'bad'
        result=export_panel(q,panel,dict(meta,sessions=[-1,2],attach_mode='ATTACH_REBUILD_LOG'),bad)
        self.assertEqual(winccflex_parse_completeness(result),'PARTIAL')
        self.assertGreaterEqual(len(result['parse_errors']),5)
        self.assertIn('Button_A',next((bad/'screens').glob('*.json')).read_text(encoding='utf-8'))

    def test_placeholder_calls_and_internal_tags(self):
        from coordinator.winccflex_catalog import export_panel
        q = {f'Q{i:02}':[] for i in range(1,23)}
        q['Q01']=[dict(DeviceType='Demo.DeviceProxy_Test_V2')]
        q['Q08']=[
            dict(TagId=uid(8),ObjName='PlcTag',ConnectionId=uid(70),connectionName='Conn1',Address='M 2.0',
                 ParentId=uid(50),DataTypeType=1926864091,DataTypeId=uid(51),ConnectableSymbolId='00000000-0000-0000-0000-000000000000'),
            dict(TagId=uid(9),ObjName='InternalCounter',dataType='Int.Internal'),
            dict(TagId=uid(10),ObjName='IndirectTag',ConnectionId=uid(70),Address='DB [Idx] DBW 0'),
        ]
        q['Q11']=[
            obj(11,MessageNumber=1,ObjName='AlarmClass',DefaultTextId='00000000-0000-0000-0000-000000000000',
                AcknowledgementReadBitNumber=2147483647,AcknowledgementWriteBitNumber=2147483647),
        ]
        q['Q13']=[dict(Id=uid(30),ObjName='ListA',rangeId=uid(31),RangeFrom='0',RangeTo='0',ListRange='Decimal',
                       kind='text',textId=None,Language0=None,Language31=None,EntryHandleType=123)]
        q['Q17']=[
            obj(40,ownerId=uid(8),HmiSubType='EventScript',ByteBlob=frame([('ParentProperties',b'\x12'+i32(1)+text('ChangeValue'))]).hex()),
            obj(41,ownerId=None,HmiSubType='EventScript',ByteBlob=frame([]).hex()),
        ]
        # Real call + WinCC flex blank trailing placeholder entry + empty orphan placeholder.
        q['Q18']=[
            dict(dynamicId=uid(40),entryId=uid(45),callPos=0,FunctionId=uid(7),functionName='SetBit',HmiObjectValueId=uid(8)),
            dict(dynamicId=uid(40),entryId=uid(46),callPos=1,FunctionId=None,functionName=None,HmiSystemFunctionNumber=None,userScriptId=None),
            dict(dynamicId=uid(41),entryId=uid(47),callPos=0,FunctionId=None,functionName=None,HmiSystemFunctionNumber=None,userScriptId=None),
        ]
        q['Q19']=[basic(7,None,'SetBit',100),basic(8,None,'PlcTag',108),basic(9,None,'InternalCounter',108)]
        out = self.ws/'clean'
        result = export_panel(q,dict(slug='demo',errors=[]),dict(expected_items=0,sessions=[-1],attach_mode='ATTACH'),out)
        # Unattached empty EventScript stub and intentionally blank alarm DefaultTextId must not trigger false PARTIAL.
        self.assertEqual(result['parse_completeness'],'COMPLETE')
        self.assertEqual(result['parse_errors'],[])
        self.assertEqual(result['other_dynamics'],[])
        with (out/'HMI_TAGS.csv').open(encoding='utf-8-sig',newline='') as stream:
            reader = csv.DictReader(stream)
            self.assertNotIn('ParentId', reader.fieldnames)
            self.assertNotIn('DataTypeType', reader.fieldnames)
            self.assertNotIn('ConnectableSymbolId', reader.fieldnames)
            by_name = {r['ObjName']: r for r in reader}
        self.assertEqual(by_name['PlcTag']['Resolution'],'direct')
        self.assertEqual(by_name['InternalCounter']['Resolution'],'internal')
        self.assertEqual(by_name['IndirectTag']['Resolution'],'unresolved')
        tag_events = json.loads(by_name['PlcTag']['Events'])
        self.assertEqual(len(tag_events[0]['calls']),1)
        self.assertEqual(tag_events[0]['calls'][0]['functionName'],'SetBit')
        with (out/'TEXT_LISTS.csv').open(encoding='utf-8-sig',newline='') as stream:
            tl_reader = csv.DictReader(stream)
            self.assertNotIn('Language0', tl_reader.fieldnames)
            self.assertNotIn('EntryHandleType', tl_reader.fieldnames)
        with (out/'DISCRETE_ALARMS.csv').open(encoding='utf-8-sig',newline='') as stream:
            alarm_row, = csv.DictReader(stream)
            self.assertEqual(alarm_row['AcknowledgementReadBitNumber'], '')
            self.assertEqual(alarm_row['AcknowledgementWriteBitNumber'], '')
        from coordinator.ai_pack import _flex_events
        legacy_events = [
            dict(events=['ChangeValue'], calls=[
                dict(functionName='SetBit', arguments=[dict(name='PlcTag')]),
                dict(functionName=None, FunctionId=None, arguments=[]),
            ]),
            dict(events=[], calls=[dict(functionName=None, FunctionId=None, arguments=[])]),
            dict(events=[], calls=[]),
        ]
        self.assertEqual(_flex_events(legacy_events), ['ChangeValue → SetBit(PlcTag)'])

    def test_null_byteblob_and_type_0x18(self):
        from coordinator.winccflex_catalog import export_panel, winccflex_parse_completeness
        q = {f'Q{i:02}':[] for i in range(1,23)}
        q['Q01']=[dict(DeviceType='Demo.DeviceProxy_Test_V2')]
        q['Q06']=[obj(3,Language0='Кнопка',TextHashtable=frame([('ru-RU',text('<text>Кнопка</text>'))],17).hex())]
        q['Q15']=[obj(1,ObjName='Main',Number=1,ByteBlob=frame([]).hex())]
        q['Q16']=[
            # Default Rectangle with SQL NULL ByteBlob (no optional property bag).
            obj(2,ObjName='Rect_Default',HmiSubType='Rectangle',ParentId=uid(1),screenId=uid(1),
                Layer=0,LocationX=10,LocationY=20,SizeX=30,SizeY=40,ByteBlob=None),
            # Control with 0x18 ComponentInfoForScramble followed by Text caption.
            obj(4,ObjName='Key_F1',HmiSubType='Softkey',ParentId=uid(1),screenId=uid(1),
                Layer=-1,LocationX=0,LocationY=0,SizeX=20,SizeY=16,
                ByteBlob=frame([
                    ('ComponentInfoForScramble', b'\x18'+string('Siemens.Simatic.Hmi.Utah.GraphX.HmiScreenItem')),
                    ('Text', b'\x13'+i32(103)+UUID(int=3).bytes_le),
                ]).hex()),
        ]
        q['Q19']=[basic(1,None,'Main',101),basic(2,1,'Rect_Default',102),basic(3,4,'Caption',103),basic(4,1,'Key_F1',102)]
        out = self.ws/'null_and_0x18'
        result = export_panel(q,dict(slug='demo',profile='Test',errors=[]),
                              dict(expected_items=2,sessions=[-1],attach_mode='ATTACH'),out)
        self.assertEqual(result['parse_errors'],[])
        self.assertEqual(winccflex_parse_completeness(result),'COMPLETE')
        screen = json.loads(next((out/'screens').glob('*.json')).read_bytes())
        by_name = {c['ObjName']: c for c in screen['controls']}
        self.assertEqual(by_name['Rect_Default']['properties'], {})
        self.assertEqual(by_name['Key_F1']['properties']['ComponentInfoForScramble'],
                         'Siemens.Simatic.Hmi.Utah.GraphX.HmiScreenItem')
        self.assertEqual(by_name['Key_F1']['captions']['Text']['ru-RU']['text'], 'Кнопка')

        # Non-null empty ByteBlob ('') must still fail decode_blob and mark PARTIAL.
        q['Q16'][0]['ByteBlob'] = ''
        bad = self.ws/'empty_non_null'
        bad_result = export_panel(q,dict(slug='demo',profile='Test',errors=[]),
                                  dict(expected_items=2,sessions=[-1],attach_mode='ATTACH'),bad)
        self.assertEqual(winccflex_parse_completeness(bad_result),'PARTIAL')
        self.assertEqual([e['stage'] for e in bad_result['parse_errors']], ['ByteBlob'])


class Queue(Example):
    def test_scopes(self):
        from coordinator.store import JobStore
        from coordinator.files import digest
        from factory_desktop.services.operator_jobs import add_projects
        _create_plc_station_and_blocks(self.src)
        _create_starter_database(self.src)
        path=self.src/'Demo.s7p'
        path.write_bytes(b'demo')
        folder=self.src/'HmiEs/PROJECT_1'
        folder.mkdir(parents=True)
        (folder/'PROJECT_1.hmi').write_bytes(header(782))
        for scope, wanted in [('plc_only','P'),('starter_only','S'),('winccflex_only','W'),
                              ('plc_and_starter','PS'),('plc_and_winccflex','PW'),
                              ('starter_and_winccflex','SW'),('plc_and_starter_and_winccflex','PSW')]:
            ws=self.ws/scope
            ws.mkdir()
            meta=dict(identity_scope='PROJECT_ONLY',classic_route='LEGACY_ORIGINAL',com_log_path=str(path),
                      classic_kind='PLC_AND_STARTER',has_starter=True,starter_ready=True,has_wincc_flex=True,
                      winccflex_ready=True,starter_scope=scope)
            row=dict(id='local_'+uid(1),project_uuid=uid(1),name='Demo',path=str(path),family='CLASSIC',
                     format='STEP7_CLASSIC',version='CLASSIC_INSTALLED',source_hash=digest(path),
                     ready='P' in wanted,metadata=meta)
            add_projects(ws,[row],destination=str(self.dest),classic_mode='full',sources=[str(self.src)])
            with JobStore(ws) as store:
                sources=[store.request(j['job_id'])['source'] for j in store.list_jobs(10)]
            self.assertEqual({s['format'] for s in sources},
                             {dict(P='STEP7_CLASSIC',S='STARTER',W='WINCC_FLEXIBLE')[c] for c in wanted})
            self.assertEqual(len({s['container_manifest_sha256'] for s in sources if s.get('container_manifest_sha256')} or {None}),1)

    def test_link_conflict(self):
        from factory_desktop.services.pack_sources import find_classic_starter_pairs
        def pack(i,env,h):
            source=dict(path=str(self.src/'Demo.s7p'),container_manifest_sha256=h*64)
            return dict(project_pack_id=uid(i),environment=env,versions=[dict(metadata=dict(legacy_source=source))])
        projects=[pack(1,'STEP7_CLASSIC','a'),pack(2,'STARTER','a'),pack(3,'WINCC_FLEXIBLE','a')]
        self.assertEqual(len(find_classic_starter_pairs(projects)['pairs'][0]['member_project_pack_ids']),3)
        for group in (projects+[pack(4,'WINCC_FLEXIBLE','a')],projects[:2]+[pack(3,'WINCC_FLEXIBLE','b')]):
            result=find_classic_starter_pairs(group)
            self.assertEqual(result['pairs'],[])
            self.assertEqual(len(result['ambiguous']),1)


class Library(Example):
    def test_partial_diff(self):
        from factory_desktop.services.pack_compare import winccflex_semantic_diff as diff
        member='panels/a/HMI_TAGS.csv'
        a='TagId,Address,IsUpToDate\n1,M1.0,True\n2,M2.0,True\n'
        b='TagId,Address,IsUpToDate\n1,M1.1,False\n'
        change=diff(member,a,b,after_complete=False)
        for word in ('M1.1','Нет наблюдения (неполная выгрузка)','Служебные'):
            self.assertIn(word,change)
        self.assertIn('КОНФЛИКТ КЛЮЧА',diff(member,a,b+'1,M2.2,True\n'))
        child=dict(Id=uid(2),LocationX=2)
        doc=dict(Id=uid(1),controls=[child,child])
        self.assertIn('КОНФЛИКТ КЛЮЧА',diff('screens/x.json',json.dumps(doc),json.dumps(doc)))

    def test_receipt_to_chat(self):
        from coordinator import pack_index, mcp_server, winccflex_export as export
        from coordinator.winccflex_readiness import READINESS, SCHEMA, machine_fingerprint, winccflex_bridge_pin
        from coordinator.files import atomic_json
        from coordinator.client import submit
        from coordinator.store import JobStore
        from coordinator.runner import run_next
        from coordinator.cli import adapter_for
        from coordinator.pack_catalog import initialise
        from factory_desktop.services.pack_sources import scan_saved_packs,register_saved_packs
        from factory_desktop.services.pack_version import load_saved_version
        from factory_desktop.services.pack_payloads import index_objects
        from factory_desktop.services.preview import preview_raw
        from coordinator.ai_pack import export_ai_pack

        def worker(work,*args):
            folder=work/'copy/0'
            folder.mkdir()
            q={f'Q{i:02}':[] for i in range(1,23)}
            q.update(Q01=[dict(DeviceType='Demo.DeviceProxy_Demo_V2')],Q02=[dict(ObjName='Demo')],
                     Q07=[obj(70,ObjName='ConnectionDemo',Driver='DemoDriver')],
                     Q08=[dict(TagId=uid(8),ObjName='SignalDemo',ConnectionId=uid(70),connectionName='ConnectionDemo',Address='M 1.0'),
                          dict(TagId=uid(9),ObjName='InternalOnlyTag',dataType='Int.Internal')],
                     Q11=[obj(4,MessageNumber=44,TriggerTagId=uid(8),DefaultTextId=uid(3))],
                     Q13=[dict(Id=uid(30),ObjName='ModeList',rangeId=uid(31),RangeFrom='2',RangeTo='2',RangeType='16',ListRange='Decimal',kind='text',textId=uid(35)),
                          dict(Id=uid(30),ObjName='ModeList',rangeId=uid(32),RangeFrom='0',RangeTo='0',RangeType='16',ListRange='Decimal',kind='text',textId=uid(33)),
                          dict(Id=uid(30),ObjName='ModeList',rangeId=uid(33),RangeFrom='1',RangeTo='1',RangeType='16',ListRange='Decimal',kind='text',textId=uid(34)),
                          dict(Id=uid(39),ObjName='StateList',rangeId=uid(38),RangeFrom='0',RangeTo='1',RangeType='16',ListRange='Decimal',kind='text',textId=uid(33))],
                     Q06=[obj(3,TextHashtable=frame([('ru-RU',text('<text>AlarmDemo</text>'))],17).hex()),
                          obj(33,TextHashtable=frame([('ru-RU',text('<text>Zero</text>'))],17).hex()),
                          obj(34,TextHashtable=frame([('ru-RU',text('<text>One</text>'))],17).hex()),
                          obj(35,TextHashtable=frame([('ru-RU',text('<text>Two</text>'))],17).hex())],
                     Q14=[obj(20,ObjName='Program',body=f'SmartTags(${uid(8)}$.Tag.HmiTag$4$10$SignalDemo$)')],
                     Q15=[obj(1,ObjName='ScreenDemo',Number=1,ByteBlob=frame([]).hex())],
                     Q17=[obj(40,ownerId=uid(8),HmiSubType='EventScript',ByteBlob=frame([('ParentProperties',b'\x12'+i32(1)+text('ChangeValue'))]).hex())],
                     Q18=[dict(dynamicId=uid(40),entryId=uid(45),callPos=0,FunctionId=uid(7),functionName='SetBit',HmiObjectValueId=uid(8)),
                          dict(dynamicId=uid(40),entryId=uid(46),callPos=1,FunctionId=None,functionName=None,HmiSystemFunctionNumber=None,userScriptId=None)],
                     Q19=[basic(7,None,'SetBit',100),basic(8,None,'SignalDemo',108),basic(9,None,'InternalOnlyTag',108)])
            for key,rows in q.items():
                (folder/(key+'.jsonl')).write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf-8')
            return dict(cleanup_proven=True,panels=[dict(slug='panel_single',ok=True,sessions=[-1],
                        expected_items=0,attach_mode='ATTACH',rows={k:len(v) for k,v in q.items()})])
        atomic_json(self.ws/READINESS,dict(schema=SCHEMA,major=12,version='12',instance='LOCAL',ok=True,
                    cleanup_proven=True,bridge_pin=winccflex_bridge_pin(),machine_fingerprint=machine_fingerprint()))
        req=export.winccflex_request(dict(path=self.hmi),self.ws,self.dest)
        submit(req,self.ws)
        with patch('coordinator.winccflex_readiness.running_instances',return_value=['LOCAL']), \
                patch.object(export,'_worker',worker), JobStore(self.ws) as store:
            run_next(store,lambda r:adapter_for(self.ws,r))
            status=store.status(req['request_id'])
            self.assertEqual(status['state'],'SUCCEEDED',status['details'])
            self.assertEqual(status['details']['delivery_status'],'VERIFIED')
        from factory_desktop.services.job_details import describe_job
        details=describe_job(self.ws,req['request_id'])
        self.assertEqual(details['environment'],'WinCC flexible 2008')
        self.assertEqual(details['counts']['scripts'],1)
        self.assertFalse(details['technical_status']['evidence_error'])
        catalog=initialise(self.dest,allow_existing=True)
        register_saved_packs(catalog,scan_saved_packs(self.ws,self.dest))
        pack,=catalog.list_projects_with_versions()
        v=pack['versions'][0]
        self.assertEqual(v['completeness'],'COMPLETE')
        args=(self.ws,pack,v,[],self.dest)
        lazy=load_saved_version(*args,lazy=True)
        self.assertTrue(lazy['deferred'])
        self.assertIn('Аварии',str(lazy['artifacts']))
        raws=load_saved_version(*args)['raws']
        script=next(r for r in raws if r['metadata']['winccflex_member'].endswith('.vbs'))
        self.assertIn('SmartTags',preview_raw(script,workspace=self.ws)['text'])
        selections=[dict(project_pack_id=pack['project_pack_id'],version_id=v['version_id'])]
        objs=list(index_objects(catalog,selections,self.ws))
        self.assertTrue(any(o['logical_object_id'].endswith('.vbs') and o['logical_object_id'].startswith('winccflex/') for o in objs))
        manifest=pack_index.build_index(catalog,selections,objs)
        pack_index.activate_index(catalog,manifest['index_id'])
        service=mcp_server.FactoryExporterService(mcp_server.LibraryResolver(library_path=self.dest))
        for alias,needle in [('hmi_tags','SignalDemo'),('screens','ScreenDemo'),('hmi_alarms','AlarmDemo'),
                             ('vbscripts','SmartTags'),('connections','DemoDriver'),('text_lists','TEXT_LISTS.csv')]:
            self.assertTrue(service.find_siemens_objects(dict(siemens_type=alias,name_filter=needle))['items'],alias)
        self.assertTrue(service.search_index(dict(query='SmartTags',kind='VBS'))['hits'])
        dest=Path(export_ai_pack(catalog,self.root/'chat',projects=[pack['project_pack_id']],mode='full')['destination'])
        for prefix,term in [('01','DemoDriver'),('05','SignalDemo'),('07','AlarmDemo'),('07','ScreenDemo'),('07','SmartTags("SignalDemo")'),('08','SignalDemo'),('08','InternalOnlyTag')]:
            self.assertIn(term,next(dest.glob(prefix+'_*.md')).read_text(encoding='utf-8-sig'))
        xref_md = next(dest.glob('05_*.md')).read_text(encoding='utf-8-sig')
        screens_md = next(dest.glob('07_*.md')).read_text(encoding='utf-8-sig')
        tags_md = next(dest.glob('08_*.md')).read_text(encoding='utf-8-sig')
        self.assertNotIn('InternalOnlyTag', xref_md)
        self.assertIn('Текстовые списки (`TextList`, 2 шт.)', screens_md)
        self.assertIn('`0`=ru-RU Zero; `1`=ru-RU One; `2`=ru-RU Two', screens_md)
        self.assertNotIn('None()', screens_md)
        self.assertNotIn('None()', tags_md)
        self.assertNotIn('· None · ? →', screens_md)
        with self.assertRaises(ValueError):
            receipt=json.loads((self.ws/status['details']['receipt']['path']).read_bytes())
            export.audit_winccflex(self.ws,dict(receipt['result'],outcome='PARTIAL'),req)
        Path(script['path']).write_bytes(b'tamper')
        self.assertTrue(preview_raw(script,workspace=self.ws).get('error'))
        receipt=json.loads((self.ws/status['details']['receipt']['path']).read_bytes())
        with self.assertRaises(ValueError):
            export.audit_winccflex(self.ws,receipt['result'],req)


class Safety(Example):
    def test_interruption_requires_original_instance_and_proof(self):
        from coordinator.winccflex_export import winccflex_request
        from coordinator.store import JobStore
        from coordinator.recovery import review_winccflex_cleanup
        from coordinator.client import submit
        from coordinator.intake import ingest
        req=winccflex_request(dict(path=self.hmi),self.ws,self.dest)
        job=req['request_id']
        submit(req,self.ws)
        with JobStore(self.ws) as store:
            ingest(store)
            store.transition(job,'PREPARING',cleanup_proven=False)
            store.transition(job,'RUNNING',native_launch_attempted=True,winccflex_sql_instance='LOCAL')
        copy=self.ws/'work/winccflex'/job/'copy'
        copy.mkdir(parents=True)
        with patch('coordinator.winccflex_readiness.check_instance',return_value=dict(cleanup_proven=False)):
            self.assertFalse(review_winccflex_cleanup(self.ws,job))
            self.assertTrue(copy.exists())
        with patch('coordinator.winccflex_readiness.check_instance',return_value=dict(cleanup_proven=True)):
            self.assertTrue(review_winccflex_cleanup(self.ws,job))
            self.assertFalse(copy.exists())
        with JobStore(self.ws) as store:
            self.assertEqual(store.status(job)['state'],'INTERRUPTED')
            self.assertTrue(store.status(job)['cleanup_proven'])

    def test_flex_diagnostics(self):
        from factory_desktop.services.job_diagnostics import diagnose_job
        status=dict(state='PARTIAL',details=dict(winccflex_counts=dict(panels=1)))
        self.assertEqual(diagnose_job(status)['category'],'winccflex_partial')
        for message,category in [('WINCCFLEX_NO_SQL_INSTANCE','environment'),('WINCCFLEX_SQL_5120','attach'),
                                 ('WINCCFLEX_SQL_948','version'),('WINCCFLEX_DETACH_UNPROVEN','cleanup')]:
            self.assertEqual(diagnose_job(dict(state='FAILED',details=dict(error=message)))['category'],'winccflex_'+category)

    def test_appearance(self):
        from coordinator.winccflex_blob import decode_blob, HEADER
        def cls(i,fields,types,codes):
            return (b'\x05'+i32(i)+string('Synthetic')+i32(len(types))+
                    b''.join(string(f) for f in fields.split())+bytes(types)+codes+i32(1))
        rule=cls(1,'range rangeFrom rangeTo foreColor backColor flashingType correspondingGridAppearanceDataID',
                 [0,0,0,4,4,4,0],bytes([1,8,8])+(string('Color')+i32(1))*3+b'\x08')
        color=cls(2,'name value knownColor state',[1,0,0,0],bytes([9,7,7]))
        flash=cls(4,'value__',[0],b'\x08')
        value=b'\x0a'+pack('<qhh',123,4,2)
        buf=(HEADER+b'\x0c'+i32(1)+string('Demo')+rule+b'\x01'+i32(-2)+i32(5)+
             color+value+b'\x01'+i32(3)+i32(2)+value+flash+i32(1)+i32(9)+b'\x0b')
        def decode(stream):
            return decode_blob(frame([('AppearanceDescriptions',b'\x12'+i32(1)+b'\xfe'+i32(len(stream))+stream)]))
        result=decode(buf)['AppearanceDescriptions'][0]
        self.assertEqual(result['backColor']['value'],123)
        self.assertEqual(result['rangeFrom'],-2)
        self.assertEqual(result['flashingType'],1)
        with self.assertRaises(ValueError):
            decode(buf[:-1])


    def test_prelaunch_failure_keeps_cleanup(self):
        from coordinator.winccflex_export import winccflex_request,execute_winccflex
        req=winccflex_request(dict(path=self.hmi),self.ws,self.dest)
        events=[]
        with patch('coordinator.winccflex_export.validate_winccflex_environment',
                   return_value=dict(major=12,instance='LOCAL',version='12')), \
             patch('coordinator.winccflex_export._worker',side_effect=RuntimeError('WINCCFLEX_MEMORY_HEADROOM_REQUIRED')):
            with self.assertRaisesRegex(RuntimeError,'MEMORY'):
                execute_winccflex(self.ws,req,lambda **d:events.append(d),lambda:False)
        self.assertFalse(any(d.get('native_launch_attempted') for d in events))
        self.assertFalse((self.ws/'work/winccflex'/req['request_id']).exists())


class AdditionalChecks(Example):
    def test_standalone_scan_without_com_or_sql(self):
        from factory_desktop.ui.projects import project_rows
        from factory_desktop.ui.project_dialogs import _composition_summary
        (self.src/'Old.backup.backup.hmi').write_bytes(header(782))
        (self.src/'Old.backup1.hmi').write_bytes(header(782))
        (self.src/'Odd.backup_old.hmi').write_bytes(header(611))
        with patch('subprocess.run',side_effect=AssertionError):
            for major in (11,12,16):
                cap=dict(winccflex=dict(available=True,static_ready=True,major=major))
                scan=browser.scan_projects(self.ws,[self.src],self.dest,capabilities=cap)
                row,=project_rows(scan['projects'])
                self.assertEqual(row['ready'],major>=12)
                self.assertEqual(row['environment_label'],'WinCC flexible 2008')
                self.assertEqual(project_environments(row),('WinCC',))
                self.assertIn('Single',_composition_summary(row))
                self.assertTrue(any('Odd.backup_old' in w for w in scan['warnings']))
                self.assertFalse(any('Old.backup1' in w for w in scan['warnings']))

    def test_cached_readiness_refresh_updates_without_disk_rescan(self):
        from factory_desktop.services.project_sources import scan_configured_sources
        cfg = dict(sources=[str(self.src)], destination=str(self.dest), mode='local')
        blocked_cap = dict(winccflex=dict(available=True, static_ready=False, major=12, reasons=['Проверьте среду']))
        first = scan_configured_sources(self.ws, cfg, capabilities=blocked_cap)
        self.assertEqual(len(first['projects']), 1)
        self.assertFalse(first['projects'][0]['ready'])
        ready_cap = dict(winccflex=dict(available=True, static_ready=True, major=12, version='12.0.5000.0'))
        with patch('factory_desktop.services.project_sources.scan_projects', side_effect=AssertionError('unexpected disk scan')):
            updated = scan_configured_sources(self.ws, cfg, only_sources=[], capabilities=ready_cap)
        self.assertEqual(len(updated['projects']), 1)
        self.assertTrue(updated['projects'][0]['ready'])

    def test_portable_lazy_preview_rechecks_pins(self):
        from coordinator.files import atomic_json,digest
        from coordinator.pack_catalog import initialise
        from coordinator.winccflex_export import SUMMARY
        from coordinator.winccflex_catalog import TABLES
        from factory_desktop.services.pack_version import load_saved_version
        from factory_desktop.services.preview import preview_raw
        from factory_desktop.ui.raw_browser import _object_type
        from uuid import uuid4
        catalog=initialise(self.dest,allow_existing=True)
        pid=catalog.register_project('Demo','WINCC_FLEXIBLE',dict(source='demo'))['project_pack_id']
        vid=str(uuid4())
        root=self.dest/'Transfer'
        root.mkdir()
        panel=dict(slug='demo',station='Test',languages={},screens=[],scripts=[],parse_completeness='COMPLETE')
        summary=dict(schema=SUMMARY,panels=[panel],counts=dict(tags=1,alarms=0),parse_completeness='COMPLETE')
        data={'WINCCFLEX_SUMMARY.json':json.dumps(summary),'WINCCFLEX_EXPORT_STATUS.json':'{}',
              'panels/demo/SCRIPTS.json':'[]'}
        data.update({'panels/demo/'+table+'.csv':'ObjName\nSignal\n' for table in TABLES})
        refs=[]
        for name,content in data.items():
            logical='state/jobs/winccflex/'+vid+'/'+name
            path=root/'payload'/logical
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(content,encoding='utf-8')
            refs.append(dict(path=path.relative_to(root).as_posix(),relative_path=logical,
                             sha256=digest(path),bytes=path.stat().st_size))
        file=root/'manifest.json'
        atomic_json(file,dict(schema='factory-portable-raw-v1',version_id=vid,files=refs))
        locator=dict(kind='portable_bundle',manifest_path=file.relative_to(self.dest).as_posix(),manifest_sha256=digest(file))
        catalog.add_version(pid,'1'*64,locator,'2026-01-01T00:00:00Z',sum(r['bytes'] for r in refs),
                            'VERIFIED','COMPLETE',version_id=vid)
        pack,=catalog.list_projects_with_versions()
        args=(self.ws,pack,pack['versions'][0],[],self.dest)
        lazy=load_saved_version(*args,lazy=True)
        nodes=list(lazy['artifacts'][pid])
        while nodes:
            node=nodes.pop()
            self.assertEqual(_object_type(node,node['preview'],''),'HMI')
            nodes.extend(node['children'])
        tag=next(r for r in load_saved_version(*args)['raws'] if r['metadata']['winccflex_member'].endswith('HMI_TAGS.csv'))
        self.assertIn('Signal',preview_raw(tag,workspace=self.ws)['text'])
        p=Path(tag['path'])
        p.write_bytes(p.read_bytes().replace(b'Signal',b'Edited'))
        self.assertTrue(preview_raw(tag,workspace=self.ws).get('error'))
        (root/refs[0]['path']).write_text('{}',encoding='utf-8')
        with self.assertRaises(ValueError):
            load_saved_version(*args,lazy=True)

    def test_malformed_nested_property_stays_local(self):
        from coordinator.winccflex_catalog import export_panel
        from coordinator.winccflex_blob import text_value
        with self.assertRaises(ValueError):
            text_value('<text')
        q={f'Q{i:02}':[] for i in range(1,23)}
        q['Q01']=[dict(DeviceType='Demo.DeviceProxy_Test_V2')]
        q['Q15']=[obj(2,ObjName='Demo',Number=1,ByteBlob=frame([]).hex())]
        q['Q17']=[obj(3,ownerId=uid(2),HmiSubType='EventScript',
                      ByteBlob=frame([('ParentProperties',b'\x05'+i32(1))]).hex())]
        result=export_panel(q,dict(slug='demo',errors=[]),dict(expected_items=0,sessions=[-1],attach_mode='ATTACH'),self.ws/'parsed')
        self.assertEqual(result['counts']['screens'],1)
        self.assertEqual(result['parse_completeness'],'PARTIAL')


class FlexInterface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import qt_cleanup
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_seven_scopes_in_each_theme(self):
        from PySide6.QtCore import Qt
        from factory_desktop.ui import motion
        from factory_desktop.ui.window import MainWindow
        from factory_desktop.ui.projects import project_rows
        self.addCleanup(motion.set_motion_enabled,motion._user_motion_enabled)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        with patch('factory_desktop.ui.window.APP_ROOT',root/'app'):
            w=MainWindow(root/'workspace',auto_load=False)
        self.addCleanup(w.close)
        w.set_animations(False)
        w.resize(980,680)
        w.show_page(1)
        w.show()
        p=dict(id='combined',family='CLASSIC',format='STEP7_CLASSIC',version='CLASSIC_INSTALLED',
               path=str(root/'Demo.s7p'),ready=True,
               metadata=dict(classic_kind='PLC_AND_STARTER',has_plc=True,has_starter=True,has_wincc_flex=True,
                             wincc_flex_projects=[dict(station='Station',model='Demo',version='V2')]))
        rows=project_rows([p])
        self.assertEqual(rows[0]['environment_label'],'Simatic Manager + STARTER + WinCC flex')
        w.project_model.replace(rows)
        w.filter_projects()
        w.project_inspector_toggle.click()
        idx=w.project_proxy.index(0,0)
        w.project_table.setCurrentIndex(w.project_proxy.index(0,1))
        w.project_proxy.setData(idx,Qt.CheckState.Checked,Qt.ItemDataRole.CheckStateRole)
        w.update_project_diagnostics()
        for theme in ('light','dark','hybrid'):
            w.set_theme(theme)
            self.app.processEvents()
            self.assertIn('Station · Demo · V2',w.project_inspector.details_text())
            self.assertFalse(w.project_inspector.winccflex_button.isHidden())
            self.assertTrue(w.starter_scope.isEnabled())
            self.assertEqual(w.starter_scope.count(),7)
            self.assertEqual(w.starter_scope.currentData(),'plc_and_starter_and_winccflex')
            self.assertTrue(w.starter_scope.geometry().right()<w.export_selected_button.geometry().left())
            self.assertTrue(all(b.isChecked() for b in w.starter_scope.buttons.values()))
        # Toggle chips directly: uncheck starter -> plc_and_winccflex; uncheck plc -> winccflex_only; last chip stays on.
        w.starter_scope.buttons['starter'].click()
        self.assertEqual(w.starter_scope.currentData(),'plc_and_winccflex')
        w.starter_scope.buttons['plc'].click()
        self.assertEqual(w.starter_scope.currentData(),'winccflex_only')
        w.starter_scope.buttons['winccflex'].click()
        self.assertEqual(w.starter_scope.currentData(),'winccflex_only')
        self.assertTrue(w.starter_scope.buttons['winccflex'].isChecked())

    def test_winccflex_raw_preview_and_jobs_label(self):
        from factory_desktop.ui.jobs_v01 import environment
        from factory_desktop.services.winccflex_raw import format_winccflex_csv, parse_winccflex_json
        from factory_desktop.ui.raw_preview import RawPreview

        self.assertEqual(environment(dict(source_format='WINCC_FLEXIBLE', exact_version='WINCC_FLEX_2008')),
                         'WinCC flexible 2008')
        # Curated CSV preview hides raw SQL GUID/empty columns and formats Folder/Events cleanly.
        cols = ['TagId','Folder','ObjName','dataType','connectionName','Address','NormalizedAddress','Resolution',
                'ParentId','DataTypeType','ConnectableSymbolId','Events','Limits']
        rows = [[uid(1),'Proj/Panel/Communication/HmiTagFolder/Drive','Speed','Int','PLC','DB 10 DBW 2','DB10.DBW2',
                 'direct',uid(2),'1926864091','00000000-0000-0000-0000-000000000000',
                 json.dumps([dict(events=['ChangeValue'],calls=[dict(functionName='SetBit',arguments=[dict(name='Run')]),
                                                                dict(functionName=None,FunctionId=None,arguments=[])])]),
                 '[]']]
        c_cols, c_rows, hidden = format_winccflex_csv('panels/p1/HMI_TAGS.csv', cols, rows)
        self.assertGreaterEqual(hidden, 5)
        self.assertIn('Имя тега', c_cols)
        self.assertNotIn('TagId', c_cols)
        self.assertNotIn('ParentId', c_cols)
        self.assertEqual(c_rows[0][c_cols.index('Папка')], 'Drive')
        self.assertEqual(c_rows[0][c_cols.index('События')], 'ChangeValue → SetBit(Run)')

        # Screen JSON renders both visual canvas and control table (never blank).
        screen_doc = {
            'Id': uid(1), 'ObjName': 'MainScreen', 'Number': 1, 'HmiSubType': 'ScreenView',
            'controls': [{
                'Id': uid(2), 'ObjName': 'BtnStart', 'HmiSubType': 'Button',
                'LocationX': 10, 'LocationY': 20, 'SizeX': 120, 'SizeY': 40,
                'captions': {'Text': {'ru-RU': {'text': 'Пуск'}, 'en-US': {'text': 'Start'}}},
                'bindings': [{'tags': [{'Id': uid(8), 'name': 'StartTag'}]}],
                'events': [{'events': ['Press'], 'calls': [{'functionName': 'SetBit', 'arguments': [{'name': 'StartTag'}]}]}],
                'animations': [], 'controls': [],
            }],
        }
        smart = parse_winccflex_json(json.dumps(screen_doc), 'panels/p1/screens/Main.json',
                                     {'screen_width': 320, 'screen_height': 240})
        self.assertTrue(smart['hmi_screen'])
        self.assertEqual(len(smart['hmi_canvas']['items']), 1)
        self.assertEqual(smart['hmi_canvas']['languages'], ['en-US', 'ru-RU'])
        self.assertEqual(len(smart['rows']), 1)

        # Summary & status JSON produce structured views.
        summary_smart = parse_winccflex_json(
            json.dumps({'parse_completeness': 'COMPLETE', 'counts': {'panels': 1, 'tags': 10, 'alarms': 2, 'screens': 3, 'controls': 5, 'scripts': 1, 'connections': 1},
                        'panels': [{'slug': 'p1', 'station': 'OP', 'device_profile': 'TP', 'languages': {'0': 'ru-RU'}, 'counts': {'tags': 10}, 'parse_completeness': 'COMPLETE'}]}),
            'WINCCFLEX_SUMMARY.json',
        )
        self.assertEqual(len(summary_smart['rows']), 1)
        status_smart = parse_winccflex_json(
            json.dumps({'parse_completeness': 'COMPLETE', 'sql_version': '12.0', 'cleanup_proven': True, 'source_unchanged': True, 'parse_errors': []}),
            'WINCCFLEX_EXPORT_STATUS.json',
        )
        self.assertIn('Ошибок разбора не обнаружено', status_smart['message'])

        # Smoke-render screen smart preview inside RawPreview widget.
        pv = RawPreview()
        self.addCleanup(pv.close)
        pv.show_artifact(
            {'name': '1 · MainScreen', 'path': 'Main.json', 'metadata': {'winccflex_member': 'panels/p1/screens/Main.json'}},
            {'path': 'Main.json', 'format': 'JSON', 'text': json.dumps(screen_doc), 'smart': smart, 'binary': False},
        )
        self.app.processEvents()
        self.assertFalse(pv._tia_header.isHidden())
        self.assertIn('Экран HMI', pv._tia_header_meta._full_text)

    def test_winccflex_version_switch_preserves_selection_and_settings_pill(self):
        from factory_desktop.ui.raw_browser import RawBrowser
        from factory_desktop.ui.window import MainWindow
        from test_raw_lazy_ui import Deferred
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        rb = RawBrowser(root, Deferred())
        self.addCleanup(rb.close)

        def make_tree(vid):
            raw = dict(id=vid+':panels/p1/HMI_TAGS.csv', project_id='p', name='Теги',
                       path=str(root/'HMI_TAGS.csv'), metadata=dict(winccflex_member='panels/p1/HMI_TAGS.csv'))
            leaf = dict(id=raw['id'], kind='block', name='Теги', preview=raw, children=[])
            panel = dict(id=vid+':panels/p1/', kind='hmi', name='Panel_1', preview=dict(title='Panel_1'), children=[leaf])
            summary = dict(id=vid+':summary', kind='hmi', name='WinCC flexible 2008 · Demo',
                           preview=dict(title='Demo'), children=[panel])
            return [dict(id='p', name='Demo', format='WINCC_FLEXIBLE', project_pack_id='pack1')], [raw], {'p': [summary]}

        p1, r1, a1 = make_tree(uid(101))
        rb.set_catalog(p1, r1, a1, pack_display_name='Demo')
        self.assertTrue(rb.select_raw(r1[0]['id']))
        self.assertEqual(rb.selected_raw()['metadata']['winccflex_member'], 'panels/p1/HMI_TAGS.csv')

        # Switch to a new version (different UUID prefix) -> selection must stay on the matching leaf.
        p2, r2, a2 = make_tree(uid(202))
        rb.set_catalog(p2, r2, a2, pack_display_name='Demo')
        self.assertEqual(rb.selected_raw()['id'], r2[0]['id'])
        self.assertEqual(rb.selected_raw()['metadata']['winccflex_member'], 'panels/p1/HMI_TAGS.csv')

        # Settings card displays both SQL Server instance and version when ready.
        with patch('factory_desktop.ui.window.APP_ROOT', root/'app'):
            w = MainWindow(root/'ws', auto_load=False)
        self.addCleanup(w.close)
        w.apply_snapshot(dict(
            projects=[], raws=[], errors=[], warnings=[],
            capabilities=dict(winccflex=dict(static_ready=True, available=True, instance='SQL2014LOCAL', version='12.0.5000.0')),
        ))
        self.assertEqual(w.winccflex_environment_pill.text(), 'SQL2014LOCAL · 12.0.5000.0')
