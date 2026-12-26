"""Synthetic tests for STARTER Stage 3: RAW Catalogue, auto System Pack linking, and lazy viewer."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from coordinator.contracts import STARTER_PROJECT_PROFILE, STARTER_PROJECT_SELECTION
from coordinator.files import canonical, digest
from coordinator.pack_catalog import Catalog, initialise
from coordinator.pack_transfer import export_packs, import_packs
from coordinator.starter_export import (
    STARTER_RESULT_SCHEMA,
    parse_starter_xml_export,
    publish_starter_artifacts,
)
from coordinator.store import JobStore
from factory_desktop.services.pack_payloads import resolve_payloads
from factory_desktop.services.pack_sources import (
    auto_link_classic_starter_systems,
    find_classic_starter_pairs,
    register_saved_packs,
    scan_saved_packs,
)
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.services.raw_lazy import clear_cache, load_component
from factory_desktop.ui.engineering_browser import EngineeringBrowser
from factory_desktop.ui.pack_catalogue_view import PackCatalogue
from factory_desktop.ui.theme import stylesheet
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import check_artifact_hash, prepare_artifact
from factory_desktop.ui.version_compare import VersionComparison

_APP = QApplication.instance() or QApplication([])

_SAMPLE_ISYMBOL_XML = '''<?xml version="1.0" encoding="utf-8"?>
<ISymbol>
  <Symbol Name="p1082[0]">
    <Value Type="VT_R4" Value="1500.0"/>
    <ESSymbolDescr>
      <VarInitDefVal Type="VT_R4" Value="1500.0"/>
    </ESSymbolDescr>
  </Symbol>
  <Symbol Name="p1120[0]">
    <Value Type="VT_R4" Value="4.5"/>
    <ESSymbolDescr>
      <VarInitDefVal Type="VT_R4" Value="10.0"/>
    </ESSymbolDescr>
  </Symbol>
  <Symbol Name="p840[0]">
    <Value Type="VT_UI4" Value="137034752"/>
    <ESSymbolDescr>
      <VarInitDefVal Type="VT_UI4" Value="0"/>
    </ESSymbolDescr>
  </Symbol>
</ISymbol>
'''

_SAMPLE_TOPO_XML = '''<?xml version="1.0" encoding="utf-8"?>
<Topology>
  <Component Name="CU240E_01" Type="CU240E-2 PN" OrderNumber="6SL3244-0BB12-1FA0"/>
  <Component Name="PM240_01" Type="PM240-2" OrderNumber="6SL3210-1PE21-8UL0"/>
</Topology>
'''


class _SyncTasks:
    """Minimal synchronous task runner matching RawBrowser's async task interface."""

    def start(self, work, on_ready, on_failed):
        try:
            res = work()
        except Exception as exc:  # pragma: no cover - surfaced to callback
            on_failed(exc)
        else:
            on_ready(res)
        return None


def _seed_starter_receipt(
    workspace: Path,
    destination: Path,
    s7p_path: Path,
    *,
    display_name: str = 'DriveCabinet_01',
    stamp: str = '2026-12-08T12:00:00+00:00',
    job_id: str | None = None,
    ramp_up: str = '4.5',
    bico_target: str = '2090:0 (r2090.0)',
    extra_symbols: str = '',
    broken_symbols: bool = False,
    legacy: bool = False,
) -> dict:
    """Create a realistic sealed STARTER job receipt and artifacts in ``workspace``."""
    jid = job_id or str(uuid.uuid4())
    xml_root = workspace / '_tmp_xml' / jid
    do_dir = xml_root / '01_MainDrive' / 'Axis_01'
    do_dir.mkdir(parents=True, exist_ok=True)
    isymbol = _SAMPLE_ISYMBOL_XML.replace('4.5', ramp_up).replace('</ISymbol>', extra_symbols + '</ISymbol>')
    if broken_symbols:
        isymbol = '<ISymbol><Symbol Name="p1082">'
    (do_dir / 'ISymbol.xml').write_text(isymbol, encoding='utf-8')
    (xml_root / '01_MainDrive' / 'ISATopologyNavigate.xml').write_text(_SAMPLE_TOPO_XML, encoding='utf-8')

    com_meta = {
        'devices': [{
            'device_name': 'MainDrive',
            'device_folder': '01_MainDrive',
            'type_name': 'SINAMICS G120',
            'external_type_name': '6SL3244-0BB12-1FA0',
            'dcc_units': [{
                'name': 'SpeedControl_DCC',
                'type_name': 'DCC_SINAMICS',
                'assigned_do': 'Axis_01',
                'param_base': 21500,
            }],
            'drive_objects': [{
                'name': 'Axis_01',
                'parameters': [
                    {
                        'number': 840, 'index': 0, 'name': 'p840[0]', 'read_only': False,
                        'act_value': bico_target, 'init_value': '0',
                        'comment': 'ON / OFF1', 'dimension': '', 'reason': 'bico',
                    },
                    {
                        'number': 1120, 'index': 0, 'name': 'p1120[0]', 'read_only': False,
                        'act_value': ramp_up, 'init_value': '10.0',
                        'comment': 'Ramp-up time', 'dimension': 's', 'reason': 'changed',
                    },
                ],
            }],
        }],
    }
    parsed = parse_starter_xml_export(xml_root, com_enrichment=com_meta)
    out_dir = workspace / 'state/jobs/starter' / jid
    files = publish_starter_artifacts(
        out_dir, workspace, parsed,
        worker_status={'ok': True, 'starter_version': '5.4'},
        provenance={'source_unchanged': True},
        xml_root=xml_root,
    )
    summary = parsed['summary']
    if legacy:
        # Generate an old synthetic artifact and pin it in the legacy receipt.
        summary = {key: summary[key] for key in ('schema', 'export_mode', 'devices_total',
                   'drive_objects_total', 'parameters_total', 'parameters_changed', 'bico_links_total',
                   'dcc_units_total', 'topology_components_total', 'devices', 'dcc_units')}
        summary_path = out_dir / 'STARTER_SUMMARY.json'
        summary_path.write_bytes(canonical(summary))
        summary_ref = next(row for row in files if row['path'].endswith('/STARTER_SUMMARY.json'))
        summary_ref.update(sha256=digest(summary_path), bytes=summary_path.stat().st_size)
    proj_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f'starter-test:{s7p_path}'))
    s7p_sha = digest(s7p_path)
    request = {
        'schema': 'factory-job-request-v3',
        'request_id': jid,
        'operation': 'create',
        'execution_kind': 'NATIVE',
        'profile': STARTER_PROJECT_PROFILE,
        'source': {
            'format': 'STARTER',
            'exact_version': 'STARTER',
            'path': str(s7p_path),
            'display_name': display_name,
            'descriptor_id': f'local_{proj_uuid}',
            'expected_sha256': s7p_sha,
            'container_manifest_sha256': s7p_sha,
        },
        'identity': {'scope': 'PROJECT_ONLY', 'project_uuid': proj_uuid},
        'selection': [STARTER_PROJECT_SELECTION],
        'checkpoint': None,
        'delivery': {'destination': str(destination)},
    }
    receipt = {
        'schema': 'factory-job-receipt-v2',
        'job_id': jid,
        'execution_kind': 'NATIVE',
        'native_verified': True,
        'audit': {'verified': True, 'kind': 'NATIVE', 'native_verified': True},
        'request': request,
        'result': {
            'schema': STARTER_RESULT_SCHEMA,
            'execution_kind': 'NATIVE',
            'source_mode': 'ISOLATED_COPY',
            'source_unchanged': True,
            'cleanup_proven': True,
            'starter_job_path': f'state/jobs/starter/{jid}',
            'files': files,
            'remaining': [],
            'processed': 1,
            'exported': 1,
            'summary': summary,
            'outcome': 'SUCCEEDED',
        },
    }
    data = canonical(receipt)
    receipt_path = workspace / 'state/jobs/receipts' / f'{jid}.json'
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()

    with JobStore(workspace) as store:
        details = {
            'sealed': True,
            'cleanup_proven': True,
            'finished_utc': stamp,
            'receipt': {'path': f'state/jobs/receipts/{jid}.json', 'sha256': sha},
        }
        req_sha = hashlib.sha256(canonical(request)).hexdigest()
        store.db.execute(
            'INSERT INTO jobs(id,request,request_sha,state,details,created,updated) VALUES (?,?,?,?,?,?,?)',
            (jid, json.dumps(request), req_sha, 'SUCCEEDED', json.dumps(details), stamp, stamp),
        )
        store.db.commit()
    return {'job_id': jid, 'receipt_sha256': sha, 'output_dir': out_dir}


def _seed_classic_receipt(
    workspace: Path,
    destination: Path,
    s7p_path: Path,
    *,
    display_name: str = 'DriveCabinet_01',
    stamp: str = '2026-12-08T11:00:00+00:00',
    network_device: str | None = None,
    profile: str = 'CLASSIC_PROJECT',
) -> dict:
    """Create a minimal sealed STEP7_CLASSIC receipt for the same ``.s7p`` path."""
    jid = str(uuid.uuid4())
    out_dir = destination / f'ClassicRun_{jid[:8]}'
    out_dir.mkdir(parents=True, exist_ok=True)
    awl = out_dir / 'OB1.awl'
    awl.write_text('ORGANIZATION_BLOCK OB1\nBEGIN\nEND_ORGANIZATION_BLOCK\n', encoding='utf-8')
    marker = out_dir / 'STEP7_EXPORT_COMPLETE.json'
    marker.write_bytes(canonical({
        'RunId': jid, 'RunStartedUtc': stamp, 'ProjectPath': str(s7p_path),
        'ExpectedUserBlocks': 1, 'BlocksOk': 1, 'BlocksProtected': 0, 'BlocksFailed': 0,
    }))
    members = [awl, marker]
    if network_device:
        hardware = out_dir / 'STEP7_HARDWARE_NETWORK.json'
        system = {'id': 10, 'type': 1314971, 'domain': 's7hdpssx',
                  'kind': 'PROFIBUS_MASTER_SYSTEM', 'name': 'DP-Mastersystem'}
        device = {'id': 11, 'type': 1314988, 'domain': 's7hslntx',
                  'kind': 'PROFIBUS_DEVICE', 'name': network_device}
        hardware.write_bytes(canonical({
            'schema': 'factory-classic-hardware-v1', 'scope': 'SAVED_OFFLINE_METADATA',
            'objects': [system, device], 'network_systems': [system],
            'device_memberships': [{'device': [1314988, 11], 'system': [1314971, 10],
                                    'domain': 's7hslntx', 'resolution': 'EXACT'}],
        }))
        members.append(hardware)
    raw_files = [{'path': str(member.resolve()), 'bytes': member.stat().st_size, 'sha256': digest(member)}
                 for member in members]
    request = {
        'schema': 'factory-job-request-v1',
        'request_id': jid,
        'profile': profile,
        'execution_kind': 'NATIVE',
        'source': {
            'format': 'STEP7_CLASSIC',
            'exact_version': '5.6',
            'path': str(s7p_path),
            'display_name': display_name,
            'descriptor_id': str(s7p_path),
            'expected_sha256': digest(s7p_path),
        },
        'identity': {'scope': 'PROJECT_ONLY'},
        'delivery': {'destination': str(destination)},
    }
    receipt = {
        'schema': 'factory-job-receipt-v2',
        'job_id': jid,
        'execution_kind': 'NATIVE',
        'native_verified': True,
        'audit': {'verified': True, 'kind': 'NATIVE'},
        'request': request,
        'result': {
            'schema': 'factory-classic-legacy-result-v1',
            'direct_output': True,
            'source_mode': 'ORIGINAL',
            'whole_project_complete': True,
            'source_unchanged': True,
            'cleanup_proven': True,
            'source_path': str(s7p_path),
            'run_id': jid, 'run_started_utc': stamp,
            'exported': 1, 'protected': 0, 'remaining': 0,
            'output_path': str(out_dir),
            'raw_files': raw_files,
        },
    }
    data = canonical(receipt)
    receipt_path = workspace / 'state/jobs/receipts' / f'{jid}.json'
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()

    with JobStore(workspace) as store:
        details = {
            'sealed': True,
            'cleanup_proven': True,
            'finished_utc': stamp,
            'receipt': {'path': f'state/jobs/receipts/{jid}.json', 'sha256': sha},
        }
        req_sha = hashlib.sha256(canonical(request)).hexdigest()
        store.db.execute(
            'INSERT INTO jobs(id,request,request_sha,state,details,created,updated) VALUES (?,?,?,?,?,?,?)',
            (jid, json.dumps(request), req_sha, 'SUCCEEDED', json.dumps(details), stamp, stamp),
        )
        store.db.commit()
    return {'job_id': jid, 'receipt_sha256': sha, 'output_dir': out_dir}


class StarterStage3Tests(unittest.TestCase):
    def tearDown(self):
        clear_cache()

    def test_partial_xml_and_legacy_receipts_in_catalog_viewer_and_comparison(self):
        """A successful worker or older receipt cannot establish XML parse completeness."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, lib = root / 'workspace', root / 'library'
            source = root / 'Project.s7p'
            source.write_bytes(b'fixture')
            _seed_starter_receipt(ws, lib, source, stamp='2026-12-08T12:00:00+00:00', legacy=True)
            _seed_starter_receipt(ws, lib, source, stamp='2026-12-09T12:00:00+00:00')
            _seed_starter_receipt(ws, lib, source, stamp='2026-12-10T12:00:00+00:00', broken_symbols=True)

            scan = scan_saved_packs(ws, lib)
            self.assertEqual(scan['warnings'], [])
            scanned = scan['projects'][0]['versions']
            self.assertEqual([version['completeness'] for version in scanned],
                             ['UNKNOWN', 'COMPLETE', 'PARTIAL'])
            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan)
            pack = catalog.list_projects_with_versions()[0]
            old, before, after = sorted(pack['versions'], key=lambda version: version['exported_at'])
            old_view = load_saved_version(ws, pack, old, [], library_root=lib, lazy=True)
            self.assertIn(('Полнота разбора XML', 'Неизвестна'),
                          old_view['projects'][0]['_starter_overview_fields'])
            partial_view = load_saved_version(ws, pack, after, [], library_root=lib, lazy=True)
            fields = dict(partial_view['projects'][0]['_starter_overview_fields'])
            self.assertEqual(fields['Полнота разбора XML'], 'Частичный')
            self.assertIn('ISymbol.xml', fields['Разбор XML'])

            originals = load_saved_version(ws, pack, before, [], library_root=lib)
            updated = load_saved_version(ws, pack, after, [], library_root=lib)
            # Even a catalog entry incorrectly marked complete cannot override the verified summary.
            dialog = VersionComparison(ws, _SyncTasks(), originals['raws'], updated['raws'], True)
            self.addCleanup(dialog.close)
            params = next(dialog.tree.topLevelItem(i) for i in range(dialog.tree.topLevelItemCount())
                          if dialog.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)['key']
                          == ('STARTER', 'DRIVE_PARAMS.csv'))
            dialog.select(params)
            diff = dialog.diff.toPlainText()
            self.assertIn('Нет наблюдения (неполная выгрузка)', diff)
            self.assertIn('не подтверждает её удаления', dialog.selection_state.text())
            self.assertIn('\n? p1082', diff)
            self.assertNotIn('\n- p1082', diff)

    def test_discovery_and_automatic_system_pack_linking_by_proven_s7p_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            src_a = root / 'projects' / 'Cabinet_A' / 'Cabinet_A.s7p'
            src_b = root / 'projects' / 'Cabinet_B' / 'Cabinet_B.s7p'
            src_a.parent.mkdir(parents=True)
            src_b.parent.mkdir(parents=True)
            src_a.write_bytes(b's7p-a')
            src_b.write_bytes(b's7p-b')

            # Same .s7p for Classic + STARTER -> MUST auto-link.
            _seed_classic_receipt(ws, lib, src_a, display_name='DriveCabinet_01')
            _seed_starter_receipt(ws, lib, src_a, display_name='DriveCabinet_01')
            # Different .s7p with identical display_name -> MUST NOT link across paths.
            _seed_starter_receipt(ws, lib, src_b, display_name='DriveCabinet_01')

            scan = scan_saved_packs(ws, lib)
            self.assertEqual(len(scan['warnings']), 0)
            self.assertEqual(len(scan['projects']), 3)
            envs = sorted(p['environment'] for p in scan['projects'])
            self.assertEqual(envs, ['STARTER', 'STARTER', 'STEP7_CLASSIC'])

            classified = find_classic_starter_pairs(scan['projects'])
            self.assertEqual(classified['ambiguous'], [])
            pairs = classified['pairs']
            self.assertEqual(len(pairs), 1)
            self.assertEqual(pairs[0]['display_name'], 'Cabinet_A')
            self.assertEqual(len(pairs[0]['member_project_pack_ids']), 2)

            catalog = initialise(lib, allow_existing=True)
            browser = EngineeringBrowser(ws, _SyncTasks())
            self.addCleanup(browser.close)
            browser.refresh(lib)
            systems = catalog.list_systems()
            self.assertEqual(len(systems), 1)
            sys_rec = systems[0]
            self.assertEqual(sys_rec['display_name'], 'Cabinet_A')
            self.assertEqual(len(sys_rec['member_project_pack_ids']), 2)

            # Both individual Project Packs remain inspectable independently.
            register_saved_packs(catalog, scan)
            projects = catalog.list_projects()
            self.assertEqual(len(projects), 3)

            # Idempotent re-run creates no duplicates.
            auto_link_classic_starter_systems(catalog)
            self.assertEqual(len(catalog.list_systems()), 1)

            # Manual edits to both the name and membership survive another auto-link pass.
            catalog.update_system(sys_rec['system_id'], 'Cabinet edited', sys_rec['member_project_pack_ids'][:1])
            edited = catalog.list_systems()[0]
            auto_link_classic_starter_systems(catalog)
            self.assertEqual(catalog.list_systems(), [edited])

            # Respect explicit deletion: deleting the auto-linked system prevents recreation.
            catalog.delete_system(sys_rec['system_id'])
            self.assertEqual(len(catalog.list_systems()), 0)
            auto_link_classic_starter_systems(catalog)
            self.assertEqual(len(catalog.list_systems()), 0)

    def test_system_raw_opens_member_versions_and_navigates_from_bus_to_drive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, lib = root / 'workspace', root / 'library'
            src = root / 'project' / 'DriveCabinet_01.s7p'
            src.parent.mkdir()
            src.write_bytes(b'project')
            _seed_classic_receipt(ws, lib, src, network_device='MainDrive')
            sentinel = '<Symbol Name="r2076[0]"><Value Type="VT_UI2" Value="65535"/></Symbol>'
            _seed_starter_receipt(ws, lib, src, extra_symbols=sentinel)
            _seed_starter_receipt(ws, lib, src, stamp='2026-12-08T13:00:00+00:00', ramp_up='9.0')
            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan_saved_packs(ws, lib))
            system, = catalog.list_systems()
            starter = next(pack for pack in catalog.list_projects() if pack['environment'] == 'STARTER')
            _, older = catalog.list_versions(starter['project_pack_id'])
            catalog.set_primary_version(starter['project_pack_id'], older['version_id'])
            browser = EngineeringBrowser(ws, _SyncTasks())
            self.addCleanup(browser.close)
            browser._catalog = catalog
            browser.apply_catalog({'projects': catalog.list_projects_with_versions(), 'warnings': []})
            browser.resize(1440, 900)
            browser.show()
            browser.open_system(system['system_id'])
            browser.system_page.open_raw_button.click()
            raw = browser.raw_browser
            self.assertIs(browser.stack.currentWidget(), raw, browser.notice.text())
            self.assertEqual(raw.proxy.rowCount(), 2, browser.notice.text())
            self.assertFalse(raw._chip_strip.isHidden())
            self.assertFalse(raw.type_chips['Drive'].isHidden())
            self.assertFalse(raw.type_chips['PLC'].isHidden())
            self.assertTrue(raw.type_chips['HMI'].isHidden())
            raw.type_chips['Drive'].click()
            self.assertEqual(raw.proxy.rowCount(), 1)
            parent = raw.proxy.index(0, 0)
            self.assertIn('STARTER', parent.data())
            raw.view.expand(parent)
            self.assertEqual(raw.proxy.rowCount(parent), 1)
            self.assertEqual(raw.proxy.index(0, 0, parent).data(), 'MainDrive')
            raw.type_chips['Все'].click()
            networks = next(node for node in raw._nodes.values() if node['kind'] == 'networks')
            self.assertTrue(raw.select_node(networks))
            _APP.processEvents()
            diagram = raw.preview._diagram
            target = next(item for item in diagram.scene().items() if item.toolTip() == '<qt>MainDrive</qt>'
                          and hasattr(item, '_target'))
            QTest.mouseClick(diagram.viewport(), Qt.MouseButton.LeftButton,
                             pos=diagram.mapFromScene(target.sceneBoundingRect().center()))
            _APP.processEvents()
            self.assertEqual(raw.view.currentIndex().data(), 'MainDrive')
            self.assertTrue(raw.preview._passport_cards)
            fields = dict(raw.preview._passport_cards[2]['fields'])
            self.assertIn('4.5 s', fields['Разгон / торможение / OFF3'])
            tabs = raw.preview.context_tabs
            tabs.setCurrentIndex(4)
            self.assertNotIn('r2076', {row[0] for row in raw.preview._table.model().rows})
            tabs.setCurrentIndex(tabs.count() - 1)
            self.assertIn('r2076', {row[0] for row in raw.preview._table.model().rows})

    def test_lazy_starter_viewer_tables_xml_and_sha256_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            s7p = root / 'projects' / 'DriveCabinet_01' / 'DriveCabinet_01.s7p'
            s7p.parent.mkdir(parents=True)
            s7p.write_bytes(b's7p-data')

            seeded = _seed_starter_receipt(ws, lib, s7p, display_name='DriveCabinet_01')
            scan = scan_saved_packs(ws, lib)
            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan)
            pack = catalog.list_projects_with_versions()[0]
            version = pack['versions'][0]

            # Lazy open returns structured tree without eagerly materializing all XML raw records.
            opened = load_saved_version(ws, pack, version, [], library_root=catalog.root, lazy=True)
            self.assertTrue(opened['deferred'])
            self.assertEqual(opened['raws'], [])
            roots = opened['artifacts'][pack['project_pack_id']]
            root_names = [n['name'] for n in roots]
            self.assertEqual(root_names, ['MainDrive', 'Топология MLFB (2)', 'Исходные файлы и XML'])
            drive_node = roots[0]
            self.assertEqual(drive_node['lazy_preview']['kind'], 'starter_do_passport')
            self.assertFalse(drive_node['children'])
            tabs = dict(drive_node['tabs'])
            self.assertIn('Железо и мотор', tabs)
            self.assertIn('Управление и рампы', tabs)
            self.assertIn('Связь PZD', tabs)
            self.assertIn('DCC-схемы (1)', tabs)

            # Project overview table is attached for root selection in RawBrowser.
            proj_rec = opened['projects'][0]
            self.assertTrue(proj_rec.get('_starter_overview_rows'))

            # 1-screen Drive Passport loads hardware, motor, BICO and changed p* summary.
            passport = load_component(ws, pack, version, [], drive_node['lazy_preview'], catalog.root)
            self.assertIn('Паспорт привода · MainDrive', passport['preview']['title'])
            self.assertTrue(passport['preview']['fields'])
            self.assertEqual(len(passport['preview']['passport_cards']), 4)

            # Per-drive sections and lazy Expert list work cleanly.
            do_bico_spec = tabs['Клеммы I/O и BICO']
            do_bico = load_component(ws, pack, version, [], do_bico_spec, catalog.root)
            self.assertEqual(len(do_bico['preview']['rows']), 1)
            self.assertIn('PROFIdrive PZD1.0', do_bico['preview']['rows'][0][2])

            do_chg_spec = tabs['Изменённые p*']
            do_chg = load_component(ws, pack, version, [], do_chg_spec, catalog.root)
            self.assertEqual(len(do_chg['preview']['rows']), 2)

            do_exp_spec = tabs['Экспертный список']
            do_exp = load_component(ws, pack, version, [], do_exp_spec, catalog.root)
            self.assertEqual(len(do_exp['preview']['rows']), 3)

            # Legacy aggregate specs also verify SHA-256 and decode engineering tables.
            topo = load_component(ws, pack, version, [], {'kind': 'starter_topology'}, catalog.root)
            self.assertEqual(len(topo['preview']['rows']), 2)
            self.assertIn('6SL3 244-0BB12-1FA0', topo['preview']['rows'][0])

            changed = load_component(ws, pack, version, [], {'kind': 'starter_params_changed'}, catalog.root)
            self.assertEqual(len(changed['preview']['rows']), 2)
            all_params = load_component(ws, pack, version, [], {'kind': 'starter_params_all'}, catalog.root)
            self.assertEqual(len(all_params['preview']['rows']), 3)

            bico = load_component(ws, pack, version, [], {'kind': 'starter_bico'}, catalog.root)
            self.assertEqual(len(bico['preview']['rows']), 1)
            self.assertEqual(bico['preview']['rows'][0][4], '2090:0 (r2090.0)')

            files_branch = load_component(ws, pack, version, [], {'kind': 'starter_files'}, catalog.root)
            self.assertGreaterEqual(len(files_branch['raws']), 6)
            xml_raw = next(r for r in files_branch['raws'] if r['path'].endswith('ISymbol.xml'))

            # Preview & SHA-256 verification button both pass on untouched verified XML.
            prepared = prepare_artifact(xml_raw, workspace=ws)
            self.assertFalse(prepared.get('error'))
            self.assertIn('p1120[0]', prepared['text'])
            tone, label, _ = check_artifact_hash(opened['projects'][0], xml_raw, workspace=ws)
            self.assertEqual(tone, 'ready')
            self.assertEqual(label, 'SHA-256 OK')

            # Offscreen Qt RawBrowser renders the lazy STARTER tree and filters cleanly by Drive chip.
            browser = RawBrowser(ws, _SyncTasks())
            browser.set_component_loader(lambda spec: load_component(ws, pack, version, [], spec, catalog.root))
            browser.set_catalog(opened['projects'], opened['raws'], opened['artifacts'], pack_display_name=pack['display_name'])
            self.addCleanup(browser.close)
            self.assertTrue(browser._chip_strip.isHidden())
            self.assertEqual(browser.proxy.index(0, 0).data(), 'MainDrive')
            browser.view.setCurrentIndex(browser.proxy.index(0, 0))
            preview = browser.preview
            self.assertTrue(preview._table.isHidden())
            for title, expected_rows in (('Клеммы I/O и BICO', 1), ('Изменённые p*', 2), ('Экспертный список', 3)):
                index = next(i for i in range(preview.context_tabs.count()) if preview.context_tabs.tabText(i).startswith(title))
                preview.context_tabs.setCurrentIndex(index)
                self.assertEqual(preview._table.model().rowCount(), expected_rows)
                self.assertTrue(preview.table_next.isHidden())
            preview.context_tabs.setCurrentIndex(0)
            self.assertTrue(preview._table.isHidden())

            for theme in ('dark', 'light', 'hybrid'):
                browser.setStyleSheet(stylesheet(theme))
                for width, height, columns in ((980, 680, 1), (1440, 900, 2)):
                    with self.subTest(theme=theme, size=(width, height)):
                        browser.resize(width, height)
                        browser.show()
                        _APP.processEvents()
                        self.assertEqual(browser.size().toTuple(), (width, height))
                        self.assertEqual(preview._passport_columns, columns)
                        self.assertEqual(len(preview._passport_widgets), 4)
                        self.assertFalse(preview._cards.grab().toImage().isNull())
                        for frame in preview._passport_widgets:
                            self.assertGreaterEqual(frame.height(), frame.minimumSizeHint().height())
                            self.assertTrue(preview._cards.widget().rect().contains(frame.geometry()))
            self.assertEqual(check_artifact_hash({}, browser.selected_raw(), workspace=ws)[:2],
                             ('ready', 'SHA-256 OK'))
            preview._source_action.click()
            self.assertIn('p1120[0]', preview._text.toPlainText())
            preview._source_action.click()
            self.assertTrue(preview._passport_cards)
            browser.close()

            # PackCatalogue filters cleanly by STARTER environment.
            cat_ui = PackCatalogue()
            cat_ui.set_catalog([dict(pack, environment='STARTER')], catalog.list_systems())
            idx = cat_ui.environment_filter.findData('starter')
            self.assertGreaterEqual(idx, 0)
            cat_ui.environment_filter.setCurrentIndex(idx)
            self.assertEqual(cat_ui.model.rowCount(), 1)

            # Tampering with a verified CSV must be caught immediately.
            csv_path = seeded['output_dir'] / 'DRIVE_PARAMS.csv'
            os.chmod(csv_path, 0o666)
            csv_path.write_text('tampered', encoding='utf-8')
            clear_cache()
            with self.assertRaises(ValueError):
                load_component(ws, pack, version, [], {'kind': 'starter_params_changed'}, catalog.root)

    def test_portable_bundle_roundtrip_opens_starter_lazy_viewer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            src_lib = root / 'source_lib'
            dst_lib = root / 'dest_lib'
            archive = root / 'starter_transfer.zip'
            s7p = root / 'projects' / 'DriveCabinet_02' / 'DriveCabinet_02.s7p'
            s7p.parent.mkdir(parents=True)
            s7p.write_bytes(b's7p-portable')

            _seed_starter_receipt(ws, src_lib, s7p, display_name='DriveCabinet_02')
            src_catalog = initialise(src_lib, allow_existing=True)
            register_saved_packs(src_catalog, scan_saved_packs(ws, src_lib))
            pid = src_catalog.list_projects()[0]['project_pack_id']

            export_packs(
                src_catalog, archive, [pid],
                resolver=lambda v: list(resolve_payloads(src_catalog, v, ws)),
            )
            dst_catalog = initialise(dst_lib, allow_existing=True)
            import_packs(dst_catalog, archive)

            imported_pack = dst_catalog.list_projects_with_versions()[0]
            imported_ver = imported_pack['versions'][0]
            self.assertEqual(imported_ver['locator']['kind'], 'portable_bundle')

            opened = load_saved_version(ws, imported_pack, imported_ver, [], library_root=dst_catalog.root, lazy=True)
            self.assertTrue(opened['deferred'])
            bico = load_component(ws, imported_pack, imported_ver, [], {'kind': 'starter_bico'}, dst_catalog.root)
            self.assertEqual(len(bico['preview']['rows']), 1)
            files_branch = load_component(ws, imported_pack, imported_ver, [], {'kind': 'starter_files'}, dst_catalog.root)
            summary_raw = next(r for r in files_branch['raws'] if r['path'].endswith('STARTER_SUMMARY.json'))
            tone, label, _ = check_artifact_hash(opened['projects'][0], summary_raw, workspace=None)
            self.assertEqual(tone, 'ready')
            self.assertEqual(label, 'SHA-256 OK')

    def test_starter_multi_do_tree_and_device_overview(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            s7p = root / 'projects' / 'MultiAxisCabinet' / 'MultiAxisCabinet.s7p'
            s7p.parent.mkdir(parents=True)
            s7p.write_bytes(b's7p-multi-do')

            jid = str(uuid.uuid4())
            xml_root = ws / '_tmp_xml' / jid
            dev_dir = xml_root / 'DriveUnit_S120'
            (dev_dir / 'Control_Unit').mkdir(parents=True, exist_ok=True)
            (dev_dir / 'Servo_01').mkdir(parents=True, exist_ok=True)
            (dev_dir / 'XML_DriveUnit_S120.xml').write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<Device OutputTypeName="SINAMICS S120 CU320-2 PN" Package="SSP Sinamics S120 V4.7">'
                '<BusAddress Value="12"/>'
                '</Device>',
                encoding='utf-8',
            )
            (dev_dir / 'Control_Unit' / 'ISymbol.xml').write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<DriveObject>'
                '<Symbol Name="r18" ReadOnly="1" Value="4702100" VarInitDefVal="0" />'
                '<Symbol Name="p922[0]" ReadOnly="0" Value="390" VarInitDefVal="999" />'
                '</DriveObject>',
                encoding='utf-8',
            )
            (dev_dir / 'Servo_01' / 'ISymbol.xml').write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<DriveObject>'
                '<Symbol Name="p307[0]" ReadOnly="0" Value="5.5" VarInitDefVal="0" />'
                '<Symbol Name="p1120[0]" ReadOnly="0" Value="2.5" VarInitDefVal="10.0" />'
                '<Symbol Name="p844[0]" ReadOnly="0" VarType="19" Value="65536" VarInitDefVal="65536" />'
                '<Symbol Name="p840[0]" ReadOnly="0" VarType="19" Value="47316992" VarInitDefVal="0" />'
                '</DriveObject>',
                encoding='utf-8',
            )
            parsed = parse_starter_xml_export(xml_root)
            out_dir = ws / 'state/jobs/starter' / jid
            files = publish_starter_artifacts(
                out_dir, ws, parsed,
                worker_status={'ok': True, 'starter_version': '5.4'},
                provenance={'source_unchanged': True},
                xml_root=xml_root,
            )
            proj_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f'starter-test:{s7p}'))
            s7p_sha = digest(s7p)
            receipt = {
                'schema': 'factory-job-receipt-v2',
                'job_id': jid,
                'execution_kind': 'NATIVE',
                'native_verified': True,
                'audit': {'verified': True, 'kind': 'NATIVE', 'native_verified': True},
                'request': {
                    'schema': 'factory-job-request-v3',
                    'request_id': jid,
                    'operation': 'create',
                    'execution_kind': 'NATIVE',
                    'profile': STARTER_PROJECT_PROFILE,
                    'source': {
                        'format': 'STARTER', 'exact_version': 'STARTER', 'path': str(s7p),
                        'display_name': 'MultiAxisCabinet', 'descriptor_id': f'local_{proj_uuid}',
                        'expected_sha256': s7p_sha, 'container_manifest_sha256': s7p_sha,
                    },
                    'identity': {'scope': 'PROJECT_ONLY', 'project_uuid': proj_uuid},
                    'selection': [STARTER_PROJECT_SELECTION],
                    'checkpoint': None,
                    'delivery': {'destination': str(lib)},
                },
                'result': {
                    'schema': STARTER_RESULT_SCHEMA, 'execution_kind': 'NATIVE',
                    'source_mode': 'ISOLATED_COPY', 'source_unchanged': True, 'cleanup_proven': True,
                    'starter_job_path': f'state/jobs/starter/{jid}', 'files': files,
                    'remaining': [], 'processed': 1, 'exported': 1,
                    'summary': parsed['summary'], 'outcome': 'SUCCEEDED',
                },
            }
            data = canonical(receipt)
            rpath = ws / 'state/jobs/receipts' / f'{jid}.json'
            rpath.parent.mkdir(parents=True, exist_ok=True)
            rpath.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            stamp = '2026-12-08T12:00:00+00:00'
            with JobStore(ws) as store:
                details = {
                    'sealed': True,
                    'cleanup_proven': True,
                    'finished_utc': stamp,
                    'receipt': {'path': f'state/jobs/receipts/{jid}.json', 'sha256': sha},
                }
                req_sha = hashlib.sha256(canonical(receipt['request'])).hexdigest()
                store.db.execute(
                    'INSERT INTO jobs(id,request,request_sha,state,details,created,updated) VALUES (?,?,?,?,?,?,?)',
                    (jid, json.dumps(receipt['request']), req_sha, 'SUCCEEDED', json.dumps(details), stamp, stamp),
                )
                store.db.commit()

            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan_saved_packs(ws, lib))
            pack = catalog.list_projects_with_versions()[0]
            ver = pack['versions'][0]
            opened = load_saved_version(ws, pack, ver, [], library_root=catalog.root, lazy=True)
            roots = opened['artifacts'][pack['project_pack_id']]
            drive_node = roots[0]
            self.assertEqual(drive_node['name'], 'DriveUnit_S120')
            self.assertEqual(drive_node['lazy_preview']['kind'], 'starter_device_overview')
            do_names = [ch['name'] for ch in drive_node['children']]
            self.assertEqual(do_names, ['Control_Unit', 'Servo_01'])

            dev_overview = load_component(ws, pack, ver, [], drive_node['lazy_preview'], catalog.root)
            self.assertIn('SINAMICS S120 CU320-2 PN', dict(dev_overview['preview']['fields']).values())
            self.assertEqual(len(dev_overview['preview']['rows']), 2)

            servo_node = drive_node['children'][1]
            self.assertEqual(servo_node['lazy_preview']['kind'], 'starter_do_passport')
            self.assertFalse(servo_node['children'])
            self.assertIn('Экспертный список', dict(servo_node['tabs']))
            servo_bico_spec = dict(servo_node['tabs'])['Клеммы I/O и BICO']
            servo_bico = load_component(ws, pack, ver, [], servo_bico_spec, catalog.root)
            # Constant p844=65536 (1) is filtered out; p840=47316992 decodes to DI 0.
            self.assertEqual(len(servo_bico['preview']['rows']), 1)
            self.assertIn('CU Digital Input DI 0', servo_bico['preview']['rows'][0][2])

    def test_raw_catalog_and_browser_apply_machine_station_prefix_consistently(self):
        from factory_desktop.services.pack_sources import pack_display_name
        from factory_desktop.ui.raw_browser import RawBrowser

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, lib = root / 'workspace', root / 'library'
            src = root / 'projects' / 'НС VS12 Unit01' / 'НС 2 PLC' / 'CellUnit.s7p'
            src.parent.mkdir(parents=True)
            src.write_bytes(b's7p-vs12-ns2')

            _seed_classic_receipt(ws, lib, src, display_name='CellUnit_Display')
            _seed_starter_receipt(ws, lib, src, display_name='CellUnit_Display')

            scan = scan_saved_packs(ws, lib)
            by_env = {p['environment']: p for p in scan['projects']}
            self.assertEqual(by_env['STEP7_CLASSIC']['display_name'], 'VS12 · НС2 · CellUnit_Display')
            self.assertEqual(by_env['STARTER']['display_name'], 'VS12 · НС2 · CellUnit_Display')

            pairs = find_classic_starter_pairs(scan['projects'])['pairs']
            self.assertEqual(len(pairs), 1)
            self.assertEqual(pairs[0]['display_name'], 'VS12 · НС2 · CellUnit')

            # Pre-existing catalog rows registered before the prefix change also render prefixed.
            legacy_pack = dict(by_env['STARTER'], display_name='CellUnit_Display')
            self.assertEqual(pack_display_name(legacy_pack), 'VS12 · НС2 · CellUnit_Display')

            browser = EngineeringBrowser(ws, _SyncTasks())
            self.addCleanup(browser.close)
            browser.apply_catalog({'projects': [legacy_pack], 'warnings': []})
            self.assertEqual(browser._packs[legacy_pack['project_pack_id']]['display_name'],
                             'VS12 · НС2 · CellUnit_Display')

            # RawBrowser must not duplicate the station prefix when display_name already contains it.
            raw = RawBrowser(ws, _SyncTasks())
            self.addCleanup(raw.close)
            project = {'id': 'p1', 'name': 'VS12 · НС2 · CellUnit_Display', 'machine': '',
                       'path': str(src), 'format': 'STARTER'}
            record = {'id': 'r1', 'project_id': 'p1', 'name': 'Drive_01', 'owner': 'Drive_01'}
            raw.set_catalog([project], [record])
            machine_item = raw.model.item(0)
            self.assertEqual(machine_item.text(), 'VS12')
            self.assertEqual(machine_item.child(0).text(), 'VS12 · НС2 · CellUnit_Display')

    def test_ambiguous_multiple_classic_on_same_s7p_are_not_auto_linked(self):
        """Two Classic + one STARTER sharing one .s7p path must require manual review."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            lib.mkdir()
            src = root / 'projects' / 'Line_01' / 'SharedUnit.s7p'
            src.parent.mkdir(parents=True)
            src.write_bytes(b's7p-shared-path')

            # Two distinct Classic packs with different profiles
            # plus one STARTER pack pointing to the exact same .s7p path.
            _seed_classic_receipt(ws, lib, src, display_name='SharedUnit')
            _seed_classic_receipt(ws, lib, src, display_name='SharedUnit', profile='DIAGNOSTIC_CORE')
            _seed_starter_receipt(ws, lib, src, display_name='SharedUnit')

            scan = scan_saved_packs(ws, lib)
            classified = find_classic_starter_pairs(scan['projects'])
            self.assertEqual(classified['pairs'], [])
            self.assertEqual(len(classified['ambiguous']), 1)
            entry = classified['ambiguous'][0]
            self.assertEqual(entry['reason'], 'MULTIPLE_CLASSIC_OR_STARTER_PROJECTS_AT_SAME_S7P')
            self.assertEqual(len(entry['classic_project_pack_ids']), 2)
            self.assertEqual(len(entry['starter_project_pack_ids']), 1)
            self.assertEqual(len(entry['member_project_pack_ids']), 3)

            catalog = initialise(lib, allow_existing=True)
            browser = EngineeringBrowser(ws, _SyncTasks())
            self.addCleanup(browser.close)
            browser.refresh(lib)
            self.assertEqual(browser._scan['ambiguous_system_candidates'], [entry])
            self.assertIn(entry['message'], browser.notice.text())
            self.assertEqual(catalog.list_systems(), [])

            selected = [entry['classic_project_pack_ids'][0], entry['starter_project_pack_ids'][0]]
            # A streamed batch can temporarily show only one of the two Classic packs.
            browser._scan_active = (browser._generation, browser._library_epoch)
            browser.apply_catalog(dict(scan, projects=[p for p in scan['projects'] if p['project_pack_id'] in selected]))
            browser._prepare(selected)
            self.assertEqual(len(catalog.list_projects()), 2)
            self.assertEqual(catalog.list_systems(), [])

            # Selecting the same two from a complete scan still considers all three packs.
            browser.refresh(lib, force=True)
            browser._prepare(selected)
            self.assertEqual(catalog.list_systems(), [])

            register_saved_packs(catalog, scan)
            diagnostics = []
            linked = auto_link_classic_starter_systems(catalog, diagnostics=diagnostics)
            self.assertEqual(linked, [])
            self.assertEqual(len(catalog.list_projects()), 3)
            self.assertEqual(catalog.list_systems(), [])
            self.assertEqual(diagnostics, [entry])

    def test_container_manifest_conflict_requires_manual_confirmation(self):
        def _fake_proj(pid, env, path, pin):
            return {
                'project_pack_id': pid,
                'display_name': 'Unit',
                'environment': env,
                'versions': [{
                    'metadata': {'legacy_source': {'path': path, 'container_manifest_sha256': pin}},
                }],
            }

        same = find_classic_starter_pairs([
            _fake_proj('11111111-1111-4111-8111-111111111111', 'STEP7_CLASSIC', r'C:\P\Unit.s7p', 'a' * 64),
            _fake_proj('22222222-2222-4222-8222-222222222222', 'STARTER', r'C:\P\Unit.s7p', 'a' * 64),
        ])
        self.assertEqual(len(same['pairs']), 1)
        self.assertIs(same['pairs'][0]['container_manifest_matched'], True)
        self.assertEqual(same['ambiguous'], [])

        diff = find_classic_starter_pairs([
            _fake_proj('11111111-1111-4111-8111-111111111111', 'STEP7_CLASSIC', r'C:\P\Unit.s7p', 'a' * 64),
            _fake_proj('22222222-2222-4222-8222-222222222222', 'STARTER', r'C:\P\Unit.s7p', 'b' * 64),
        ])
        self.assertEqual(diff['pairs'], [])
        self.assertEqual(len(diff['ambiguous']), 1)
        self.assertEqual(diff['ambiguous'][0]['reason'], 'CONFLICTING_S7P_RECEIPT_HASHES')
        self.assertEqual(diff['ambiguous'][0]['conflicting_hash_fields'], ['container_manifest_sha256'])

    def test_source_hash_conflict_from_sealed_receipts_blocks_automatic_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws, lib = root / 'workspace', root / 'library'
            src = root / 'Reused.s7p'
            src.write_bytes(b'classic project')
            _seed_classic_receipt(ws, lib, src)
            src.write_bytes(b'replacement project')
            _seed_starter_receipt(ws, lib, src)

            scan = scan_saved_packs(ws, lib)
            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan)
            diagnostics = []
            self.assertEqual(auto_link_classic_starter_systems(catalog, diagnostics=diagnostics), [])
            self.assertEqual(len(catalog.list_projects()), 2)
            self.assertEqual(catalog.list_systems(), [])
            self.assertEqual(len(diagnostics), 1)
            self.assertEqual(diagnostics[0]['conflicting_hash_fields'], ['expected_sha256'])


if __name__ == '__main__':
    unittest.main()
