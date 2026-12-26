"""UX 07.2 unit tests: VersionComparison filters/pills/diff highlights and ChatExportDialog.

Uses strictly synthetic RAW entries and synthetic AI-chat target metadata with
offscreen PySide6 rendering; no Siemens runtime or workspace data is required.
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup  # noqa: F401 - ensures clean Qt teardown in test runner
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QTextFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem

from factory_desktop.ui.chat_export_dialog import (
    MAX_CHAT_FILES,
    MAX_CHAT_MB,
    ChatExportDialog,
    estimate_chat_export_plan,
)
from factory_desktop.ui.theme import palette, status_pill_tokens, stylesheet
from factory_desktop.ui.version_compare import (
    FILTER_ADDED,
    FILTER_ALL,
    FILTER_CHANGED,
    FILTER_DIFF,
    FILTER_MISSING,
    FILTER_SAME,
    STATE_TONES,
    VersionComparison,
)


class _ImmediateTasks:
    """Synchronous task runner stub for deterministic offscreen Qt tests."""

    def start(self, work, done, failed) -> None:
        try:
            done(work())
        except Exception as exc:  # noqa: BLE001
            failed(exc)


def _visible_names(tree) -> list[str]:
    """Return object names for currently non-hidden rows in ``tree``."""
    return [
        tree.topLevelItem(i).text(0)
        for i in range(tree.topLevelItemCount())
        if not tree.topLevelItem(i).isHidden()
    ]


def _synthetic_chat_targets() -> dict:
    """Return synthetic `list_snapshot_chat_targets`-shaped metadata."""
    return {
        'index_id': 'synth-index-0001',
        'chat_root': 'Chat',
        'systems': [
            {
                'kind': 'system',
                'id': 'sys-line-01',
                'display_name': 'Synthetic Line 01',
                'folder_name': 'Synthetic Line 01',
                'member_count': 3,
                'indexed_member_count': 2,
                'object_count': 420,
            },
        ],
        'projects': [
            {
                'kind': 'project',
                'id': 'proj-tia-01',
                'display_name': 'Demo PLC TIA',
                'folder_name': 'Demo PLC TIA',
                'environment': 'TIA_PORTAL',
                'object_count': 85,
            },
            {
                'kind': 'project',
                'id': 'proj-classic-02',
                'display_name': 'Demo Classic S7',
                'folder_name': 'Demo Classic S7',
                'environment': 'STEP7_CLASSIC',
                'object_count': 0,
            },
        ],
    }


class VersionComparisonUX072Tests(unittest.TestCase):
    """Verify clickable KPI filters, status pill rendering, and diff ExtraSelections."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _build_mixed_members(self):
        before = [
            {'name': 'FB_Changed', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '111'},
            {'name': 'DB_Absent', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '222'},
            {'name': 'FC_Same_1', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '333'},
            {'name': 'FC_Same_2', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '444'},
            {'name': 'FC_Same_3', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '555'},
        ]
        after = [
            {'name': 'FB_Changed', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '999'},
            {'name': 'OB_Added', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '666'},
            {'name': 'FC_Same_1', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '333'},
            {'name': 'FC_Same_2', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '444'},
            {'name': 'FC_Same_3', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': '555'},
        ]
        return before, after

    def test_default_diff_filter_and_clickable_kpi_cards_in_complete_and_partial_modes(self) -> None:
        before, after = self._build_mixed_members()
        for after_complete in (True, False):
            with self.subTest(after_complete=after_complete):
                dlg = VersionComparison('.', _ImmediateTasks(), before, after, after_complete)
                self.addCleanup(dlg.close)
                dlg.show()
                self.app.processEvents()

                # Total items preserved; default filter hides SAME items when diffs > 0.
                self.assertEqual(dlg.tree.topLevelItemCount(), 6)
                self.assertEqual(dlg.active_state_filter(), FILTER_DIFF)
                self.assertTrue(dlg.filter_cards[FILTER_DIFF].is_active())
                self.assertFalse(dlg.show_all_button.isChecked())
                self.assertEqual(
                    set(_visible_names(dlg.tree)),
                    {'FB_Changed', 'OB_Added', 'DB_Absent'},
                )
                self.assertEqual(dlg.filter_cards[FILTER_DIFF].value.text(), '3')
                self.assertEqual(dlg.filter_cards[FILTER_CHANGED].value.text(), '1')
                self.assertEqual(dlg.filter_cards[FILTER_ADDED].value.text(), '1')
                self.assertEqual(dlg.filter_cards[FILTER_MISSING].value.text(), '1')
                self.assertEqual(dlg.filter_cards[FILTER_SAME].value.text(), '3')

                # Click individual state KPI cards.
                QTest.mouseClick(dlg.filter_cards[FILTER_CHANGED], Qt.MouseButton.LeftButton)
                self.assertEqual(dlg.active_state_filter(), FILTER_CHANGED)
                self.assertEqual(_visible_names(dlg.tree), ['FB_Changed'])

                QTest.mouseClick(dlg.filter_cards[FILTER_ADDED], Qt.MouseButton.LeftButton)
                self.assertEqual(dlg.active_state_filter(), FILTER_ADDED)
                self.assertEqual(_visible_names(dlg.tree), ['OB_Added'])

                QTest.mouseClick(dlg.filter_cards[FILTER_MISSING], Qt.MouseButton.LeftButton)
                self.assertEqual(dlg.active_state_filter(), FILTER_MISSING)
                self.assertEqual(_visible_names(dlg.tree), ['DB_Absent'])

                QTest.mouseClick(dlg.filter_cards[FILTER_SAME], Qt.MouseButton.LeftButton)
                self.assertEqual(dlg.active_state_filter(), FILTER_SAME)
                self.assertEqual(
                    set(_visible_names(dlg.tree)),
                    {'FC_Same_1', 'FC_Same_2', 'FC_Same_3'},
                )

                # Clicking the already active KPI card toggles back to ALL.
                QTest.mouseClick(dlg.filter_cards[FILTER_SAME], Qt.MouseButton.LeftButton)
                self.assertEqual(dlg.active_state_filter(), FILTER_ALL)
                self.assertTrue(dlg.show_all_button.isChecked())
                self.assertEqual(len(_visible_names(dlg.tree)), 6)

                # Search intersects with the active KPI state filter.
                QTest.mouseClick(dlg.filter_cards[FILTER_DIFF], Qt.MouseButton.LeftButton)
                dlg.search.setText('OB_')
                self.assertEqual(_visible_names(dlg.tree), ['OB_Added'])
                dlg.search.clear()
                self.assertEqual(len(_visible_names(dlg.tree)), 3)

    def test_zero_differences_defaults_to_showing_all_rows(self) -> None:
        same_rows = [
            {'name': 'FC_1', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': 'aaa'},
            {'name': 'FC_2', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': 'bbb'},
        ]
        dlg = VersionComparison('.', _ImmediateTasks(), same_rows, same_rows, True)
        self.addCleanup(dlg.close)

        self.assertEqual(dlg.active_state_filter(), FILTER_ALL)
        self.assertTrue(dlg.show_all_button.isChecked())
        self.assertFalse(dlg.filter_cards[FILTER_DIFF].is_active())
        self.assertEqual(dlg.filter_cards[FILTER_DIFF].value.text(), '0')
        self.assertEqual(set(_visible_names(dlg.tree)), {'FC_1', 'FC_2'})

        QTest.mouseClick(dlg.filter_cards[FILTER_DIFF], Qt.MouseButton.LeftButton)
        self.assertEqual(_visible_names(dlg.tree), [])
        dlg.show_all_button.click()
        self.assertEqual(set(_visible_names(dlg.tree)), {'FC_1', 'FC_2'})

    def test_status_column_paints_theme_pills_in_dark_and_light_themes(self) -> None:
        before, after = self._build_mixed_members()
        dlg = VersionComparison('.', _ImmediateTasks(), before, after, True)
        self.addCleanup(dlg.close)
        dlg.set_state_filter(FILTER_ALL)
        dlg.show()

        delegate = dlg.tree.itemDelegateForColumn(1)
        self.assertIsNotNone(delegate)

        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                dlg.setStyleSheet(stylesheet(theme))
                self.app.processEvents()
                colors = palette(theme)

                for row_idx in range(dlg.tree.topLevelItemCount()):
                    item = dlg.tree.topLevelItem(row_idx)
                    state = item.data(0, Qt.ItemDataRole.UserRole)['state']
                    tone = STATE_TONES[state]
                    expected_tokens = status_pill_tokens(tone, colors)
                    self.assertEqual(
                        item.foreground(1).color().name().lower(),
                        expected_tokens['fg'].lower(),
                    )

                    # Render column 1 via the delegate onto an offscreen canvas.
                    image = QImage(240, 34, QImage.Format.Format_ARGB32)
                    image.fill(QColor(colors['panel']))
                    option = QStyleOptionViewItem()
                    option.rect = QRect(0, 0, 240, 34)
                    option.widget = dlg.tree
                    index = dlg.tree.model().index(row_idx, 1)
                    painter = QPainter(image)
                    try:
                        delegate.paint(painter, option, index)
                    finally:
                        painter.end()

                    # Pill starts at x=6, height=20 centered in 34px -> y=17; x=10 is pill interior fill.
                    sample = image.pixelColor(10, 17).name().lower()
                    self.assertEqual(sample, expected_tokens['bg'].lower(), (theme, state))

    def test_diff_extra_selections_update_on_page_change_and_theme_switch(self) -> None:
        old = {'name': 'FB_Logic', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': 'old'}
        new = {'name': 'FB_Logic', 'owner': 'CPU1', 'software_id': 'SW', 'sha256': 'new'}
        dlg = VersionComparison('.', _ImmediateTasks(), [old], [new], True)
        self.addCleanup(dlg.close)
        dlg.show()

        sample_diff = (
            '--- Предыдущая версия\n'
            '+++ Выбранная версия\n'
            '@@ -1,3 +1,3 @@\n'
            ' NETWORK 1\n'
            '-  A I0.0\n'
            '+  A I0.1\n'
            '   = Q0.0\n'
        )
        dlg.setStyleSheet(stylesheet('dark'))
        self.app.processEvents()
        dlg.show_page(sample_diff, 1, -1, -1)

        dark_sels = dlg.diff.extraSelections()
        self.assertEqual(len(dark_sels), 2)
        for sel in dark_sels:
            self.assertTrue(sel.format.boolProperty(QTextFormat.Property.FullWidthSelection))
        dark_minus_bg = dark_sels[0].format.background().color()
        dark_plus_bg = dark_sels[1].format.background().color()
        self.assertEqual(
            dark_minus_bg.name().lower(),
            status_pill_tokens('error', 'dark')['bg'].lower(),
        )
        self.assertEqual(
            dark_plus_bg.name().lower(),
            status_pill_tokens('ready', 'dark')['bg'].lower(),
        )
        self.assertLess(dark_minus_bg.alpha(), 255)
        self.assertLess(dark_plus_bg.alpha(), 255)

        # Live theme switch via stylesheet must trigger changeEvent and update colors.
        dlg.setStyleSheet(stylesheet('light'))
        self.app.processEvents()
        light_sels = dlg.diff.extraSelections()
        self.assertEqual(len(light_sels), 2)
        light_minus_bg = light_sels[0].format.background().color()
        light_plus_bg = light_sels[1].format.background().color()
        self.assertEqual(
            light_minus_bg.name().lower(),
            status_pill_tokens('error', 'light')['bg'].lower(),
        )
        self.assertEqual(
            light_plus_bg.name().lower(),
            status_pill_tokens('ready', 'light')['bg'].lower(),
        )
        self.assertNotEqual(dark_plus_bg.name().lower(), light_plus_bg.name().lower())

        # Switching pages in a multi-page diff refreshes extraSelections for the active page.
        left_big = '\n'.join(f'line_old_{i}' for i in range(6000))
        right_big = '\n'.join(f'line_new_{i}' for i in range(6000))

        def fake_preview(raw, *args, **kwargs):
            return {'text': left_big if raw['sha256'] == 'old' else right_big}

        with patch('factory_desktop.ui.version_compare.preview_raw', side_effect=fake_preview):
            dlg.select(dlg.tree.topLevelItem(0))
        self.assertGreater(dlg.pager.page.maximum(), 1)
        page1_count = len(dlg.diff.extraSelections())
        self.assertGreater(page1_count, 0)

        dlg.pager.page.setValue(2)
        self.app.processEvents()
        page2_sels = dlg.diff.extraSelections()
        self.assertGreater(len(page2_sels), 0)
        # Ensure all selections on page 2 belong to the current document blocks.
        self.assertTrue(all(sel.cursor.block().isValid() for sel in page2_sels))


class ChatExportDialogUX072Tests(unittest.TestCase):
    """Verify preset cards, honest quota indicators, structure preview, and backward compatibility."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_backward_compatible_contract_and_preset_card_synchronization(self) -> None:
        targets = _synthetic_chat_targets()
        dlg = ChatExportDialog(targets, preselect=('project', 'proj-tia-01'))
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        # Backward-compatible public attributes for test_ai_pack.py and callers.
        for attr in (
            'tree', 'filter', 'mode_full', 'mode_light',
            'attach_pdfs', 'ok_button', 'destination_preview',
        ):
            self.assertTrue(hasattr(dlg, attr), attr)

        self.assertTrue(dlg.mode_full.isChecked())
        self.assertTrue(dlg.card_full.is_selected())
        self.assertFalse(dlg.card_light.is_selected())
        self.assertTrue(dlg.attach_pdfs.isEnabled())
        self.assertTrue(dlg.ok_button.isEnabled())
        self.assertEqual(dlg.selection()['mode'], 'full')
        self.assertFalse(dlg.selection()['attach_source_pdfs'])

        # Clicking the light preset card syncs mode_light, disables attach_pdfs, updates preview.
        QTest.mouseClick(dlg.card_light, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(dlg.mode_light.isChecked())
        self.assertTrue(dlg.card_light.is_selected())
        self.assertFalse(dlg.card_full.is_selected())
        self.assertFalse(dlg.attach_pdfs.isEnabled())
        self.assertEqual(dlg.selection()['mode'], 'light')
        self.assertFalse(dlg.selection()['attach_source_pdfs'])
        self.assertIn('Demo PLC TIA.md', dlg.destination_preview.text())

        # Programmatic radio toggle also keeps cards synchronized.
        dlg.mode_full.setChecked(True)
        self.app.processEvents()
        self.assertTrue(dlg.card_full.is_selected())
        self.assertFalse(dlg.card_light.is_selected())
        self.assertTrue(dlg.attach_pdfs.isEnabled())

    def test_quota_bars_and_file_structure_preview_react_to_mode_pdfs_and_metadata(self) -> None:
        targets = _synthetic_chat_targets()
        dlg = ChatExportDialog(targets, preselect=('system', 'sys-line-01'))
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        self.assertEqual(dlg.files_bar.objectName(), 'kitIndexTrack')
        self.assertEqual(dlg.size_bar.objectName(), 'kitIndexTrack')
        self.assertEqual(dlg.files_bar.maximum(), MAX_CHAT_FILES)
        self.assertEqual(dlg.size_bar.maximum(), MAX_CHAT_MB)

        # Full mode without PDFs.
        base_files_val = dlg.files_bar.value()
        self.assertGreater(base_files_val, 1)
        self.assertLessEqual(base_files_val, MAX_CHAT_FILES)
        self.assertIn('ориентир', dlg.size_quota_label.text().lower())
        struct_no_pdf = dlg.structure_preview.text()
        self.assertIn('00_ИНСТРУКЦИЯ_И_ПРОМПТ.md', struct_no_pdf)
        self.assertIn('Слой A', struct_no_pdf)
        self.assertIn('Слой B', struct_no_pdf)
        self.assertIn('10+_СХЕМА_*.md', struct_no_pdf)
        self.assertNotIn('NN_PDF_*.pdf', struct_no_pdf)

        # Enable PDF originals attachment.
        dlg.attach_pdfs.setChecked(True)
        self.app.processEvents()
        self.assertGreaterEqual(dlg.files_bar.value(), base_files_val)
        self.assertLessEqual(dlg.files_bar.value(), MAX_CHAT_FILES)
        self.assertIn('NN_PDF_*.pdf', dlg.structure_preview.text())
        self.assertIn('+ оригиналы .pdf', dlg.destination_preview.text())

        # Switch to single-file light mode.
        dlg.mode_light.setChecked(True)
        self.app.processEvents()
        self.assertEqual(dlg.files_bar.value(), 1)
        self.assertIn('1 / 15', dlg.files_quota_label.text())
        self.assertIn('Synthetic Line 01.md', dlg.structure_preview.text())
        self.assertNotIn('00_ИНСТРУКЦИЯ_И_ПРОМПТ.md', dlg.structure_preview.text())

        # Pure metadata estimator edge cases (zero objects, warning/limit thresholds).
        empty_plan = estimate_chat_export_plan(
            {'kind': 'project', 'folder_name': 'EmptyProj', 'object_count': 0},
            mode='full',
            attach_pdfs=False,
        )
        self.assertEqual(empty_plan['size_bar_value'], 0)
        self.assertIn('размер неизвестен', empty_plan['size_text'])
        self.assertIn('лимит 100 МБ', empty_plan['size_text'])

        warn_plan = estimate_chat_export_plan(
            {
                'kind': 'system',
                'folder_name': 'LargeLine',
                'object_count': 2000,
                'estimated_bytes': 80 * 1024 * 1024,
            },
            mode='full',
            attach_pdfs=False,
        )
        self.assertEqual(warn_plan['size_bar_value'], 80)
        self.assertEqual(warn_plan['size_quota_state'], 'warn')

        limit_plan = estimate_chat_export_plan(
            {
                'kind': 'system',
                'folder_name': 'HugeLine',
                'object_count': 4000,
                'estimated_bytes': 98 * 1024 * 1024,
            },
            mode='full',
            attach_pdfs=True,
        )
        self.assertEqual(limit_plan['size_bar_value'], 98)
        self.assertEqual(limit_plan['size_quota_state'], 'limit')

    def test_chat_dialog_renders_tokens_in_both_themes_within_compact_viewport(self) -> None:
        targets = _synthetic_chat_targets()
        for theme in ('dark', 'light'):
            with self.subTest(theme=theme):
                colors = palette(theme)
                dlg = ChatExportDialog(targets, preselect=('project', 'proj-tia-01'))
                self.addCleanup(dlg.close)
                dlg.setStyleSheet(stylesheet(theme))
                dlg.show()
                self.app.processEvents()

                # Compact viewport readiness (fits inside 980x680 target size without clipping).
                self.assertLessEqual(dlg.minimumWidth(), 980)
                self.assertLessEqual(dlg.minimumHeight(), 680)
                self.assertLessEqual(dlg.width(), 980)
                self.assertLessEqual(dlg.height(), 680)
                self.assertGreaterEqual(dlg.card_full.height(), 68)
                self.assertGreaterEqual(dlg.card_light.height(), 68)
                self.assertGreaterEqual(dlg.structure_preview.height(), 74)
                self.assertGreaterEqual(dlg.tree.height(), 120)

                # Monospace font on file structure preview.
                self.assertEqual(dlg.structure_preview.font().family(), 'Consolas')

                # Status pill fill must survive QDialog#libraryDialog QLabel transparency rule.
                badge_img = dlg.quota_badge.grab().toImage()
                badge_pixel = badge_img.pixelColor(4, badge_img.height() // 2).name().lower()
                expected_pill_bg = status_pill_tokens(dlg.quota_badge.property('tone'), colors)['bg'].lower()
                self.assertEqual(badge_pixel, expected_pill_bg)

                # Selected preset card uses unified selected surface color.
                card_img = dlg.card_full.grab().toImage()
                card_pixel = card_img.pixelColor(4, card_img.height() - 4).name().lower()
                self.assertEqual(card_pixel, colors['selected'].lower())


if __name__ == '__main__':
    unittest.main()
