"""Stage 2 synthetic tests for STARTER readiness, Hybrid+ parser, adapter and dual queueing.

All fixtures are generated inside temporary directories using purely synthetic
names and identifiers so no Siemens installation or real engineering project is
required.
"""
import csv
import json
import os
import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QGridLayout

from coordinator.adapters.starter import StarterAdapter
from coordinator.cli import adapter_for
from coordinator.client import submit
from coordinator.contracts import (
    STARTER_PROJECT_PROFILE,
    STARTER_PROJECT_SELECTION,
    validate_request,
)
from coordinator.files import atomic_json, digest
from coordinator.runner import run_next
from coordinator.starter_export import (
    STARTER_RESULT_SCHEMA,
    STARTER_SUMMARY_SCHEMA,
    audit_starter,
    diagnose_saved_starter_export,
    parse_starter_xml_export,
    publish_starter_artifacts,
    starter_request,
)
from coordinator.starter_readiness import (
    STARTER_READINESS_PATH,
    STARTER_READINESS_SCHEMA,
    prepare_starter_readiness,
    probe_starter_status,
    starter_bridge_pin,
    validate_starter_environment,
)
from coordinator.store import JobStore
from factory_desktop.services import operator_jobs
from factory_desktop.services.coordinator_jobs import _queue_names
from factory_desktop.services.project_browser import scan_projects
from factory_desktop.ui import motion
from factory_desktop.ui.projects import _abbreviate_issue, project_rows
from factory_desktop.ui.window import MainWindow
from test_starter_stage1_detection import (
    _create_plc_station_and_blocks,
    _create_starter_database,
)


_SAMPLE_TOPOLOGY_XML = """<?xml version="1.0" encoding="utf-8"?>
<ISATopologyNavigate>
  <SATopology MasterDeviceID="1" Type="Persistent">
    <SAComponents>
      <SAComponentBox MLFB="6SL3040-1MA01-0Axx" Name="DriveCabinet_01" ThirdPartyBox="False">
        <SAComponent DeviceID="1" IsActive="True" MLFB="6SL3040-1MA01-0Axx" Name="DriveCabinet_01"/>
      </SAComponentBox>
      <SAComponentBox MLFB="6SL3320-1TE32-1AAx" Name="Axis_01_Power" ThirdPartyBox="False"/>
    </SAComponents>
  </SATopology>
</ISATopologyNavigate>
"""

_SAMPLE_ISYMBOL_XML = """<?xml version="1.0" encoding="utf-8"?>
<ISymbol Type="ISymbol">
  <Default_Symbols>
    <Symbol Name="r128">
      <Value Type="VT_UI4" Value="4743508"/>
      <ESSymbolDescr Name="r128" TypeSpec="ES_UDOUBLEINT">
        <VarInitDefVal Type="VT_UI4" Value="0"/>
      </ESSymbolDescr>
    </Symbol>
    <Symbol Name="p307">
      <Members>
        <Symbol Name="p307[0]">
          <Value Type="VT_R4" Value="55.0"/>
          <ESSymbolDescr Name="p307[0]" TypeSpec="ES_REAL">
            <VarInitDefVal Type="VT_R4" Value="0.0"/>
          </ESSymbolDescr>
        </Symbol>
      </Members>
    </Symbol>
    <Symbol Name="p404">
      <Members>
        <Symbol Name="p404[0]">
          <Value Type="VT_UI4" Value="1085488"/>
          <ESSymbolDescr Name="p404[0]" TypeSpec="ES_UDOUBLEINT">
            <VarInitDefVal Type="VT_UI4" Value="0"/>
          </ESSymbolDescr>
        </Symbol>
      </Members>
    </Symbol>
    <Symbol Name="p840">
      <Members>
        <Symbol Name="p840[0]">
          <Value Type="VT_UI4" Value="137034752"/>
          <ESSymbolDescr Name="p840[0]" TypeSpec="ES_UDOUBLEINT">
            <VarInitDefVal Type="VT_UI4" Value="0"/>
          </ESSymbolDescr>
        </Symbol>
      </Members>
    </Symbol>
    <Symbol Name="p1080">
      <Members>
        <Symbol Name="p1080[0]">
          <Value Type="VT_R4" Value="0.0"/>
          <ESSymbolDescr Name="p1080[0]" TypeSpec="ES_REAL">
            <VarInitDefVal Type="VT_R4" Value="0"/>
          </ESSymbolDescr>
        </Symbol>
      </Members>
    </Symbol>
  </Default_Symbols>
</ISymbol>
"""


def _fake_registration(root):
    """Build a synthetic 32-bit STARTER COM registration backed by temporary files."""
    dll = root / 'fake_s7bin/U7WSCOAX.DLL'
    dll.parent.mkdir(parents=True, exist_ok=True)
    dll.write_bytes(b'fake-starter-com-dll')
    ps = root / 'fake_syswow64/powershell.exe'
    ps.parent.mkdir(parents=True, exist_ok=True)
    ps.write_bytes(b'fake-ps')
    return {
        'progid': 'Simotion.Application',
        'clsid': '{ABB9F12F-ADF9-484C-BD00-06FA51EF9D72}',
        'dll_path': str(dll),
        'dll_sha256': digest(dll),
        'exe_path': '',
        'powershell_x86': str(ps),
    }


def _write_valid_readiness(ws, reg, *, fingerprint='fp-synth'):
    profile = {
        'schema': STARTER_READINESS_SCHEMA,
        'checked_utc': '2026-12-08T00:00:00+00:00',
        'machine_fingerprint': fingerprint,
        'bridge_pin': starter_bridge_pin(),
        'registration': reg,
        'com_smoke_ok': True,
        'starter_version': 'V5.4.2.1',
        'install_path': 'C:/Fixture/Siemens/STARTER',
    }
    atomic_json(ws / STARTER_READINESS_PATH, profile)
    return profile


class StarterReadinessTests(unittest.TestCase):
    """Verify read-only readiness pinning, drift invalidation and explicit smoke check."""

    def test_validate_starter_environment_detects_missing_and_drift(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            reg = _fake_registration(root)

            with self.assertRaisesRegex(ValueError, 'STARTER_ENVIRONMENT_CHECK_REQUIRED'):
                validate_starter_environment(ws, reg=reg, fingerprint='fp-1')

            _write_valid_readiness(ws, reg, fingerprint='fp-1')
            validated = validate_starter_environment(ws, reg=reg, fingerprint='fp-1')
            self.assertEqual(validated['starter_version'], 'V5.4.2.1')

            with self.assertRaisesRegex(ValueError, 'STARTER_MACHINE_CHANGED'):
                validate_starter_environment(ws, reg=reg, fingerprint='fp-other')

            bad_reg = {**reg, 'dll_sha256': '0' * 64}
            with self.assertRaisesRegex(ValueError, 'STARTER_REGISTRATION_CHANGED'):
                validate_starter_environment(ws, reg=bad_reg, fingerprint='fp-1')

            with patch('coordinator.starter_readiness.starter_bridge_pin', return_value='f' * 64):
                with self.assertRaisesRegex(ValueError, 'STARTER_BRIDGE_CHANGED'):
                    validate_starter_environment(ws, reg=reg, fingerprint='fp-1')

    def test_prepare_starter_readiness_runs_x86_smoke_script_and_persists_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            reg = _fake_registration(root)

            def fake_run(cmd, **kwargs):
                res_path = Path(cmd[cmd.index('-ResultPath') + 1])
                res_path.write_text(json.dumps({
                    'ok': True,
                    'progid': 'Simotion.Application',
                    'version': 'V5.4.2.1',
                    'install_path': 'C:/Fixture/Siemens/STARTER',
                }), encoding='utf-8')
                return type('Completed', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()

            with (
                patch('coordinator.starter_readiness.os.name', 'nt'),
                patch('coordinator.starter_readiness.starter_registration', return_value=reg),
                patch('coordinator.starter_readiness.machine_fingerprint', return_value='fp-smoke'),
                patch('coordinator.starter_readiness.subprocess.run', side_effect=fake_run) as run_mock,
            ):
                profile = prepare_starter_readiness(ws)
                self.assertTrue(profile['com_smoke_ok'])
                self.assertEqual(profile['starter_version'], 'V5.4.2.1')
                self.assertTrue((ws / STARTER_READINESS_PATH).is_file())
                # Verify 32-bit SysWOW64 PowerShell executable was invoked.
                self.assertEqual(run_mock.call_args.args[0][0], reg['powershell_x86'])
                status = probe_starter_status(ws)
                self.assertTrue(status['available'])
                self.assertTrue(status['static_ready'])
                self.assertEqual(status['version'], 'V5.4.2.1')


class StarterHybridParserAndAdapterTests(unittest.TestCase):
    """Verify Hybrid+ XML/COM parsing, artifact audit, contracts and end-to-end execution."""

    def test_parse_starter_xml_export_merges_com_and_filters_bico_accurately(self):
        with tempfile.TemporaryDirectory() as folder:
            xml_root = Path(folder) / 'xml'
            dev_dir = xml_root / '01_DriveCabinet_01' / 'XML_DriveCabinet_01'
            do_dir = dev_dir / 'Axis_01'
            do_dir.mkdir(parents=True)
            (dev_dir / 'ISATopologyNavigate.xml').write_text(_SAMPLE_TOPOLOGY_XML, encoding='utf-8')
            (do_dir / 'ISymbol.xml').write_text(_SAMPLE_ISYMBOL_XML, encoding='utf-8')

            com_enrichment = {
                'schema': 'factory-starter-com-enrichment-v1',
                'devices': [{
                    'device_name': 'DriveCabinet_01',
                    'device_folder': '01_DriveCabinet_01',
                    'type_name': 'DVCU320_2_S120_PN.4.7',
                    'external_type_name': 'SINAMICS_S120_2_PN',
                    'dcc_units': [{
                        'name': 'Chart_01',
                        'type_name': 'UMCPlan.1.0',
                        'assigned_do': 'Axis_01',
                        'param_base': 500,
                    }],
                    'drive_objects': [{
                        'name': 'Axis_01',
                        'parameters': [
                            {'number': 307, 'index': 0, 'act_value': '55', 'dimension': 'kW', 'comment': 'Rated motor power', 'reason': 'passport'},
                            {'number': 404, 'index': 0, 'act_value': '1085488', 'dimension': '', 'comment': 'Encoder configuration effective', 'reason': 'bico'},
                            {'number': 840, 'index': 0, 'act_value': '2090:0:.', 'dimension': '', 'comment': 'BI: ON / OFF (OFF1)', 'reason': 'bico'},
                        ],
                    }],
                }],
            }

            parsed = parse_starter_xml_export(xml_root, com_enrichment)
            summary = parsed['summary']
            self.assertEqual(summary['schema'], STARTER_SUMMARY_SCHEMA)
            self.assertEqual(summary['devices_total'], 1)
            self.assertEqual(summary['drive_objects_total'], 1)
            self.assertEqual(summary['dcc_units_total'], 1)
            self.assertEqual(summary['parameters_total'], 5)

            by_param = {row['Parameter']: row for row in parsed['params_rows']}
            # Numeric 0.0 vs 0 must NOT be flagged as changed.
            self.assertEqual(by_param['p1080']['Changed'], '0')
            self.assertEqual(by_param['p307']['Changed'], '1')
            self.assertEqual(by_param['p307']['Unit'], 'kW')
            self.assertEqual(by_param['p307']['Source'], 'COM+XML')
            self.assertEqual(by_param['p840']['Value'], '2090:0:.')
            self.assertEqual(by_param['p840']['RawXmlValue'], '137034752')

            # ONLY real writable BICO sink p840 belongs in BICO_LINKS.csv (not r128 or p404 mask).
            self.assertEqual(len(parsed['bico_rows']), 1)
            self.assertEqual(parsed['bico_rows'][0]['Parameter'], 'p840')
            self.assertEqual(parsed['bico_rows'][0]['Target'], '2090:0:.')
            self.assertEqual(parsed['bico_rows'][0]['DecodedByCom'], '1')

            mlfbs = {c['order_number'] for c in parsed['topology']['components']}
            self.assertIn('6SL3 040-1MA01-0Axx', mlfbs)
            self.assertIn('6SL3 320-1TE32-1AAx', mlfbs)

    def test_starter_request_rejects_pure_plc_and_validates_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            out = root / 'out'
            out.mkdir()

            plc_dir = root / 'PurePlc'
            _create_plc_station_and_blocks(plc_dir)
            plc_s7p = plc_dir / 'PurePlc.s7p'
            plc_s7p.write_bytes(b's7p-plc')
            with self.assertRaisesRegex(ValueError, 'STARTER_DATABASE_NOT_FOUND'):
                starter_request(
                    {'id': 'p1', 'name': 'PurePlc', 'path': str(plc_s7p), 'metadata': {'identity_scope': 'PROJECT_ONLY'}},
                    ws, out,
                )

            drv_dir = root / 'DriveProj'
            _create_starter_database(drv_dir)
            drv_s7p = drv_dir / 'DriveProj.s7p'
            drv_s7p.write_bytes(b's7p-drv')
            req = starter_request(
                {'id': 'p2', 'name': 'DriveProj', 'path': str(drv_s7p), 'metadata': {'identity_scope': 'PROJECT_ONLY'}},
                ws, out,
            )
            self.assertEqual(req['profile'], STARTER_PROJECT_PROFILE)
            self.assertEqual(req['source']['format'], 'STARTER')
            self.assertEqual(req['selection'], [STARTER_PROJECT_SELECTION])
            self.assertIsInstance(adapter_for(ws, req), StarterAdapter)

            # Contract rejects missing container manifest or non-.s7p path.
            bad = json.loads(json.dumps(req))
            bad['source']['path'] = str(drv_dir / 'DriveProj.mcp')
            with self.assertRaisesRegex(ValueError, 'STARTER_PROJECT_REQUEST_REQUIRED'):
                validate_request(bad)

    def test_end_to_end_runner_with_mocked_worker_seals_and_delivers_verified_output(self):
        self._assert_runner_delivers_xml(_SAMPLE_ISYMBOL_XML, 'SUCCEEDED')

    def test_end_to_end_runner_seals_truncated_symbols_as_partial(self):
        self._assert_runner_delivers_xml('<ISymbol><Symbol Name="p840">', 'PARTIAL')

    def _assert_runner_delivers_xml(self, symbols_xml, expected_state):
        """Check native sealing, RAW delivery and content coverage with a simulated worker."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            out = root / 'out'
            out.mkdir()
            reg = _fake_registration(root)
            _write_valid_readiness(ws, reg, fingerprint='fp-e2e')

            proj_dir = root / 'CellProject'
            _create_plc_station_and_blocks(proj_dir)
            _create_starter_database(proj_dir)
            s7p = proj_dir / 'CellProject.s7p'
            s7p.write_bytes(b's7p-cell')
            before_sha = digest(s7p)

            req = starter_request(
                {'id': 'cell', 'name': 'CellProject', 'path': str(s7p), 'metadata': {'identity_scope': 'PROJECT_ONLY'}},
                ws, out,
            )
            submit(req, ws)

            def fake_worker(exe, args, cwd, workspace, emit, stop_requested, progress_path, stop_file, timeout, *, registration=None):
                spec = json.loads(Path(args[args.index('-SpecPath') + 1]).read_text(encoding='utf-8'))
                # Verify worker only receives an isolated copy path, never the original s7p.
                self.assertNotEqual(Path(spec['copy_s7p']).resolve(), s7p.resolve())
                self.assertTrue(Path(spec['copy_s7p']).is_file())
                emit(phase='STARTER_XML_EXPORT', native_launch_attempted=True, processed=0, total=1)
                dev_xml = Path(spec['raw_xml_dir']) / '01_DriveCabinet_01' / 'XML_DriveCabinet_01'
                (dev_xml / 'Axis_01').mkdir(parents=True, exist_ok=True)
                (dev_xml / 'ISATopologyNavigate.xml').write_text(_SAMPLE_TOPOLOGY_XML, encoding='utf-8')
                (dev_xml / 'Axis_01' / 'ISymbol.xml').write_bytes(symbols_xml.encode('utf-8'))
                Path(spec['com_enrichment_json']).write_text(json.dumps({
                    'schema': 'factory-starter-com-enrichment-v1',
                    'devices': [{
                        'device_name': 'DriveCabinet_01',
                        'device_folder': '01_DriveCabinet_01',
                        'dcc_units': [],
                        'drive_objects': [{
                            'name': 'Axis_01',
                            'parameters': [
                                {'number': 840, 'index': 0, 'act_value': '2090:0:.', 'comment': 'BI: ON / OFF (OFF1)', 'reason': 'bico'},
                            ],
                        }],
                    }],
                }), encoding='utf-8')
                Path(spec['status_json']).write_text(json.dumps({
                    'schema': 'factory-starter-worker-status-v1',
                    'ok': True,
                    'starter_version': 'V5.4.2.1',
                    'devices': [{'name': 'DriveCabinet_01', 'folder': '01_DriveCabinet_01', 'xml_files': 2, 'errors': []}],
                    'errors': [],
                }), encoding='utf-8')
                emit(native_cleanup_proven=True)
                return {'returncode': 0, 'cleanup_proven': True, 'remaining_processes': [], 'nonblocking_siemens_processes': []}

            with (
                patch('coordinator.starter_readiness.starter_registration', return_value=reg),
                patch('coordinator.starter_readiness.machine_fingerprint', return_value='fp-e2e'),
                patch('coordinator.starter_export._run_starter_worker', side_effect=fake_worker),
            ):
                with JobStore(ws) as store:
                    res = run_next(store, lambda r: adapter_for(ws, r))
                    status = store.status(req['request_id'])

            self.assertEqual(status['state'], expected_state)
            self.assertTrue(status['sealed'])
            self.assertTrue(status['cleanup_proven'])
            self.assertEqual(status['details']['delivery_status'], 'VERIFIED')
            self.assertEqual(digest(s7p), before_sha)
            # Temporary work copy must be removed after run.
            self.assertFalse((ws / 'work/starter' / req['request_id']).exists())
            # Delivery folder uses a human-readable short name and contains MANIFEST.json + RECEIPT.json.
            delivered = Path(status['details']['delivery']['path'])
            self.assertEqual(delivered.parent.resolve(), out.resolve())
            self.assertIn('STARTER', delivered.name)
            self.assertIn(req['request_id'].replace('-', '')[:8], delivered.name)
            self.assertTrue((delivered / 'MANIFEST.json').is_file())
            self.assertTrue((delivered / 'RECEIPT.json').is_file())
            self.assertEqual(res['schema'], STARTER_RESULT_SCHEMA)
            self.assertEqual(res['outcome'], expected_state)
            receipt = json.loads((ws / status['details']['receipt']['path']).read_bytes())
            self.assertEqual(receipt['audit']['files_verified'], len(res['files']))
            self.assertEqual(receipt['audit']['files_integrity'], 'VERIFIED')
            summary = res['summary']
            job_dir = ws / res['starter_job_path']
            status_report = json.loads((job_dir / 'STARTER_EXPORT_STATUS.json').read_bytes())
            self.assertEqual(status_report['devices'], summary['devices'])
            self.assertEqual(status_report['parse_errors'], summary['parse_errors'])
            self.assertEqual(status_report['files_integrity'], 'HASHED')
            self.assertEqual(summary['xml_files_expected'], 2)
            self.assertEqual(summary['xml_files_found'], 2)
            symbol_path = 'xml/01_DriveCabinet_01/XML_DriveCabinet_01/Axis_01/ISymbol.xml'
            self.assertEqual((job_dir / symbol_path).read_bytes(), symbols_xml.encode('utf-8'))
            if expected_state == 'PARTIAL':
                self.assertEqual(summary['xml_files_corrupt'], 1)
                self.assertEqual(summary['xml_files_parsed'], 1)
                self.assertTrue(res['remaining'])
                self.assertEqual(summary['parse_errors'][0]['relative_path'], symbol_path)
                self.assertEqual(summary['parse_errors'][0]['error_type'], 'ParseError')
                self.assertIn('line 1', summary['parse_errors'][0]['message'])
                self.assertEqual(receipt['audit']['parse_completeness'], 'PARTIAL')
                self.assertGreaterEqual(receipt['audit']['parse_errors_count'], 1)
            else:
                self.assertEqual(receipt['audit']['parse_completeness'], 'COMPLETE')
                self.assertEqual(receipt['audit']['parse_errors_count'], 0)

    def test_empty_xml_is_valid_but_corrupt_topology_and_header_are_reported(self):
        """Cover zero parameters, unreadable reports and unrecognized XML independently."""
        with tempfile.TemporaryDirectory() as folder:
            xml_root = Path(folder)
            device_dir = xml_root / '01_Empty'
            (device_dir / 'Axis').mkdir(parents=True)
            (device_dir / 'Axis' / 'ISymbol.xml').write_bytes(b'<ISymbol/>')
            worker_device = {'name': 'Empty', 'folder': device_dir.name, 'xml_files': 1,
                             'drive_objects': ['Axis']}
            worker_status = {'ok': True, 'devices': [worker_device]}
            summary = parse_starter_xml_export(xml_root, worker_status=worker_status)['summary']
            self.assertEqual(summary['parameters_total'], 0)
            self.assertEqual(summary['parse_completeness'], 'COMPLETE')
            self.assertEqual(summary['devices_completeness'], 'COMPLETE')
            self.assertEqual(summary['parse_errors'], [])

            (device_dir / 'ISATopologyNavigate.xml').write_bytes(b'<ISATopologyNavigate>')
            (device_dir / 'XML_Empty.xml').write_bytes(b'<Device')
            (device_dir / 'unknown.xml').write_bytes(b'<Unrecognized/>')
            worker_device['xml_files'] = 4
            summary = parse_starter_xml_export(xml_root, worker_status=worker_status)['summary']
            self.assertEqual(summary['xml_files_corrupt'], 2)
            self.assertEqual(summary['xml_files_unsupported'], 1)
            self.assertEqual(summary['xml_files_skipped'], 3)
            self.assertEqual(summary['parse_completeness'], 'PARTIAL')
            self.assertEqual(summary['devices_completeness'], 'COMPLETE')
            by_stage = {issue['stage']: issue for issue in summary['parse_errors']}
            self.assertTrue(by_stage['topology']['relative_path'].endswith('/ISATopologyNavigate.xml'))
            self.assertEqual(by_stage['device_header']['error_type'], 'ParseError')
            self.assertEqual(by_stage['parameters']['error_type'], 'UnsupportedXml')
            self.assertIn('line 1', by_stage['topology']['message'])

    def test_worker_and_com_inventory_report_missing_devices_files_and_drive_objects(self):
        """A missing folder or COM-only drive object cannot satisfy XML coverage."""
        with tempfile.TemporaryDirectory() as folder:
            xml_root = Path(folder)
            device_dir = xml_root / '01_Present'
            device_dir.mkdir()
            (xml_root / '03_Empty').mkdir()
            (device_dir / 'XML_Present.xml').write_bytes(b'<Device/>')
            worker_status = {'ok': True, 'devices': [
                {'folder': '01_Present', 'name': 'Present', 'xml_files': 2},
                {'folder': '02_Absent', 'name': 'Absent', 'xml_files': 3},
                {'folder': '03_Empty', 'name': 'Empty', 'xml_files': 0},
            ]}
            com_data = {'devices': [
                {'device_folder': '01_Present', 'device_name': 'Present', 'drive_objects': [{'name': 'Axis'}]},
            ]}
            summary = parse_starter_xml_export(xml_root, com_data, worker_status)['summary']
            self.assertEqual(summary['xml_files_expected'], 5)
            self.assertEqual(summary['devices_total'], 2)
            self.assertEqual(summary['devices_completeness'], 'PARTIAL')
            self.assertEqual(summary['parse_completeness'], 'PARTIAL')
            self.assertCountEqual(summary['remaining'], ['01_Present', '02_Absent', '03_Empty'])
            self.assertEqual({issue['error_type'] for issue in summary['parse_errors']},
                             {'MissingDevice', 'MissingXml', 'MissingDriveObject'})

    def test_audit_starter_rejects_tampered_file_and_unproven_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            xml_root = root / 'xml'
            do_dir = xml_root / '01_Drive_A' / 'Axis_01'
            do_dir.mkdir(parents=True)
            (do_dir / 'ISymbol.xml').write_text(_SAMPLE_ISYMBOL_XML, encoding='utf-8')
            parsed = parse_starter_xml_export(xml_root)

            req_id = '11111111-2222-3333-4444-555555555555'
            out_dir = ws / 'state/jobs/starter' / req_id
            files = publish_starter_artifacts(out_dir, ws, parsed, {'ok': True}, {'source_unchanged': True}, xml_root)
            result = {
                'schema': STARTER_RESULT_SCHEMA,
                'source_unchanged': True,
                'cleanup_proven': True,
                'files': files,
            }
            request = {'request_id': req_id}
            audit = audit_starter(ws, result, request)
            self.assertTrue(audit['verified'])

            with self.assertRaisesRegex(ValueError, 'STARTER_AUDIT_CLEANUP_UNPROVEN'):
                audit_starter(ws, {**result, 'cleanup_proven': False}, request)

            # Tamper with expected sha256 to confirm hash audit catches drift.
            tampered = [{**files[0], 'sha256': '0' * 64}, *files[1:]]
            with self.assertRaisesRegex(ValueError, 'STARTER_AUDIT_FILE_HASH_MISMATCH'):
                audit_starter(ws, {**result, 'files': tampered}, request)


class StarterDriveIdentityTests(unittest.TestCase):
    """Exercise device-scoped ownership, conflict reports and combined XML coverage."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.version = Path(temporary.name)
        self.xml = self.version / 'xml'

    def write_xml(self, relative, content):
        """Write a synthetic XML document and return its path relative to xml/."""
        path = self.xml / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return relative

    def test_all_com_orders_preserve_exact_axis_names_and_values(self):
        axes = {'Axis1': '1', 'Axis10': '10', 'Axis11': '11'}
        objects = []
        for name, value in axes.items():
            self.write_xml(f'01_Device/{name.lower()}/ISymbol.xml',
                           f'<Symbol Name="p1080" Value="{value}"/>')
            objects.append({'name': name, 'drive_id': int(value), 'parameters': [
                {'number': 1080, 'act_value': value + '0'},
                {'number': 1082, 'act_value': value + '5'},
            ]})
        reference = None
        for order in permutations(objects):
            with self.subTest(order=[row['name'] for row in order]):
                parsed = parse_starter_xml_export(self.xml, {'devices': [{
                    'device_name': 'Device', 'device_folder': '01_Device', 'drive_objects': order,
                }]})
                self.assertEqual(parsed['summary']['parameters_total'], 6)
                actual = {(row['DriveObject'], row['Parameter']): row['Value'] for row in parsed['params_rows']}
                self.assertEqual(actual, {
                    (name, parameter): value + suffix
                    for name, value in axes.items()
                    for parameter, suffix in [('p1080', '0'), ('p1082', '5')]
                })
                if reference is None:
                    reference = parsed
                self.assertEqual(parsed, reference)

    def test_repeated_drive_names_and_ids_are_scoped_to_the_device_folder(self):
        devices = []
        for folder, name, value in [('01_A', 'A', '101'), ('02_B', '01_A', '202')]:
            self.write_xml(f'{folder}/SERVO_01/ISymbol.xml', '<Symbol Name="p1080" Value="1" DriveId="0"/>')
            devices.append({'device_folder': folder, 'device_name': name, 'drive_objects': [{
                'name': 'SERVO_01', 'drive_id': 0, 'parameters': [{'number': 1080, 'act_value': value}],
            }]})
        parsed = parse_starter_xml_export(self.xml, {'devices': devices})
        self.assertEqual([(row['Device'], row['DriveObject'], row['Value']) for row in parsed['params_rows']],
                         [('A', 'SERVO_01', '101'), ('01_A', 'SERVO_01', '202')])
        self.assertEqual(parsed['summary']['param_conflicts'], [])

    def test_explicit_identity_indexed_parameters_bico_and_prefixes(self):
        self.write_xml('01_Device/Axis1/ISymbol.xml', """
            <DriveObject Id="0010">
              <Symbol Name="p1080"><Members>
                <Symbol Name="p1080[0]"><Value Type="VT_R4" Value="5"/></Symbol>
                <Symbol Name="p1080[1]"><Value Type="VT_R4" Value="8"/></Symbol>
              </Members></Symbol>
              <Symbol Name="r1080" Value="90"/>
              <Symbol Name="r128" Value="4"/>
              <Symbol Name="p840[0]" DriveObject="010">
                <Value Type="VT_UI4" Value="137034752"/>
                <ESSymbolDescr><VarInitDefVal Value="0"/></ESSymbolDescr>
              </Symbol>
              <Symbol Name="p1082" DriveObject="axis11" Value="12"/>
            </DriveObject>
        """)
        parsed = parse_starter_xml_export(self.xml, {'devices': [{
            'device_folder': '01_Device',
            'drive_objects': [
                {'name': 'Axis1', 'drive_id': 1},
                {'name': 'Axis10', 'drive_id': 10, 'parameters': [
                    {'number': 1080, 'act_value': '999'},
                    {'number': 1080, 'prefix': 'p', 'act_value': '50'},
                    {'number': 1080, 'name': 'r1080', 'act_value': '91'},
                    {'number': 128, 'act_value': '40'},
                    {'number': 840, 'act_value': '2090:0:.'},
                ]},
                {'name': 'Axis11', 'drive_id': 11},
            ],
        }]})
        actual = {row['Parameter']: (row['DriveObject'], row['Index'], row['Value']) for row in parsed['params_rows']}
        self.assertEqual(actual, {
            'p1080': ('Axis10', 0, '50'), 'p1080[1]': ('Axis10', 1, '8'),
            'r1080': ('Axis10', 0, '91'), 'r128': ('Axis10', 0, '40'),
            'p840': ('Axis10', 0, '2090:0:.'), 'p1082': ('Axis11', 0, '12'),
        })
        self.assertEqual(parsed['summary']['parameters_total'], 6)
        self.assertEqual([(row['DriveObject'], row['Target']) for row in parsed['bico_rows']],
                         [('Axis10', '2090:0:.')])

    def test_token_boundaries_and_conflicts_survive_publication(self):
        first = self.write_xml('01_Device/Axis1/a.xml', '<Symbol Name="p1080[1]" Value="7"/>')
        second = self.write_xml('01_Device/Axis1/b.xml', '<Symbol Name="p1080[1]" Value="8"/>')
        self.write_xml('01_Device/Axis1/c.xml', '<Symbol Name="p1080[1]" Value="7"/>')
        self.write_xml('01_Device/Axis1/d.xml', '<Symbol Name="p1080[1]" Value="8"/>')
        ambiguous = self.write_xml('01_Device/Axis1-Axis10/ISymbol.xml', '<Symbol Name="p1080[1]" Value="9"/>')
        self.write_xml('01_Device/pack_Axis10.params/symbols.xml', '<Symbol Name="p1080[1]" Value="10"/>')
        self.write_xml('01_Device/pack_Axis11.params/symbols.xml', '<Symbol Name="p1080[1]" Value="11"/>')
        parsed = parse_starter_xml_export(self.xml, {'devices': [{
            'device_folder': '01_Device',
            'drive_objects': [
                {'name': 'Axis1', 'parameters': [{'number': 1080, 'index': 1, 'act_value': '70'}]},
                {'name': 'Axis10'},
            ],
        }]})
        self.assertEqual({row['DriveObject']: row['Value'] for row in parsed['params_rows']},
                         {'Axis1': '70', 'Axis1-Axis10': '9', 'Axis10': '10', 'pack_Axis11.params': '11'})
        conflicts = parsed['summary']['param_conflicts']
        self.assertEqual(conflicts, [{
            'device': '01_Device', 'device_folder': '01_Device', 'drive_object': 'Axis1',
            'parameter': 'p1080[1]', 'index': 1, 'values': ['7', '8'], 'xml_paths': [first, second],
        }])
        ambiguities = parsed['summary']['identity_ambiguities']
        self.assertEqual([(row['xml_path'], row['inferred_do'], row['candidates']) for row in ambiguities],
                         [(ambiguous, 'Axis1-Axis10', ['Axis1', 'Axis10'])])

        output = self.version / 'export'
        publish_starter_artifacts(output, self.version, parsed, {}, {}, self.xml)
        for name in ('STARTER_SUMMARY.json', 'STARTER_EXPORT_STATUS.json'):
            doc = json.loads((output / name).read_text(encoding='utf-8'))
            self.assertEqual(doc['param_conflicts'], conflicts)
            self.assertEqual(doc['identity_ambiguities'], ambiguities)

    def test_diagnose_saved_version_reports_without_writing_raw_or_receipts(self):
        first = self.write_xml('01_Device/Axis1/a.xml', '<Symbol Name="p1080" Value="1"/>')
        second = self.write_xml('01_Device/Axis1/b.xml', '<Symbol Name="p1080" Value="2"/>')
        longer = self.write_xml('01_Device/Axis10/ISymbol.xml', '<Symbol Name="p1080" Value="10"/>')
        (self.version / 'STARTER_SUMMARY.json').write_bytes(b'{"parameters_total":1}\r\n')
        (self.version / 'RECEIPT.json').write_bytes(b'{"synthetic":"old version"}\r\n')
        (self.version / 'DRIVE_PARAMS.csv').write_bytes(b'synthetic,axis1,1\r\n')

        def snapshot():
            return {p.relative_to(self.version): p.read_bytes() for p in self.version.rglob('*') if p.is_file()}

        before = snapshot()
        report = diagnose_saved_starter_export(self.version)
        self.assertEqual(len(report['param_conflicts']), 1)
        self.assertEqual(report['param_conflicts'][0]['xml_paths'], [first, second])
        self.assertEqual(report['param_conflicts'][0]['values'], ['1', '2'])
        self.assertEqual(report['potential_identity_collisions'], [{
            'device': '01_Device', 'device_folder': '01_Device', 'inferred_do': 'Axis10',
            'xml_paths': [longer], 'candidates': ['Axis1'],
        }])
        self.assertEqual(snapshot(), before)

    def test_corrupt_xml_alongside_axis1_and_axis10_preserves_identity_and_partial_status(self):
        """Combined P0 #2 + P0 #3: broken XML yields PARTIAL without merging Axis1/Axis10."""
        self.write_xml('01_Device/Axis1/ISymbol.xml', '<Symbol Name="p1080" Value="10"/>')
        self.write_xml('01_Device/Axis10/ISymbol.xml', '<Symbol Name="p1080" Value="20"/>')
        self.write_xml('01_Device/Axis11/ISymbol.xml', '<ISymbol><Symbol Name="p1080"')
        com = {'devices': [{
            'device_name': 'Device',
            'device_folder': '01_Device',
            'drive_objects': [
                {'name': 'Axis1', 'drive_id': 1},
                {'name': 'Axis10', 'drive_id': 10},
                {'name': 'Axis11', 'drive_id': 11},
            ],
        }]}
        worker = {'ok': True, 'devices': [{
            'name': 'Device',
            'folder': '01_Device',
            'xml_files': 3,
            'drive_objects': ['Axis1', 'Axis10', 'Axis11'],
        }]}
        parsed = parse_starter_xml_export(self.xml, com, worker)
        summary = parsed['summary']
        self.assertEqual({row['DriveObject']: row['Value'] for row in parsed['params_rows']},
                         {'Axis1': '10', 'Axis10': '20'})
        self.assertEqual(summary['xml_files_parsed'], 2)
        self.assertEqual(summary['xml_files_corrupt'], 1)
        self.assertEqual(summary['parse_completeness'], 'PARTIAL')
        self.assertEqual(summary['devices_completeness'], 'PARTIAL')
        self.assertEqual(summary['outcome'], 'PARTIAL')
        self.assertEqual(summary['remaining'], ['01_Device'])
        error_types = {issue['error_type'] for issue in summary['parse_errors']}
        self.assertEqual(error_types, {'ParseError', 'MissingDriveObject'})


class StarterDualQueueAndUiTests(unittest.TestCase):
    """Verify dual-job queueing (PLC + STARTER on same .s7p) and Settings UI card."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_plc_and_starter_scope_queues_two_sibling_jobs_without_dedup_collision(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            out = root / 'out'
            out.mkdir()
            src_root = root / 'sources'
            proj_dir = src_root / 'IntegratedCell'
            _create_plc_station_and_blocks(proj_dir)
            _create_starter_database(proj_dir)
            s7p = proj_dir / 'IntegratedCell.s7p'
            s7p.write_bytes(b's7p-integrated')

            project = {
                'id': 'local_11111111-1111-4111-8111-111111111111',
                'project_uuid': '11111111-1111-4111-8111-111111111111',
                'name': 'IntegratedCell',
                'path': str(s7p),
                'family': 'CLASSIC',
                'format': 'STEP7_CLASSIC',
                'version': 'CLASSIC_INSTALLED',
                'source_hash': digest(s7p),
                'ready': True,
                'metadata': {
                    'identity_scope': 'PROJECT_ONLY',
                    'classic_route': 'LEGACY_ORIGINAL',
                    'com_log_path': str(s7p),
                    'classic_kind': 'PLC_AND_STARTER',
                    'has_starter': True,
                    'starter_scope': 'plc_and_starter',
                    'starter_ready': True,
                },
            }

            added = operator_jobs.add_projects(ws, [project], destination=str(out), classic_mode='full', sources=[str(src_root)])
            self.assertEqual(added['added'], 2)
            self.assertEqual(added['duplicates'], 0)

            # Re-adding the same project while both are queued must deduplicate both.
            dup = operator_jobs.add_projects(ws, [project], destination=str(out), classic_mode='full', sources=[str(src_root)])
            self.assertEqual(dup['added'], 0)
            self.assertEqual(dup['duplicates'], 2)

            with JobStore(ws) as store:
                jobs = store.list_jobs(10)
                requests = [store.request(row['job_id']) for row in jobs]
            self.assertEqual({r['source']['format'] for r in requests}, {'STEP7_CLASSIC', 'STARTER'})
            # Both jobs share the exact same source path and identity for Stage 3 linking.
            self.assertEqual(len({r['source']['path'] for r in requests}), 1)
            self.assertEqual(len({json.dumps(r['identity'], sort_keys=True) for r in requests}), 1)

            names = _queue_names(ws, {r['request_id'] for r in requests})
            starter_id = next(r['request_id'] for r in requests if r['source']['format'] == 'STARTER')
            self.assertTrue(names[starter_id].endswith('· STARTER'))

    def test_scan_projects_marks_standalone_starter_ready_when_capability_verified(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            src = root / 'src'
            out = root / 'out'
            out.mkdir()
            proj = src / 'StandaloneDrive'
            (proj / 'Global').mkdir(parents=True)
            _create_starter_database(proj)
            (proj / 'StandaloneDrive.s7p').write_bytes(b's7p-standalone')

            caps_ready = {
                'classic': {'available': False, 'static_ready': False, 'native_qualified': False, 'reasons': []},
                'tia': {'portal_available': False, 'apis': {}, 'openness_member': False, 'fixed_workspace': False},
                'starter': {'available': True, 'static_ready': True, 'version': 'V5.4.2.1', 'reasons': []},
            }
            (row,) = scan_projects(ws, [src], out, capabilities=caps_ready, include_raw=False)['projects']
            self.assertEqual(row['family'], 'STARTER')
            self.assertTrue(row['ready'])
            self.assertEqual(row['readiness_code'], 'READY')

    def test_settings_starter_card_inspector_button_and_check_starter_flow(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch('factory_desktop.ui.window.APP_ROOT', root / 'application'):
                w = MainWindow(root / 'workspace', auto_load=False)
            self.addCleanup(w.close)
            self.addCleanup(motion.set_motion_enabled, motion._user_motion_enabled)
            w.set_animations(False)
            w.resize(980, 680)
            w.show()

            # Settings -> Environment keeps 2x2 grid intact AND shows STARTER card below it.
            w.show_page(7)
            w.settings_sections.setCurrentRow(2)
            self.app.processEvents()
            page = w.settings_stack.currentWidget()
            grid = page.findChild(QGridLayout, 'settingsDiagnosticsGrid')
            self.assertEqual((grid.rowCount(), grid.columnCount()), (2, 2))
            self.assertTrue(w.starter_environment_pill.isVisible())
            self.assertTrue(w.starter_check_button.isVisible())

            # Clicking check_starter dispatches background check and updates pill on completion.
            with patch.object(w.tasks, 'start') as start, patch.object(w, 'refresh') as refresh:
                w.starter_check_button.click()
                start.assert_called_once()
                self.assertFalse(w.starter_check_button.isEnabled())
                self.assertEqual(w.starter_environment_pill.text(), 'Проверка…')
                done_cb = start.call_args.args[1]
                done_cb({'starter_version': 'V5.4.2.1', 'com_smoke_ok': True})
                self.assertTrue(w.starter_check_button.isEnabled())
                self.assertEqual(w.starter_environment_pill.text(), 'Готова · V5.4.2.1')
                self.assertEqual(w.starter_environment_pill.property('tone'), 'ready')
                refresh.assert_called_once()

            # Inspector shows starter_button when blocked by STARTER environment check.
            w.show_page(1)
            w.browser_config['sources'] = ['C:/Fixture']
            w.browser_config['destination'] = 'C:/Out'
            issue = 'Нажмите «Проверить среду STARTER» в разделе «Настройки и среда»'
            self.assertEqual(_abbreviate_issue(issue), 'Проверьте среду STARTER')
            w.project_model.replace(project_rows([{
                'id': 'st1', 'family': 'STARTER', 'format': 'STARTER', 'version': 'STARTER',
                'path': 'C:/Fixture/Drive.s7p', 'ready': False, 'issues': issue,
                'metadata': {'classic_kind': 'STARTER_ONLY', 'has_starter': True, 'legacy_mcp_only': False},
            }]))
            w.filter_projects()
            w.project_inspector_toggle.click()
            w.project_table.setCurrentIndex(w.project_proxy.index(0, 1))
            self.app.processEvents()
            self.assertTrue(w.project_inspector.starter_button.isVisible())

    def test_jobs_table_environment_label_and_drive_counts_for_starter(self):
        from factory_desktop.services.job_metrics import counts_from_status
        from factory_desktop.ui.jobs_v01 import environment as jobs_environment

        row = {
            'job_id': 'j1',
            'state': 'SUCCEEDED',
            'execution_kind': 'NATIVE',
            'source_format': 'STARTER',
            'exact_version': 'STARTER',
            'details': {'processed': 7, 'remaining': [], 'progress_unit': 'приводов'},
        }
        self.assertEqual(jobs_environment(row), 'Siemens STARTER')
        counts = counts_from_status(row)
        self.assertEqual(counts['unit'], 'приводов')
        self.assertEqual((counts['total'], counts['success'], counts['errors'], counts['remaining']), (7, 7, 0, 0))

    def test_queue_names_apply_matching_machine_station_prefix_to_classic_and_starter(self):
        from factory_desktop.services.coordinator_jobs import classic_display_name
        from factory_desktop.services.job_details import describe_job

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws, out = root / 'ws', root / 'out'
            ws.mkdir()
            out.mkdir()
            src_root = root / 'sources'
            proj_dir = src_root / 'НС КМ09 Line01' / 'НС 4 PLC'
            _create_plc_station_and_blocks(proj_dir)
            _create_starter_database(proj_dir)
            s7p = proj_dir / 'Cell_04.s7p'
            s7p.write_bytes(b's7p-prefixed')

            self.assertEqual(classic_display_name('Cell_04', str(s7p)), 'КМ09 · НС4 · Cell_04')
            self.assertEqual(classic_display_name('КМ09 · НС4 · Cell_04', str(s7p)), 'КМ09 · НС4 · Cell_04')

            project = {
                'id': 'local_22222222-2222-4222-8222-222222222222',
                'project_uuid': '22222222-2222-4222-8222-222222222222',
                'name': 'Cell_04',
                'path': str(s7p),
                'family': 'CLASSIC',
                'format': 'STEP7_CLASSIC',
                'version': 'CLASSIC_INSTALLED',
                'source_hash': digest(s7p),
                'ready': True,
                'metadata': {
                    'identity_scope': 'PROJECT_ONLY',
                    'classic_route': 'LEGACY_ORIGINAL',
                    'com_log_path': str(s7p),
                    'classic_kind': 'PLC_AND_STARTER',
                    'has_starter': True,
                    'starter_scope': 'plc_and_starter',
                    'starter_ready': True,
                },
            }
            operator_jobs.add_projects(ws, [project], destination=str(out), classic_mode='full', sources=[str(src_root)])
            with JobStore(ws) as store:
                requests = [store.request(row['job_id']) for row in store.list_jobs(10)]
            names = _queue_names(ws, {r['request_id'] for r in requests})
            classic_id = next(r['request_id'] for r in requests if r['source']['format'] == 'STEP7_CLASSIC')
            starter_id = next(r['request_id'] for r in requests if r['source']['format'] == 'STARTER')
            self.assertEqual(names[classic_id], 'КМ09 · НС4 · Cell_04')
            self.assertEqual(names[starter_id], 'КМ09 · НС4 · Cell_04 · STARTER')
            self.assertEqual(describe_job(ws, starter_id)['title'], 'КМ09 · НС4 · Cell_04')


if __name__ == '__main__':
    unittest.main()
