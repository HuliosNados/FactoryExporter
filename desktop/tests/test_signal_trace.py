"""Synthetic end-to-end tests for cross-system signal tracing (engine, UI, and MCP)."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup  # noqa: F401
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from coordinator.mcp_server import FactoryExporterService, LibraryResolver, McpStdioServer
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator.pack_index import activate_index, build_index
from coordinator.pack_transfer import import_packs
from coordinator.signal_trace import (
    SignalGraph,
    addr_variants,
    build_signal_graph_from_catalog,
    build_signal_graph_from_index,
    normalize_drive_param,
    normalize_siemens_addr,
)
from factory_desktop.ui.project_pack_view import ProjectPackView
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import RawPreview, prepare_artifact
from factory_desktop.ui.signal_trace_view import SignalTraceView
from factory_desktop.ui.system_pack_view import SystemPackView
from factory_desktop.ui.theme import stylesheet
from test_pack_documents import pdf_bytes

ROOT = Path(__file__).resolve().parents[2]


def symbols(*rows):
    graph = SignalGraph()
    for pid, name, addr in rows:
        graph.register_project(pid, pid, 'STEP7_CLASSIC', 'v1')
        graph.ingest_member(project_pack_id=pid, version_id='v1', environment='STEP7_CLASSIC',
                            member='stored_symbols/10/SYMBOLS.csv', raw_sha256='sha',
                            text=f'symbol,address_iec,data_type,comment\n{name},{addr},BOOL,Test\n')
    return graph


class SignalTraceEngineTests(unittest.TestCase):
    def test_tia_connection_joins_only_unique_matching_cpu_endpoint(self):
        for slot, duplicate, linked in [('2', False, True), ('3', False, False), ('2', True, False),
                                        ('', False, False)]:
            graph = SignalGraph()
            graph.register_project('p', 'Test', 'TIA_PORTAL', 'v')

            def add(name, text, controller=''):
                graph.ingest_member(project_pack_id='p', version_id='v', environment='TIA_PORTAL',
                                    member=name, text=text, raw_sha256='sha', controller=controller)

            inventory = []
            for index in range(2 if duplicate else 1):
                path = f'/Devices[{index}]/Items[0]'
                owner = f'cpu{index}'
                inventory.extend([
                    dict(native_path=path, attributes=dict(Classification='CPU', PositionNumber=2)),
                    dict(native_path=path + '/DeviceItems[0]/Service:NetworkInterface/Nodes[0]',
                         native_type='Siemens.Engineering.HW.Node', attributes=dict(Address='192.0.2.1')),
                    dict(native_path=path + '/SoftwareContainerOwner/ProgramInstance/Tags',
                         native_type='Siemens.Engineering.SW.Tags.PlcTag', controller_or_hmi_id=owner),
                ])
                add(owner + '.xml', '<Document><SW.Tags.PlcTag><AttributeList><Name>Input</Name>'
                    '<LogicalAddress>%I0.0</LogicalAddress></AttributeList></SW.Tags.PlcTag></Document>', owner)
            add('objects.jsonl', '\n'.join(map(json.dumps, inventory)))
            pairs = ''.join(f'<Hmi.Communication.NameValuePair><AttributeList><Name>{key}</Name>'
                            f'<Value>{value}</Value></AttributeList></Hmi.Communication.NameValuePair>'
                            for key, value in [('RemStAddress', '192.0.2.1'), ('Rack', '0'), ('Slot', slot)])
            add('link.xml', '<Document><Hmi.Communication.Connection><AttributeList><Name>Line</Name>'
                '<InterfaceType>ETHERNET</InterfaceType></AttributeList>' + pairs +
                '</Hmi.Communication.Connection></Document>' if slot else '<Document/>', 'panel')
            add('tag.xml', '<Document><Hmi.Tag.Tag><AttributeList><Name>PanelInput</Name>'
                '<LogicalAddress>%I0.0</LogicalAddress></AttributeList><LinkList>'
                '<Connection><Name>Line</Name></Connection></LinkList></Hmi.Tag.Tag></Document>', 'panel')
            for source in (graph, SignalGraph.from_cache_dict(graph.to_cache_dict())):
                result = source.trace('PanelInput')
                self.assertEqual('SYMBOL' in result['summary']['stages_present'], linked)
                self.assertEqual(bool(result.get('plc_routes')), linked)
                self.assertEqual(bool(result['controllers']), linked)

    def test_classic_controller_paths_scope_awl_and_bound_symbols(self):
        graph = SignalGraph()
        graph.register_project('project', 'Classic', 'STEP7_CLASSIC', 'v1')
        owners = ('c4_' + '1' * 24, 'c4_' + '2' * 24)
        for index, owner in enumerate(owners, 1):
            folder = f'source/controllers/{owner}/programs/p4_{str(index) * 24}'
            artifacts = {
                'blocks/FC1.awl': 'FUNCTION FC 1 : VOID\nBEGIN\nNETWORK\n A "Start";\n = Q 0.1;\nEND_FUNCTION',
                'SYMBOL_TABLE.asc': f'126,{"Start":<24}{f"I {index}.0":<12}{"BOOL":<10}\n',
            }
            for path, text in artifacts.items():
                relative = f'{folder}/{path}'
                graph.ingest_member(project_pack_id='project', version_id='v1', environment='STEP7_CLASSIC',
                                    member=f'C:/RAW/{relative}', relative_member=relative, text=text, raw_sha256='sha')
        graph.add_pdf_page(document_id='d', revision_id='r', display_name='Wiring',
                           page_index=0, text='A 0.1', raw_sha256='pdf', system_id='system')
        for candidate_graph in (graph.finalize(), SignalGraph.from_cache_dict(graph.to_cache_dict())):
            unscoped = candidate_graph.trace('Q0.1')
            self.assertEqual(unscoped['resolution'], 'AMBIGUOUS')
            self.assertFalse(unscoped['confirmed'])
            candidates = unscoped['candidates']
            self.assertEqual(len(candidates), 3)
            pdf_scope = next(c['scope_key'] for c in candidates if not any(o in c['scope_key'] for o in owners))
            pdf, = candidate_graph.trace('Q0.1', scope_key=pdf_scope)['confirmed']
            self.assertEqual(pdf['jump']['highlight'], 'A 0.1')
            for index, owner in enumerate(owners, 1):
                scope = next(c['scope_key'] for c in candidates if owner in c['scope_key'])
                result = candidate_graph.trace('Start', scope_key=scope)
                self.assertEqual(result['canonical_address'], f'I{index}.0')
                self.assertEqual({hop['stage'] for hop in result['confirmed']}, {'SYMBOL', 'LOGIC'})
                self.assertTrue(all(f'/{owner}/' in hop['jump']['member'] for hop in result['confirmed']))

    def test_inconsistent_symbol_and_classic_tables(self):
        graph = symbols(('P', 'Start', 'I0.0'), ('P', 'Start', 'I7.1'))
        self.assertEqual(graph.trace('I0.0')['anchor_addresses'], ['I0.0'])
        self.assertEqual({c['query'] for c in graph.trace('Start')['candidates']}, {'I0.0','I7.1'})
        graph = symbols(('P', 'Start', 'I0.0'))
        graph.ingest_member(project_pack_id='P', version_id='v1', environment='STEP7_CLASSIC',
                            member='stored_symbols/20/SYMBOLS.csv', raw_sha256='sha',
                            text='symbol,address_iec,data_type,comment\nPump,I0.0,BOOL,Test\n')
        self.assertEqual(len(graph.trace('I0.0')['candidates']), 2)

    def test_read_and_write_open_different_lines(self):
        graph = symbols(('P', 'Motor', 'Q1.0'))
        graph.ingest_member(project_pack_id='P', version_id='v1', environment='STEP7_CLASSIC',
                            member='stored_sources/10/FC1.awl', raw_sha256='sha',
                            text='FUNCTION FC 1 : VOID\nBEGIN\nNETWORK\n A Q 1.0;\n = Q 1.0;\nEND_FUNCTION')
        hits = [h for h in graph.trace('Q1.0')['confirmed'] if h['stage'] == 'LOGIC']
        self.assertEqual({h['access']: h['jump']['line_no'] for h in hits}, {'R': 4, 'W': 5})

    def test_isolated_controllers(self):
        for name, addr in [('Pump', 'I0.0'), ('Start', 'I7.1')]:
            graph = symbols(('PLC1', 'Start', 'I0.0'), ('PLC2', name, addr))
            for g in (graph, SignalGraph.from_cache_dict(graph.to_cache_dict())):
                rows = g.catalog_signals()
                self.assertEqual(len(rows), 2)
                res = g.trace('I0.0')
                self.assertNotIn('I7.1', res['anchor_addresses'])
                if addr == 'I0.0':
                    self.assertFalse(res['confirmed'])
                    self.assertEqual(len(res['candidates']), 2)
                row = next(r for r in rows if r['project_pack_id'] == 'PLC1')
                exact = g.trace(row['query'], scope_key=row['scope_key'])
                self.assertEqual([x['project_pack_id'] for x in exact['confirmed']], ['PLC1'])

    def test_cache_recovery_and_version_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = initialise(root / 'lib')
            import_packs(cat, ROOT / 'samples/DemoLine_01_PortablePack.zip')
            pid = next(p['project_pack_id'] for p in cat.list_projects() if p['environment'] == 'STARTER')
            def build(**kwargs):
                return build_signal_graph_from_catalog(cat, root / 'ws', project_pack_id=pid, **kwargs)
            first = build()
            cache = next(root.rglob('*.json.gz'))
            cache.write_bytes(cache.read_bytes()[:24])
            self.assertTrue(build().catalog_signals())
            self.assertGreater(cache.stat().st_size, 24)
            cache.write_bytes(b'old')
            build(refresh=True)
            self.assertGreater(cache.stat().st_size, 24)
            missing = build(use_cache=False, resolve_payloads_fn=lambda *a, **k: [
                dict(original_member='DRIVE_PARAMS.csv', source=root / 'missing.csv')])
            self.assertTrue(missing.coverage_notes)
            vid = next(v['version_id'] for v in cat.list_versions(pid) if v['version_id'] != first.projects[pid]['version_id'])
            self.assertEqual(build(version_pin=(pid, vid)).projects[pid]['version_id'], vid)
            self.assertEqual(build(version_pin={pid: vid}).projects[pid]['version_id'], vid)
            def failed_reader(*args, **kwargs):
                yield from ()
                raise ValueError('missing receipt')
            self.assertTrue(build(use_cache=False, resolve_payloads_fn=failed_reader).coverage_notes)
            oversized = root / 'large.csv'
            with oversized.open('wb') as stream:
                stream.truncate(16 * 1024 * 1024 + 1)
            report = build(use_cache=False, resolve_payloads_fn=lambda *a, **k: [
                dict(original_member='DRIVE_PARAMS.csv', source=oversized)])
            self.assertIn('16 MiB', report.coverage_notes[0])
            with self.assertRaises(ValueError):
                build(version_pin=(pid, 'missing'))

    def test_siemens_address_and_drive_param_normalization(self):
        self.assertEqual(normalize_siemens_addr('%I 0.0'), 'I0.0')
        self.assertEqual(normalize_siemens_addr('E 0.0'), 'I0.0')
        self.assertEqual(normalize_siemens_addr('A 1.0'), 'Q1.0')
        self.assertEqual(normalize_siemens_addr('PAW 256'), 'PQW256')
        self.assertEqual(normalize_siemens_addr('DB 10 DBW 0'), 'DB10.DBW0')
        self.assertEqual(normalize_siemens_addr('%DB10.DBX 4.0'), 'DB10.DBX4.0')
        self.assertIn('E0.0', addr_variants('I0.0'))
        self.assertIn('PAW256', addr_variants('PQW256'))
        self.assertEqual(normalize_drive_param('p0840'), 'p840')
        self.assertEqual(normalize_drive_param('r2050[1]'), 'r2050[1]')
        self.assertEqual(normalize_drive_param('r2090.0'), 'r2090.0')

    def test_demoline_portable_pack_direct_cross_system_tracing(self):
        """DemoLine_01 traces end-to-end across PDF, Classic PLC, WinCC flexible HMI, and STARTER."""
        demo = ROOT / 'samples/DemoLine_01_PortablePack.zip'
        self.assertTrue(demo.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = initialise(root / 'lib')
            import_packs(cat, demo)
            sys_id = cat.list_systems()[0]['system_id']

            graph = build_signal_graph_from_catalog(cat, root / 'ws', system_id=sys_id)
            directory = graph.catalog_signals()
            self.assertGreaterEqual(len(directory), 10)
            # Signals are ordered deterministically by engineering group: INPUTS -> OUTPUTS -> DB -> ...
            by_addr = {row['address']: (idx, row) for idx, row in enumerate(directory) if row.get('address')}
            self.assertIn('I0.0', by_addr)
            self.assertIn('Q1.0', by_addr)
            self.assertIn('DB10.DBW0', by_addr)
            self.assertEqual(by_addr['I0.0'][1]['group'], 'INPUTS')
            self.assertEqual(by_addr['Q1.0'][1]['group'], 'OUTPUTS')
            self.assertEqual(by_addr['DB10.DBW0'][1]['group'], 'DB')
            self.assertLess(by_addr['I0.0'][0], by_addr['Q1.0'][0])
            self.assertLess(by_addr['Q1.0'][0], by_addr['DB10.DBW0'][0])

            # I0.0 / Motor_M1_Start -> PDF p1 + Symbol + OB1 (R) + HMI Tag + HMI Screen 01_Main_Conveyor;
            # PDF p2 only mentions the symbol name without I0.0 -> explicitly separated as NAME_MATCH.
            tr_start = graph.trace('Motor_M1_Start')
            self.assertEqual(tr_start['canonical_address'], 'I0.0')
            self.assertEqual(tr_start['summary']['stages_present'], ['PDF', 'SYMBOL', 'LOGIC', 'HMI'])
            conf_titles = [h['title'] for h in tr_start['confirmed']]
            self.assertTrue(any('стр. 1' in t for t in conf_titles), conf_titles)
            self.assertTrue(any('OB1' in t for t in conf_titles), conf_titles)
            self.assertTrue(any('01_Main_Conveyor' in t for t in conf_titles), conf_titles)
            self.assertTrue(any('стр. 2' in h['title'] for h in tr_start['name_matches']))
            for hop in tr_start['confirmed']:
                self.assertEqual(hop['confidence'], 'CONFIRMED')
                self.assertIn(hop['jump']['kind'], ('raw', 'pdf'))

            # DB10.DBW0 bridges PLC DB field SpeedRef_rpm <-> differently-named HMI tag Drive_SpeedRef_rpm <-> VBScript!
            tr_speed = graph.trace('DB10.DBW0')
            self.assertEqual(tr_speed['summary']['stages_present'], ['PDF', 'SYMBOL', 'LOGIC', 'HMI'])
            self.assertTrue(any('Drive_SpeedRef_rpm' in h['title'] for h in tr_speed['confirmed']))
            self.assertTrue(any('CalcLineThroughput' in h['title'] for h in tr_speed['confirmed']))

            # Line_Fault_Active (HMI name) bridges via I0.4 to Drive_Fault (PLC name) + OB1 + 3 Alarms.
            tr_fault = graph.trace('Line_Fault_Active')
            self.assertEqual(tr_fault['canonical_address'], 'I0.4')
            self.assertTrue(any(h['stage'] == 'SYMBOL' and h['title'] == 'Drive_Fault' for h in tr_fault['confirmed']))
            self.assertEqual(sum(1 for h in tr_fault['confirmed'] if h['kind'] == 'HMI_ALARM'), 3)

            # PQW256 links PDF + OB1 (W) as CONFIRMED and drive PZD BICO hints honestly as NAME_MATCH.
            tr_pqw = graph.trace('PQW256')
            self.assertEqual(tr_pqw['summary']['stages_present'], ['PDF', 'LOGIC'])
            self.assertTrue(any(h['stage'] == 'DRIVE' and h['confidence'] == 'NAME_MATCH' for h in tr_pqw['name_matches']))

            # Drive parameter p840 / p1120 confirmed across PDF and STARTER drive.
            tr_p840 = graph.trace('p0840')
            self.assertEqual(tr_p840['summary']['stages_present'], ['PDF', 'DRIVE'])
            self.assertTrue(any(h['kind'] == 'DRIVE_BICO' for h in tr_p840['confirmed']))
            self.assertTrue(any(h['kind'] == 'DRIVE_PARAM' for h in tr_p840['confirmed']))

    def test_tia_portal_index_snapshot_and_mcp_trace_signal(self):
        """Index-backed tracing and MCP trace_signal cover TIA PLC, AML HW, HMI, and PDF."""
        plc_tag_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Document><SW.Tags.PlcTagTable ID="0"><AttributeList><Name>MainTags</Name></AttributeList>'
            '<ObjectList><SW.Tags.PlcTag ID="1"><AttributeList>'
            '<Name>Pump_Start</Name><DataTypeName>Bool</DataTypeName><LogicalAddress>%I0.0</LogicalAddress>'
            '</AttributeList></SW.Tags.PlcTag></ObjectList></SW.Tags.PlcTagTable></Document>'
        ).encode('utf-8')
        from coordinator.signal_trace import tia_owners, tia_owner
        inventory = tia_owners(b'\n'.join(json.dumps(dict(object_id=f'o_{n}', station_id='S',
            controller_or_hmi_id=cpu)).encode() for n, cpu in enumerate(('CPU1', 'CPU2'))))
        for with_inventory in (True, False):
            isolated = SignalGraph()
            isolated.register_project('proj', 'TIA', 'TIA_PORTAL')
            for n in range(2):
                member = f'raw/o_{n}/tags.xml'
                isolated.ingest_member(project_pack_id='proj', version_id='v', environment='TIA_PORTAL',
                    member=member, raw_sha256='sha', text=plc_tag_xml.decode(),
                    controller=tia_owner(member, inventory) if with_inventory else '')
            ambiguous = isolated.trace('I0.0')
            self.assertEqual(ambiguous['resolution'], 'AMBIGUOUS')
            self.assertFalse(ambiguous['confirmed'])
            self.assertEqual(len(ambiguous['candidates']), 2)
            if with_inventory:
                self.assertIn('CPU1', ambiguous['candidates'][0]['label'])
            selected = isolated.trace('I0.0', scope_key=ambiguous['candidates'][0]['scope_key'])
            self.assertEqual(selected['confirmed'][0]['evidence'], 'ADDRESS')

        hmi_tag_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Document><Hmi.Tag.TagTable ID="0"><AttributeList><Name>HmiTags</Name></AttributeList>'
            '<ObjectList><Hmi.Tag.Tag ID="1"><AttributeList>'
            '<Name>HMI_PumpStart</Name><LogicalAddress>%I0.0</LogicalAddress><DataTypeName>Bool</DataTypeName>'
            '</AttributeList></Hmi.Tag.Tag></ObjectList></Hmi.Tag.TagTable></Document>'
        ).encode('utf-8')
        vbs_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Document><Hmi.RuntimeScripting.VBScript ID="0"><AttributeList>'
            '<Name>LogPumpStart</Name><Code>Sub LogPumpStart()\n  If SmartTags("HMI_PumpStart") Then\n  End If\nEnd Sub</Code>'
            '</AttributeList></Hmi.RuntimeScripting.VBScript></Document>'
        ).encode('utf-8')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = initialise(root / 'lib')
            proj = cat.register_project('Line_TIA', 'TIA_PORTAL', {'synthetic': 'tia-trace-1'})
            pid = proj['project_pack_id']

            members = {
                'raw/plc_tags.xml': plc_tag_xml,
                'raw/hmi_tags.xml': hmi_tag_xml,
                'raw/log_pump.xml': vbs_xml,
            }
            pins = [{'path': m, 'sha256': hashlib.sha256(b).hexdigest()} for m, b in members.items()]
            ver = cat.add_version(
                pid, 'a' * 64, {'kind': 'managed'}, '2026-12-26T10:00:00Z',
                sum(len(b) for b in members.values()), 'VERIFIED', 'COMPLETE',
                metadata={'files': pins},
            )

            docs = Documents(cat)
            pdf = root / 'schematic.pdf'
            pdf.write_bytes(pdf_bytes('Sheet 1: I0.0 Pump_Start -K1'))
            doc = docs.import_pdf(pdf, display_name='Pump_Schematic', project_ids=[pid])
            rev_id = docs.list_revisions(doc['document_id'])[-1]['revision_id']

            selections = [
                {'project_pack_id': pid, 'version_id': ver['version_id']},
                {'project_pack_id': pid, 'revision_id': rev_id},
            ]
            from coordinator.pack_index import verified_pdf_pages
            pdf_rev, pdf_pages = verified_pdf_pages(cat, rev_id, project_pack_id=pid)
            objects = [
                dict(
                    project_pack_id=pid,
                    version_id=ver['version_id'],
                    object_id=m,
                    kind='XML',
                    name=Path(m).name,
                    content=b,
                    raw_sha256=hashlib.sha256(b).hexdigest(),
                    provenance={'member': m, 'relative_path': m},
                )
                for m, b in members.items()
            ] + [
                dict(
                    project_pack_id=pid,
                    revision_id=rev_id,
                    object_id=f"pdf:{rev_id}:page:{pg['page_number']}",
                    kind='PDF_TEXT',
                    name=f"Pump_Schematic · p.{pg['page_number']}",
                    content=pg['text'].encode('utf-8'),
                    raw_sha256=pdf_rev['sha256'],
                    provenance=dict(
                        document_id=doc['document_id'],
                        revision_id=rev_id,
                        member=pdf_rev['relative_path'],
                        page_index=pg['page_index'],
                        page_number=pg['page_number'],
                        source_name=pdf_rev['source_name'],
                    ),
                )
                for pg in pdf_pages
            ]
            snap = build_index(cat, selections, objects)
            activate_index(cat, snap['index_id'])

            graph = build_signal_graph_from_index(cat, project_pack_id=pid)
            tr = graph.trace('Pump_Start')
            self.assertEqual(tr['canonical_address'], 'I0.0')
            self.assertEqual(tr['summary']['stages_present'], ['PDF', 'SYMBOL', 'HMI'])
            self.assertTrue(any(h['kind'] == 'HMI_SCRIPT' and 'LogPumpStart' in h['title'] for h in tr['confirmed']))

            # Also verify EPLAN tag tracing (-K1) on PDF schematic.
            tr_ep = graph.trace('-K1')
            self.assertEqual(tr_ep['summary']['stages_present'], ['PDF'])
            self.assertEqual(tr_ep['confirmed'][0]['address'], '-K1')

            # MCP trace_signal tool: both directory mode and trace mode.
            service = FactoryExporterService(LibraryResolver(library_path=cat.root))
            server = McpStdioServer(service)

            dir_resp = server.handle_message({
                'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call',
                'params': {'name': 'trace_signal', 'arguments': {'project_pack_id': pid}},
            })
            assert dir_resp is not None
            dir_data = json.loads(dir_resp['result']['content'][0]['text'])
            self.assertEqual(dir_data['schema'], 'factory-signal-directory-v1')
            self.assertTrue(any(s['address'] == 'I0.0' for s in dir_data['signals']))

            trace_resp = server.handle_message({
                'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call',
                'params': {'name': 'trace_signal', 'arguments': {'query': 'I0.0', 'project_pack_id': pid}},
            })
            assert trace_resp is not None
            self.assertFalse(trace_resp['result'].get('isError'))
            trace_data = json.loads(trace_resp['result']['content'][0]['text'])
            self.assertEqual(trace_data['schema'], 'factory-signal-trace-v1')
            self.assertEqual(trace_data['canonical_address'], 'I0.0')
            self.assertEqual(trace_data['summary']['stages_present'], ['PDF', 'SYMBOL', 'HMI'])
            cached = next(iter(service._signal_snapshot.values()))
            short = service.trace_signal(dict(project_pack_id=pid, query='I0.0', limit=1))
            self.assertIs(next(iter(service._signal_snapshot.values())), cached)
            self.assertTrue(short['truncated'])
            self.assertEqual(len(short['confirmed']), 1)
            from coordinator.pdf_engine import search_pages, available
            if available():
                pages = list(search_pages(pdf, 'Pump_Start', page_index=0))
                self.assertEqual(len(pages), 1)
                self.assertTrue(pages[0]['hit']['rectangles'])


class SignalTraceUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_late_result_does_not_replace_new_scope(self):
        from factory_desktop.ui.engineering_browser import EngineeringBrowser
        from unittest.mock import Mock
        browser = Mock(_library_epoch=1, _trace_request=0)
        browser.stack.currentWidget.return_value = browser.signal_trace
        load = EngineeringBrowser._load_signal_trace
        load(browser, 'system', 'A', 'A')
        _, old_ready, old_failed = browser.tasks.start.call_args.args
        load(browser, 'system', 'B', 'B')
        browser.tasks.start.call_args.args[1]('graph B')
        old_ready('graph A')
        old_failed(ValueError('A'))
        browser.signal_trace.set_graph.assert_called_once_with('graph B', initial_query='')

    def test_long_results_expand_inside_stage(self):
        from PySide6.QtWidgets import QPushButton
        view = SignalTraceView()
        self.addCleanup(view.close)
        graph = symbols(('P','Motor','I0.0'))
        for page in range(65):
            graph.add_pdf_page(document_id='d', revision_id='rev', display_name='Test',
                               page_index=page, text='I0.0 Motor', raw_sha256='sha')
        view.set_graph(graph)
        def cards():
            return [view.rows.itemAt(i).widget() for i in range(view.rows.count()) if view.rows.itemAt(i).widget()]
        for size in (31, 61, 66):
            self.assertEqual(sum(w.objectName() == 'versionRow' for w in cards()), size)
            more = [w for w in cards() if isinstance(w, QPushButton) and 'Показать ещё' in w.text()]
            if more:
                more[0].click()

    def test_classic_candidate_requires_explicit_navigation(self):
        from PySide6.QtWidgets import QPushButton
        graph = SignalGraph()
        owner = 'c4_' + '1' * 24
        for pid, env in [('panel', 'TIA_PORTAL'), ('plc', 'STEP7_CLASSIC')]:
            graph.register_project(pid, pid, env, 'v')

        def add(pid, member, text, controller=''):
            graph.ingest_member(project_pack_id=pid, version_id='v', environment=graph.projects[pid]['environment'],
                                member=member, text=text, raw_sha256='sha', controller=controller)

        add('plc', 'STEP7_PROGRAM_INSTANCES.csv', f'ControllerId,ControllerDisplay\n{owner},CPU 315-2\n')
        add('plc', 'SYMBOL_TABLE.asc', f'126,{"Run":<24}{"I 0.0":<12}{"BOOL":<10}\n', owner)
        add('panel', 'connection.xml', '<Document><Hmi.Communication.Connection><AttributeList>'
            '<Name>CPU315</Name><InterfaceType>ETHERNET</InterfaceType></AttributeList>'
            '<Hmi.Communication.NameValuePair><AttributeList><Name>RemStAddress</Name>'
            '<Value>192.0.2.1</Value></AttributeList></Hmi.Communication.NameValuePair>'
            '</Hmi.Communication.Connection></Document>', 'hmi')
        add('panel', 'tag.xml', '<Document><Hmi.Tag.Tag><AttributeList><Name>PanelRun</Name>'
            '<LogicalAddress>%I0.0</LogicalAddress></AttributeList><LinkList>'
            '<Connection><Name>CPU315</Name></Connection></LinkList></Hmi.Tag.Tag></Document>', 'hmi')
        view = SignalTraceView()
        self.addCleanup(view.close)
        view.set_graph(SignalGraph.from_cache_dict(graph.to_cache_dict()), initial_query='PanelRun')
        result = view._last_trace
        self.assertNotIn('SYMBOL', result['summary']['stages_present'])
        self.assertEqual('MODEL_AND_ADDRESS', result['plc_routes'][0]['evidence'])
        button, = [b for b in view.findChildren(QPushButton) if 'CPU315' in b.text()]
        button.click()
        self.assertIn('Run', view._last_trace['anchor_symbols'])
        view.prev_signal.click()
        self.assertEqual('PanelRun', view._last_trace['query'])

    def test_ambiguity_and_history(self):
        view = SignalTraceView()
        self.addCleanup(view.close)
        view.set_graph(symbols(('A', 'Start', 'I0.0'), ('B', 'Pump', 'I0.0')), initial_query='I0.0')
        self.assertEqual(len(view._last_trace['candidates']), 2)
        view.trace_query('Start')
        view.trace_query('Pump')
        view.prev_signal.click()
        self.assertIn('Start', view.trace_title.text())
        view.next_signal.click()
        self.assertIn('Pump', view.trace_title.text())
        view.cross_only_check.setChecked(True)
        self.assertEqual(view.signal_tree.topLevelItemCount(), 0)
        self.assertNotIn('Pump', view.trace_title.text())

    def test_de_filter_and_stale_result(self):
        view = SignalTraceView()
        self.addCleanup(view.close)
        view.set_graph(symbols(('P', 'Motor', 'I0.0')))
        view.search.setText('E0.0')
        view._trace_from_input()
        self.assertEqual(view.dir_count.text(), '1 / 1')
        view._set_filter('DRIVE')
        self.assertNotIn('Motor', view.trace_title.text())
        view.set_graph(symbols(('P', 'Motor', 'I0.0')))
        self.assertFalse(view.search.text())

    def test_signal_trace_view_and_entry_points(self):
        """SignalTraceView renders confirmed vs name matches, emits jumps, and entry buttons work."""
        sys_view = SystemPackView()
        self.addCleanup(sys_view.close)
        self.assertEqual(sys_view.tabs.labels, ('Проекты', 'Документация', 'Сквозная навигация'))

        proj_view = ProjectPackView()
        self.addCleanup(proj_view.close)
        self.assertEqual(proj_view.trace_button.text(), 'Сигналы')
        proj_spy = QSignalSpy(proj_view.trace_signals_requested)
        proj_view.trace_button.click()
        self.assertEqual(proj_spy.count(), 1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = initialise(root / 'lib')
            import_packs(cat, ROOT / 'samples/DemoLine_01_PortablePack.zip')
            sys_id = cat.list_systems()[0]['system_id']
            graph = build_signal_graph_from_catalog(cat, root / 'ws', system_id=sys_id)

            view = SignalTraceView()
            self.addCleanup(view.close)
            view.resize(1020, 680)
            view.show()
            view.set_graph(graph, initial_query='Motor_M1_Start')
            self.app.processEvents()

            self.assertIn('I0.0', view.trace_title.text())
            self.assertIn('Схема PDF', view.chain_strip.text())
            self.assertIn('HMI', view.chain_strip.text())

            jump_spy = QSignalSpy(view.jump_requested)
            from PySide6.QtWidgets import QPushButton
            open_buttons = [b for b in view.body.findChildren(QPushButton) if 'Открыть' in b.text()]
            self.assertGreaterEqual(len(open_buttons), 5)
            open_buttons[0].click()
            self.assertEqual(jump_spy.count(), 1)
            self.assertIn(jump_spy.at(0)[0]['kind'], ('pdf', 'raw'))

            # RawBrowser trace button extracts selected block name and emits trace_signal_requested.
            class _NoopTasks:
                def start(self, work, done, failed):
                    pass

            rb = RawBrowser(root / 'ws', _NoopTasks())
            self.addCleanup(rb.close)
            rb.set_catalog(
                [{'id': 'p1', 'name': 'Demo_PLC', 'format': 'STEP7_CLASSIC', 'machine': ''}],
                [{'id': 'r1', 'project_id': 'p1', 'name': 'OB1', 'path': str(root / 'OB1.awl'), 'format': 'AWL'}],
                {},
            )
            rb.select_raw('r1')
            self.assertTrue(rb.trace_button.isEnabled())
            raw_spy = QSignalSpy(rb.trace_signal_requested)
            rb.trace_button.click()
            self.assertEqual(raw_spy.count(), 1)
            self.assertEqual(raw_spy.at(0), ['OB1'])
            rb.preview.show_artifact(dict(id='r1', name='OB1', path='OB1.awl', format='AWL'),
                                     dict(path='OB1.awl', format='AWL', text='A Motor_M1_Start', binary=False, truncated=False))
            editor = rb.preview._source_editor
            editor.setTextCursor(editor.document().find('Motor_M1_Start'))
            rb.trace_button.click()
            self.assertEqual(raw_spy.at(1), ['Motor_M1_Start'])

    def test_nested_struct_drive_words_dedup_tree_and_line_highlight(self):
        """Verify nested DB STRUCT STW/ZSW drive links, block dedup, tree navigation, contrast & line highlight."""
        g = SignalGraph(scope_label='DemoLine_DriveTest')
        g.register_project('plc1', 'Demo_PLC', 'STEP7_CLASSIC', version_id='v1')
        g.register_project('drv1', 'Demo_Drives', 'STARTER', version_id='v2')

        # Symbols table with analog LoadCell sensor + output valve
        g.ingest_member(
            project_pack_id='plc1', version_id='v1', environment='STEP7_CLASSIC',
            member='stored_symbols/10/SYMBOLS.csv', raw_sha256='sha-sym',
            text=(
                'symbol,address_iec,data_type,comment\n'
                '"Load_Cell_01","PIW 256","INT","Tension Load Cell"\n'
                '"PAW602","PQW 602","INT","Proportional Valve"\n'
                '"SinamicsCU1","DB 120","DB 120","CU320 Control Block"\n'
                '"ITF_MainDrive","DB 121","DB 121","Main Drive Interface"\n'
            ),
        )
        # Nested STRUCT DB120 (Control_Unit) + DB121 (MainDrive) sharing CW_00 tail — must NOT cross-bleed!
        db120_text = (
            'DATA_BLOCK "SinamicsCU1"\n'
            'STRUCT\n'
            '  WriteToCU320 : STRUCT\n'
            '    PZD1 : STRUCT\n'
            '      CW_08 : BOOL ; // Bit 8\n'
            '      CW_09 : BOOL ; // Bit 9\n'
            '      CW_10 : BOOL ; // Bit 10\n'
            '      CW_11 : BOOL ; // Bit 11\n'
            '      CW_12 : BOOL ; // Bit 12\n'
            '      CW_13 : BOOL ; // Bit 13\n'
            '      CW_14 : BOOL ; // Bit 14\n'
            '      CW_15 : BOOL ; // Bit 15\n'
            '      CW_00 : BOOL ; // PZD1 Command Word (r2090.0) --> p738 Cooling Fan\n'
            '    END_STRUCT ;\n'
            '  END_STRUCT ;\n'
            'END_STRUCT ;\n'
            'BEGIN\n'
            'END_DATA_BLOCK\n'
        )
        db121_text = (
            'DATA_BLOCK "ITF_MainDrive"\n'
            'STRUCT\n'
            '  WriteToDrive : STRUCT\n'
            '    PZD1 : STRUCT\n'
            '      CW_08 : BOOL ;\n'
            '      CW_09 : BOOL ;\n'
            '      CW_10 : BOOL ;\n'
            '      CW_11 : BOOL ;\n'
            '      CW_12 : BOOL ;\n'
            '      CW_13 : BOOL ;\n'
            '      CW_14 : BOOL ;\n'
            '      CW_15 : BOOL ;\n'
            '      CW_00 : BOOL ; // PZD1 Command Word (r2090.0) --> p840.0 Run Drive\n'
            '    END_STRUCT ;\n'
            '  END_STRUCT ;\n'
            'END_STRUCT ;\n'
            'BEGIN\n'
            'END_DATA_BLOCK\n'
        )
        fc111_text = (
            'FUNCTION FC 111 : VOID\n'
            'BEGIN\n'
            'NETWORK\n'
            'TITLE = Valve and Drive Exchange\n'
            '  L "Load_Cell_01";\n'
            '  T "PAW602";\n'
            '  CALL "DPWR_DAT"\n'
            '  (\n'
            '    LADDR := W#16#100,\n'
            '    RECORD := "SinamicsCU1".WriteToCU320\n'
            '  );\n'
            'END_FUNCTION\n'
        )
        g.ingest_member(
            project_pack_id='plc1', version_id='v1', environment='STEP7_CLASSIC',
            member='source/controllers/c1/programs/p1/blocks/DB120.awl', raw_sha256='sha-db120', text=db120_text,
        )
        g.ingest_member(
            project_pack_id='plc1', version_id='v1', environment='STEP7_CLASSIC',
            member='source/controllers/c1/programs/p1/blocks/DB121.awl', raw_sha256='sha-db121', text=db121_text,
        )
        g.ingest_member(
            project_pack_id='plc1', version_id='v1', environment='STEP7_CLASSIC',
            member='source/controllers/c1/programs/p1/blocks/FC111.awl', raw_sha256='sha-fc111', text=fc111_text,
        )
        # Recovery / monolith duplicates must be ignored completely!
        g.ingest_member(
            project_pack_id='plc1', version_id='v1', environment='STEP7_CLASSIC',
            member='recovery_phase2/GENERATED_FC111.awl', raw_sha256='sha-gen', text=fc111_text,
        )
        g.ingest_member(
            project_pack_id='plc1', version_id='v1', environment='STEP7_CLASSIC',
            member='source/ALL_BLOCKS.awl', raw_sha256='sha-all', text=fc111_text,
        )
        # STARTER BICO links for Control_Unit (p738) and MainDrive (p840)
        g.ingest_member(
            project_pack_id='drv1', version_id='v2', environment='STARTER',
            member='state/jobs/starter/j1/BICO_LINKS.csv', raw_sha256='sha-bico',
            text=(
                'Device,DriveObject,Parameter,Name,Target,RawXmlValue,DecodedByCom\n'
                'S120_CU320,Control_Unit,p738,BI: CU signal source for DI/DO 8,2090:0:.,136970240,1\n'
                'S120_CU320,MainDrive,p840,BI: ON / OFF (OFF1),2090:0:.,136970240,1\n'
                'S120_CU320,MainDrive,p844,BI: No coast-down,4294967295,4294967295,0\n'
            ),
        )
        g.finalize()

        # 1. Verify zero recovery/monolith blocks
        self.assertEqual([b['block_id'] for b in g.plc_blocks], ['FC111'])

        # 2. Verify DB120.DBX1.0 traces cleanly to Control_Unit p738 + SFC15 with ZERO DB121 cross-bleed!
        res = g.trace('DB120.DBX1.0')
        sym_titles = [h['title'] for h in res['confirmed'] if h['stage'] == 'SYMBOL']
        self.assertEqual(sym_titles, ['SinamicsCU1.WriteToCU320.PZD1.CW_00'])
        self.assertEqual(res['confirmed'][0]['jump']['line_no'], 13)
        drv_hops = [h for h in res['confirmed'] if h['stage'] == 'DRIVE']
        self.assertTrue(any('Control_Unit' in h['title'] and 'p738' in h['title'] for h in drv_hops))
        self.assertEqual(drv_hops[0]['jump']['drive_do'], 'Control_Unit')
        self.assertEqual(drv_hops[0]['jump']['drive_tab'], 'bico')
        self.assertTrue(any('DPWR_DAT' in h['title'] for h in res['confirmed'] if h['stage'] == 'LOGIC'))

        # 3. Verify analog Load_Cell_01 PIW256 is grouped under INPUTS with NO false DRIVE domain!
        items = g.catalog_signals()
        lc = next(i for i in items if i['address'] == 'PIW256')
        self.assertEqual(lc['group'], 'INPUTS')
        self.assertNotIn('DRIVE', lc['domains'])

        # 4. Verify cache serialization round-trip
        g_restored = SignalGraph.from_cache_dict(g.to_cache_dict())
        self.assertEqual(len(g_restored.trace('DB120.DBX1.0')['confirmed']), len(res['confirmed']))

        # 5. Verify grouped SignalTraceView tree, search through cross_only, and theme selection contrast
        view = SignalTraceView()
        self.addCleanup(view.close)
        view.set_graph(g_restored)
        self.app.processEvents()
        top_labels = [view.signal_tree.topLevelItem(i).text(0) for i in range(view.signal_tree.topLevelItemCount())]
        self.assertIn('Входы ПЛК (I / PI)', top_labels)
        self.assertIn('Выходы ПЛК (Q / PQ)', top_labels)
        self.assertIn('Приводы (STW / ZSW / PZD / BICO)', top_labels)

        view.cross_only_check.setChecked(True)
        view.search.setText('PQW602')
        view._populate_directory()
        self.assertGreaterEqual(view.signal_tree.topLevelItemCount(), 1)

        for mode in ('light', 'dark'):
            qss = stylesheet(mode)
            self.assertIn('QTreeWidget#signalTraceTree::item:selected', qss)
            self.assertRegex(qss, r'QListWidget#systemPicker::item:selected[^{]*\{[^}]*color:')

        # 6. Verify RawPreview exact line highlighting in AWL and row filtering in table
        raw_awl = {'id': 'r-fc111', 'name': 'FC111', 'path': 'FC111.awl', 'format': 'AWL'}
        prepared_awl = {'path': 'FC111.awl', 'format': 'AWL', 'text': fc111_text, 'binary': False, 'truncated': False}
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.show_artifact(raw_awl, prepared_awl)
        preview.focus_highlight('PAW602', line_no=6)
        self.app.processEvents()
        self.assertEqual(preview._awl._highlight_lines, [5])
        self.assertIn('PAW602', preview._awl.textCursor().block().text())

        raw_csv = {'id': 'r-sym', 'name': 'SYMBOLS.csv', 'path': 'SYMBOLS.csv', 'format': 'CSV'}
        prepared_csv = {
            'path': 'SYMBOLS.csv', 'format': 'CSV', 'binary': False, 'truncated': False,
            'columns': ['Symbol', 'Address'],
            'rows': [['Load_Cell_01', 'PIW256'], ['PAW602', 'PQW602']],
        }
        preview.show_artifact(raw_csv, prepared_csv)
        preview.focus_highlight('PAW602')
        self.app.processEvents()
        self.assertEqual(preview.table_search.text(), 'PAW602')
        self.assertEqual(preview._table.model().rowCount(), 1)


if __name__ == '__main__':
    unittest.main()
