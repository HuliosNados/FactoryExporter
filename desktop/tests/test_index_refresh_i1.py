"""Stage I1 acceptance & unit tests: background FTS5 index auto-refresh,
conditional atomic activation (I01: A -> C and A -> C -> A), active MCP reader
protection & failure resilience (I02), completeness/pinned/PDF preservation,
coalescing, low-RAM deferral, and GUI policy/status controls."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest

from PySide6.QtWidgets import QApplication

import qt_cleanup
from coordinator import index_refresh, mcp_server, pack_index
from coordinator.pack_catalog import CatalogError, initialise
from coordinator.pack_documents import Documents
from coordinator.settings import (
    DEFAULT_INDEX_REFRESH_POLICY,
    load_settings,
    set_index_refresh_policy,
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class IndexRefreshI1CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fe-i1-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.cat = initialise(self.root / 'Library')

        self.p1 = self.cat.register_project('Line_Track', 'STEP7_CLASSIC', {'fixture': 'i1_p1'})['project_pack_id']
        self.p2 = self.cat.register_project('Line_Pinned', 'STEP7_CLASSIC', {'fixture': 'i1_p2'})['project_pack_id']
        self.sys_id = self.cat.create_system('System_Alpha', [self.p1, self.p2])['system_id']

        self._objects_by_version: dict[tuple[str, str], list[dict]] = {}

        self.p1_v1 = self._add_ver(self.p1, '2026-12-01T10:00:00Z', 'COMPLETE', 'OB1_V1', b'ORGANIZATION_BLOCK OB1 // V1 StartMotor_Alpha\n')
        self.p2_v1 = self._add_ver(self.p2, '2026-12-01T10:05:00Z', 'COMPLETE', 'FC1_V1', b'FUNCTION FC1 // Pinned_V1\n')

        # Optional synthetic PDF attached to system when PDFium is available.
        self.pdf_rev = None
        if Documents.capabilities()['pdfium']:
            from test_pack_index_sources import pdf_pages
            pdf_path = self.root / 'sys_schema.pdf'
            pdf_path.write_bytes(pdf_pages(['Relay K101 MainContactor', 'Sensor B202 EndStop']))
            rev = Documents(self.cat).import_pdf(pdf_path, display_name='System Schema', system_ids=[self.sys_id])
            self.pdf_rev = rev['revision_id']

        base_sel = [
            {'project_pack_id': self.p1, 'version_id': self.p1_v1},
            {'project_pack_id': self.p2, 'version_id': self.p2_v1},
        ]
        if self.pdf_rev:
            base_sel.append({'system_id': self.sys_id, 'revision_id': self.pdf_rev, 'pages': [0]})

        self.snap_a = pack_index.build_index(self.cat, base_sel, self._load_objects(self.cat, base_sel))
        pack_index.activate_index(self.cat, self.snap_a['index_id'])

    def _add_ver(self, pid: str, exported_at: str, completeness: str, obj_id: str, payload: bytes) -> str:
        sha = _sha256(payload)
        receipt_sha = _sha256(f'{pid}:{exported_at}:{obj_id}:{sha}'.encode('utf-8'))
        ver = self.cat.add_version(
            pid,
            receipt_sha,
            {},
            exported_at,
            len(payload),
            'VERIFIED',
            completeness,
            metadata={'raw_sha256s': [sha]},
        )['version_id']
        self._objects_by_version[(pid, ver)] = [{
            'object_id': obj_id,
            'project_pack_id': pid,
            'version_id': ver,
            'raw_sha256': sha,
            'kind': 'AWL',
            'content': payload,
            'provenance': {'member': f'raw/{obj_id}.awl', 'name': f'{obj_id}.awl'},
            'dependencies': [],
        }]
        return ver

    def _load_objects(self, catalog, selections):
        out = []
        for choice in selections:
            if choice.get('version_id'):
                out.extend(self._objects_by_version.get((choice['project_pack_id'], choice['version_id']), []))
            elif choice.get('revision_id'):
                from factory_desktop.services.pack_payloads import index_objects
                out.extend(index_objects(catalog, [choice], self.workspace))
        return out

    def test_policy_defaults_off_validation_and_persistence(self):
        s = load_settings(self.workspace)
        self.assertFalse(s.index_refresh_policy['auto_enabled'])
        self.assertEqual(s.index_refresh_policy['coalesce_seconds'], DEFAULT_INDEX_REFRESH_POLICY['coalesce_seconds'])
        self.assertFalse(s.index_refresh_policy['allow_partial_replace'])
        self.assertFalse(s.index_refresh_policy['auto_prune'])

        updated = set_index_refresh_policy(self.workspace, {
            'auto_enabled': True,
            'coalesce_seconds': 120,
            'default_project_policy': 'track_latest',
            'min_free_ram_mb': 2048,
            'keep_snapshots': 4,
            'project_policies': {self.p2: 'pinned'},
        })
        self.assertTrue(updated.index_refresh_policy['auto_enabled'])
        self.assertEqual(updated.index_refresh_policy['coalesce_seconds'], 120)
        self.assertEqual(updated.index_refresh_policy['project_policies'][self.p2], 'pinned')

        # Invalid ranges fail closed.
        for bad in (
            {'coalesce_seconds': 10},
            {'coalesce_seconds': 600},
            {'default_project_policy': 'magic'},
            {'keep_snapshots': 1},
            {'project_policies': {self.p1: 'invalid'}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                set_index_refresh_policy(self.workspace, bad)

    def test_version_policy_pinned_vs_track_latest_completeness_guard_and_pdf_system_preservation(self):
        # 1) Add a newer PARTIAL version for p1 (track_latest) and a newer COMPLETE version for p2 (pinned).
        p1_v2_partial = self._add_ver(self.p1, '2026-12-02T10:00:00Z', 'PARTIAL', 'OB1_V2P', b'OB1 // partial\n')
        p2_v2_complete = self._add_ver(self.p2, '2026-12-02T10:05:00Z', 'COMPLETE', 'FC1_V2', b'FC1 // new complete\n')

        set_index_refresh_policy(self.workspace, {
            'auto_enabled': True,
            'allow_partial_replace': False,
            'project_policies': {self.p1: 'track_latest', self.p2: 'pinned'},
        })
        pol = load_settings(self.workspace).index_refresh_policy

        # Because p1's newer version is PARTIAL (guard blocks downgrade!) and p2 is pinned, NO rebuild needed!
        plan1 = index_refresh.resolve_refresh_plan(self.cat, pol)
        self.assertFalse(plan1['needs_rebuild'])
        self.assertEqual(plan1['pinned_projects'], [self.p2])
        self.assertEqual(len(plan1['skipped_partial_projects']), 1)
        self.assertEqual(plan1['skipped_partial_projects'][0]['skipped_version_id'], p1_v2_partial)
        self.assertNotIn(p2_v2_complete, [c.get('version_id') for c in plan1['selections']])
        if self.pdf_rev:
            self.assertEqual(len(plan1['preserved_pdfs']), 1)
            self.assertEqual(plan1['preserved_pdfs'][0]['pages'], [0])

        # 2) Add a newer COMPLETE version for p1 -> now auto-refresh updates p1, keeps p2 pinned, preserves PDF & System!
        p1_v3_complete = self._add_ver(self.p1, '2026-12-03T10:00:00Z', 'COMPLETE', 'OB1_V3', b'ORGANIZATION_BLOCK OB1 // V3 ConveyorBoost\n')
        coord = index_refresh.IndexRefreshCoordinator(self.workspace)
        res = coord.run_once(
            self.cat,
            self._load_objects,
            ram_probe=lambda: 8 * 1024**3,
            force=True,
        )
        self.assertEqual(res['status'], index_refresh.STATUS_READY)
        self.assertTrue(res['activated'])

        active = pack_index.get_active_index(self.cat)
        self.assertEqual(active['index_id'], res['index_id'])
        raw_versions = {c['project_pack_id']: c['version_id'] for c in active['requested_selections'] if c.get('version_id')}
        self.assertEqual(raw_versions[self.p1], p1_v3_complete)
        self.assertEqual(raw_versions[self.p2], self.p2_v1)
        self.assertEqual([s['system_id'] for s in active['navigation']['systems']], [self.sys_id])
        if self.pdf_rev:
            pdfs = [c for c in active['requested_selections'] if c.get('revision_id')]
            self.assertEqual(len(pdfs), 1)
            self.assertEqual(pdfs[0]['revision_id'], self.pdf_rev)
            self.assertEqual(pdfs[0]['pages'], [0])
        # Verify search hits the newly indexed V3 symbol!
        self.assertEqual(len(pack_index.search_index(self.cat, active['index_id'], 'ConveyorBoost')), 1)

    def test_i01_manual_switch_a_to_c_and_a_to_c_to_a_never_overwritten(self):
        """Acceptance Matrix I01:
        - Build B starts while A is active (sequence 1).
        - Case 1: User manually switches A -> C during build -> B MUST NOT overwrite C!
        - Case 2: User switches A -> C -> A (same index_id A, but sequence advanced!) -> B MUST NOT overwrite A!
        - Case 3: User modifies source selection (selection_version bumped) during build -> B MUST NOT activate!
        """
        # Create an alternate snapshot C for manual switching.
        c_sel = [{'project_pack_id': self.p2, 'version_id': self.p2_v1}]
        snap_c = pack_index.build_index(self.cat, c_sel, self._load_objects(self.cat, c_sel))

        p1_v2 = self._add_ver(self.p1, '2026-12-04T10:00:00Z', 'COMPLETE', 'OB1_B1', b'OB1 // BuildB1\n')
        set_index_refresh_policy(self.workspace, {'auto_enabled': True})
        coord = index_refresh.IndexRefreshCoordinator(self.workspace)

        # Case 1: Manual switch A -> C during object loading of B.
        def loader_switch_to_c(cat, sels):
            pack_index.activate_index(cat, snap_c['index_id'])
            return self._load_objects(cat, sels)

        res1 = coord.run_once(self.cat, loader_switch_to_c, ram_probe=lambda: 8 * 1024**3, force=True)
        self.assertEqual(res1['status'], index_refresh.STATUS_SKIPPED_MANUAL_OVERRIDE)
        self.assertFalse(res1['activated'])
        self.assertEqual(res1['reason'], 'ACTIVATION_SEQUENCE_CHANGED')
        self.assertEqual(pack_index.get_active_index(self.cat)['index_id'], snap_c['index_id'])

        # Case 2: Start on A, manually switch A -> C -> A during build (ABA problem!).
        pack_index.activate_index(self.cat, self.snap_a['index_id'])
        seq_before_aba = pack_index.get_active_index_state(self.cat)['sequence']

        def loader_aba_switch(cat, sels):
            pack_index.activate_index(cat, snap_c['index_id'])
            pack_index.activate_index(cat, self.snap_a['index_id'])
            return self._load_objects(cat, sels)

        res2 = coord.run_once(self.cat, loader_aba_switch, ram_probe=lambda: 8 * 1024**3, force=True)
        self.assertEqual(res2['status'], index_refresh.STATUS_SKIPPED_MANUAL_OVERRIDE)
        self.assertFalse(res2['activated'])
        self.assertEqual(res2['reason'], 'ACTIVATION_SEQUENCE_CHANGED')
        after_aba = pack_index.get_active_index_state(self.cat)
        self.assertEqual(after_aba['index_id'], self.snap_a['index_id'])
        self.assertEqual(after_aba['sequence'], seq_before_aba + 2)

        # Case 3: Selection version bumped mid-build without switching active snapshot.
        def loader_bump_selection(cat, sels):
            pack_index.bump_selection_version(cat)
            return self._load_objects(cat, sels)

        res3 = coord.run_once(self.cat, loader_bump_selection, ram_probe=lambda: 8 * 1024**3, force=True)
        self.assertEqual(res3['status'], index_refresh.STATUS_SKIPPED_MANUAL_OVERRIDE)
        self.assertFalse(res3['activated'])
        self.assertEqual(res3['reason'], 'SELECTION_VERSION_CHANGED')
        self.assertEqual(pack_index.get_active_index(self.cat)['index_id'], self.snap_a['index_id'])
        self.assertIsNotNone(p1_v2)

    def test_i02_mcp_reads_old_snapshot_during_build_failure_preserves_active_and_prune_respects_readers(self):
        """Acceptance Matrix I02:
        - MCP session queries old index A consistently while new index B builds.
        - A build failure never breaks active index A or MCP search.
        - Auto-pruning never deletes a snapshot held by an active MCP reader.
        """
        self._add_ver(self.p1, '2026-12-05T10:00:00Z', 'COMPLETE', 'OB1_V2', b'OB1 // NextGenSignal\n')
        set_index_refresh_policy(self.workspace, {'auto_enabled': True, 'auto_prune': True, 'keep_snapshots': 2})
        coord = index_refresh.IndexRefreshCoordinator(self.workspace)

        resolver = mcp_server.LibraryResolver(library_path=self.cat.root)
        svc = mcp_server.FactoryExporterService(resolver)

        # 1) Build failure leaves active index A completely intact for MCP.
        def failing_loader(_cat, _sels):
            raise RuntimeError('SYNTHETIC_INDEX_BUILD_BOOM')

        fail_res = coord.run_once(self.cat, failing_loader, ram_probe=lambda: 8 * 1024**3, force=True)
        self.assertEqual(fail_res['status'], index_refresh.STATUS_FAILED)
        self.assertEqual(pack_index.get_active_index(self.cat)['index_id'], self.snap_a['index_id'])
        mcp_hits = svc.search_index({'query': 'StartMotor_Alpha'})
        self.assertEqual(mcp_hits['index_id'], self.snap_a['index_id'])
        self.assertEqual(mcp_hits['total'], 1)

        # 2) Concurrent MCP read on A while B is mid-build finishes cleanly on consistent A.
        build_entered = threading.Event()
        release_build = threading.Event()
        build_result: dict = {}

        def slow_loader(cat, sels):
            build_entered.set()
            release_build.wait(timeout=5.0)
            return self._load_objects(cat, sels)

        t = threading.Thread(
            target=lambda: build_result.update(
                coord.run_once(self.cat, slow_loader, ram_probe=lambda: 8 * 1024**3, force=True)
            ),
            daemon=True,
        )
        t.start()
        self.assertTrue(build_entered.wait(timeout=5.0))

        # While B is building, MCP reads A without interference and sees consistent status.
        with pack_index.acquire_index_reader(self.cat, self.snap_a['index_id']):
            mid_status = svc.get_library_status({})
            self.assertEqual(mid_status['active_index']['index_id'], self.snap_a['index_id'])
            mid_search = svc.search_index({'query': 'StartMotor_Alpha'})
            self.assertEqual(mid_search['index_id'], self.snap_a['index_id'])
            self.assertEqual(mid_search['total'], 1)
            release_build.set()
            t.join(timeout=10.0)

        self.assertEqual(build_result['status'], index_refresh.STATUS_READY)
        self.assertTrue(build_result['activated'])
        new_active_id = build_result['index_id']
        self.assertEqual(pack_index.get_active_index(self.cat)['index_id'], new_active_id)

        # 3) Active MCP reader protects an old inactive snapshot from deletion & auto-pruning!
        stale_sel = [{'project_pack_id': self.p2, 'version_id': self.p2_v1}]
        stale_1 = pack_index.build_index(self.cat, stale_sel, self._load_objects(self.cat, stale_sel))
        stale_2 = pack_index.build_index(self.cat, stale_sel, self._load_objects(self.cat, stale_sel))
        stale_3 = pack_index.build_index(self.cat, stale_sel, self._load_objects(self.cat, stale_sel))

        with pack_index.acquire_index_reader(self.cat, stale_1['index_id']):
            with self.assertRaisesRegex(CatalogError, 'INDEX_READER_ACTIVE'):
                pack_index.remove_index(self.cat, stale_1['index_id'])
            prune_res = pack_index.prune_old_indexes(self.cat, keep_snapshots=2)
            self.assertIn(stale_1['index_id'], prune_res['skipped_active_reader'])
            self.assertTrue(pack_index.verify_index(self.cat, stale_1['index_id']))

        # Once MCP reader finishes, stale_1 can be safely pruned while active & rollback remain protected.
        prune_after = pack_index.prune_old_indexes(self.cat, keep_snapshots=2)
        self.assertIn(stale_1['index_id'], prune_after['deleted'])
        self.assertNotIn(new_active_id, prune_after['deleted'])
        self.assertNotIn(self.snap_a['index_id'], prune_after['deleted'])
        self.assertIsNotNone(stale_2)
        self.assertIsNotNone(stale_3)

    def test_coalescing_window_low_ram_deferral_cancellation_and_dirty_during_build(self):
        self._add_ver(self.p1, '2026-12-06T10:00:00Z', 'COMPLETE', 'OB1_V2', b'OB1 // CoalesceTest\n')
        set_index_refresh_policy(self.workspace, {'auto_enabled': True, 'coalesce_seconds': 90, 'min_free_ram_mb': 2048})
        coord = index_refresh.IndexRefreshCoordinator(self.workspace)

        # Multiple burst notifications coalesce into one PENDING state.
        s1 = coord.notify_change('export_1', now_ts=1000.0)
        s2 = coord.notify_change('export_2', now_ts=1020.0)
        self.assertEqual(s1['status'], index_refresh.STATUS_PENDING)
        self.assertEqual(s2['status'], index_refresh.STATUS_PENDING)
        self.assertEqual(s2['pending_reasons'], ['export_1', 'export_2'])
        self.assertFalse(coord.is_due(now_ts=1050.0))
        self.assertTrue(coord.is_due(now_ts=1120.0))

        # Before coalesce window expires -> stays PENDING.
        early = coord.run_once(self.cat, self._load_objects, ram_probe=lambda: 8 * 1024**3, now_ts=1050.0)
        self.assertEqual(early['status'], index_refresh.STATUS_PENDING)

        # Low free RAM -> DEFERRED_LOW_RAM without touching active index.
        low_ram = coord.run_once(self.cat, self._load_objects, ram_probe=lambda: 512 * 1024**2, now_ts=1120.0)
        self.assertEqual(low_ram['status'], index_refresh.STATUS_DEFERRED_LOW_RAM)
        self.assertEqual(pack_index.get_active_index(self.cat)['index_id'], self.snap_a['index_id'])

        # Cooperative cancellation leaves active index untouched.
        cancelled = coord.run_once(
            self.cat,
            self._load_objects,
            ram_probe=lambda: 8 * 1024**3,
            cancel=lambda: True,
            force=True,
        )
        self.assertEqual(cancelled['status'], index_refresh.STATUS_CANCELLED)
        self.assertEqual(pack_index.get_active_index(self.cat)['index_id'], self.snap_a['index_id'])

        # Event arriving mid-build marks dirty_during_build -> transitions back to PENDING after build completes!
        def loader_notifies_mid_build(cat, sels):
            coord.notify_change('mid_build_export', now_ts=2000.0)
            return self._load_objects(cat, sels)

        res = coord.run_once(self.cat, loader_notifies_mid_build, ram_probe=lambda: 8 * 1024**3, force=True, now_ts=2000.0)
        self.assertEqual(res['status'], index_refresh.STATUS_READY)
        self.assertEqual(coord.status_snapshot(now_ts=2005.0)['status'], index_refresh.STATUS_PENDING)


class IndexRefreshI1GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_i1_policy_dialog_and_index_browser_status_banner(self):
        from factory_desktop.ui.index_browser import IndexAutoRefreshDialog, IndexBrowser
        from factory_desktop.workers.tasks import Tasks

        with tempfile.TemporaryDirectory(prefix='fe-i1-gui-') as tmp:
            root = Path(tmp).resolve()
            ws = root / 'workspace'
            ws.mkdir()
            cat = initialise(root / 'Library')
            p1 = cat.register_project('Line_One', 'STEP7_CLASSIC', {'fixture': 'g1'})
            p2 = cat.register_project('Line_Two', 'TIA_PORTAL', {'fixture': 'g2'})

            dlg = IndexAutoRefreshDialog(ws, projects=[p1, p2])
            self.addCleanup(dlg.close)
            self.assertFalse(dlg.auto_enabled_check.isChecked())
            self.assertEqual(dlg.coalesce_spin.value(), 90)
            self.assertFalse(dlg.allow_partial_check.isChecked())
            self.assertEqual(dlg.project_table.rowCount(), 2)

            dlg.auto_enabled_check.setChecked(True)
            dlg.coalesce_spin.setValue(120)
            # Pin p2 specifically in the table
            combo_p2 = dlg._project_combos[p2['project_pack_id']]
            combo_p2.setCurrentIndex(combo_p2.findData('pinned'))
            dlg._save()

            saved = load_settings(ws).index_refresh_policy
            self.assertTrue(saved['auto_enabled'])
            self.assertEqual(saved['coalesce_seconds'], 120)
            self.assertEqual(saved['project_policies'][p2['project_pack_id']], 'pinned')

            tasks = Tasks()
            self.addCleanup(tasks.shutdown)
            browser = IndexBrowser(tasks, lambda: cat, lambda _: [], lambda *_: [], workspace=ws)
            self.addCleanup(browser.close)
            browser.show()
            self.app.processEvents()
            self.assertTrue(browser.auto_refresh_button.isVisible())
            self.assertTrue(browser.auto_refresh_banner.isHidden())

            browser.update_auto_refresh_status({'status': index_refresh.STATUS_PENDING, 'due_in_seconds': 45})
            self.app.processEvents()
            self.assertTrue(browser.auto_refresh_banner.isVisible())
            self.assertEqual(browser.auto_refresh_pill.text(), 'Ожидает индексации')
            self.assertTrue(browser.auto_refresh_run_button.isVisible())

            browser.update_auto_refresh_status({'status': index_refresh.STATUS_BUILDING, 'progress': {'processed': 5, 'total': 20}})
            self.app.processEvents()
            self.assertEqual(browser.auto_refresh_pill.text(), 'Сборка')
            self.assertTrue(browser.auto_refresh_cancel_button.isVisible())

            browser.update_auto_refresh_status({'status': index_refresh.STATUS_IDLE})
            self.app.processEvents()
            self.assertTrue(browser.auto_refresh_banner.isHidden())


if __name__ == '__main__':
    unittest.main()
