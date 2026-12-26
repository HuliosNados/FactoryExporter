"""UX 07.9 tests: color-coded ZIP transfer conflicts, compact wizard headers, and WCAG AA tones."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup  # noqa: F401
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QFrame, QLabel

from coordinator.pack_catalog import initialise
from factory_desktop.ui.pack_transfer import PackTransfer
from factory_desktop.ui.theme import palette, status_pill_tokens, stylesheet
from factory_desktop.ui.transfer_cards import CONFLICT_PRESENTATION, conflict_presentation


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))


def _contrast(a, b):
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


class _Deferred:
    def __init__(self):
        self.calls = []

    def start(self, work, done, failed):
        self.calls.append((work, done, failed))

    def finish(self):
        work, done, _ = self.calls.pop(0)
        done(work())


class Ux079TransferPolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.catalog = initialise(self.root / 'Library')
        self.known = self.catalog.register_project('Line_Known', 'STEP7_CLASSIC', {'anchor': 'known'})
        self.same = self.catalog.register_project('Line_Same', 'STEP7_CLASSIC', {'anchor': 'same'})
        self.named = self.catalog.register_project('Line_NameClash', 'STEP7_CLASSIC', {'anchor': 'existing-name'})
        self.conflict = self.catalog.register_project('Line_IdClash', 'STEP7_CLASSIC', {'anchor': 'local-id'})
        self.catalog.add_version(
            self.known['project_pack_id'], '1' * 64, {'kind': 'fixture'},
            '2026-12-22T09:00:00Z', 100, 'VERIFIED', 'COMPLETE',
        )
        self.catalog.add_version(
            self.same['project_pack_id'], '2' * 64, {'kind': 'fixture'},
            '2026-12-22T09:00:00Z', 100, 'VERIFIED', 'COMPLETE',
        )
        self.tasks = _Deferred()

    def _widget(self, theme='light'):
        widget = PackTransfer(self.tasks, lambda: self.catalog, lambda ids: self.catalog, lambda c, v: [])
        self.addCleanup(widget.close)
        widget.setStyleSheet(stylesheet(theme))
        projects = [
            dict(self.catalog.get_project(p['project_pack_id']), versions=self.catalog.list_versions(p['project_pack_id']))
            for p in (self.known, self.same, self.named, self.conflict)
        ]
        widget.refresh(projects, [])
        return widget

    def _inspection_with_all_categories(self):
        return {
            'archive_sha256': 'f' * 64,
            'manifest': {
                'projects': [
                    {
                        'project_pack_id': 'new-project-uuid',
                        'display_name': 'Line_BrandNew',
                        'environment': 'STEP7_CLASSIC',
                        'source_identity': {'anchor': 'brand-new'},
                        'versions': [{'version_id': 'v-new', 'receipt_sha256': 'a' * 64, 'files': [{'bytes': 512}]}],
                    },
                    {
                        'project_pack_id': self.same['project_pack_id'],
                        'display_name': 'Line_Same',
                        'environment': 'STEP7_CLASSIC',
                        'source_identity': {'anchor': 'same'},
                        'versions': [{'version_id': 'v-upd', 'receipt_sha256': 'b' * 64, 'files': [{'bytes': 1024}]}],
                    },
                    {
                        'project_pack_id': self.known['project_pack_id'],
                        'display_name': 'Line_Known',
                        'environment': 'STEP7_CLASSIC',
                        'source_identity': {'anchor': 'known'},
                        'versions': [{'version_id': 'v-dup', 'receipt_sha256': '1' * 64, 'files': [{'bytes': 256}]}],
                    },
                    {
                        'project_pack_id': 'foreign-name-uuid',
                        'display_name': 'Line_NameClash',
                        'environment': 'STEP7_CLASSIC',
                        'source_identity': {'anchor': 'other-name'},
                        'versions': [{'version_id': 'v-name', 'receipt_sha256': 'c' * 64, 'files': [{'bytes': 512}]}],
                    },
                    {
                        'project_pack_id': self.conflict['project_pack_id'],
                        'display_name': 'Line_IdClash',
                        'environment': 'STEP7_CLASSIC',
                        'source_identity': {'anchor': 'different-origin'},
                        'versions': [{'version_id': 'v-id', 'receipt_sha256': 'd' * 64, 'files': [{'bytes': 512}]}],
                    },
                ],
                'systems': [
                    {
                        'system_id': 'sys-01',
                        'display_name': 'Synthetic_Line_01',
                        'member_project_pack_ids': ['new-project-uuid'],
                    }
                ],
                'documents': [],
            },
        }

    def test_conflict_pill_tokens_meet_wcag_aa_and_have_qss_rules(self):
        tones = {tone for _, tone, _ in CONFLICT_PRESENTATION.values()}
        self.assertEqual(tones, {'ready', 'running', 'neutral', 'partial', 'error'})
        for theme in ('light', 'dark', 'hybrid'):
            qss = stylesheet(theme)
            colors = palette(theme)
            for tone in tones:
                tokens = status_pill_tokens(tone, colors)
                with self.subTest(theme=theme, tone=tone):
                    self.assertGreaterEqual(_contrast(tokens['bg'], tokens['fg']), 4.5)
                    self.assertIn(f'QLabel#transferConflictTag[tone="{tone}"]', qss)
                    self.assertIn(f'QFrame#transferCard[conflictTone="{tone}"]', qss)
            for ver_tone in ('ready', 'running', 'error'):
                self.assertIn(f'QLabel#archiveVerification[tone="{ver_tone}"]', qss)

    def test_import_cards_and_summary_color_code_every_conflict_category(self):
        widget = self._widget('light')
        inspection = self._inspection_with_all_categories()
        archive_path = self.root / 'Synthetic_Transfer.zip'
        archive_path.write_bytes(b'PK')
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getOpenFileName', return_value=(str(archive_path), '')), \
             patch('coordinator.pack_transfer.inspect_archive', return_value=inspection):
            widget.inspect_selected()
            self.tasks.finish()

        self.assertFalse(widget.archive_card.isHidden())
        self.assertEqual(widget.archive_verification.property('tone'), 'ready')
        self.assertFalse(widget.conflict_summary.isHidden())
        summary_pills = widget.conflict_summary.findChildren(QLabel, 'transferConflictTag')
        self.assertEqual(len(summary_pills), 6)
        summary_by_category = {pill.property('category'): pill.property('tone') for pill in summary_pills}
        self.assertEqual(
            summary_by_category,
            {
                'NEW_PROJECT': 'ready',
                'SAME_PROJECT': 'running',
                'KNOWN_DATA': 'neutral',
                'NAME_ONLY': 'partial',
                'IDENTITY_CONFLICT': 'error',
                'SYSTEM': 'neutral',
            },
        )

        self.assertEqual(len(widget.import_cards.cards), 6)
        seen = {}
        for card in widget.import_cards.cards:
            tag = card.findChild(QLabel, 'transferConflictTag')
            self.assertIsNotNone(tag)
            cat = tag.property('category')
            expected_caption, expected_tone, _ = conflict_presentation(cat)
            self.assertEqual(tag.text(), expected_caption)
            self.assertEqual(tag.property('tone'), expected_tone)
            self.assertEqual(card.property('conflictTone'), expected_tone)
            self.assertEqual(bool(tag.property('warning')), cat in ('NAME_ONLY', 'IDENTITY_CONFLICT'))
            seen[cat] = tag.text()
        self.assertEqual(set(seen), set(CONFLICT_PRESENTATION))
        # No repeated per-card "Действие при импорте" header label on project cards.
        for card in widget.import_cards.cards[:5]:
            self.assertIsNone(card.findChild(QLabel, 'transferActionLabel'))
            self.assertIsNotNone(card.findChild(QComboBox, 'transferPolicy'))

    def test_duplicate_wizard_headers_are_hidden_and_space_is_reclaimed(self):
        inspection = self._inspection_with_all_categories()
        archive_path = self.root / 'Compact.zip'
        archive_path.write_bytes(b'PK')
        for theme in ('light', 'dark', 'hybrid'):
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    widget = self._widget(theme)
                    widget.resize(width - 220, height - 90)
                    widget.show()
                    self.app.processEvents()
                    # Duplicate wizard_title and stage stay hidden on Export tab.
                    self.assertTrue(widget.wizard_title.isHidden())
                    self.assertTrue(widget.stage.isHidden())
                    self.assertFalse(widget.notice.isHidden())
                    self.assertGreaterEqual(widget.tables.height(), 240)

                    # Switch to Import tab before opening an archive: archive_card and notice stay collapsed.
                    widget.operation_tabs.setCurrentIndex(1)
                    self.app.processEvents()
                    self.assertTrue(widget.wizard_title.isHidden())
                    self.assertTrue(widget.stage.isHidden())
                    self.assertTrue(widget.archive_card.isHidden())
                    self.assertTrue(widget.notice.isHidden())

                    # Inspect archive: archive_card appears cleanly with conflict summary,
                    # leaving ample vertical room for cards even at 980x680.
                    with patch('factory_desktop.ui.pack_transfer.QFileDialog.getOpenFileName', return_value=(str(archive_path), '')), \
                         patch('coordinator.pack_transfer.inspect_archive', return_value=inspection):
                        widget.inspect_selected()
                        self.tasks.finish()
                    self.app.processEvents()
                    self.assertFalse(widget.archive_card.isHidden())
                    self.assertTrue(widget.notice.isHidden())
                    self.assertGreaterEqual(widget.tables.height(), 240)
                    # Check no vertical overlap between steps, archive card, and card viewport.
                    self.assertLessEqual(widget.steps_panel.geometry().bottom(), widget.archive_card.geometry().top())
                    self.assertLessEqual(widget.archive_card.geometry().bottom(), widget.tables.geometry().top())
                    widget.close()

    def test_clicking_import_card_selects_item_and_apply_to_similar_shows_notice(self):
        widget = self._widget('dark')
        inspection = self._inspection_with_all_categories()
        # Add a second NAME_ONLY item to test mass apply via card click.
        inspection['manifest']['projects'].append({
            'project_pack_id': 'foreign-name-uuid-2',
            'display_name': 'Line_NameClash',
            'environment': 'STEP7_CLASSIC',
            'source_identity': {'anchor': 'other-name-2'},
            'versions': [{'version_id': 'v-name-2', 'receipt_sha256': 'e' * 64, 'files': [{'bytes': 512}]}],
        })
        archive_path = self.root / 'Mass.zip'
        archive_path.write_bytes(b'PK')
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getOpenFileName', return_value=(str(archive_path), '')), \
             patch('coordinator.pack_transfer.inspect_archive', return_value=inspection):
            widget.inspect_selected()
            self.tasks.finish()

        name_card = widget.import_cards.cards[3]
        widget._policies['foreign-name-uuid'].setCurrentIndex(
            widget._policies['foreign-name-uuid'].findData('skip')
        )
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(8, 8),
            QPointF(8, 8),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        name_card.mousePressEvent(press)
        widget.apply_to_similar()
        self.assertEqual(widget._policies['foreign-name-uuid-2'].currentData(), 'skip')
        self.assertFalse(widget.notice.isHidden())
        self.assertIn('2', widget.notice.text())

    def test_confirm_plan_cards_carry_color_coded_conflict_tags(self):
        widget = self._widget('light')
        inspection = self._inspection_with_all_categories()
        archive_path = self.root / 'Plan.zip'
        archive_path.write_bytes(b'PK')
        with patch('factory_desktop.ui.pack_transfer.QFileDialog.getOpenFileName', return_value=(str(archive_path), '')), \
             patch('coordinator.pack_transfer.inspect_archive', return_value=inspection):
            widget.inspect_selected()
            self.tasks.finish()

        captured = {}

        def fake_exec(dialog):
            tags = dialog.findChildren(QLabel, 'transferConflictTag')
            captured['tags'] = [(t.property('category'), t.property('tone'), t.text()) for t in tags]
            cards = dialog.findChildren(QFrame, 'transferCard')
            captured['tones'] = [c.property('conflictTone') for c in cards]
            return QDialog.DialogCode.Rejected

        policies = {pid: combo.currentData() for pid, combo in widget._policies.items()}
        with patch.object(QDialog, 'exec', fake_exec):
            accepted = widget._confirm_plan(policies)
        self.assertFalse(accepted)
        self.assertEqual(len(captured['tags']), 6)
        self.assertEqual(
            {cat: tone for cat, tone, _ in captured['tags']},
            {
                'NEW_PROJECT': 'ready',
                'SAME_PROJECT': 'running',
                'KNOWN_DATA': 'neutral',
                'NAME_ONLY': 'partial',
                'IDENTITY_CONFLICT': 'error',
                'SYSTEM': 'neutral',
            },
        )
        self.assertEqual(captured['tones'], ['ready', 'running', 'neutral', 'partial', 'error', 'neutral'])


if __name__ == '__main__':
    unittest.main()
