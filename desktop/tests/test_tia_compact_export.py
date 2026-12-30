"""End-to-end synthetic tests for alternative COMPACT TIA Portal export profile."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup  # noqa: F401
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from coordinator.ai_pack import export_ai_pack, parse_hmi_tag_table, parse_plc_tag_table
from coordinator.contracts import TIA_EXPORT_MODES, validate_request
from coordinator.files import digest
from coordinator.pack_catalog import initialise
from coordinator.pack_index import build_index
from coordinator.store import JobStore
from coordinator.tia_v17 import project_request_v17
from coordinator.tia_xml_attempts import instrument_worker, read_attempts
from factory_desktop.services.coordinator_jobs import bound_project_request
from factory_desktop.services.job_details import describe_job
from factory_desktop.services.pack_payloads import index_objects
from factory_desktop.ui.projects import project_rows
from factory_desktop.ui.tables import RECORD_ROLE
from factory_desktop.ui.window import MainWindow

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'native/KT4_BULK_FIRST_0.2_CONTINUATION/src'
CSC = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'

COMPACT_CSHARP_FIXTURE = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Web.Script.Serialization;

namespace Siemens.Engineering.SW.Tags {
    public class PlcTag {
        public string Name { get; set; }
        public void Export(FileInfo f) { File.WriteAllText(f.FullName, "<Document><SW.Tags.PlcTag/></Document>"); }
    }
    public class PlcTagTable {
        public string Name { get; set; }
        public bool FailExport { get; set; }
        public List<PlcTag> Tags { get; set; }
        public void Export(FileInfo f) {
            if (FailExport) throw new IOException("simulated-table-failure");
            File.WriteAllText(f.FullName, "<Document><SW.Tags.PlcTagTable/></Document>");
        }
    }
}
namespace Siemens.Engineering.Hmi.Tag {
    public class Tag {
        public string Name { get; set; }
        public void Export(FileInfo f) { File.WriteAllText(f.FullName, "<Document><Hmi.Tag.Tag/></Document>"); }
    }
    public class TagTable {
        public string Name { get; set; }
        public List<Tag> Tags { get; set; }
        public void Export(FileInfo f) { File.WriteAllText(f.FullName, "<Document><Hmi.Tag.TagTable/></Document>"); }
    }
}
namespace Siemens.Engineering.Hmi.Globalization {
    public class MultiLingualGraphic {
        public string Name { get; set; }
        public void Export(FileInfo f) { File.WriteAllText(f.FullName, "<Document><Graphic/></Document>"); }
    }
}
namespace Siemens.Engineering.Hmi.Cycle {
    public class Cycle {
        public string Name { get; set; }
        public void Export(FileInfo f) { File.WriteAllText(f.FullName, "<Document><Cycle/></Document>"); }
    }
}
namespace Siemens.Engineering.Hmi.Screen {
    public class Screen {
        public string Name { get; set; }
        public void Export(FileInfo f) { File.WriteAllText(f.FullName, "<Document><Hmi.Screen.Screen/></Document>"); }
    }
}
namespace FakeRoot {
    using Siemens.Engineering.SW.Tags;
    using Siemens.Engineering.Hmi.Tag;
    using Siemens.Engineering.Hmi.Globalization;
    using Siemens.Engineering.Hmi.Cycle;
    using Siemens.Engineering.Hmi.Screen;
    public class ProjectRoot {
        public string Name { get; set; }
        public List<PlcTagTable> TagTables { get; set; }
        public List<TagTable> HmiTables { get; set; }
        public List<MultiLingualGraphic> Graphics { get; set; }
        public List<Cycle> Cycles { get; set; }
        public List<Screen> Screens { get; set; }
        public TagTable DefaultHmiTable { get; set; }
    }
    public class HmiContainer {
        public string Name { get; set; }
        public List<TagTable> TagTables { get; set; }
        public List<Cycle> Cycles { get; set; }
        public List<Screen> Screens { get; set; }
    }
    public class TopProject {
        public string Name { get; set; }
        public List<PlcTagTable> TagTables { get; set; }
        public List<MultiLingualGraphic> Graphics { get; set; }
        public HmiContainer ScreenFolder { get; set; }
    }
}
public class CompactContract {
    static Type T = typeof(KT4TiaLab.TiaWorker);
    static void Set(string name, object value) {
        T.GetField(name, BindingFlags.NonPublic | BindingFlags.Static).SetValue(null, value);
    }
    static object Get(string name) {
        return T.GetField(name, BindingFlags.NonPublic | BindingFlags.Static).GetValue(null);
    }
    static object Call(string name, params object[] args) {
        return T.GetMethod(name, BindingFlags.NonPublic | BindingFlags.Static).Invoke(null, args);
    }
    public static int Main(string[] args) {
        string dir = args[0];
        bool compact = args[1] == "COMPACT";
        Set("JobDir", dir);
        Set("DescriptorId", "d_fixture");
        Set("MaxObjects", 500);
        Set("MaxDepth", 24);
        Set("SoftwareOnly", false);
        Set("CompactProfile", compact);
        Set("Request", new Dictionary<string, object> { { "portal_generation", "17" } });
        Directory.CreateDirectory(Path.Combine(dir, "raw"));

        var plcTags = new List<Siemens.Engineering.SW.Tags.PlcTag> {
            new Siemens.Engineering.SW.Tags.PlcTag { Name = "Motor_M1" },
            new Siemens.Engineering.SW.Tags.PlcTag { Name = "Motor_M2" },
        };
        var fallbackTags = new List<Siemens.Engineering.SW.Tags.PlcTag> {
            new Siemens.Engineering.SW.Tags.PlcTag { Name = "Fallback_Tag" },
        };
        var hmiTags = new List<Siemens.Engineering.Hmi.Tag.Tag> {
            new Siemens.Engineering.Hmi.Tag.Tag { Name = "HMI_M1_Run" },
            new Siemens.Engineering.Hmi.Tag.Tag { Name = "HMI_M2_Run" },
        };
        var project = new FakeRoot.TopProject {
            Name = "SyntheticLine",
            TagTables = new List<Siemens.Engineering.SW.Tags.PlcTagTable> {
                new Siemens.Engineering.SW.Tags.PlcTagTable { Name = "MainTags", FailExport = false, Tags = plcTags },
                new Siemens.Engineering.SW.Tags.PlcTagTable { Name = "BrokenTable", FailExport = true, Tags = fallbackTags },
            },
            Graphics = new List<Siemens.Engineering.Hmi.Globalization.MultiLingualGraphic> {
                new Siemens.Engineering.Hmi.Globalization.MultiLingualGraphic { Name = "Arrow_Left" },
            },
            ScreenFolder = new FakeRoot.HmiContainer {
                Name = "HMI_1",
                TagTables = new List<Siemens.Engineering.Hmi.Tag.TagTable> {
                    new Siemens.Engineering.Hmi.Tag.TagTable { Name = "DriveTags", Tags = hmiTags },
                },
                Cycles = new List<Siemens.Engineering.Hmi.Cycle.Cycle> {
                    new Siemens.Engineering.Hmi.Cycle.Cycle { Name = "100 ms" },
                },
                Screens = new List<Siemens.Engineering.Hmi.Screen.Screen> {
                    new Siemens.Engineering.Hmi.Screen.Screen { Name = "01_Main" },
                },
            },
        };
        Call("Visit", project, "/Project", null, null, "owner_1", "prog_1", 0, "PROJECT");
        var summary = new Dictionary<string, object> {
            { "exclusions", Get("ProfileExclusions") },
            { "closure", Call("XmlAttemptClosure") },
        };
        File.WriteAllText(Path.Combine(dir, "summary.json"), new JavaScriptSerializer().Serialize(summary));
        return 0;
    }
}
'''


class TiaCompactWorkerTests(unittest.TestCase):
    @unittest.skipUnless(CSC.is_file(), 'Windows .NET Framework compiler required')
    def test_compact_mode_skips_duplicate_tags_and_boilerplate_with_lossless_fallback(self):
        original = (BASE / 'TiaWorker.cs').read_text(encoding='utf-8-sig')
        derived = instrument_worker(original)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            worker_cs = root / 'TiaWorker.cs'
            fixture_cs = root / 'Fixture.cs'
            exe = root / 'compact_contract.exe'
            worker_cs.write_text(derived, encoding='utf-8-sig')
            fixture_cs.write_text(COMPACT_CSHARP_FIXTURE, encoding='utf-8')
            compiled = subprocess.run(
                [str(CSC), '/nologo', '/target:exe', '/platform:x64',
                 '/reference:System.Web.Extensions.dll', '/reference:System.Xml.Linq.dll',
                 '/main:CompactContract', '/out:' + str(exe),
                 str(worker_cs), str(BASE / 'BulkFirst.cs'), str(BASE / 'LegacyV13Acceptance.cs'), str(fixture_cs)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)

            def run_mode(mode: str):
                out = root / mode.lower()
                out.mkdir()
                res = subprocess.run([str(exe), str(out), mode], capture_output=True, text=True, timeout=30)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                objs = [json.loads(line) for line in (out / 'objects.jsonl').read_text(encoding='utf-8-sig').splitlines() if line.strip()]
                events = [json.loads(line) for line in (out / 'events.jsonl').read_text(encoding='utf-8-sig').splitlines() if line.strip()]
                summary = json.loads((out / 'summary.json').read_text(encoding='utf-8-sig'))
                attempts = read_attempts((out / 'xml_export_attempts.jsonl').read_bytes(), summary['closure'])
                return objs, events, summary, attempts

            c_objs, c_events, c_summary, c_attempts = run_mode('COMPACT')
            f_objs, f_events, _f_summary, f_attempts = run_mode('FULL')

            c_exported = {o['name'] for o in c_objs if o.get('status') == 'EXPORTED'}
            f_exported = {o['name'] for o in f_objs if o.get('status') == 'EXPORTED'}

            # COMPACT exports tables, screens, AND falls back to individual tag when table export fails!
            self.assertEqual(c_exported, {'MainTags', 'Fallback_Tag', 'DriveTags', '01_Main'})
            # Duplicate tags covered by exported TagTables, graphics, and cycles are NOT exported in COMPACT.
            self.assertNotIn('Motor_M1', c_exported)
            self.assertNotIn('HMI_M1_Run', c_exported)
            self.assertNotIn('Arrow_Left', c_exported)
            self.assertNotIn('100 ms', c_exported)

            # FULL retains legacy export of every object.
            self.assertTrue({'MainTags', 'Motor_M1', 'Motor_M2', 'Fallback_Tag', 'DriveTags', 'HMI_M1_Run', 'Arrow_Left', '100 ms', '01_Main'}.issubset(f_exported))

            # Exclusions are explicitly recorded and XML attempt closure stays valid.
            ex = c_summary['exclusions']
            self.assertEqual(ex.get('plc_tag_tables_skip_child_tags'), 1)
            self.assertEqual(ex.get('hmi_tag_tables_skip_child_tags'), 1)
            self.assertEqual(ex.get('navigator:Graphics'), 1)
            self.assertEqual(ex.get('navigator:Cycles'), 1)
            self.assertTrue(c_attempts['complete'])
            self.assertTrue(f_attempts['complete'])

            # Micro-phases (PROPERTY_READ/ENUMERATE/etc.) do not flood events.jsonl.
            for evs in (c_events, f_events):
                self.assertFalse(any(e.get('phase') == 'PROPERTY_READ' for e in evs))
                self.assertTrue(any(e.get('phase') == 'EXPORT' for e in evs))


class TiaCompactContractAndConsumerTests(unittest.TestCase):
    def test_contracts_and_project_request_accept_tia_mode(self):
        self.assertEqual(TIA_EXPORT_MODES, ('compact', 'full'))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ap = root / 'Line.ap17'
            ap.write_bytes(b'tia')
            (root / 'System').mkdir()
            (root / 'System/PEData.plf').write_bytes(b'plf')
            row = {'format': 'TIA_PORTAL', 'version': '17', 'path': str(ap),
                   'name': 'Line', 'source_hash': digest(ap), 'identity_status': 'PROJECT_ONLY'}
            compact_req = bound_project_request(row, root / 'ws', tia_mode='compact')
            self.assertEqual(compact_req['source']['tia_mode'], 'compact')
            self.assertEqual(validate_request(compact_req), compact_req)

            full_req = project_request_v17(row, root / 'ws', tia_mode='full')
            self.assertEqual(full_req['source']['tia_mode'], 'full')

            bad = dict(compact_req, source={**compact_req['source'], 'tia_mode': 'invalid'})
            with self.assertRaisesRegex(ValueError, 'TIA_EXPORT_MODE'):
                validate_request(bad)

            # Non-TIA project rejects tia_mode.
            classic_row = {'format': 'STEP7_CLASSIC', 'path': str(root / 'p.s7p')}
            with self.assertRaisesRegex(ValueError, 'TIA_EXPORT_MODE'):
                bound_project_request(classic_row, root / 'ws', tia_mode='compact')

    def test_ai_pack_parses_tag_tables_and_deduplicates_legacy_mixed_exports(self):
        plc_table_xml = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Tags.PlcTagTable ID="0">
    <AttributeList><Name>Main_IO</Name></AttributeList>
    <ObjectList>
      <SW.Tags.PlcTag ID="1" CompositionName="Tags">
        <AttributeList>
          <DataTypeName>Bool</DataTypeName>
          <LogicalAddress>%Q0.0</LogicalAddress>
          <Name>Motor_M1_Cmd</Name>
        </AttributeList>
        <ObjectList>
          <MultilingualText ID="2" CompositionName="Comment">
            <ObjectList>
              <MultilingualTextItem ID="3" CompositionName="Items">
                <AttributeList><Culture>en-US</Culture><Text>Conveyor drive start</Text></AttributeList>
              </MultilingualTextItem>
            </ObjectList>
          </MultilingualText>
        </ObjectList>
      </SW.Tags.PlcTag>
    </ObjectList>
  </SW.Tags.PlcTagTable>
</Document>'''
        plc_solo_xml = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Tags.PlcTag ID="0">
    <AttributeList>
      <DataTypeName>Bool</DataTypeName>
      <LogicalAddress>%Q0.0</LogicalAddress>
      <Name>Motor_M1_Cmd</Name>
    </AttributeList>
  </SW.Tags.PlcTag>
</Document>'''
        hmi_table_xml = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Hmi.Tag.TagTable ID="0">
    <AttributeList><Name>Conveyor_HMI_Tags</Name></AttributeList>
    <ObjectList>
      <Hmi.Tag.Tag ID="1" CompositionName="Tags">
        <AttributeList>
          <Name>HMI_M1_Speed</Name>
          <LogicalAddress>DB10.DBD0</LogicalAddress>
          <LinearScaling>true</LinearScaling>
          <ScalingPlcLow>0</ScalingPlcLow><ScalingPlcHigh>1000</ScalingPlcHigh>
          <ScalingHmiLow>0</ScalingHmiLow><ScalingHmiHigh>50</ScalingHmiHigh>
        </AttributeList>
        <LinkList>
          <Connection><Name>PLC_1</Name></Connection>
          <DataType><Name>Real</Name></DataType>
          <HmiDataType><Name>Real</Name></HmiDataType>
        </LinkList>
      </Hmi.Tag.Tag>
    </ObjectList>
  </Hmi.Tag.TagTable>
</Document>'''

        parsed_plc = parse_plc_tag_table(plc_table_xml)
        self.assertEqual(len(parsed_plc), 1)
        self.assertEqual(parsed_plc[0]['name'], 'Motor_M1_Cmd')
        self.assertEqual(parsed_plc[0]['address'], '%Q0.0')
        self.assertEqual(parsed_plc[0]['comment'], 'Conveyor drive start')

        parsed_hmi = parse_hmi_tag_table(hmi_table_xml)
        self.assertEqual(len(parsed_hmi), 1)
        self.assertEqual(parsed_hmi[0]['name'], 'HMI_M1_Speed')
        self.assertEqual(parsed_hmi[0]['tag_table'], 'Conveyor_HMI_Tags')
        self.assertEqual(parsed_hmi[0]['connection'], 'PLC_1')
        self.assertIn('PLC[0..1000]->HMI[0..50]', parsed_hmi[0]['scaling'])

        # Full index -> AI Pack export with BOTH table + solo PLC tag verifies deduplication.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cat = initialise(root / 'Library')
            pid = cat.register_project('TIA_Line', 'TIA_PORTAL', {'fixture': 'compact'})['project_pack_id']
            vid = str(uuid.uuid4())
            files_map = {
                'raw/o_tbl_plc/native.xml': plc_table_xml.encode('utf-8'),
                'raw/o_solo_plc/native.xml': plc_solo_xml.encode('utf-8'),
                'raw/o_tbl_hmi/native.xml': hmi_table_xml.encode('utf-8'),
                'events.jsonl': b'{"phase":"PROPERTY_READ","utc":"2026-12-26T00:00:00Z"}\n',
                'RAW_AUDIT.json': b'{"jobs":[]}\n',
                'objects.jsonl': b'{"object_id":"o_tbl_hmi","native_type":"Siemens.Engineering.Hmi.Tag.TagTable","attributes":{"Name":"Conveyor_HMI_Tags"}}\n',
            }
            bundle_dir = cat.root / 'Portable' / vid
            bundle_dir.mkdir(parents=True)
            manifest_files = []
            pins = []
            for idx, (orig, payload) in enumerate(files_map.items()):
                rel = f'payload/{idx:06d}_{Path(orig).name}'
                target = bundle_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(payload)
                sha = hashlib.sha256(payload).hexdigest()
                manifest_files.append({'path': rel, 'relative_path': rel, 'original_member': orig, 'bytes': len(payload), 'sha256': sha})
                pins.append({'path': orig, 'sha256': sha})
            manifest_path = bundle_dir / 'MANIFEST.json'
            manifest_bytes = json.dumps({'schema': 'factory-portable-raw-v1', 'version_id': vid, 'files': manifest_files}).encode('utf-8')
            manifest_path.write_bytes(manifest_bytes)
            msha = hashlib.sha256(manifest_bytes).hexdigest()
            cat.add_version(
                pid, msha,
                {'kind': 'portable_bundle', 'manifest_path': manifest_path.relative_to(cat.root).as_posix(), 'manifest_sha256': msha},
                '2026-12-26T00:00:00Z', sum(len(v) for v in files_map.values()), 'VERIFIED', 'COMPLETE',
                version_id=vid, metadata={'files': pins},
            )
            selection = [{'project_pack_id': pid, 'version_id': vid}]
            yielded = list(index_objects(cat, selection, root / 'ws'))
            yielded_members = {o['provenance']['member'] for o in yielded}
            # Telemetry logs (events.jsonl, RAW_AUDIT.json) are skipped from FTS5 while objects.jsonl & XMLs stay indexed.
            self.assertNotIn('events.jsonl', yielded_members)
            self.assertNotIn('RAW_AUDIT.json', yielded_members)
            self.assertIn('objects.jsonl', yielded_members)
            self.assertIn('raw/o_tbl_plc/native.xml', yielded_members)

            snap = build_index(cat, selection, yielded)
            out_dir = root / 'ai_out'
            export_ai_pack(cat, out_dir, projects=[pid], index_id=snap['index_id'], mode='full')
            tags_md = (out_dir / '02_ТЕГИ_И_СИМВОЛЫ.md').read_text(encoding='utf-8')
            hmi_md = (out_dir / '08_HMI_ВСЕ_ТЕГИ.md').read_text(encoding='utf-8')
            self.assertEqual(tags_md.count('Motor_M1_Cmd'), 1)
            self.assertIn('Conveyor drive start', tags_md)
            self.assertIn('HMI_M1_Speed', hmi_md)
            self.assertIn('Conveyor_HMI_Tags', hmi_md)

    def test_job_details_displays_compact_tia_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = root / 'ws'
            src = root / 'proj' / 'Line.ap17'
            src.parent.mkdir(parents=True)
            src.write_bytes(b'synthetic-tia-v17')
            (src.parent / 'System').mkdir()
            (src.parent / 'System' / 'PEData.plf').write_bytes(b'data')
            row = {'format': 'TIA_PORTAL', 'version': '17', 'path': str(src),
                   'name': 'Line', 'source_hash': digest(src), 'identity_status': 'PROJECT_ONLY'}
            compact_req = project_request_v17(row, ws, tia_mode='compact')
            full_req = project_request_v17(row, ws, tia_mode='full')
            with JobStore(ws) as store:
                store.accept(compact_req)
                store.accept(full_req)
            compact_info = describe_job(ws, compact_req['request_id'])
            full_info = describe_job(ws, full_req['request_id'])
            self.assertEqual(compact_info['environment'], 'TIA Portal · Инженерная')
            self.assertEqual(full_info['environment'], 'TIA Portal')


class TiaModeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_tia_mode_control_defaults_compact_enables_on_tia_and_fits_980x680(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch('factory_desktop.ui.window.APP_ROOT', root / 'app'):
                w = MainWindow(root / 'ws', auto_load=False)
            self.addCleanup(w.close)
            from factory_desktop.ui import motion as _motion
            self.addCleanup(_motion.set_motion_enabled, _motion._user_motion_enabled)
            w.set_animations(False)
            w.resize(980, 680)
            w.show_page(1)
            w.show()
            w.project_model.replace(project_rows([
                dict(id='classic', family='CLASSIC', path='C:/Fixture/PLC.s7p', ready=True),
                dict(id='tia', family='TIA', version='17', path='C:/Fixture/Line.ap17', ready=True),
            ], []))
            w.filter_projects()
            self.app.processEvents()

            self.assertTrue(w.tia_mode.isVisible())
            self.assertFalse(w.tia_mode.isEnabled())
            self.assertEqual(w.tia_mode.currentData(), 'compact')

            # Check TIA row -> tia_mode enables without moving buttons or clipping at 980x680.
            baseline = (w.classic_mode.geometry(), w.tia_mode.geometry(), w.export_selected_button.geometry())
            proxy = w.project_proxy
            tia_idx = next(proxy.index(i, 0) for i in range(proxy.rowCount())
                           if proxy.index(i, 0).data(RECORD_ROLE).get('id') == 'tia')
            self.assertTrue(proxy.setData(tia_idx, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
            self.app.processEvents()
            self.assertTrue(w.tia_mode.isEnabled())
            self.assertFalse(w.classic_mode.isEnabled())
            self.assertEqual((w.classic_mode.geometry(), w.tia_mode.geometry(), w.export_selected_button.geometry()), baseline)
            for widget in (w.clear_project_selection_button, w.classic_mode, w.tia_mode, w.starter_scope, w.export_selected_button):
                self.assertTrue(w.rect().contains(widget.mapTo(w, widget.rect().topLeft())))
                self.assertTrue(w.rect().contains(widget.mapTo(w, widget.rect().bottomRight())))

            # Verify 980x680 fit across all 5 supported locales (no clipped export button).
            from factory_desktop.i18n import current_language, set_language
            prev_lang = current_language()
            self.addCleanup(set_language, prev_lang)
            for lang in ('ru', 'en', 'de', 'zh', 'es'):
                with self.subTest(lang=lang):
                    w.set_language(lang)
                    self.app.processEvents()
                    self.assertEqual(w.tia_mode.currentData(), 'compact')
                    for widget in (w.clear_project_selection_button, w.classic_mode, w.tia_mode, w.starter_scope, w.export_selected_button):
                        self.assertTrue(w.rect().contains(widget.mapTo(w, widget.rect().topLeft())), f'{lang}: left clipped')
                        self.assertTrue(w.rect().contains(widget.mapTo(w, widget.rect().bottomRight())), f'{lang}: right clipped')

    def test_full_and_compact_unify_in_same_pack_show_badges_and_compare_cleanly(self):
        import sqlite3
        from coordinator.files import canonical
        from coordinator.pack_catalog import Catalog, initialise
        from factory_desktop.services.pack_compare import (
            compare_members,
            tia_xml_semantic_diff,
        )
        from factory_desktop.services.pack_sources import (
            merge_saved_catalog,
            project_tia_profile_summary,
            register_saved_packs,
            scan_saved_packs,
            version_tia_profile,
        )
        from factory_desktop.ui.pack_catalogue import PackCatalogue
        from factory_desktop.ui.project_pack_view import ProjectPackView
        from factory_desktop.ui.version_compare import (
            FILTER_DIFF,
            FILTER_SAME,
            VersionComparison,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws1 = root / 'ws_old'
            ws2 = root / 'ws_new'
            for ws in (ws1, ws2):
                (ws / 'state/jobs/receipts').mkdir(parents=True)
                db = sqlite3.connect(ws / 'state/jobs/queue.sqlite')
                db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
                db.close()

            csha = '1' * 64
            def insert_job(ws, job_id, src_path, dest, stamp, *, tia_mode=None, profile_res='FULL', identity=None):
                src = dict(
                    format='TIA_PORTAL', exact_version='15.1', path=src_path,
                    display_name='Line_HMI', descriptor_id=job_id,
                    container_manifest_sha256=csha,
                )
                if tia_mode is not None:
                    src['tia_mode'] = tia_mode
                req = dict(
                    source=src,
                    identity=identity or dict(scope='PROJECT_ONLY'),
                    delivery=dict(destination=str(dest)),
                )
                receipt = dict(
                    schema='factory-job-receipt-v2', job_id=job_id, execution_kind='NATIVE', native_verified=True,
                    audit=dict(verified=True, kind='NATIVE'), request=req,
                    result=dict(
                        schema='factory-tia-v17-result-v1',
                        classified=dict(export_profile=profile_res),
                        files=[dict(path='raw/screen.xml', bytes=120, sha256='a' * 64)],
                    ),
                )
                data = canonical(receipt)
                rpath = ws / f'state/jobs/receipts/{job_id}.json'
                rpath.write_bytes(data)
                details = dict(
                    sealed=True, cleanup_proven=True,
                    receipt=dict(path=rpath.relative_to(ws).as_posix(), sha256=hashlib.sha256(data).hexdigest()),
                )
                db = sqlite3.connect(ws / 'state/jobs/queue.sqlite')
                db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)', (job_id, 'PARTIAL', json.dumps(req), json.dumps(details), stamp))
                db.commit()
                db.close()

            lib_root = root / 'library'
            cat = initialise(lib_root)
            # 1. Old FULL export from machine 1 registered in catalog.
            insert_job(ws1, 'j_full', 'C:/OldHost/Line_HMI.ap15_1', lib_root, '2026-11-18T10:00:00+00:00',
                       identity={'asset_uuid': 'a1', 'reviewed': True})
            register_saved_packs(cat, scan_saved_packs(ws1, lib_root))
            saved = cat.list_projects_with_versions()
            self.assertEqual(len(saved), 1)
            self.assertEqual(project_tia_profile_summary(saved[0]), ('FULL', 'Full'))

            # 2. Fresh COMPACT export on machine 2 (different path, destination & identity) matches uniquely by container SHA!
            dest2 = root / 'dest_local'
            insert_job(ws2, 'j_compact', 'C:/NewHost/Line_HMI.ap15_1', dest2, '2026-12-26T10:00:00+00:00',
                       tia_mode='compact', profile_res='COMPACT')
            scan2 = scan_saved_packs(ws2, dest2)
            self.assertEqual(version_tia_profile(scan2['projects'][0]['versions'][0], 'TIA_PORTAL'), 'COMPACT')
            merged = merge_saved_catalog(Catalog(lib_root), scan2)
            self.assertEqual(len(merged['projects']), 1)
            self.assertEqual(len(merged['projects'][0]['versions']), 2)
            self.assertEqual(project_tia_profile_summary(merged['projects'][0]), ('MIXED', 'Full / Compact'))

            # Registering attaches the new legacy_alias and saves Compact version inside the same Project Pack.
            register_saved_packs(cat, scan2)
            after_reg = cat.list_projects_with_versions()
            self.assertEqual(len(after_reg), 1)
            self.assertEqual(len(after_reg[0]['versions']), 2)
            self.assertEqual(len(after_reg[0]['legacy_aliases']), 2)
            profiles = {version_tia_profile(v, 'TIA_PORTAL') for v in after_reg[0]['versions']}
            self.assertEqual(profiles, {'FULL', 'COMPACT'})

            # 3. Clean 'TIA Portal' in PackCatalogue table; Full/Compact badges inside ProjectPackView.
            cat_view = PackCatalogue()
            self.addCleanup(cat_view.close)
            row_mixed = dict(after_reg[0], environment='TIA Portal', tia_profile='MIXED', tia_profile_label='Full / Compact')
            cat_view.set_catalog([row_mixed], [])
            self.assertEqual(cat_view.model.data(cat_view.model.index(0, 1)), 'TIA Portal')
            tia_idx = cat_view.environment_filter.findData('tia portal')
            cat_view.environment_filter.setCurrentIndex(tia_idx)
            self.assertEqual(cat_view.model.rowCount(), 1)
            cat_view.search.setText('compact')
            self.assertEqual(cat_view.model.rowCount(), 1)
            cat_view.search.setText('full')
            self.assertEqual(cat_view.model.rowCount(), 1)

            pack_view = ProjectPackView()
            self.addCleanup(pack_view.close)
            pack_view.set_pack(after_reg[0])
            self.assertIn('Full / Compact', pack_view.meta.text())
            badge_texts = [lbl.text() for _, row_w in pack_view.version_cards for lbl in row_w.findChildren(type(pack_view.title))]
            self.assertTrue(any('Full' in t for t in badge_texts), badge_texts)
            self.assertTrue(any('Compact' in t for t in badge_texts), badge_texts)

            # 4. Profile-aware Full <-> Compact comparison + multi-stream graphic + XML <Created> diff.
            tbl_path = '/Project/Devices[0]/TagFolder/TagTables[0]'
            old_raws = [
                {'object_id': 'old_tbl', 'name': 'MainTags', 'path': 'C:/raw/old/native.xml', 'sha256': '1' * 64,
                 'metadata': {'tia_job_id': 'j1', 'tia_native_type': 'Siemens.Engineering.Hmi.Tag.TagTable', 'tia_native_path': tbl_path}},
                {'object_id': 'old_t1', 'name': 'Tag1', 'path': 'C:/raw/old/tag1.xml', 'sha256': '2' * 64,
                 'metadata': {'tia_job_id': 'j1', 'tia_native_type': 'Siemens.Engineering.Hmi.Tag.Tag', 'tia_native_path': tbl_path + '/Tags[0]'}},
                {'object_id': 'old_gfx', 'name': 'Logo', 'path': 'C:/raw/old/DefaultImageStream.bmp', 'sha256': '3' * 64,
                 'metadata': {'tia_job_id': 'j1', 'tia_native_type': 'Siemens.Engineering.Hmi.Globalization.MultiLingualGraphic', 'tia_native_path': '/Project/Graphics[0]'}},
                {'object_id': 'old_gfx', 'name': 'Logo', 'path': 'C:/raw/old/ImageStream.bmp', 'sha256': '4' * 64,
                 'metadata': {'tia_job_id': 'j1', 'tia_native_type': 'Siemens.Engineering.Hmi.Globalization.MultiLingualGraphic', 'tia_native_path': '/Project/Graphics[0]'}},
                {'object_id': 'old_cyc', 'name': '1 s', 'path': 'C:/raw/old/cyc.xml', 'sha256': '5' * 64,
                 'metadata': {'tia_job_id': 'j1', 'tia_native_type': 'Siemens.Engineering.Hmi.Cycle.Cycle', 'tia_native_path': '/Project/Cycles[0]'}},
            ]
            new_raws = [
                {'object_id': 'new_tbl_different_id', 'name': 'MainTags', 'path': 'C:/raw/new/native.xml', 'sha256': '9' * 64,
                 'metadata': {'tia_job_id': 'j2', 'tia_native_type': 'Siemens.Engineering.Hmi.Tag.TagTable', 'tia_native_path': tbl_path}},
            ]
            compared = compare_members(old_raws, new_raws, after_complete=False, before_profile='FULL', after_profile='COMPACT')
            by_name = {(r['name'], r['key'][-1]): r['state'] for r in compared}
            self.assertEqual(by_name[('MainTags', 'native.xml')], 'CHANGED')
            self.assertEqual(by_name[('Tag1', 'tag1.xml')], 'EXCLUDED_BY_PROFILE')
            self.assertEqual(by_name[('Logo', 'defaultimagestream.bmp')], 'EXCLUDED_BY_PROFILE')
            self.assertEqual(by_name[('Logo', 'imagestream.bmp')], 'EXCLUDED_BY_PROFILE')
            self.assertEqual(by_name[('1 s', 'cyc.xml')], 'EXCLUDED_BY_PROFILE')

            # Uncovered tag (when parent TagTable is absent in Compact) is NEVER marked EXCLUDED_BY_PROFILE.
            uncovered = compare_members([old_raws[1]], [], after_complete=False, before_profile='FULL', after_profile='COMPACT')
            self.assertEqual(uncovered[0]['state'], 'MISSING_UNKNOWN')

            # XML diff ignores <Created> timestamp while reporting real edits.
            xml_a = '<Document><DocumentInfo><Created>2026-11-18T01:00:00Z</Created></DocumentInfo><Val>1</Val></Document>'
            xml_b = '<Document><DocumentInfo><Created>2026-12-26T06:00:00Z</Created></DocumentInfo><Val>1</Val></Document>'
            xml_c = '<Document><DocumentInfo><Created>2026-12-26T06:00:00Z</Created></DocumentInfo><Val>2</Val></Document>'
            self.assertIn('совпадает', tia_xml_semantic_diff(xml_a, xml_b))
            self.assertIn('+ <Document>', tia_xml_semantic_diff(xml_a, xml_c).replace('+<Document>', '+ <Document>'))

            # VersionComparison UI counts SAME_CONTENT under SAME and excludes EXCLUDED_BY_PROFILE from DIFF.
            next(r for r in compared if r['name'] == 'MainTags')['state'] = 'SAME_CONTENT'
            class _NoopTasks:
                def start(self, work, done, failed): pass
            dlg = VersionComparison(
                root, _NoopTasks(), old_raws, new_raws, False,
                before_profile='FULL', after_profile='COMPACT', precomputed_rows=compared,
            )
            self.addCleanup(dlg.close)
            self.assertEqual(dlg.filter_cards[FILTER_DIFF].value.text(), '0')
            self.assertEqual(dlg.filter_cards[FILTER_SAME].value.text(), '1')
            self.assertIn('Full → Compact', dlg.notice.text())
            self.assertIn('4', dlg.notice.text())

    def test_local_project_prefix_stripped_and_catalog_merge_projects(self):
        """Local placeholder prefix is omitted/stripped and Catalog.merge_projects merges safely."""
        from coordinator.pack_catalog import Catalog, CatalogError, IdentityConflict, NotFound, initialise
        from coordinator.pack_documents import Documents
        from coordinator.pack_index import activate_index, build_index
        from coordinator.tia_v17 import project_request_v17
        from factory_desktop.services.pack_sources import pack_display_name

        # 1. project_request_v17 skips 'Локальный проект' / 'Самостоятельный проект' placeholders.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ap = root / 'Line_HMI.ap15_1'
            ap.write_bytes(b'tia')
            (root / 'System').mkdir()
            (root / 'System/PEData.plf').write_bytes(b'plf')
            dest = root / 'out'
            dest.mkdir()
            base_row = {'name': 'Line_HMI', 'path': str(ap), 'version': '15.1',
                        'source_hash': digest(ap), 'identity_status': 'PROJECT_ONLY'}

            req_local = project_request_v17(dict(base_row, machine='Локальный проект'), str(dest), tia_mode='compact')
            self.assertEqual(req_local['source']['display_name'], 'Line_HMI')

            req_standalone = project_request_v17(dict(base_row, machine='Самостоятельный проект'), str(dest), tia_mode='compact')
            self.assertEqual(req_standalone['source']['display_name'], 'Line_HMI')

            req_machine = project_request_v17(dict(base_row, machine='Line_01'), str(dest), tia_mode='compact')
            self.assertEqual(req_machine['source']['display_name'], 'Line_01 · Line_HMI')

            # Display helper strips legacy prefixes already stored in SQLite.
            self.assertEqual(
                pack_display_name({'display_name': 'Локальный проект · Line_HMI', 'environment': 'TIA_PORTAL'}),
                'Line_HMI',
            )
            self.assertEqual(
                pack_display_name({'display_name': 'Самостоятельный проект · Line_HMI', 'environment': 'TIA_PORTAL'}),
                'Line_HMI',
            )

            # 2. Catalog.merge_projects moves versions, aliases, systems, PDF links and blocks unsafe merges.
            lib = root / 'lib'
            cat = initialise(lib)
            p_full = cat.register_project(
                'Line_HMI', 'TIA_PORTAL', {'anchor': 'full'}, legacy_alias='legacy-export:full',
            )
            p_compact = cat.register_project(
                'Локальный проект · Line_HMI', 'TIA_PORTAL', {'anchor': 'compact'}, legacy_alias='legacy-export:compact',
            )
            p_classic = cat.register_project(
                'Line_PLC', 'STEP7_CLASSIC', {'anchor': 'classic'}, legacy_alias='legacy-export:classic',
            )
            sha_full = 'a' * 64
            sha_compact = 'b' * 64
            sha_dup = 'c' * 64
            raw_xml = b'<Document><Screen>Main</Screen></Document>'
            raw_xml_sha = hashlib.sha256(raw_xml).hexdigest()
            v_full = cat.add_version(
                p_full['project_pack_id'], sha_full, {'kind': 'managed'},
                '2026-11-18T10:00:00+00:00', 1000, 'VERIFIED', 'PARTIAL', make_primary=True,
                metadata={'tia_export_profile': 'FULL', 'files': [{'path': 'raw/Main.xml', 'sha256': raw_xml_sha}]},
            )
            cat.add_version(
                p_full['project_pack_id'], sha_dup, {'kind': 'managed'},
                '2026-11-19T10:00:00+00:00', 500, 'VERIFIED', 'PARTIAL', make_primary=False,
            )
            v_compact = cat.add_version(
                p_compact['project_pack_id'], sha_compact, {'kind': 'managed'},
                '2026-12-26T10:00:00+00:00', 400, 'VERIFIED', 'PARTIAL', make_primary=True,
                metadata={'tia_export_profile': 'COMPACT'},
            )
            cat.add_version(
                p_compact['project_pack_id'], sha_dup, {'kind': 'managed'},
                '2026-11-19T10:00:00+00:00', 500, 'VERIFIED', 'PARTIAL', make_primary=False,
            )

            sys_pack = cat.create_system('LineSystem', [p_compact['project_pack_id']])
            docs = Documents(cat)
            from test_pack_documents import pdf_bytes
            pdf = root / 'manual.pdf'
            pdf.write_bytes(pdf_bytes('Line Manual'))
            doc_rec = docs.import_pdf(pdf, display_name='Manual', project_ids=[p_compact['project_pack_id']])

            # Reject same project and mismatched environments.
            with self.assertRaisesRegex(IdentityConflict, 'CATALOG_MERGE_SAME_PROJECT'):
                cat.merge_projects(p_compact['project_pack_id'], p_compact['project_pack_id'])
            with self.assertRaisesRegex(IdentityConflict, 'CATALOG_MERGE_ENVIRONMENT_MISMATCH'):
                cat.merge_projects(p_compact['project_pack_id'], p_classic['project_pack_id'])

            # Pin p_full in active index: merging p_full as SOURCE is blocked,
            # while merging p_compact INTO p_full succeeds!
            idx = build_index(
                cat,
                [{'project_pack_id': p_full['project_pack_id'], 'version_id': v_full['version_id']}],
                [dict(
                    project_pack_id=p_full['project_pack_id'],
                    version_id=v_full['version_id'],
                    object_id='s1',
                    kind='XML',
                    name='Main',
                    content=raw_xml,
                    raw_sha256=raw_xml_sha,
                    provenance={'member': 'raw/Main.xml', 'relative_path': 'raw/Main.xml'},
                )],
            )
            activate_index(cat, idx['index_id'])
            with self.assertRaisesRegex(CatalogError, 'CATALOG_MERGE_BLOCKED_BY_ACTIVE_INDEX'):
                cat.merge_projects(p_full['project_pack_id'], p_compact['project_pack_id'])

            report = cat.merge_projects(p_compact['project_pack_id'], p_full['project_pack_id'])
            self.assertEqual(report['moved_count'], 1)
            self.assertEqual(report['duplicate_count'], 1)
            with self.assertRaises(NotFound):
                cat.get_project(p_compact['project_pack_id'])

            merged = cat.get_project(p_full['project_pack_id'])
            self.assertEqual(merged['primary_version_id'], v_full['version_id'])
            self.assertEqual(set(merged['legacy_aliases']), {'legacy-export:full', 'legacy-export:compact'})
            versions = cat.list_versions(p_full['project_pack_id'])
            self.assertEqual({v['receipt_sha256'] for v in versions}, {sha_full, sha_compact, sha_dup})
            self.assertEqual({v['version_id'] for v in versions} >= {v_full['version_id'], v_compact['version_id']}, True)
            self.assertEqual(cat.get_system(sys_pack['system_id'])['member_project_pack_ids'], [p_full['project_pack_id']])
            linked_docs = docs.list_documents(p_full['project_pack_id'])
            self.assertEqual([d['document_id'] for d in linked_docs], [doc_rec['document_id']])
            audits = [a for a in cat.list_audit() if a['operation'] == 'MERGE_PROJECT']
            self.assertEqual(len(audits), 1)
            self.assertEqual(audits[0]['entity_id'], p_full['project_pack_id'])

    def test_merge_project_pack_dialog_and_catalogue_ui(self):
        """PackCatalogue menu, ProjectPackView button, and ProjectPackMergeDialog work cleanly."""
        from PySide6.QtTest import QSignalSpy
        from PySide6.QtWidgets import QApplication
        from factory_desktop.ui.pack_catalogue import PackCatalogue, ProjectPackMergeDialog
        from factory_desktop.ui.project_pack_view import ProjectPackView

        app = QApplication.instance() or QApplication([])
        _ = app

        cat_view = PackCatalogue()
        self.addCleanup(cat_view.close)
        merge_spy = QSignalSpy(cat_view.merge_project)
        menu = cat_view._build_context_menu('p-src')
        self.addCleanup(menu.deleteLater)
        merge_action = next((a for a in menu.actions() if a.text() == 'Объединить с другим Project Pack…'), None)
        self.assertIsNotNone(merge_action)
        merge_action.trigger()
        self.assertEqual(merge_spy.count(), 1)
        self.assertEqual(merge_spy.at(0), ['p-src'])

        pack_view = ProjectPackView()
        self.addCleanup(pack_view.close)
        btn_spy = QSignalSpy(pack_view.merge_project_requested)
        self.assertEqual(pack_view.merge_button.text(), 'Объединить…')
        pack_view.merge_button.click()
        self.assertEqual(btn_spy.count(), 1)

        src = {'project_pack_id': 'p-src', 'display_name': 'Line_HMI', 'version_count': 1, 'size_bytes': 1024}
        cands = [
            {'project_pack_id': 'p-match', 'display_name': 'Line_HMI', 'tia_profile_label': 'Full', 'version_count': 1, 'size_bytes': 4096},
            {'project_pack_id': 'p-other', 'display_name': 'Other_HMI', 'tia_profile_label': 'Full', 'version_count': 2, 'size_bytes': 8192},
        ]
        dlg = ProjectPackMergeDialog(src, cands, recommended_ids={'p-match'})
        self.addCleanup(dlg.close)
        self.assertEqual(dlg.target_list.count(), 2)
        self.assertIn('совпадает проект', dlg.target_list.item(0).text())
        self.assertTrue(dlg.confirm_button.isEnabled())
        self.assertEqual(dlg._selected_target_id(), 'p-match')

        # Filtering out the selected row disables confirmation; clearing restores it.
        dlg.search.setText('NoSuchProject')
        self.assertFalse(dlg.confirm_button.isEnabled())
        dlg.search.clear()
        self.assertTrue(dlg.confirm_button.isEnabled())

        confirmed = QSignalSpy(dlg.confirmed)
        dlg.confirm_button.click()
        self.assertEqual(confirmed.count(), 1)
        self.assertEqual(confirmed.at(0), ['p-match'])


if __name__ == '__main__':
    unittest.main()
