"""Comprehensive Stage L0 offline PLC diagnostics tests (Acceptance Matrix L01, L02, binding, chart & GUI)."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup  # noqa: F401
from PySide6.QtWidgets import QApplication

from coordinator import live_snapshots, szl_decoder


class StageL0SzlDecoderTests(unittest.TestCase):
    """Acceptance Matrix L02: strict offline decoding of complete, truncated, and defective SZL xyA0 buffers."""

    def test_l02_full_buffer_known_and_unknown_events_plus_bcd_timestamps(self):
        rec_run = szl_decoder.encode_szl_record(
            0x4302,
            info1=0x0001,
            info2=0x00000010,
            info3=0x00000020,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 9, 15, 30, 250, 4),
        )
        rec_ob82_in = szl_decoder.encode_szl_record(
            0x3942,
            info1=0x0052,
            info2=0x00000100,
            info3=0x00000001,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 9, 16, 1, 5, 4),
        )
        rec_ob82_out = szl_decoder.encode_szl_record(
            0x3842,
            info1=0x0052,
            info2=0x00000100,
            info3=0x00000000,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 9, 17, 0, 999, 4),
        )
        rec_unknown = szl_decoder.encode_szl_record(
            0x9F77,
            info1=0x1234,
            info2=0xAABBCCDD,
            info3=0x00000000,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 9, 18, 0, 0, 4),
        )
        buf = szl_decoder.encode_szl_xya0_buffer(
            [rec_run, rec_ob82_in, rec_ob82_out, rec_unknown],
            szl_id=0x00A0,
            index=0x0000,
        )

        res = szl_decoder.decode_szl_xya0(buf)
        self.assertEqual(res['decoder_version'], szl_decoder.SZL_DECODER_VERSION)
        self.assertEqual(res['integrity'], 'COMPLETE')
        self.assertEqual(res['declared_count'], 4)
        self.assertEqual(res['decoded_count'], 4)
        self.assertEqual(res['unknown_event_count'], 1)
        self.assertEqual(res['corrupted_timestamp_count'], 0)
        self.assertEqual(res['defects'], [])
        self.assertEqual([e['event_id'] for e in res['events']], [0x4302, 0x3942, 0x3842, 0x9F77])
        self.assertEqual(res['events'][0]['timestamp_iso'], '2026-12-30T09:15:30.250')
        self.assertEqual(res['events'][1]['direction'], 'INCOMING')
        self.assertEqual(res['events'][2]['direction'], 'OUTGOING')
        # Unknown Event ID is preserved honestly, never guessed.
        self.assertFalse(res['events'][3]['known_event'])
        self.assertIn('0x9F77', res['events'][3]['summary'])
        self.assertEqual(len(res['events'][3]['raw_hex']), 40)

    def test_l02_truncated_buffer_header_defects_trailing_bytes_and_corrupted_bcd(self):
        recs = [
            szl_decoder.encode_szl_record(0x4301),
            szl_decoder.encode_szl_record(0x4302),
            szl_decoder.encode_szl_record(0x2942),
            szl_decoder.encode_szl_record(0x4563),
            szl_decoder.encode_szl_record(0x4303),
        ]
        # 1) Truncated payload: declares 5 records (100 bytes), cut mid-record at 50 bytes (2 full + 10 tail)
        full = szl_decoder.encode_szl_xya0_buffer(recs, szl_id=0x01A0, declared_count=5)
        truncated = full[:8 + 50]
        t_res = szl_decoder.decode_szl_xya0(truncated)
        self.assertEqual(t_res['integrity'], 'TRUNCATED')
        self.assertEqual(t_res['declared_count'], 5)
        self.assertEqual(t_res['decoded_count'], 2)
        self.assertEqual([e['event_id'] for e in t_res['events']], [0x4301, 0x4302])
        self.assertEqual(len(t_res['truncated_tail_hex']), 20)
        codes = [d['code'] for d in t_res['defects']]
        self.assertIn('TRUNCATED_BUFFER', codes)

        # 2) Header defects: truncated header, wrong LENTHDR, wrong SZL_ID
        self.assertEqual(szl_decoder.decode_szl_xya0(b'\x00\xA0\x00')['integrity'], 'HEADER_DEFECT')
        bad_len = szl_decoder.encode_szl_xya0_buffer(recs[:1], lenthdr=16)
        bl_res = szl_decoder.decode_szl_xya0(bad_len)
        self.assertEqual(bl_res['integrity'], 'HEADER_DEFECT')
        self.assertIn('INVALID_RECORD_LENGTH', [d['code'] for d in bl_res['defects']])
        bad_id = szl_decoder.encode_szl_xya0_buffer(recs[:1], szl_id=0x0011)
        bi_res = szl_decoder.decode_szl_xya0(bad_id, framing='SSL_HEADER')
        self.assertEqual(bi_res['integrity'], 'HEADER_DEFECT')
        self.assertIn('UNEXPECTED_SZL_ID', [d['code'] for d in bi_res['defects']])

        # 3) Trailing garbage bytes after declared records
        extra = szl_decoder.encode_szl_xya0_buffer(recs[:2]) + b'\xDE\xAD\xBE\xEF'
        ex_res = szl_decoder.decode_szl_xya0(extra)
        self.assertEqual(ex_res['integrity'], 'CORRUPTED')
        self.assertEqual(ex_res['decoded_count'], 2)
        self.assertEqual(ex_res['trailing_bytes_hex'], 'DEADBEEF')
        self.assertIn('TRAILING_BYTES', [d['code'] for d in ex_res['defects']])

        # 4) Corrupted BCD timestamp (nibble 0xAF) -> flagged explicitly, never fabricated
        bad_ts_rec = szl_decoder.encode_szl_record(0x4302, timestamp_bytes=b'\x26\xAF\x30\x12\x00\x00\x00\x04')
        bcd_res = szl_decoder.decode_szl_xya0(szl_decoder.encode_szl_xya0_buffer([bad_ts_rec]))
        self.assertEqual(bcd_res['integrity'], 'CORRUPTED')
        self.assertEqual(bcd_res['corrupted_timestamp_count'], 1)
        self.assertFalse(bcd_res['events'][0]['timestamp_valid'])
        self.assertIsNone(bcd_res['events'][0]['timestamp_iso'])
        self.assertEqual(bcd_res['events'][0]['timestamp_issue'], 'CORRUPTED_BCD')


class StageL0SnapshotAndL01Tests(unittest.TestCase):
    """Acceptance Matrix L01 & explicit ControllerBinding offline verification."""

    def test_l01_offline_import_then_corrupted_bank_and_sequence_gap_separated_without_interpolation(self):
        with tempfile.TemporaryDirectory(prefix='fe-l0-l01-') as tmp:
            root = Path(tmp).resolve()
            store = root / 'library'
            store.mkdir()

            # 1) Clean CSV recording (seq 1..30) imported offline
            clean_csv = root / 'clean_run.csv'
            with clean_csv.open('w', encoding='utf-8', newline='') as fh:
                writer = csv.writer(fh)
                writer.writerow(['seq', 't_ms', 'Motor_Run', 'Speed_RPM'])
                for seq in range(1, 31):
                    writer.writerow([seq, seq * 100, 'true' if seq >= 3 else 'false', 1200 + seq * 5])

            clean_res = live_snapshots.import_offline_recording(
                store,
                timeseries_path=clean_csv,
                binding={
                    'controller_id': 'CPU315_LINE_A',
                    'project_pack_id': 'pack-synth-01',
                    'station_id': 'ST_01',
                    'program_instance_id': 'PRG_01',
                    'model': 'CPU 315-2 PN/DP',
                    'serial_number': 'S-SYNTH-1001',
                    'rack': 0,
                    'slot': 2,
                },
                bank_size=10,
                cpu_clock='2026-12-30T10:00:00Z',
            )
            clean_insp = live_snapshots.inspect_live_snapshot(clean_res['snapshot_dir'])
            self.assertFalse(clean_insp['has_corruption'])
            self.assertFalse(clean_insp['has_gaps'])
            self.assertEqual(clean_insp['manifest']['binding']['binding_status'], 'BOUND_EXPLICIT')
            self.assertEqual(clean_insp['timeseries']['integrity'], 'COMPLETE')
            self.assertEqual(clean_insp['timeseries']['banks_total'], 3)
            self.assertEqual(clean_insp['timeseries']['banks_valid'], 3)
            self.assertEqual(len(clean_insp['timeseries']['segments']), 1)
            self.assertEqual(len(clean_insp['timeseries']['samples']), 30)

            # Verify atomic latest.json points to the published snapshot
            latest = json.loads((store / 'LiveSnapshots' / 'CPU315_LINE_A' / 'latest.json').read_text(encoding='utf-8'))
            self.assertEqual(latest['snapshot_id'], clean_res['snapshot_id'])

            # 2) Recording with an explicit sequence gap (seq 24..27 missing) saved into 3 banks,
            #    then tamper bank_0002 on a forensic copy so BOTH bank corruption AND sequence gap coexist!
            gapped_csv = root / 'gapped_run.csv'
            with gapped_csv.open('w', encoding='utf-8', newline='') as fh:
                writer = csv.writer(fh)
                writer.writerow(['seq', 't_ms', 'Motor_Run', 'Speed_RPM'])
                for seq in range(1, 35):
                    if 24 <= seq <= 27:
                        continue  # 4 missing samples inside bank 3
                    writer.writerow([seq, seq * 100, 'true', 1500 + seq])

            ext_store = root / 'external_capture'
            ext_store.mkdir()
            ext_res = live_snapshots.import_offline_recording(
                ext_store,
                timeseries_path=gapped_csv,
                binding={'controller_id': 'CPU315_LINE_A', 'model': 'CPU 315-2 PN/DP', 'serial_number': 'S-SYNTH-1001'},
                bank_size=10,
            )
            # Corrupt bank_0002 in the external copy before importing
            damaged_copy = root / 'damaged_copy'
            shutil.copytree(ext_res['snapshot_dir'], damaged_copy)
            bank2 = damaged_copy / 'banks' / 'bank_0002.jsonl'
            bank2.write_bytes(bank2.read_bytes() + b'CORRUPTED_BYTES')

            # Strict mode rejects corrupted import; forensic import preserves exact diagnostics!
            with self.assertRaisesRegex(live_snapshots.LiveSnapshotError, 'IMPORTED_SNAPSHOT_CORRUPTED'):
                live_snapshots.import_snapshot_folder(store, damaged_copy, allow_corrupted=False)

            forensic = live_snapshots.import_snapshot_folder(store, damaged_copy, allow_corrupted=True)
            ts = forensic['timeseries']
            self.assertTrue(forensic['has_corruption'])
            self.assertTrue(forensic['has_gaps'])
            self.assertEqual(ts['integrity'], 'CORRUPTED')
            self.assertEqual(ts['banks_total'], 3)
            self.assertEqual(ts['banks_valid'], 2)

            # Corruption and sequence gap are reported SEPARATELY!
            self.assertEqual(len(ts['corrupted_banks']), 1)
            self.assertEqual(ts['corrupted_banks'][0]['bank_id'], 'bank_0002')
            self.assertEqual(ts['corrupted_banks'][0]['reason'], 'SHA256_MISMATCH')

            gap_kinds = [g['kind'] for g in ts['gaps']]
            self.assertIn('CORRUPTED_BANK_GAP', gap_kinds)
            self.assertIn('SEQUENCE_GAP', gap_kinds)
            seq_gap = next(g for g in ts['gaps'] if g['kind'] == 'SEQUENCE_GAP')
            self.assertEqual(seq_gap['after_seq'], 23)
            self.assertEqual(seq_gap['before_seq'], 28)
            self.assertEqual(seq_gap['missing_count'], 4)

            # Segments are strictly disjoint (3 segments: bank1 [1..10], bank3a [21..23], bank3b [28..34]) — ZERO interpolation!
            self.assertEqual(len(ts['segments']), 3)
            all_seqs = {pt['seq'] for pt in ts['samples']}
            for missing_seq in (11, 15, 20, 24, 25, 26, 27):
                self.assertNotIn(missing_seq, all_seqs)

    def test_controller_binding_ip_alone_never_bound_and_modules_stay_offline(self):
        ip_only = live_snapshots.normalize_controller_binding({
            'controller_id': 'PLC_IP_ONLY',
            'ip_hint': '192.168.0.10',
        })
        self.assertEqual(ip_only['binding_status'], 'UNBOUND')

        hw_only = live_snapshots.normalize_controller_binding({
            'controller_id': 'PLC_HW_ONLY',
            'model': 'CPU 317-2 PN/DP',
            'rack': 0,
            'slot': 2,
        })
        self.assertEqual(hw_only['binding_status'], 'IDENTITY_ONLY')

        # Verify L0 modules have zero network socket imports
        for mod_path in (Path(szl_decoder.__file__), Path(live_snapshots.__file__)):
            src = mod_path.read_text(encoding='utf-8')
            self.assertNotIn('import socket', src)
            self.assertNotIn('urllib', src)
            self.assertNotIn('snap7', src)


class StageL0GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def test_l0_gui_chart_breaks_at_gaps_szl_table_and_mainwindow_route(self):
        from factory_desktop.ui.window import MainWindow, ShellSection

        class _ImmediateTasks:
            def start(self, work, done, failed):
                try:
                    done(work())
                except Exception as exc:
                    failed(str(exc))

        with tempfile.TemporaryDirectory(prefix='fe-l0-gui-') as tmp:
            ws = Path(tmp).resolve() / 'workspace'
            ws.mkdir()
            w = MainWindow(ws, auto_load=False)
            self.addCleanup(w.close)
            w.set_animations(False)
            w.resize(1100, 720)
            w.show()
            self.app.processEvents()

            # Click sidebar 'Диагностика ПЛК' route
            diag_btn = w.nav.buttons[ShellSection.DIAGNOSTICS]
            self.assertEqual(diag_btn.text(), 'Диагностика ПЛК')
            diag_btn.click()
            self.app.processEvents()
            self.assertIs(w.engineering_browser.stack.currentWidget(), w.engineering_browser.live_diagnostics)

            view = w.engineering_browser.live_diagnostics
            view.tasks = _ImmediateTasks()
            view.create_demo_snapshot()
            self.app.processEvents()

            self.assertEqual(view.snapshot_table.rowCount(), 1)
            self.assertTrue(view.gap_banner.isVisible())
            self.assertFalse(view.corruption_banner.isVisible())
            self.assertEqual(view.szl_table.rowCount(), 5)

            # Verify chart renders 2 disjoint polylines per signal (broken at seq 26..30 gap — NEVER interpolated!)
            seg_counts = view.chart.rendered_segment_counts()
            self.assertGreaterEqual(len(seg_counts), 4)
            for name, count in seg_counts.items():
                self.assertEqual(count, 2, f'Signal {name} must break into 2 disjoint segments across gap')
            self.assertEqual(len(view.chart.gap_bands()), 1)

            # SZL search filter narrows table cleanly
            view.szl_search.setText('0x9F77')
            self.assertEqual(sum(not view.szl_table.isRowHidden(r) for r in range(view.szl_table.rowCount())), 0)
            view.szl_search.setText('0x9F11')
            self.assertEqual(sum(not view.szl_table.isRowHidden(r) for r in range(view.szl_table.rowCount())), 1)
            view.szl_search.clear()

            # Paint chart cleanly in both dark & light themes
            for theme in ('dark', 'light'):
                w.set_theme(theme)
                self.app.processEvents()
                pix = view.chart.grab()
                self.assertGreater(pix.width(), 100)


if __name__ == '__main__':
    unittest.main()
