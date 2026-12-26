"""Behavior of the read-only engineering previews using synthetic artifacts."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QGraphicsLineItem, QGraphicsSimpleTextItem, QGraphicsView,
    QLabel, QPlainTextEdit, QTableView,
)


class RawPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from factory_desktop.ui.raw_preview import RawPreview, prepare_artifact

        self.prepare_artifact = prepare_artifact
        self.preview = RawPreview()
        self.preview.resize(850, 550)
        self.preview.show()
        self.addCleanup(self.preview.close)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def artifact(self, name, data, *, approve=True, **record):
        path = self.root / name
        path.write_bytes(data)
        raw = {'name': path.stem, 'path': str(path), **record}
        roots = (self.root,) if approve else ()
        with patch('factory_desktop.services.preview.APPROVED_ARTIFACT_ROOTS', roots):
            prepared = self.prepare_artifact(raw)
        self.preview.show_artifact(raw, prepared)

    def visible(self, widget_type):
        return [widget for widget in self.preview.findChildren(widget_type) if widget.isVisible()]

    def test_empty_preview_centers_title_and_prompt_together(self):
        self.preview.show_empty('Просмотр выгрузки', 'Выберите объект в дереве слева.')
        for width, height in ((850, 550), (300, 700)):
            self.preview.resize(width, height)
            self.app.processEvents()
            title, prompt = self.visible(QLabel)
            title_top = title.mapTo(self.preview, title.rect().topLeft()).y()
            prompt_top = prompt.mapTo(self.preview, prompt.rect().topLeft()).y()
            self.assertTrue(title.alignment() & Qt.AlignmentFlag.AlignHCenter)
            self.assertTrue(prompt.alignment() & Qt.AlignmentFlag.AlignHCenter)
            self.assertLessEqual(prompt_top - title_top - title.height(), 12)
            self.assertAlmostEqual((title_top + prompt_top + prompt.height()) / 2, height / 2, delta=6)

        self.preview.show_node({'kind': 'controller', 'name': 'CPU', 'preview': {
            'fields': [('Модуль', 'CPU 315')],
        }})
        self.app.processEvents()
        self.assertFalse(title.isVisible())
        self.assertIn('CPU 315', {label.text() for label in self.visible(QLabel)})

    def test_awl_retains_source_text_and_marks_networks_in_read_only_editor(self):
        code = 'FUNCTION FC 1 : VOID\nNETWORK\nTITLE =Start\n      U     M 0.0; // test\n'
        self.artifact('FC1.awl', code.encode())

        editor, = self.visible(QPlainTextEdit)
        self.assertTrue(editor.isReadOnly())
        self.assertEqual(editor.toPlainText(), code)
        self.assertGreater(editor.viewportMargins().left(), 0)
        network = editor.document().findBlockByNumber(1).layout().formats()
        instruction = editor.document().findBlockByNumber(3).layout().formats()
        self.assertTrue(network)
        self.assertTrue(instruction)
        self.assertNotEqual(network[0].format.foreground().color(), instruction[0].format.foreground().color())

    def test_csv_displays_quoted_values_in_read_only_table(self):
        self.artifact('SYMBOLS.csv', 'Symbol;Address;Comment\n"Pump;1";M 0.0;"Start, stop"\n'.encode('utf-16'))

        table, = self.visible(QTableView)
        model = table.model()
        self.assertEqual(model.rowCount(), 1)
        self.assertEqual(model.columnCount(), 3)
        self.assertEqual(model.headerData(1, Qt.Orientation.Horizontal), 'Address')
        self.assertEqual(model.index(0, 0).data(), 'Pump;1')
        self.assertEqual(model.index(0, 2).data(), 'Start, stop')
        self.assertFalse(model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsEditable)

    def test_structured_selection_shows_plain_fields_and_engineering_table(self):
        self.preview.show_node({'kind': 'controller', 'name': 'CPU', 'preview': {
            'title': 'CPU 315-2 PN/DP', 'fields': [('Модуль', '<CPU 315>')],
            'columns': ['Слот', 'Устройство'], 'rows': [['2', 'CPU 315']],
        }})

        labels = {label.text(): label for label in self.visible(QLabel)}
        self.assertIn('CPU 315-2 PN/DP', labels)
        self.assertEqual(labels['<CPU 315>'].textFormat(), Qt.TextFormat.PlainText)
        table, = self.visible(QTableView)
        self.assertEqual(table.model().index(0, 0).data(), '2')
        self.assertFalse(self.visible(QPlainTextEdit))

    def test_symbol_comment_column_can_scroll_and_tooltip_preserves_elided_text(self):
        self.preview.resize(560, 450)
        comment = 'Проверить блокировку ' * 25 + '<уточнение>'
        self.preview.show_node({'kind': 'table', 'name': 'Таблица символов', 'preview': {
            'columns': ['Символ', 'Адрес IEC', 'Локальный адрес', 'Тип данных', 'Комментарий'],
            'rows': [['PumpReady', 'M0.0', 'M0.0', 'BOOL', comment]],
        }})
        self.app.processEvents()

        table, = self.visible(QTableView)
        self.assertEqual(table.horizontalScrollMode(), QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.assertGreater(table.columnWidth(4), table.columnWidth(0) * 2)
        self.assertGreater(table.horizontalScrollBar().maximum(), 0)
        index = table.model().index(0, 4)
        self.assertEqual(index.data(), comment)
        self.assertIn('&lt;уточнение&gt;', index.data(Qt.ItemDataRole.ToolTipRole))

    def test_unapproved_path_displays_error_without_leaking_file_contents(self):
        self.artifact('FC1.awl', b'NETWORK\nTITLE =secret', approve=False)

        self.assertFalse(self.visible(QPlainTextEdit))
        labels = '\n'.join(label.text() for label in self.visible(QLabel))
        self.assertIn('PermissionError', labels)
        self.assertNotIn('secret', labels)

    def test_suffixless_json_does_not_replace_structured_engineering_view(self):
        self.artifact('payload', b'{"hardware": ["Test PLC"]}', trust='VERIFIED', metadata={
            'evidence_status': 'VERIFIED', 'raw_reference': {'media_type': 'application/json'},
        })

        self.assertFalse(self.visible(QPlainTextEdit))

    def test_network_diagram_draws_only_explicit_membership_edges(self):
        self.preview.show_node({'kind': 'network', 'name': 'DP 1', 'preview': {
            'columns': ['Устройство'], 'rows': [['Drive 1'], ['Drive 2']],
            'topology': {'nodes': [{'id': 'dp', 'label': 'DP 1'}, {'id': 'drive', 'label': 'Drive 1'}],
                         'edges': [('dp', 'drive'), ('dp', 'missing')]},
        }})

        self.preview.network_mode.setCurrentText('Схема')
        diagram, = self.visible(QGraphicsView)
        items = diagram.scene().items()
        labels = {item.text() for item in items if isinstance(item, QGraphicsSimpleTextItem)}
        self.assertTrue({'DP 1', 'Drive 1'}.issubset(labels))
        self.assertTrue(labels.issubset({'DP 1', 'Drive 1', 'Сеть', 'Устройство'}))
        self.assertNotIn('Drive 2', labels)
        self.assertNotIn('missing', labels)
        self.assertEqual(sum(isinstance(item, QGraphicsLineItem) for item in items), 1)


if __name__ == '__main__':
    unittest.main()
