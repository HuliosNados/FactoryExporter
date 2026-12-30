"""Stage B2 acceptance & unit tests: change detector, batch backup, pinning/baselines,
journal-loss protection, previewed safe retention (B05), auto-backup deferral, and GUI.

All fixtures are synthetic and isolated in temporary directories.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from coordinator import backup_vault
from coordinator.settings import load_settings, set_plc_backup_policy, set_plc_backup_vault


def _make_project(root: Path, name: str, payload: bytes = b'DBF_V1', *, age_seconds: int = 300) -> Path:
    container = root / name
    container.mkdir(parents=True, exist_ok=True)
    s7p = container / f'{name}.s7p'
    s7p.write_bytes(b'STEP7_SYNTHETIC_B2_V1\x00' + name.encode('utf-8'))
    dbf_dir = container / 'ombstx' / 'offline' / '00000001'
    dbf_dir.mkdir(parents=True, exist_ok=True)
    dbf = dbf_dir / 'SUBBLK.DBF'
    dbf.write_bytes(payload)
    if age_seconds > 0:
        old_ts = time.time() - age_seconds
        for p in (s7p, dbf):
            os.utime(p, (old_ts, old_ts))
    return s7p


def _backdate_backup(workspace: Path, backup_id: str, days_ago: int) -> None:
    """Adjust created_utc in local SQLite (and manifest check is unaffected) to test age retention."""
    from contextlib import closing
    db_path = workspace / backup_vault.LOCAL_DB_REL
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute('UPDATE backups SET created_utc = ? WHERE backup_id = ?', (ts, backup_id))


class BackupVaultB2CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fe-b2-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.sources = self.root / 'sources'
        self.sources.mkdir()
        self.vault = self.root / 'vault_b2'
        self.extract_root = self.root / 'extracted'

    def test_policy_defaults_off_validation_and_persistence(self):
        ws = load_settings(self.workspace)
        pol = ws.plc_backup_policy
        self.assertFalse(pol['auto_enabled'])
        self.assertFalse(pol['retention_enabled'])
        self.assertEqual(pol['interval_minutes'], 15)
        self.assertEqual(pol['quiet_seconds'], 60)
        self.assertTrue(pol['defer_when_siemens_open'])
        self.assertEqual(pol['keep_days'], 90)
        self.assertEqual(pol['min_keep_per_project'], 3)
        self.assertEqual(pol['max_vault_bytes'], 0)

        updated = set_plc_backup_policy(self.workspace, {
            'auto_enabled': True,
            'interval_minutes': 30,
            'quiet_seconds': 90,
            'keep_days': 45,
            'min_keep_per_project': 2,
            'max_vault_bytes': 512 * 1024 * 1024,
        }).plc_backup_policy
        self.assertTrue(updated['auto_enabled'])
        self.assertEqual(updated['interval_minutes'], 30)
        self.assertEqual(updated['quiet_seconds'], 90)
        self.assertEqual(updated['keep_days'], 45)
        self.assertEqual(updated['min_keep_per_project'], 2)
        self.assertEqual(updated['max_vault_bytes'], 512 * 1024 * 1024)

        with self.assertRaises(ValueError):
            set_plc_backup_policy(self.workspace, {'min_keep_per_project': 0})
        with self.assertRaises(ValueError):
            set_plc_backup_policy(self.workspace, {'quiet_seconds': 5})
        with self.assertRaises(ValueError):
            set_plc_backup_policy(self.workspace, {'unknown_key': True})

    def test_change_detector_fast_metadata_and_full_hash(self):
        s7p = _make_project(self.sources, 'Line_Detector')

        res0 = backup_vault.detect_project_changes(self.workspace, self.vault, s7p)
        self.assertEqual(res0['status'], 'NO_BACKUP_YET')

        backup_vault.create_backup(self.workspace, self.vault, s7p)

        res1 = backup_vault.detect_project_changes(self.workspace, self.vault, s7p)
        self.assertEqual(res1['status'], 'METADATA_UNCHANGED')

        # Same-size rewrite with restored mtime: fast metadata honestly reports METADATA_UNCHANGED,
        # while explicit full_hash=True detects CONTENT_CHANGED!
        dbf = s7p.parent / 'ombstx' / 'offline' / '00000001' / 'SUBBLK.DBF'
        st = dbf.stat()
        dbf.write_bytes(b'DBF_V2')
        os.utime(dbf, ns=(st.st_atime_ns, st.st_mtime_ns))

        res_meta = backup_vault.detect_project_changes(self.workspace, self.vault, s7p, full_hash=False)
        self.assertEqual(res_meta['status'], 'METADATA_UNCHANGED')
        res_full = backup_vault.detect_project_changes(self.workspace, self.vault, s7p, full_hash=True)
        self.assertEqual(res_full['status'], 'CONTENT_CHANGED')

        # Normal edit changes size/mtime -> fast metadata detects METADATA_CHANGED.
        dbf.write_bytes(b'DBF_V3_LONGER_BYTES')
        res_changed = backup_vault.detect_project_changes(self.workspace, self.vault, s7p, full_hash=False)
        self.assertEqual(res_changed['status'], 'METADATA_CHANGED')

        # Missing source -> SOURCE_MISSING.
        shutil.rmtree(s7p.parent)
        res_miss = backup_vault.detect_project_changes(self.workspace, self.vault, s7p)
        self.assertEqual(res_miss['status'], 'SOURCE_MISSING')

    def test_batch_backup_continues_on_single_error_and_deduplicates(self):
        p1 = _make_project(self.sources, 'Batch_Line1')
        p2_bad = self.sources / 'Unsupported.txt'
        p2_bad.write_text('not a siemens project', encoding='utf-8')
        p3 = _make_project(self.sources, 'Batch_Line3')

        batch1 = backup_vault.create_backups_batch(
            self.workspace,
            self.vault,
            [
                {'source': p1, 'display_name': 'Линия 1'},
                {'source': p2_bad, 'display_name': 'Плохой файл'},
                {'source': p3, 'display_name': 'Линия 3'},
            ],
        )
        self.assertEqual(len(batch1['created']), 2)
        self.assertEqual(len(batch1['failed']), 1)
        self.assertEqual(len(batch1['no_changes']), 0)
        self.assertFalse(batch1['cancelled'])

        # Second batch skips unchanged projects cleanly.
        batch2 = backup_vault.create_backups_batch(
            self.workspace,
            self.vault,
            [{'source': p1, 'display_name': 'Линия 1'}, {'source': p3, 'display_name': 'Линия 3'}],
        )
        self.assertEqual(len(batch2['created']), 0)
        self.assertEqual(len(batch2['no_changes']), 2)
        self.assertEqual(len(batch2['failed']), 0)

    def test_independent_pin_baselines_notes_and_catalog_rebuild(self):
        s7p = _make_project(self.sources, 'Line_Markers')
        snap = backup_vault.create_backup(self.workspace, self.vault, s7p, display_name='Линия с метками')
        bid = snap['backup_id']

        updated = backup_vault.set_backup_flags(
            self.workspace,
            bid,
            pinned=True,
            is_program_baseline=True,
            is_params_baseline=False,
            is_mode_baseline=True,
            note='Эталон после ПНР',
        )
        self.assertTrue(updated['pinned'])
        self.assertTrue(updated['is_program_baseline'])
        self.assertFalse(updated['is_params_baseline'])
        self.assertTrue(updated['is_mode_baseline'])
        self.assertEqual(updated['note'], 'Эталон после ПНР')

        # Unpinning MUST NOT alter baseline flags (independent lifecycle).
        unpinned = backup_vault.set_backup_flags(self.workspace, bid, pinned=False)
        self.assertFalse(unpinned['pinned'])
        self.assertTrue(unpinned['is_program_baseline'])
        self.assertTrue(unpinned['is_mode_baseline'])
        self.assertEqual(unpinned['note'], 'Эталон после ПНР')

        # Re-pin and rebuild local SQLite from vault -> all flags and note must survive!
        backup_vault.set_backup_flags(self.workspace, bid, pinned=True)
        (self.workspace / backup_vault.LOCAL_DB_REL).unlink()
        rec = backup_vault.reconcile_vault(self.workspace, self.vault)
        self.assertEqual(rec['imported'], 1)
        self.assertEqual(rec['journal_status'], 'OK')
        rows = backup_vault.list_backups(self.workspace, self.vault)
        self.assertTrue(rows[0]['pinned'])
        self.assertTrue(rows[0]['is_program_baseline'])
        self.assertFalse(rows[0]['is_params_baseline'])
        self.assertTrue(rows[0]['is_mode_baseline'])
        self.assertEqual(rows[0]['note'], 'Эталон после ПНР')

    def test_b05_retention_protections_foreign_vault_journal_loss_race_and_quota(self):
        s7p = _make_project(self.sources, 'Line_Retention')
        dbf = s7p.parent / 'ombstx' / 'offline' / '00000001' / 'SUBBLK.DBF'

        snaps = []
        for idx, age_days in enumerate((120, 100, 80, 60, 10, 1), start=1):
            dbf.write_bytes(f'DBF_VERSION_{idx:02d}_DATA_'.encode('ascii') + bytes([idx]) * 64)
            snap = backup_vault.create_backup(self.workspace, self.vault, s7p, display_name='Линия ротации')
            _backdate_backup(self.workspace, snap['backup_id'], age_days)
            snaps.append(snap)

        b1_pin, b2_prog, b3_restored, b4_old_unprotected, b5_recent, b6_latest = snaps
        backup_vault.set_backup_flags(self.workspace, b1_pin['backup_id'], pinned=True)
        backup_vault.set_backup_flags(self.workspace, b2_prog['backup_id'], is_program_baseline=True)
        backup_vault.extract_backup(
            Path(b3_restored['snapshot_dir']),
            self.extract_root / 'b3_restore_test',
            workspace=self.workspace,
        )

        # 1) Active reader protects b4 while held.
        with backup_vault.acquire_backup_reader(b4_old_unprotected['backup_id']):
            prev_busy = backup_vault.preview_retention(
                self.workspace, self.vault, keep_days=30, min_keep_per_project=2
            )
            self.assertEqual(prev_busy['deletable'], [])
            reasons = {row['backup_id']: row['protection_reasons'] for row in prev_busy['protected']}
            self.assertIn('ACTIVE_READER', reasons[b4_old_unprotected['backup_id']])

        # 2) Normal preview: ONLY b4 is deletable; all 5 others are protected for exact reasons.
        prev = backup_vault.preview_retention(
            self.workspace, self.vault, keep_days=30, min_keep_per_project=2
        )
        self.assertTrue(prev['can_execute'])
        self.assertEqual([r['backup_id'] for r in prev['deletable']], [b4_old_unprotected['backup_id']])
        reasons = {row['backup_id']: set(row['protection_reasons']) for row in prev['protected']}
        self.assertIn('PINNED', reasons[b1_pin['backup_id']])
        self.assertIn('PROGRAM_BASELINE', reasons[b2_prog['backup_id']])
        self.assertIn('LATEST_RESTORE_VERIFIED', reasons[b3_restored['backup_id']])
        self.assertIn('MIN_KEEP', reasons[b5_recent['backup_id']])
        self.assertIn('LATEST_VERIFIED', reasons[b6_latest['backup_id']])

        # 3) B05: Quota smaller than protected snapshots NEVER deletes protected copies!
        prev_quota = backup_vault.preview_retention(
            self.workspace, self.vault, keep_days=30, min_keep_per_project=2, max_vault_bytes=64
        )
        self.assertTrue(prev_quota['quota_exceeded_by_protected'])
        self.assertEqual([r['backup_id'] for r in prev_quota['deletable']], [b4_old_unprotected['backup_id']])

        # 4) B05: Race — user pins b4 AFTER preview and BEFORE execute -> must skip b4!
        backup_vault.set_backup_flags(self.workspace, b4_old_unprotected['backup_id'], pinned=True)
        exec_race = backup_vault.execute_retention(
            self.workspace,
            self.vault,
            keep_days=30,
            min_keep_per_project=2,
            candidate_ids=[b4_old_unprotected['backup_id']],
        )
        self.assertEqual(exec_race['deleted'], [])
        self.assertEqual(exec_race['skipped_now_protected'], [b4_old_unprotected['backup_id']])
        self.assertTrue(Path(b4_old_unprotected['snapshot_dir']).is_dir())

        # Unpin b4 again so we can verify foreign owner, journal loss, and finally clean execution.
        backup_vault.set_backup_flags(self.workspace, b4_old_unprotected['backup_id'], pinned=False)

        # 5) B05: Foreign workspace is strictly blocked from retention.
        other_ws = self.root / 'other_ws'
        other_ws.mkdir()
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'VAULT_FOREIGN_OWNER'):
            backup_vault.preview_retention(other_ws, self.vault, keep_days=30, min_keep_per_project=2)
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'VAULT_FOREIGN_OWNER'):
            backup_vault.execute_retention(other_ws, self.vault, keep_days=30, min_keep_per_project=2)

        # 6) B05: Lost event journal -> retention policy unknown -> cleanup strictly refused!
        events_backup = self.root / 'events_saved_copy'
        shutil.copytree(self.vault / 'events', events_backup)
        shutil.rmtree(self.vault / 'events')
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'RETENTION_JOURNAL_UNKNOWN'):
            backup_vault.preview_retention(self.workspace, self.vault, keep_days=30, min_keep_per_project=2)
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'RETENTION_JOURNAL_UNKNOWN'):
            backup_vault.execute_retention(self.workspace, self.vault, keep_days=30, min_keep_per_project=2)
        # Restore events directory and verify clean single deletion of b4.
        shutil.copytree(events_backup, self.vault / 'events')

        # 7) Clean execution deletes ONLY b4, preserves all 5 protected snapshots, and logs audit trail.
        exec_ok = backup_vault.execute_retention(
            self.workspace,
            self.vault,
            keep_days=30,
            min_keep_per_project=2,
            candidate_ids=[b4_old_unprotected['backup_id']],
        )
        self.assertEqual(exec_ok['deleted'], [b4_old_unprotected['backup_id']])
        self.assertFalse(Path(b4_old_unprotected['snapshot_dir']).exists())
        for kept in (b1_pin, b2_prog, b3_restored, b5_recent, b6_latest):
            self.assertTrue(Path(kept['snapshot_dir']).is_dir())
        self.assertEqual(len(backup_vault.list_backups(self.workspace, self.vault)), 5)
        audit = backup_vault.list_retention_audit(self.workspace)
        self.assertGreaterEqual(len(audit), 2)

    def test_auto_backup_pass_respects_enabled_quiet_period_and_siemens_open(self):
        p_quiet = _make_project(self.sources, 'Auto_Quiet', age_seconds=300)
        p_fresh = _make_project(self.sources, 'Auto_Fresh', age_seconds=0)

        # Default: auto_enabled is False -> disabled, creates nothing.
        res_off = backup_vault.run_auto_backup_pass(
            self.workspace, self.vault, [{'source': p_quiet, 'display_name': 'Quiet'}],
            siemens_running_probe=lambda: False,
        )
        self.assertEqual(res_off['status'], 'DISABLED')
        self.assertEqual(backup_vault.list_backups(self.workspace, self.vault), [])

        # Enable auto-backup in workspace policy.
        set_plc_backup_policy(self.workspace, {'auto_enabled': True, 'quiet_seconds': 60, 'defer_when_siemens_open': True})

        # Siemens running -> defers whole auto pass without touching files.
        res_siemens = backup_vault.run_auto_backup_pass(
            self.workspace, self.vault, [{'source': p_quiet, 'display_name': 'Quiet'}],
            siemens_running_probe=lambda: True,
        )
        self.assertEqual(res_siemens['status'], 'DEFERRED_SIEMENS_RUNNING')
        self.assertEqual(backup_vault.list_backups(self.workspace, self.vault), [])

        # Siemens closed: p_quiet backed up, p_fresh deferred due to quiet period (< 60s).
        res_run = backup_vault.run_auto_backup_pass(
            self.workspace, self.vault,
            [{'source': p_quiet, 'display_name': 'Quiet'}, {'source': p_fresh, 'display_name': 'Fresh'}],
            siemens_running_probe=lambda: False,
        )
        self.assertEqual(res_run['status'], 'COMPLETED')
        self.assertEqual(len(res_run['created']), 1)
        self.assertEqual(res_run['created'][0]['source_origin'], 'auto_scheduled')
        self.assertEqual(len(res_run['deferred']), 1)
        self.assertEqual(res_run['deferred'][0]['reason'], 'DEFERRED_QUIET_PERIOD')

        # Repeat pass skips already-backed-up unchanged p_quiet.
        res_repeat = backup_vault.run_auto_backup_pass(
            self.workspace, self.vault, [{'source': p_quiet, 'display_name': 'Quiet'}],
            siemens_running_probe=lambda: False,
        )
        self.assertEqual(len(res_repeat['created']), 0)
        self.assertEqual(len(res_repeat['no_changes']), 1)


class BackupVaultB2GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_b2_gui_batch_backup_pin_markers_policy_and_retention_preview(self):
        from factory_desktop.ui.backup_history import (
            BackupPolicyDialog,
            ProjectBackupHistoryDialog,
            RetentionPreviewDialog,
        )
        from factory_desktop.ui.projects import project_rows
        from factory_desktop.ui.window import MainWindow
        from factory_desktop.ui import motion

        self.addCleanup(motion.set_motion_enabled, motion._user_motion_enabled)
        with tempfile.TemporaryDirectory(prefix='fe-b2-gui-') as tmp:
            root = Path(tmp).resolve()
            ws = root / 'workspace'
            ws.mkdir()
            vault = root / 'vault'
            src_root = root / 'sources'
            src_root.mkdir()
            p1 = _make_project(src_root, 'Line_A')
            p2 = _make_project(src_root, 'Line_B')
            set_plc_backup_vault(ws, vault)

            w = MainWindow(ws, auto_load=False)
            self.addCleanup(w.close)
            w.set_animations(False)
            w.resize(980, 680)
            w.show_page(1)
            w.project_model.replace(project_rows([
                {'id': 'p1', 'name': 'Line_A', 'path': str(p1), 'format': 'STEP7_CLASSIC', 'version': 'V5.5', 'ready': True, 'readiness': 'Готов'},
                {'id': 'p2', 'name': 'Line_B', 'path': str(p2), 'format': 'STEP7_CLASSIC', 'version': 'V5.5', 'ready': True, 'readiness': 'Готов'},
            ], []))
            w.show()
            self.app.processEvents()

            # Check BOTH projects and click Create Backup -> runs batch backup off GUI thread!
            for row in w.project_model.rows:
                w.project_model.checked.add(row['_key'])
            w.update_project_diagnostics()
            w.create_backup_button.click()
            for _ in range(600):
                self.app.processEvents()
                if not w._backup_running and not w.tasks.active:
                    break
                time.sleep(0.01)
            self.assertFalse(w._backup_running)
            rows = backup_vault.list_backups(ws, vault)
            self.assertEqual(len(rows), 2)

            # Open History dialog, pin selected backup, inspect protection badges.
            dlg = ProjectBackupHistoryDialog(ws, parent=w)
            self.addCleanup(dlg.close)
            dlg.show()
            self.app.processEvents()
            self.assertEqual(dlg.table.rowCount(), 2)
            dlg.table.selectRow(0)
            self.app.processEvents()
            dlg.pin_button.click()
            for _ in range(300):
                self.app.processEvents()
                if not dlg._busy and not dlg.tasks.active:
                    break
                time.sleep(0.01)
            self.assertIn('Закреплена', dlg.table.item(0, 5).text())

            # Policy dialog defaults to auto_enabled == False.
            pol_dlg = BackupPolicyDialog(ws, parent=dlg)
            self.addCleanup(pol_dlg.close)
            pol_dlg.show()
            self.app.processEvents()
            self.assertFalse(pol_dlg.auto_enabled_check.isChecked())
            self.assertEqual(pol_dlg.min_keep_spin.value(), 3)

            # Retention preview dialog opens cleanly and disables delete when nothing is eligible.
            ret_dlg = RetentionPreviewDialog(ws, vault, parent=dlg)
            self.addCleanup(ret_dlg.close)
            ret_dlg.show()
            for _ in range(300):
                self.app.processEvents()
                if not ret_dlg._busy and not ret_dlg.tasks.active:
                    break
                time.sleep(0.01)
            self.assertFalse(ret_dlg.execute_button.isEnabled())
            self.assertGreaterEqual(ret_dlg.protected_table.rowCount(), 2)


if __name__ == '__main__':
    unittest.main()
