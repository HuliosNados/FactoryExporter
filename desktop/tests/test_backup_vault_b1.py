"""Stage B1 acceptance & unit tests: verified ZIP64 project backups, local catalog, and safe extraction.

Covers audit matrix B01, B02, B03, B04, source immutability, orphan recovery,
standalone verification/extraction without vault.sqlite or source, separate RAW
status, and minimal Windows/offscreen GUI integration. All fixtures are synthetic.
"""
import hashlib
import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from coordinator import backup_vault
from coordinator.files import atomic_json, digest, read_json


def _make_classic_project(root: Path, name: str = 'Линия_04_Тест') -> Path:
    """Create a synthetic closed STEP 7 Classic .s7p container with Cyrillic, empty dirs, and long paths."""
    container = root / name
    container.mkdir(parents=True, exist_ok=True)
    descriptor = container / f'{name}.s7p'
    descriptor.write_bytes(b'STEP7_SYNTHETIC_PROJECT_HEADER_V1\x00\x01\x02')
    (container / 'Global').mkdir()
    (container / 'Global' / 'S7hstatx').mkdir()  # intentionally empty directory
    (container / 'ombstx' / 'offline' / '00000001').mkdir(parents=True)
    (container / 'ombstx' / 'offline' / '00000001' / 'SUBBLK.DBF').write_bytes(b'DBF_SYNTHETIC_PAYLOAD_0001')
    (container / 'ombstx' / 'offline' / '00000001' / 'Комментарий_ПЛК.txt').write_text(
        'Синтетический комментарий блока FC1\n', encoding='utf-8'
    )
    # Nested deep directory to exercise long-path handling cleanly on Windows.
    deep = container / 's7asrcom' / ('Подкаталог_' + 'A' * 35) / ('Уровень_' + 'B' * 35)
    deep.mkdir(parents=True)
    (deep / 'Источник_AWL_длинный_идентификатор.awl').write_text('FUNCTION FC 1 : VOID\nEND_FUNCTION\n', encoding='utf-8')
    (container / 'Empty_Folder_Кириллица').mkdir()  # another empty directory
    return descriptor


def _snapshot_tree(folder: Path) -> tuple[dict[str, str], set[str]]:
    """Return ({rel_posix: sha256}, {empty_dir_rel_posix}) for verifying exact source/extract parity."""
    files: dict[str, str] = {}
    empty_dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(folder):
        cur = Path(dirpath)
        rel_dir = cur.relative_to(folder).as_posix()
        if rel_dir != '.' and not dirnames and not filenames:
            empty_dirs.add(rel_dir)
        for fname in filenames:
            fpath = cur / fname
            files[fpath.relative_to(folder).as_posix()] = hashlib.sha256(fpath.read_bytes()).hexdigest()
    return files, empty_dirs


class BackupVaultB1CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fe-b1-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.sources = self.root / 'sources'
        self.sources.mkdir()
        self.vault = self.root / 'vault_storage'
        self.extract_root = self.root / 'extracted'

    def test_tree_hash_is_deterministic_utf8_and_mtime_independent(self):
        v1 = backup_vault.compute_tree_hash(
            [{'relative_path': 'b/file.bin', 'bytes': 3, 'sha256': 'a' * 64},
             {'relative_path': 'a/Кириллица.txt', 'bytes': 5, 'sha256': 'b' * 64}],
            ['z_empty', 'a_empty'],
        )
        v2 = backup_vault.compute_tree_hash(
            [{'relative_path': 'a/Кириллица.txt', 'bytes': 5, 'sha256': 'b' * 64},
             {'relative_path': 'b/file.bin', 'bytes': 3, 'sha256': 'a' * 64}],
            ['a_empty', 'z_empty'],
        )
        self.assertEqual(v1, v2)
        self.assertEqual(len(v1), 64)

    def test_b01_closed_classic_backup_extract_dedup_and_source_immutability(self):
        descriptor = _make_classic_project(self.sources)
        before_files, before_empty = _snapshot_tree(descriptor.parent)

        res = backup_vault.create_backup(
            self.workspace, self.vault, descriptor,
            display_name='Линия 04 (тест)', source_origin='manual_1click',
        )
        self.assertEqual(res['status'], 'CREATED')
        self.assertEqual(res['integrity'], 'VERIFIED')
        self.assertEqual(res['artifact_type'], 'PROJECT_ARCHIVE')
        self.assertEqual(res['raw_status'], 'NONE')
        self.assertTrue(res['source_unchanged'])

        # Local SQLite must reside inside workspace, never inside vault (safe for NAS/SMB).
        self.assertTrue((self.workspace / 'state/backups/vault.sqlite').is_file())
        self.assertFalse(list(self.vault.rglob('*.sqlite')))
        self.assertTrue((self.vault / backup_vault.VAULT_MARKER).is_file())

        # Source directory must remain byte-for-byte unchanged.
        after_files, after_empty = _snapshot_tree(descriptor.parent)
        self.assertEqual((before_files, before_empty), (after_files, after_empty))

        # Repeat backup without changes must NOT create a duplicate archive.
        dup = backup_vault.create_backup(self.workspace, self.vault, descriptor)
        self.assertEqual(dup['status'], 'NO_CHANGES')
        self.assertEqual(dup['backup_id'], res['backup_id'])
        self.assertEqual(len(backup_vault.list_backups(self.workspace, self.vault)), 1)

        # Standalone verification and extraction work even when original source AND workspace DB are deleted!
        snap_dir = Path(res['snapshot_dir'])
        import shutil
        shutil.rmtree(descriptor.parent)
        (self.workspace / 'state/backups/vault.sqlite').unlink()

        verify = backup_vault.verify_backup_dir(snap_dir)
        self.assertTrue(verify['ok'], verify)
        self.assertEqual(verify['integrity'], 'VERIFIED')

        target = self.extract_root / 'restored_line04'
        ext = backup_vault.extract_backup(snap_dir, target)
        self.assertTrue(ext['ok'])
        self.assertEqual(ext['extracted_files'], len(before_files))
        restored_files, restored_empty = _snapshot_tree(target)
        self.assertEqual(restored_files, before_files)
        self.assertEqual(restored_empty, before_empty)

    def test_b02_same_size_restored_mtime_detected_and_changing_source_rejected(self):
        descriptor = _make_classic_project(self.sources)
        first = backup_vault.create_backup(self.workspace, self.vault, descriptor)
        self.assertEqual(first['status'], 'CREATED')

        # Rewrite bytes with identical length and restored mtime -> full tree hash MUST detect change.
        dbf = descriptor.parent / 'ombstx' / 'offline' / '00000001' / 'SUBBLK.DBF'
        st = dbf.stat()
        dbf.write_bytes(b'DBF_SYNTHETIC_PAYLOAD_9999')
        os.utime(dbf, ns=(st.st_atime_ns, st.st_mtime_ns))

        second = backup_vault.create_backup(self.workspace, self.vault, descriptor)
        self.assertEqual(second['status'], 'CREATED')
        self.assertNotEqual(second['backup_id'], first['backup_id'])
        self.assertEqual(second['parent_backup_id'], first['backup_id'])

        # Simulate source modification mid-copy (TOCTOU) -> must reject and publish NOTHING.
        orig_read = backup_vault._read_container_tree
        calls = {'n': 0}
        def mutate_on_after(container, **kwargs):
            calls['n'] += 1
            if calls['n'] == 2:
                dbf.write_bytes(b'DBF_CHANGED_DURING_ARCHIVE!')
            return orig_read(container, **kwargs)

        with patch.object(backup_vault, '_read_container_tree', side_effect=mutate_on_after):
            with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_SOURCE_CHANGED_DURING_COPY'):
                backup_vault.create_backup(self.workspace, self.vault, descriptor, allow_duplicate=True)

        # No staging leftovers and no corrupt third snapshot registered.
        self.assertEqual(len(backup_vault.list_backups(self.workspace, self.vault)), 2)
        staging = list((self.vault / 'snapshots').glob('.staging_*'))
        self.assertEqual(staging, [])

    def test_b03_interrupted_publication_orphan_import_and_catalog_rebuild(self):
        descriptor = _make_classic_project(self.sources)
        first = backup_vault.create_backup(self.workspace, self.vault, descriptor)
        self.assertEqual(first['status'], 'CREATED')

        # 1) Simulate leftover incomplete staging dir from a killed process before publication.
        orphan_staging = self.vault / 'snapshots' / '.staging_aborted1234'
        orphan_staging.mkdir(parents=True)
        (orphan_staging / 'payload.zip').write_bytes(b'PARTIAL_BROKEN')

        # 2) Simulate crash AFTER publication onto vault but BEFORE local SQLite commit:
        #    delete the local vault.sqlite completely and run reconcile_vault().
        db_path = self.workspace / 'state/backups/vault.sqlite'
        db_path.unlink()

        rec = backup_vault.reconcile_vault(self.workspace, self.vault)
        self.assertEqual(rec['imported'], 1)
        self.assertEqual(len(rec['incomplete_staging']), 1)

        # Idempotent: second reconcile imports 0 duplicates.
        rec2 = backup_vault.reconcile_vault(self.workspace, self.vault)
        self.assertEqual(rec2['imported'], 0)
        rows = backup_vault.list_backups(self.workspace, self.vault)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['backup_id'], first['backup_id'])
        self.assertEqual(rows[0]['integrity'], 'VERIFIED')

        # 3) Insufficient space must fail cleanly before touching existing snapshots.
        low_space = type('DiskUsage', (), {'total': 1024, 'used': 0, 'free': 1024})()
        with patch('shutil.disk_usage', return_value=low_space):
            with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_INSUFFICIENT_SPACE'):
                backup_vault.create_backup(self.workspace, self.vault, descriptor, allow_duplicate=True)

        # 4) Foreign vault marker blocks writes from another workspace.
        other_ws = self.root / 'other_workspace'
        other_ws.mkdir()
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'VAULT_FOREIGN_OWNER'):
            backup_vault.create_backup(other_ws, self.vault, descriptor)

        # 5) Foreign non-empty directory without vault marker is rejected.
        foreign_dir = self.root / 'unrelated_user_folder'
        foreign_dir.mkdir()
        (foreign_dir / 'personal.txt').write_text('do not pollute', encoding='utf-8')
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'VAULT_FOREIGN_DIRECTORY'):
            backup_vault.create_backup(self.workspace, foreign_dir, descriptor)

    def test_b04_corrupted_archive_traversal_collisions_ads_symlinks_and_limits_rejected(self):
        descriptor = _make_classic_project(self.sources)
        res = backup_vault.create_backup(self.workspace, self.vault, descriptor)
        snap_dir = Path(res['snapshot_dir'])

        # Extraction to non-empty folder is rejected.
        non_empty = self.extract_root / 'non_empty'
        non_empty.mkdir(parents=True)
        (non_empty / 'existing.txt').write_text('keep', encoding='utf-8')
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'EXTRACT_TARGET_NOT_EMPTY'):
            backup_vault.extract_backup(snap_dir, non_empty)

        # Excess file-count / byte-size limits abort cleanly without leaking files outside target.
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'EXTRACT_LIMIT_EXCEEDED'):
            backup_vault.extract_backup(snap_dir, self.extract_root / 'limit_files', max_files=1)
        self.assertFalse((self.extract_root / 'limit_files').exists())

        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'EXTRACT_LIMIT_EXCEEDED'):
            backup_vault.extract_backup(snap_dir, self.extract_root / 'limit_bytes', max_total_bytes=10)
        self.assertFalse((self.extract_root / 'limit_bytes').exists())

        # Helper to build a tampered snapshot copy in temp and confirm extract/verify rejects it.
        def make_tampered_snapshot(name: str, entries: list[tuple[str, bytes, int | None]], *, mutate_manifest=None) -> Path:
            sdir = self.root / ('bad_' + name)
            sdir.mkdir(parents=True)
            zpath = sdir / backup_vault.PAYLOAD_NAME
            files_list = []
            with zipfile.ZipFile(zpath, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                for arcname, data, ext_attr in entries:
                    zi = zipfile.ZipInfo(arcname)
                    if ext_attr is not None:
                        zi.external_attr = ext_attr
                    zf.writestr(zi, data)
                    files_list.append({
                        'relative_path': arcname, 'bytes': len(data),
                        'sha256': hashlib.sha256(data).hexdigest(),
                    })
            files_doc = {'schema': backup_vault.FILES_SCHEMA, 'tree_hash_version': backup_vault.TREE_HASH_VERSION,
                         'files': files_list, 'empty_dirs': []}
            atomic_json(sdir / backup_vault.FILES_MANIFEST_NAME, files_doc)
            tree_hash = backup_vault.compute_tree_hash(files_list, [])
            manifest = {
                'schema': backup_vault.MANIFEST_SCHEMA, 'schema_version': 1,
                'vault_id': '11111111-1111-4111-8111-111111111111',
                'backup_id': '22222222-2222-4222-8222-222222222222',
                'project_id': 'proj_bad', 'parent_backup_id': None,
                'created_utc': '2026-12-30T12:00:00+00:00',
                'source_origin': 'manual_1click', 'artifact_type': 'PROJECT_ARCHIVE',
                'environment': 'STEP7_CLASSIC', 'tool_version': '0.6.4',
                'source_descriptor': {'path': 'C:/Synthetic/Bad.s7p', 'boundary': 'CLASSIC_S7P_CONTAINER'},
                'integrity': 'VERIFIED', 'completeness': 'COMPLETE',
                'source_hashes': {'before': tree_hash, 'copied': tree_hash, 'after': tree_hash, 'unchanged': True},
                'payload': {'path': backup_vault.PAYLOAD_NAME, 'bytes': zpath.stat().st_size,
                            'sha256': digest(zpath), 'file_count': len(files_list), 'empty_dir_count': 0},
                'files_manifest': {'path': backup_vault.FILES_MANIFEST_NAME, 'sha256': digest(sdir / backup_vault.FILES_MANIFEST_NAME)},
                'warnings': [],
            }
            if mutate_manifest:
                mutate_manifest(manifest, sdir)
            atomic_json(sdir / backup_vault.MANIFEST_NAME, manifest)
            return sdir

        # Path traversal ../escape.txt
        s_trav = make_tampered_snapshot('trav', [('../escape.txt', b'evil', None)])
        with self.assertRaises(backup_vault.BackupVaultError):
            backup_vault.extract_backup(s_trav, self.extract_root / 't_trav')
        self.assertFalse((self.extract_root / 'escape.txt').exists())

        # NTFS Alternate Data Stream file:stream
        s_ads = make_tampered_snapshot('ads', [('sub/data.txt:hidden', b'ads', None)])
        with self.assertRaises(backup_vault.BackupVaultError):
            backup_vault.extract_backup(s_ads, self.extract_root / 't_ads')

        # Windows reserved name CON.txt
        s_res = make_tampered_snapshot('res', [('sub/CON.txt', b'x', None)])
        with self.assertRaises(backup_vault.BackupVaultError):
            backup_vault.extract_backup(s_res, self.extract_root / 't_res')

        # Case-insensitive collision on Windows (Foo.txt vs foo.txt)
        s_col = make_tampered_snapshot('col', [('Foo.txt', b'1', None), ('foo.txt', b'2', None)])
        with self.assertRaises(backup_vault.BackupVaultError):
            backup_vault.extract_backup(s_col, self.extract_root / 't_col')

        # Symlink inside ZIP (Unix S_IFLNK mode in external_attr)
        s_lnk = make_tampered_snapshot('lnk', [('link.txt', b'/etc/passwd', (stat.S_IFLNK | 0o777) << 16)])
        with self.assertRaises(backup_vault.BackupVaultError):
            backup_vault.extract_backup(s_lnk, self.extract_root / 't_lnk')

        # Extra unlisted file inside payload.zip (even if payload sha256 matches manifest)
        def inject_extra_zip_member(manifest, sdir):
            zpath = sdir / backup_vault.PAYLOAD_NAME
            with zipfile.ZipFile(zpath, 'a', compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr('unlisted_surprise.txt', b'sneaky')
            manifest['payload']['bytes'] = zpath.stat().st_size
            manifest['payload']['sha256'] = digest(zpath)

        s_extra = make_tampered_snapshot('extra', [('ok.txt', b'ok', None)], mutate_manifest=inject_extra_zip_member)
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_ZIP_EXTRA_ENTRY'):
            backup_vault.extract_backup(s_extra, self.extract_root / 't_extra')

        # Corrupted payload.zip bytes (manifest hash mismatch) -> archive stays preserved for diagnosis.
        bad_payload = snap_dir / backup_vault.PAYLOAD_NAME
        orig_bytes = bad_payload.read_bytes()
        bad_payload.write_bytes(orig_bytes[:-4] + b'XXXX')
        ver = backup_vault.verify_backup_dir(snap_dir)
        self.assertFalse(ver['ok'])
        self.assertEqual(ver['integrity'], 'CORRUPTED')
        with self.assertRaises(backup_vault.BackupVaultError):
            backup_vault.extract_backup(snap_dir, self.extract_root / 't_corrupt')
        self.assertTrue(bad_payload.is_file())  # preserved untouched for diagnosis

    def test_path_overlap_rejection_and_separate_raw_status(self):
        descriptor = _make_classic_project(self.sources)
        # Vault inside workspace must be rejected.
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_PATH_OVERLAP'):
            backup_vault.create_backup(self.workspace, self.workspace / 'vault', descriptor)
        # Vault inside source container must be rejected.
        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_PATH_OVERLAP'):
            backup_vault.create_backup(self.workspace, descriptor.parent / 'vault', descriptor)

        res = backup_vault.create_backup(self.workspace, self.vault, descriptor)
        # RAW failure must NEVER degrade the verified backup archive or block extraction!
        backup_vault.set_backup_raw_status(
            self.workspace, res['backup_id'], 'FAILED', error_summary='RAW_READ_PARTIAL'
        )
        rows = backup_vault.list_backups(self.workspace, self.vault)
        self.assertEqual(rows[0]['integrity'], 'VERIFIED')
        self.assertEqual(rows[0]['raw_status'], 'FAILED')
        self.assertEqual(rows[0]['raw_error'], 'RAW_READ_PARTIAL')

        target = self.extract_root / 'after_raw_fail'
        ext = backup_vault.extract_backup(Path(res['snapshot_dir']), target, workspace=self.workspace)
        self.assertTrue(ext['ok'])
        rows_after = backup_vault.list_backups(self.workspace, self.vault)
        self.assertEqual(rows_after[0]['restore_status'], 'EXTRACT_VERIFIED')
        self.assertEqual(rows_after[0]['raw_status'], 'FAILED')

        # Rebuild local DB after loss: vault events must replay restore_status & raw_status!
        (self.workspace / 'state/backups/vault.sqlite').unlink()
        rec = backup_vault.reconcile_vault(self.workspace, self.vault)
        self.assertEqual(rec['imported'], 1)
        self.assertGreaterEqual(rec['events_replayed'], 2)
        rebuilt = backup_vault.list_backups(self.workspace, self.vault)
        self.assertEqual(rebuilt[0]['restore_status'], 'EXTRACT_VERIFIED')
        self.assertEqual(rebuilt[0]['raw_status'], 'FAILED')
        self.assertEqual(rebuilt[0]['integrity'], 'VERIFIED')

    def test_cancellation_mid_copy_deletion_access_denied_and_zap_profile(self):
        descriptor = _make_classic_project(self.sources)

        # 1) Cancellation cleans up staging directory and registers nothing.
        ticks = {'n': 0}
        def cancel_soon():
            ticks['n'] += 1
            return ticks['n'] >= 4

        with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_CANCELLED'):
            backup_vault.create_backup(self.workspace, self.vault, descriptor, cancel=cancel_soon)
        self.assertEqual(backup_vault.list_backups(self.workspace, self.vault), [])
        if (self.vault / 'snapshots').exists():
            self.assertEqual(list((self.vault / 'snapshots').glob('.staging_*')), [])

        # 2) Access denied on source file surfaces cleanly without partial publication.
        with patch.object(backup_vault, 'shared_read', side_effect=PermissionError('locked')):
            with self.assertRaisesRegex(backup_vault.BackupVaultError, 'BACKUP_ACCESS_DENIED'):
                backup_vault.create_backup(self.workspace, self.vault, descriptor)
        self.assertEqual(backup_vault.list_backups(self.workspace, self.vault), [])

        # 3) TIA .zap17 single-file archive profile backs up and extracts verbatim.
        zap = self.sources / 'Line07_Backup.zap17'
        zap.write_bytes(b'PK\x03\x04SYNTHETIC_ZAP17_BYTES_0123456789')
        res = backup_vault.create_backup(self.workspace, self.vault, zap)
        self.assertEqual(res['status'], 'CREATED')
        self.assertEqual(res['file_count'], 1)
        out = self.extract_root / 'zap_out'
        ext = backup_vault.extract_backup(Path(res['snapshot_dir']), out)
        self.assertTrue(ext['ok'])
        self.assertEqual((out / 'Line07_Backup.zap17').read_bytes(), zap.read_bytes())


class BackupVaultB1GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_projects_create_backup_action_history_dialog_and_980px_fit(self):
        from factory_desktop.ui.backup_history import ProjectBackupHistoryDialog
        from factory_desktop.ui.window import MainWindow
        from factory_desktop.ui import motion
        from coordinator.settings import set_plc_backup_vault

        self.addCleanup(motion.set_motion_enabled, motion._user_motion_enabled)
        with tempfile.TemporaryDirectory(prefix='fe-b1-gui-') as tmp:
            root = Path(tmp).resolve()
            ws = root / 'workspace'
            ws.mkdir()
            vault = root / 'vault'
            src_root = root / 'sources'
            src_root.mkdir()
            descriptor = _make_classic_project(src_root)
            set_plc_backup_vault(ws, vault)

            w = MainWindow(ws, auto_load=False)
            self.addCleanup(w.close)
            w.set_animations(False)
            w.resize(980, 680)
            w.show_page(1)
            w.show()
            self.app.processEvents()

            # Buttons visible in Projects header and fit within 980x680 without clipping.
            self.assertTrue(w.create_backup_button.isVisible())
            self.assertTrue(w.backup_history_button.isVisible())
            self.assertEqual(w.shell_header.height(), 44)
            win_right = w.rect().right()
            for btn in (w.create_backup_button, w.backup_history_button, w.refresh_button):
                br = btn.mapTo(w, btn.rect().bottomRight())
                self.assertLessEqual(br.x(), win_right + 1)

            # Switching to German (longest labels) must still fit 980x680 cleanly.
            from factory_desktop.i18n import set_language
            self.addCleanup(set_language, 'ru')
            w.set_language('de', emit=False)
            self.app.processEvents()
            for btn in (w.create_backup_button, w.backup_history_button, w.refresh_button):
                br = btn.mapTo(w, btn.rect().bottomRight())
                self.assertLessEqual(br.x(), win_right + 1)
            w.set_language('ru', emit=False)
            self.app.processEvents()

            # Buttons hide cleanly on non-Projects pages.
            w.show_page(3)
            self.app.processEvents()
            self.assertFalse(w.create_backup_button.isVisible())
            self.assertFalse(w.backup_history_button.isVisible())
            w.show_page(1)
            self.app.processEvents()
            self.assertTrue(w.create_backup_button.isVisible())

            # Clicking Create Backup with a selected project runs off the GUI thread and creates a verified snapshot.
            from factory_desktop.ui.projects import project_rows
            w.project_model.replace(project_rows([{
                'id': 'p1',
                'name': 'Линия 04',
                'path': str(descriptor),
                'format': 'STEP7_CLASSIC',
                'version': 'V5.5',
                'ready': True,
                'readiness': 'Готов',
            }], []))
            self.app.processEvents()
            w.project_table.selectRow(0)
            self.app.processEvents()
            w.create_backup_button.click()
            deadline = 500
            for _ in range(deadline):
                self.app.processEvents()
                if not w._backup_running and not w.tasks.active:
                    break
                import time
                time.sleep(0.01)
            self.assertFalse(w._backup_running)
            rows = backup_vault.list_backups(ws, vault)
            self.assertEqual(len(rows), 1)
            res = rows[0]

            # Corrupt a second snapshot to verify CORRUPTED disables extraction while VERIFIED+RAW_FAILED stays extractable.
            backup_vault.set_backup_raw_status(ws, res['backup_id'], 'FAILED', error_summary='Тестовая ошибка RAW')
            dbf = descriptor.parent / 'ombstx' / 'offline' / '00000001' / 'SUBBLK.DBF'
            dbf.write_bytes(b'DBF_SYNTHETIC_PAYLOAD_SECOND')
            res2 = backup_vault.create_backup(ws, vault, descriptor, display_name='Линия 04 (битая)')
            bad_zip = Path(res2['snapshot_dir']) / backup_vault.PAYLOAD_NAME
            bad_zip.write_bytes(bad_zip.read_bytes()[:-4] + b'BAD!')
            ver2 = backup_vault.verify_and_update_backup(ws, res2['backup_id'])
            self.assertFalse(ver2['ok'])

            dlg = ProjectBackupHistoryDialog(ws, parent=w)
            self.addCleanup(dlg.close)
            dlg.show()
            self.app.processEvents()
            self.assertEqual(dlg.table.rowCount(), 2)
            # Row 0 is newest (corrupted) -> extract disabled; Row 1 is VERIFIED + RAW FAILED -> extract enabled!
            dlg.table.selectRow(0)
            self.app.processEvents()
            self.assertIn('Повреждено', dlg.table.item(0, 2).text())
            self.assertFalse(dlg.extract_button.isEnabled())

            dlg.table.selectRow(1)
            self.app.processEvents()
            self.assertIn('Линия_04_Тест', dlg.table.item(1, 1).text())
            self.assertIn('Проверено', dlg.table.item(1, 2).text())
            self.assertIn('Ошибка RAW', dlg.table.item(1, 4).text())
            self.assertTrue(dlg.extract_button.isEnabled())

            # Dialog renders cleanly in English without untranslated Russian headers/buttons.
            set_language('en')
            dlg_en = ProjectBackupHistoryDialog(ws, parent=w)
            self.addCleanup(dlg_en.close)
            dlg_en.show()
            self.app.processEvents()
            self.assertEqual(dlg_en.extract_button.text(), 'Extract to New Folder…')
            self.assertEqual(dlg_en.table.horizontalHeaderItem(4).text(), 'RAW Status')
            self.assertIn('Verified', dlg_en.table.item(1, 2).text())
            self.assertIn('RAW error', dlg_en.table.item(1, 4).text())


if __name__ == '__main__':
    unittest.main()
