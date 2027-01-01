"""Stage B3 acceptance & unit tests: isolated RAW export from published backups
(copy_only / copy_raw), temporary staging cleanup, file-level diff (files.json),
engineering RAW diff via pack_compare (including B06: RAW failure, partial new version,
copy_only between two RAWs, TIA Compact profile), and B3 GUI dialogs.

All fixtures are synthetic and isolated in temporary directories.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import unittest
import uuid

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from coordinator import backup_vault
from coordinator import managed_queue
from coordinator.files import atomic_json, digest
from coordinator.settings import load_settings, set_plc_backup_policy, set_plc_backup_vault
from factory_desktop.services import backup_compare


def _make_classic_project(
    root: Path,
    name: str,
    *,
    ob1_text: str = 'ORGANIZATION_BLOCK OB 1\nBEGIN\n  CALL FC 1;\nEND_ORGANIZATION_BLOCK\n',
    fc1_text: str = 'FUNCTION FC 1 : VOID\nBEGIN\n  A I 0.0;\n  = Q 0.0;\nEND_FUNCTION\n',
    fc2_text: str | None = 'FUNCTION FC 2 : VOID\nBEGIN\n  A I 0.1;\n  = Q 0.1;\nEND_FUNCTION\n',
    extra_text: str | None = 'Symbol,Address\nStartBtn,I 0.0\n',
    binary_payload: bytes = b'\x00\x01\x02DBF_BIN_V1\x00\xff',
    empty_subdir: str | None = 'EmptySlot',
) -> Path:
    container = root / name
    container.mkdir(parents=True, exist_ok=True)
    s7p = container / f'{name}.s7p'
    s7p.write_bytes(b'STEP7_SYNTHETIC_B3\x00' + name.encode('utf-8'))
    dbf_dir = container / 'ombstx' / 'offline' / '00000001'
    dbf_dir.mkdir(parents=True, exist_ok=True)
    (dbf_dir / 'SUBBLK.DBF').write_bytes(binary_payload)
    # Synthetic text payload inside the container for deterministic files.json text diff & adapter reading.
    blocks_spec = {'OB1': ob1_text, 'FC1': fc1_text}
    if fc2_text is not None:
        blocks_spec['FC2'] = fc2_text
    (container / 'synthetic_blocks.json').write_text(
        json.dumps(blocks_spec, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    if extra_text is not None:
        (container / 'notes.csv').write_text(extra_text, encoding='utf-8')
    elif (container / 'notes.csv').exists():
        (container / 'notes.csv').unlink()
    if empty_subdir:
        (container / empty_subdir).mkdir(exist_ok=True)
    return s7p


def _set_backup_created_offset(workspace: Path, backup_id: str, minutes_offset: int) -> None:
    """Ensure deterministic strictly increasing timestamps for multi-version chronology tests."""
    from contextlib import closing
    db_path = workspace / backup_vault.LOCAL_DB_REL
    ts = (datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes_offset)).isoformat()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute('UPDATE backups SET created_utc = ? WHERE backup_id = ?', (ts, backup_id))


class _SyntheticBackupClassicAdapter:
    """In-process test adapter verifying coordinator runner reads ONLY the staged extracted archive."""

    kind = 'NATIVE'

    def __init__(self, workspace: Path, *, mode: str = 'complete', omit_blocks: tuple[str, ...] = ()):
        self.workspace = Path(workspace)
        self.mode = mode  # 'complete' | 'partial' | 'fail'
        self.omit_blocks = set(omit_blocks)
        self.cleanup_confirmed = True
        self.seen_source_paths: list[Path] = []

    def preflight(self, request):
        src = Path(request['source']['path'])
        self.seen_source_paths.append(src)
        if not src.is_file():
            return {'eligible': False, 'reasons': ['SOURCE_MISSING']}
        return {'eligible': True, 'reasons': [], 'source_mode': 'ORIGINAL'}

    def execute(self, request, emit, stop_requested):
        if self.mode == 'fail':
            raise RuntimeError('SYNTHETIC_RAW_ADAPTER_FAILURE')
        src = Path(request['source']['path'])
        spec = json.loads((src.parent / 'synthetic_blocks.json').read_text(encoding='utf-8'))
        dest = Path(request['delivery']['destination'])
        run_id = uuid.uuid4().hex[:12]
        output = dest / 'assets' / 'synthetic' / f'native_{run_id}'
        blocks_dir = output / 'source' / 'controllers' / 'CPU' / 'programs' / 'Program' / 'blocks'
        blocks_dir.mkdir(parents=True, exist_ok=True)

        status_rows = []
        raw_files = []
        exported = 0
        for bname, content in sorted(spec.items()):
            if bname in self.omit_blocks:
                continue
            bpath = blocks_dir / f'{bname}.awl'
            bpath.write_text(content, encoding='utf-8')
            raw_files.append({'path': str(bpath), 'sha256': digest(bpath), 'bytes': bpath.stat().st_size})
            status_rows.append({
                'ControllerId': 'CPU',
                'ProgramInstanceId': 'Program',
                'Program': 'PLC Program',
                'Block': bname,
                'Status': 'OK_NATIVE_READER',
                'Bytes': bpath.stat().st_size,
                'File': str(bpath),
            })
            exported += 1

        started_utc = datetime.now(timezone.utc).isoformat()
        marker = output / 'STEP7_EXPORT_COMPLETE.json'
        atomic_json(marker, {
            'RunId': run_id,
            'RunStartedUtc': started_utc,
            'ProjectPath': str(src),
            'ExpectedUserBlocks': len(spec),
            'BlocksOk': exported,
            'BlocksProtected': 0,
            'BlocksFailed': len(spec) - exported,
        })
        raw_files.append({'path': str(marker), 'sha256': digest(marker), 'bytes': marker.stat().st_size})

        status_csv = output / 'BLOCK_EXPORT_STATUS.csv'
        with status_csv.open('w', encoding='utf-16', newline='') as fh:
            writer = csv.DictWriter(fh, fieldnames=['ControllerId', 'ProgramInstanceId', 'Program', 'Block', 'Status', 'Bytes', 'File'])
            writer.writeheader()
            writer.writerows(status_rows)
        raw_files.append({'path': str(status_csv), 'sha256': digest(status_csv), 'bytes': status_csv.stat().st_size})

        is_partial = (self.mode == 'partial' or exported < len(spec))
        return {
            'schema': 'factory-classic-legacy-result-v1',
            'direct_output': True,
            'source_unchanged': True,
            'cleanup_proven': True,
            'source_mode': 'ORIGINAL',
            'source_path': str(src),
            'output_path': str(output),
            'run_id': run_id,
            'run_started_utc': started_utc,
            'exported': exported,
            'processed': exported,
            'remaining': (len(spec) - exported) if is_partial else 0,
            'protected': 0,
            'outcome': 'PARTIAL' if is_partial else 'SUCCEEDED',
            'whole_project_complete': not is_partial,
            'coverage_incomplete': is_partial,
            'files': raw_files,
            'raw_files': raw_files,
        }

    def audit(self, result, request):
        return {'kind': 'NATIVE', 'verified': True, 'native_verified': True}


class BackupVaultB3CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fe-b3-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.sources = self.root / 'sources'
        self.sources.mkdir()
        self.vault = self.root / 'vault_b3'
        self.delivery = self.root / 'library_out'
        self.delivery.mkdir()
        self.stage_base = self.root / 'b3_stage'
        self.extract_root = self.root / 'extracted'

    def test_backup_mode_policy_copy_raw_reads_only_published_archive_and_cleans_stage(self):
        # 1) Policy defaults to copy_only; copy_raw persists cleanly; invalid mode rejected.
        pol0 = load_settings(self.workspace).plc_backup_policy
        self.assertEqual(pol0['backup_mode'], 'copy_only')
        pol1 = set_plc_backup_policy(self.workspace, {'backup_mode': 'copy_raw'}).plc_backup_policy
        self.assertEqual(pol1['backup_mode'], 'copy_raw')
        with self.assertRaises(ValueError):
            set_plc_backup_policy(self.workspace, {'backup_mode': 'invalid_mode'})

        # 2) Create backup in copy_only, then DELETE the original working project directory!
        #    Queueing RAW export MUST succeed strictly from the published archive!
        s7p = _make_classic_project(self.sources, 'Line_Isolated')
        snap = backup_vault.create_backup_with_mode(
            self.workspace, self.vault, s7p, display_name='Линия изоляции', mode='copy_only'
        )
        self.assertEqual(snap['status'], 'CREATED')
        self.assertEqual(snap['raw_status'], 'NONE')

        # Completely delete original project folder before queueing RAW from backup.
        shutil.rmtree(s7p.parent)
        self.assertFalse(s7p.exists())

        qres = backup_vault.queue_backup_raw_export(
            self.workspace,
            snap['backup_id'],
            self.delivery,
            stage_base=self.stage_base,
        )
        self.assertTrue(qres['ok'])
        stage_dir = Path(qres['stage_dir'])
        self.assertTrue(stage_dir.is_dir())
        self.assertTrue(Path(qres['source_descriptor']).is_relative_to(stage_dir))

        # Retention MUST protect a backup whose RAW export is queued.
        prev = backup_vault.preview_retention(self.workspace, self.vault, keep_days=0, min_keep_per_project=1)
        reasons = {r['backup_id']: set(r['protection_reasons']) for r in prev['protected']}
        self.assertIn('RAW_EXPORT_QUEUED', reasons[snap['backup_id']])

        # Execute the queued job via managed_queue -> runner automatically syncs RAW status & cleans stage_dir!
        adapter = _SyntheticBackupClassicAdapter(self.workspace, mode='complete')
        managed_queue.start(self.workspace)
        changed = managed_queue.run_step(self.workspace, adapter)
        self.assertTrue(changed)
        self.assertEqual(len(adapter.seen_source_paths), 1)
        self.assertTrue(adapter.seen_source_paths[0].is_relative_to(stage_dir))

        # Temporary extracted folder is automatically cleaned after terminal state!
        self.assertFalse(stage_dir.exists())

        updated = backup_vault.get_backup(self.workspace, snap['backup_id'])
        self.assertEqual(updated['integrity'], 'VERIFIED')
        self.assertEqual(updated['raw_status'], 'READY')
        self.assertEqual(updated['raw_completeness'], 'COMPLETE')
        self.assertEqual(updated['raw_job_id'], qres['job_id'])
        self.assertTrue(updated['raw_receipt_sha256'])

        # Delete local vault.sqlite and rebuild via reconcile_vault -> B3 RAW provenance survives!
        (self.workspace / backup_vault.LOCAL_DB_REL).unlink()
        rec = backup_vault.reconcile_vault(self.workspace, self.vault)
        self.assertEqual(rec['imported'], 1)
        rebuilt = backup_vault.get_backup(self.workspace, snap['backup_id'])
        self.assertEqual(rebuilt['raw_status'], 'READY')
        self.assertEqual(rebuilt['raw_completeness'], 'COMPLETE')
        self.assertEqual(rebuilt['raw_receipt_sha256'], updated['raw_receipt_sha256'])
        self.assertEqual(rebuilt['raw_job_id'], qres['job_id'])

    def test_copy_raw_mode_on_zap_keeps_verified_backup_and_marks_raw_failed(self):
        zap = self.sources / 'ArchivedPortal.zap17'
        zap.write_bytes(b'PK\x03\x04SYNTHETIC_ZAP17_BYTES')

        res = backup_vault.create_backup_with_mode(
            self.workspace,
            self.vault,
            zap,
            display_name='Архив TIA',
            mode='copy_raw',
            destination=self.delivery,
            stage_base=self.stage_base,
        )
        self.assertEqual(res['status'], 'CREATED')
        self.assertEqual(res['integrity'], 'VERIFIED')
        self.assertEqual(res['raw_status'], 'FAILED')
        self.assertIn('BACKUP_RAW_UNSUPPORTED_ZAP', res.get('raw_queue_error', ''))

        # Archive remains VERIFIED and extractable despite RAW failure!
        rec = backup_vault.get_backup(self.workspace, res['backup_id'])
        self.assertEqual(rec['integrity'], 'VERIFIED')
        self.assertEqual(rec['raw_status'], 'FAILED')
        ext = backup_vault.extract_backup(Path(rec['snapshot_dir']), self.extract_root / 'zap_ok')
        self.assertTrue(ext['ok'])

    def test_workspace_redirected_temp_never_causes_stage_base_overlap(self):
        """Regression: desktop/app.py redirects TEMP/TMP/tempfile.tempdir into workspace/t.

        ``queue_backup_raw_export`` with default ``stage_base=None`` MUST pick an
        isolated non-overlapping staging directory automatically instead of raising
        ``BACKUP_PATH_OVERLAP: stage_base``.
        """
        from coordinator.runtime import configure_workspace_temp

        orig_temp = os.environ.get('TEMP')
        orig_tmp = os.environ.get('TMP')
        orig_tempdir = tempfile.tempdir
        try:
            ws_tmp = configure_workspace_temp(self.workspace)
            tempfile.tempdir = str(ws_tmp)
            self.assertTrue(Path(tempfile.gettempdir()).resolve().is_relative_to(self.workspace))

            s7p = _make_classic_project(self.sources, 'Line_WsTemp')
            events: list[dict] = []
            res = backup_vault.create_backup_with_mode(
                self.workspace,
                self.vault,
                s7p,
                display_name='Линия с TEMP внутри workspace',
                mode='copy_raw',
                destination=self.delivery,
                on_progress=lambda **ev: events.append(ev),
            )
            self.assertEqual(res['status'], 'CREATED')
            self.assertEqual(res['raw_status'], 'QUEUED', f"Unexpected RAW error: {res.get('raw_queue_error')}")
            self.assertTrue(res.get('raw_job_id'))
            stage_dir = Path(res['raw_stage_dir'])
            self.assertTrue(stage_dir.is_dir())
            self.assertFalse(stage_dir.resolve().is_relative_to(self.workspace))
            self.assertTrue(any(e.get('stage') == 'archive' for e in events))
            self.assertTrue(any(e.get('stage') == 'verify_zip' for e in events))
            self.assertTrue(any(e.get('stage') == 'queue_raw' for e in events))

            managed_queue.start(self.workspace)
            managed_queue.run_step(self.workspace, _SyntheticBackupClassicAdapter(self.workspace, mode='complete'))
            self.assertFalse(stage_dir.exists())
            self.assertEqual(backup_vault.get_backup(self.workspace, res['backup_id'])['raw_status'], 'READY')
        finally:
            if orig_temp is None:
                os.environ.pop('TEMP', None)
            else:
                os.environ['TEMP'] = orig_temp
            if orig_tmp is None:
                os.environ.pop('TMP', None)
            else:
                os.environ['TMP'] = orig_tmp
            tempfile.tempdir = orig_tempdir

    def test_file_level_diff_files_json_text_binary_empty_dirs_and_partial_safety(self):
        s7p = _make_classic_project(
            self.sources,
            'Line_FileDiff',
            extra_text='Symbol,Address\nStartBtn,I 0.0\nStopBtn,I 0.1\n',
            binary_payload=b'\x00\x01\x02DBF_OLD\x00',
            empty_subdir='OldEmpty',
        )
        b1 = backup_vault.create_backup(self.workspace, self.vault, s7p, display_name='Линия файлов')

        # Modify text, modify binary, remove empty dir, add new file & new empty dir, remove notes.csv -> wait keep notes.csv modified & add extra.txt
        (s7p.parent / 'OldEmpty').rmdir()
        (s7p.parent / 'NewEmpty').mkdir()
        (s7p.parent / 'added_cfg.txt').write_text('Mode=AUTO\nSpeed=1500\n', encoding='utf-8')
        _make_classic_project(
            self.sources,
            'Line_FileDiff',
            ob1_text='ORGANIZATION_BLOCK OB 1\nBEGIN\n  CALL FC 1;\n  CALL FC 2;\nEND_ORGANIZATION_BLOCK\n',
            extra_text='Symbol,Address\nStartBtn,I 0.0\nResetBtn,I 0.2\n',
            binary_payload=b'\x00\x01\x02DBF_NEW_LONGER\x00',
            empty_subdir=None,
        )
        b2 = backup_vault.create_backup(self.workspace, self.vault, s7p, display_name='Линия файлов')

        fdiff = backup_vault.compare_backup_files(b1['snapshot_dir'], b2['snapshot_dir'])
        self.assertTrue(fdiff['same_project_origin'])
        self.assertFalse(fdiff['identical_tree'])
        by_path = {r['relative_path']: r for r in fdiff['rows']}
        self.assertEqual(by_path['notes.csv']['state'], 'CHANGED')
        self.assertEqual(by_path['ombstx/offline/00000001/SUBBLK.DBF']['state'], 'CHANGED')
        self.assertEqual(by_path['added_cfg.txt']['state'], 'ADDED')
        self.assertEqual(by_path['Line_FileDiff.s7p']['state'], 'SAME')
        self.assertEqual(by_path['OldEmpty/']['state'], 'REMOVED')
        self.assertEqual(by_path['NewEmpty/']['state'], 'ADDED')

        # Verified text diff from payload.zip highlights exact +/- lines.
        tdiff = backup_compare.backup_file_member_diff(
            b1['snapshot_dir'], b2['snapshot_dir'], 'notes.csv', state='CHANGED'
        )
        self.assertFalse(tdiff['binary'])
        self.assertIn('-StopBtn,I 0.1', tdiff['text'])
        self.assertIn('+ResetBtn,I 0.2', tdiff['text'])

        # Binary file returns honest byte/SHA-256 summary, never garbage text.
        bdiff = backup_compare.backup_file_member_diff(
            b1['snapshot_dir'], b2['snapshot_dir'], 'ombstx/offline/00000001/SUBBLK.DBF', state='CHANGED'
        )
        self.assertTrue(bdiff['binary'])
        self.assertIn('SHA-256', bdiff['text'])

        # Tampered files.json fails closed.
        tampered_dir = self.root / 'tampered_snap'
        shutil.copytree(b2['snapshot_dir'], tampered_dir)
        (tampered_dir / backup_vault.FILES_MANIFEST_NAME).write_text('{"corrupt":true}', encoding='utf-8')
        with self.assertRaises(ValueError):
            backup_vault.compare_backup_files(b1['snapshot_dir'], tampered_dir)

    def test_b06_raw_failure_partial_new_version_copy_only_between_raws_and_tia_compact(self):
        """Acceptance matrix B06:
        - B1: verified backup + COMPLETE RAW (OB1, FC1, FC2)
        - B2: copy_only verified backup between two RAWs (raw_status == NONE)
        - B3: verified backup where RAW export FAILS -> archive stays VERIFIED & extractable
        - B4: verified backup + PARTIAL RAW (OB1 changed, FC1 same, FC3 added, FC2 omitted -> MISSING_UNKNOWN!)
        """
        s7p = _make_classic_project(
            self.sources,
            'Line_B06',
            ob1_text='ORGANIZATION_BLOCK OB 1\nBEGIN\n  CALL FC 1;\nEND_ORGANIZATION_BLOCK\n',
            fc1_text='FUNCTION FC 1 : VOID\nBEGIN\n  A I 0.0;\n  = Q 0.0;\nEND_FUNCTION\n',
            fc2_text='FUNCTION FC 2 : VOID\nBEGIN\n  A I 0.1;\n  = Q 0.1;\nEND_FUNCTION\n',
        )
        # B1: copy_raw -> COMPLETE RAW
        b1 = backup_vault.create_backup_with_mode(
            self.workspace, self.vault, s7p, display_name='Линия B06',
            mode='copy_raw', destination=self.delivery, stage_base=self.stage_base,
        )
        _set_backup_created_offset(self.workspace, b1['backup_id'], 10)
        managed_queue.start(self.workspace)
        managed_queue.run_step(self.workspace, _SyntheticBackupClassicAdapter(self.workspace, mode='complete'))
        self.assertEqual(backup_vault.get_backup(self.workspace, b1['backup_id'])['raw_status'], 'READY')
        self.assertEqual(backup_vault.get_backup(self.workspace, b1['backup_id'])['raw_completeness'], 'COMPLETE')

        # B2: copy_only backup (intermediate copy with NO RAW)
        _make_classic_project(
            self.sources,
            'Line_B06',
            ob1_text='ORGANIZATION_BLOCK OB 1\nBEGIN\n  // Intermediate edit in B2\n  CALL FC 1;\nEND_ORGANIZATION_BLOCK\n',
        )
        b2 = backup_vault.create_backup_with_mode(
            self.workspace, self.vault, s7p, display_name='Линия B06', mode='copy_only',
        )
        _set_backup_created_offset(self.workspace, b2['backup_id'], 20)
        self.assertEqual(backup_vault.get_backup(self.workspace, b2['backup_id'])['raw_status'], 'NONE')

        # B3: copy_raw where adapter FAILS -> archive MUST remain VERIFIED and extractable!
        _make_classic_project(
            self.sources,
            'Line_B06',
            ob1_text='ORGANIZATION_BLOCK OB 1\nBEGIN\n  // Edit in B3 whose RAW fails\n  CALL FC 1;\nEND_ORGANIZATION_BLOCK\n',
        )
        b3 = backup_vault.create_backup_with_mode(
            self.workspace, self.vault, s7p, display_name='Линия B06',
            mode='copy_raw', destination=self.delivery, stage_base=self.stage_base,
        )
        _set_backup_created_offset(self.workspace, b3['backup_id'], 30)
        managed_queue.start(self.workspace)
        managed_queue.run_step(self.workspace, _SyntheticBackupClassicAdapter(self.workspace, mode='fail'))
        b3_rec = backup_vault.get_backup(self.workspace, b3['backup_id'])
        self.assertEqual(b3_rec['integrity'], 'VERIFIED')
        self.assertEqual(b3_rec['raw_status'], 'FAILED')
        self.assertIn('SYNTHETIC_RAW_ADAPTER_FAILURE', b3_rec['raw_error'])
        ext_b3 = backup_vault.extract_backup(Path(b3_rec['snapshot_dir']), self.extract_root / 'b3_still_extractable')
        self.assertTrue(ext_b3['ok'])

        # B4: copy_raw -> PARTIAL RAW (OB1 changed, FC1 same, FC3 added, FC2 omitted by partial export)
        _make_classic_project(
            self.sources,
            'Line_B06',
            ob1_text='ORGANIZATION_BLOCK OB 1\nBEGIN\n  CALL FC 1;\n  CALL FC 3;\nEND_ORGANIZATION_BLOCK\n',
            fc1_text='FUNCTION FC 1 : VOID\nBEGIN\n  A I 0.0;\n  = Q 0.0;\nEND_FUNCTION\n',
            fc2_text='FUNCTION FC 2 : VOID\nBEGIN\n  A I 0.1;\n  = Q 0.1;\nEND_FUNCTION\n',
        )
        spec_path = s7p.parent / 'synthetic_blocks.json'
        spec_doc = json.loads(spec_path.read_text(encoding='utf-8'))
        spec_doc['FC3'] = 'FUNCTION FC 3 : VOID\nBEGIN\n  A I 0.5;\n  = Q 0.5;\nEND_FUNCTION\n'
        spec_path.write_text(json.dumps(spec_doc, ensure_ascii=False, indent=2), encoding='utf-8')

        b4 = backup_vault.create_backup_with_mode(
            self.workspace, self.vault, s7p, display_name='Линия B06',
            mode='copy_raw', destination=self.delivery, stage_base=self.stage_base,
        )
        _set_backup_created_offset(self.workspace, b4['backup_id'], 40)
        managed_queue.start(self.workspace)
        managed_queue.run_step(
            self.workspace,
            _SyntheticBackupClassicAdapter(self.workspace, mode='partial', omit_blocks=('FC2',)),
        )
        b4_rec = backup_vault.get_backup(self.workspace, b4['backup_id'])
        self.assertEqual(b4_rec['raw_status'], 'READY')
        self.assertEqual(b4_rec['raw_completeness'], 'PARTIAL')

        # --- Verification 1: Compare B1 vs B4 (with copy_only B2 & failed B3 in between) ---
        cmp_1_4 = backup_compare.compare_backup_snapshots(self.workspace, b1['backup_id'], b4['backup_id'])
        self.assertTrue(cmp_1_4['pair']['same_project_origin'])
        self.assertEqual(cmp_1_4['engineering']['mode'], 'EXACT_PAIR')
        self.assertFalse(cmp_1_4['engineering']['base_shifted'])
        self.assertTrue(cmp_1_4['engineering']['available'])
        self.assertFalse(cmp_1_4['engineering']['after_complete'])
        skipped_ids = [item['backup_id'] for item in cmp_1_4['engineering']['skipped_without_raw']]
        self.assertEqual(skipped_ids, [b2['backup_id'], b3['backup_id']])

        states = {r['name']: r['state'] for r in cmp_1_4['engineering']['rows']}
        self.assertEqual(states['OB1'], 'CHANGED')
        self.assertEqual(states['FC1'], 'SAME')
        self.assertEqual(states['FC3'], 'ADDED')
        # B06: Partial new version MUST mark omitted FC2 as MISSING_UNKNOWN, NEVER ABSENT!
        self.assertEqual(states['FC2'], 'MISSING_UNKNOWN')

        # --- Verification 2: Compare B2 (copy_only) vs B4 (PARTIAL RAW) -> explicit shifted base B1 -> B4 ---
        cmp_2_4 = backup_compare.compare_backup_snapshots(self.workspace, b2['backup_id'], b4['backup_id'])
        self.assertEqual(cmp_2_4['file_diff']['before']['backup_id'], b2['backup_id'])
        self.assertEqual(cmp_2_4['file_diff']['after']['backup_id'], b4['backup_id'])
        self.assertEqual(cmp_2_4['engineering']['mode'], 'SHIFTED_BEFORE_BASE')
        self.assertTrue(cmp_2_4['engineering']['base_shifted'])
        self.assertEqual(cmp_2_4['engineering']['before_backup']['backup_id'], b1['backup_id'])
        self.assertEqual(cmp_2_4['engineering']['after_backup']['backup_id'], b4['backup_id'])
        self.assertEqual(
            [item['backup_id'] for item in cmp_2_4['engineering']['skipped_without_raw']],
            [b2['backup_id'], b3['backup_id']],
        )
        states_2_4 = {r['name']: r['state'] for r in cmp_2_4['engineering']['rows']}
        self.assertEqual(states_2_4['FC2'], 'MISSING_UNKNOWN')

        # --- Verification 3: Compare B1 vs B3 (FAILED RAW) -> file diff works, RAW explicitly reports failure ---
        cmp_1_3 = backup_compare.compare_backup_snapshots(self.workspace, b1['backup_id'], b3['backup_id'])
        self.assertFalse(cmp_1_3['engineering']['available'])
        self.assertEqual(cmp_1_3['engineering']['unavailable_reason'], 'AFTER_RAW_FAILED')
        self.assertGreater(cmp_1_3['file_diff']['summary']['changed'], 0)

        # --- Verification 4: TIA Portal FULL vs COMPACT profile preserves EXCLUDED_BY_PROFILE ---
        from factory_desktop.services.pack_compare import compare_members
        tia_full = [
            {'name': 'PlcTags', 'path': 'PlcTags.xml', 'sha256': '1' * 64,
             'metadata': {'tia_native_type': 'Siemens.Engineering.SW.Tags.PlcTagTable', 'tia_native_path': 'PLC/Tags'}},
            {'name': 'Tag1', 'path': 'Tag1.xml', 'sha256': '2' * 64,
             'metadata': {'tia_native_type': 'Siemens.Engineering.SW.Tags.PlcTag', 'tia_native_path': 'PLC/Tags/Tags[Tag1]'}},
            {'name': 'Cycle_1s', 'path': 'Cycle_1s.xml', 'sha256': '3' * 64,
             'metadata': {'tia_native_type': 'Siemens.Engineering.Hmi.Cycle.Cycle', 'tia_native_path': 'HMI/Cycle_1s'}},
        ]
        tia_compact = [tia_full[0]]
        tia_rows = compare_members(
            tia_full, tia_compact, after_complete=True, before_profile='FULL', after_profile='COMPACT'
        )
        tia_states = {r['name']: r['state'] for r in tia_rows}
        self.assertEqual(tia_states['PlcTags'], 'SAME')
        self.assertEqual(tia_states['Tag1'], 'EXCLUDED_BY_PROFILE')
        self.assertEqual(tia_states['Cycle_1s'], 'EXCLUDED_BY_PROFILE')


class BackupVaultB3GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def _drain(self, widget, *, timeout_steps: int = 400):
        for _ in range(timeout_steps):
            self.app.processEvents()
            tasks = getattr(widget, 'tasks', None)
            busy = getattr(widget, '_busy', False)
            if not busy and (tasks is None or not tasks.active):
                break
            time.sleep(0.01)

    def test_b3_gui_policy_mode_export_raw_and_comparison_dialog_highlights(self):
        from factory_desktop.ui.backup_history import (
            BackupComparisonDialog,
            BackupPolicyDialog,
            ProjectBackupHistoryDialog,
        )
        from factory_desktop.ui import motion

        self.addCleanup(motion.set_motion_enabled, motion._user_motion_enabled)
        with tempfile.TemporaryDirectory(prefix='fe-b3-gui-') as tmp:
            root = Path(tmp).resolve()
            ws = root / 'workspace'
            ws.mkdir()
            vault = root / 'vault'
            delivery = root / 'delivery'
            delivery.mkdir()
            stage_base = root / 'stage'
            src_root = root / 'sources'
            src_root.mkdir()
            set_plc_backup_vault(ws, vault)

            # Build B1 (COMPLETE RAW), B2 (copy_only), B3 (PARTIAL RAW missing FC2, OB1 changed)
            s7p = _make_classic_project(
                src_root, 'Line_GUI',
                extra_text='Sym,Addr\nStart,I0.0\nOldTag,I0.9\n',
            )
            b1 = backup_vault.create_backup_with_mode(
                ws, vault, s7p, display_name='Линия GUI',
                mode='copy_raw', destination=delivery, stage_base=stage_base,
            )
            _set_backup_created_offset(ws, b1['backup_id'], 10)
            managed_queue.start(ws)
            managed_queue.run_step(ws, _SyntheticBackupClassicAdapter(ws, mode='complete'))

            _make_classic_project(src_root, 'Line_GUI', extra_text='Sym,Addr\nStart,I0.0\nMidTag,I0.5\n')
            b2 = backup_vault.create_backup_with_mode(
                ws, vault, s7p, display_name='Линия GUI', mode='copy_only',
            )
            _set_backup_created_offset(ws, b2['backup_id'], 20)

            _make_classic_project(
                src_root, 'Line_GUI',
                ob1_text='ORGANIZATION_BLOCK OB 1\nBEGIN\n  CALL FC 1;\n  // Modified in B3\nEND_ORGANIZATION_BLOCK\n',
                extra_text='Sym,Addr\nStart,I0.0\nNewTag,I0.2\n',
            )
            b3 = backup_vault.create_backup_with_mode(
                ws, vault, s7p, display_name='Линия GUI',
                mode='copy_raw', destination=delivery, stage_base=stage_base,
            )
            _set_backup_created_offset(ws, b3['backup_id'], 30)
            managed_queue.start(ws)
            managed_queue.run_step(
                ws, _SyntheticBackupClassicAdapter(ws, mode='partial', omit_blocks=('FC2',))
            )

            # 1) Policy dialog exposes backup_mode combo (copy_only default -> copy_raw saved).
            pol_dlg = BackupPolicyDialog(ws)
            self.addCleanup(pol_dlg.close)
            self.assertEqual(pol_dlg.backup_mode_combo.currentData(), 'copy_only')
            idx = pol_dlg.backup_mode_combo.findData('copy_raw')
            self.assertGreaterEqual(idx, 0)
            pol_dlg.backup_mode_combo.setCurrentIndex(idx)
            pol_dlg._save()
            self.assertEqual(load_settings(ws).plc_backup_policy['backup_mode'], 'copy_raw')

            # 2) History dialog shows RAW completeness labels and enables Export RAW & Compare buttons.
            hist_dlg = ProjectBackupHistoryDialog(ws, destination=delivery)
            self.addCleanup(hist_dlg.close)
            hist_dlg.resize(980, 620)
            hist_dlg.show()
            self._drain(hist_dlg)
            self.assertEqual(hist_dlg.table.rowCount(), 3)
            self.assertTrue(hist_dlg.compare_button.isEnabled())
            raw_col_texts = [hist_dlg.table.item(r, 4).text() for r in range(3)]
            self.assertTrue(any('частичная' in t for t in raw_col_texts))
            self.assertTrue(any('полная' in t for t in raw_col_texts))
            self.assertTrue(any('Нет RAW' in t for t in raw_col_texts))

            # 3) Comparison dialog comparing B2 (copy_only) -> B3 (PARTIAL RAW):
            #    Verifies shifted engineering baseline warning, files.json +/- highlights, and RAW MISSING_UNKNOWN!
            cmp_dlg = BackupComparisonDialog(
                ws,
                b2['backup_id'],
                b3['backup_id'],
                library_root=delivery,
                destination=delivery,
            )
            self.addCleanup(cmp_dlg.close)
            cmp_dlg.resize(980, 640)
            cmp_dlg.show()
            self._drain(cmp_dlg)

            # Provenance explicitly discloses shifted base & skipped copy_only backup.
            prov_text = cmp_dlg.provenance_label.text()
            self.assertIn('files.json', prov_text)
            self.assertIn('Пропущено копий без RAW: 1', prov_text)

            # Tab 0: files.json click changed text file -> highlighted +/- selections!
            notes_item = None
            for i in range(cmp_dlg.file_tree.topLevelItemCount()):
                it = cmp_dlg.file_tree.topLevelItem(i)
                if it.text(0) == 'notes.csv':
                    notes_item = it
                    break
            self.assertIsNotNone(notes_item)
            cmp_dlg._select_file_item(notes_item)
            self._drain(cmp_dlg)
            self.assertIn('-MidTag,I0.5', cmp_dlg.file_diff.toPlainText())
            self.assertIn('+NewTag,I0.2', cmp_dlg.file_diff.toPlainText())
            self.assertGreaterEqual(len(cmp_dlg.file_diff.extraSelections()), 2)

            # Tab 1: RAW engineering diff uses the unified RawComparisonPanel (shared with VersionComparison)
            from factory_desktop.ui.compare_widgets import RawComparisonPanel
            self.assertIsInstance(cmp_dlg.eng_panel, RawComparisonPanel)
            self.assertFalse(hasattr(cmp_dlg, 'open_full_raw_button'))
            self.assertIn('PARTIAL', cmp_dlg.eng_banner_label.text())
            ob1_item = None
            fc2_item = None
            for i in range(cmp_dlg.eng_tree.topLevelItemCount()):
                it = cmp_dlg.eng_tree.topLevelItem(i)
                if it.text(0) == 'OB1':
                    ob1_item = it
                elif it.text(0) == 'FC2':
                    fc2_item = it
            self.assertIsNotNone(ob1_item)
            self.assertIsNotNone(fc2_item)
            self.assertEqual(fc2_item.data(0, Qt.ItemDataRole.UserRole)['state'], 'MISSING_UNKNOWN')
            self.assertIn('удаление не доказано', fc2_item.text(1))

            cmp_dlg._select_eng_item(ob1_item)
            self._drain(cmp_dlg)
            self.assertIn('+  // Modified in B3', cmp_dlg.eng_diff.toPlainText())
            self.assertGreaterEqual(len(cmp_dlg.eng_diff.extraSelections()), 1)

            # Redesigned Side-by-Side (Было / Стало), hunk navigation, expand toggle, and history search/filter chips.
            cmp_dlg.eng_viewer.set_view_mode(1)
            self.app.processEvents()
            self.assertEqual(cmp_dlg.eng_viewer.stack.currentIndex(), 1)
            self.assertIn('// Modified in B3', cmp_dlg.eng_viewer.new_edit.toPlainText())
            cmp_dlg.eng_viewer.jump_hunk(1)
            cmp_dlg.eng_viewer.expand_btn.click()
            self.app.processEvents()
            self.assertTrue(cmp_dlg.eng_tree.isHidden())
            cmp_dlg.eng_viewer.expand_btn.click()
            self.app.processEvents()
            self.assertFalse(cmp_dlg.eng_tree.isHidden())

            hist_dlg._set_filter_mode('with_raw')
            self.app.processEvents()
            visible_raw = sum(not hist_dlg.table.isRowHidden(r) for r in range(hist_dlg.table.rowCount()))
            self.assertEqual(visible_raw, 2)
            hist_dlg._set_filter_mode('all')

            # Keyboard navigation (currentItemChanged) selects another item cleanly.
            cmp_dlg.eng_tree.setCurrentItem(fc2_item)
            self._drain(cmp_dlg)
            self.assertIn('FC2', cmp_dlg.eng_state_label.text() or fc2_item.text(0))

            # Explicit Swap (↔) genuinely reverses the pair without bouncing back!
            old_b = cmp_dlg.before_combo.currentData()
            old_a = cmp_dlg.after_combo.currentData()
            cmp_dlg.swap_pair_button.click()
            self._drain(cmp_dlg)
            self.assertEqual(cmp_dlg.before_combo.currentData(), old_a)
            self.assertEqual(cmp_dlg.after_combo.currentData(), old_b)

            # Theme refresh works cleanly in both dark and light modes.
            cmp_dlg.theme = 'light'
            cmp_dlg._refresh_theme_visuals()
            cmp_dlg.theme = 'dark'
            cmp_dlg._refresh_theme_visuals()

    def test_mainwindow_live_backup_progress_banner_and_copy_raw_queue_button(self):
        from factory_desktop.ui.projects import project_rows
        from factory_desktop.ui.window import MainWindow
        from factory_desktop.ui import motion

        self.addCleanup(motion.set_motion_enabled, motion._user_motion_enabled)
        with tempfile.TemporaryDirectory(prefix='fe-b3-mw-') as tmp:
            root = Path(tmp).resolve()
            ws = root / 'workspace'
            ws.mkdir()
            vault = root / 'vault'
            delivery = root / 'delivery'
            delivery.mkdir()
            src_root = root / 'sources'
            src_root.mkdir()
            p1 = _make_classic_project(src_root, 'Line_MW1')
            p2 = _make_classic_project(src_root, 'Line_MW2')
            set_plc_backup_vault(ws, vault)
            set_plc_backup_policy(ws, {'backup_mode': 'copy_raw'})

            w = MainWindow(ws, auto_load=False)
            self.addCleanup(w.close)
            w.set_animations(False)
            w.browser_config['destination'] = str(delivery)
            w.resize(980, 680)
            w.show_page(1)
            w.project_model.replace(project_rows([
                {'id': 'p1', 'name': 'Line_MW1', 'path': str(p1), 'format': 'STEP7_CLASSIC', 'version': 'V5.5', 'ready': True, 'readiness': 'Готов'},
                {'id': 'p2', 'name': 'Line_MW2', 'path': str(p2), 'format': 'STEP7_CLASSIC', 'version': 'V5.5', 'ready': True, 'readiness': 'Готов'},
            ], []))
            w.show()
            self.app.processEvents()

            # Check 2 projects -> header button updates count and active highlight property.
            for row in w.project_model.rows:
                w.project_model.checked.add(row['_key'])
            w.update_project_diagnostics()
            self.app.processEvents()
            self.assertEqual(w.create_backup_button.text(), 'Создать копии (2)')
            self.assertTrue(bool(w.create_backup_button.property('active')))

            # Trigger batch copy_raw backup -> banner shows finished result + Open Queue + History!
            w.create_backup_button.click()
            for _ in range(600):
                self.app.processEvents()
                if not w._backup_running and not w.tasks.active:
                    break
                time.sleep(0.01)
            self.assertFalse(w._backup_running)
            self.assertTrue(w.backup_progress_banner.isVisible())
            self.assertTrue(w.backup_open_queue_button.isVisible())
            self.assertTrue(w.backup_open_history_button.isVisible())
            self.assertIn('RAW в очереди: 2', w.backup_progress_text.text())
            self.assertEqual(len(managed_queue.snapshot(ws)['rows']), 2)


if __name__ == '__main__':
    unittest.main()
