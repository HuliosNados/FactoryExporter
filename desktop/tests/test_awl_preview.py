"""Проверки полного пути от записи RAW до сплошного просмотра AWL, LAD и FBD."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from factory_desktop.services import preview
from factory_desktop.services.awl import Status
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import RawPreview, prepare_artifact
from factory_desktop.ui.theme import stylesheet


class DiagramPreviewTests(unittest.TestCase):
    """Проверить границы чтения, автоматический CP1251/1252 Classic, поток сетей и темы."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        roots = patch.object(preview, 'APPROVED_ARTIFACT_ROOTS', (self.root,))
        roots.start()
        self.addCleanup(roots.stop)

    def member(self, name, text, *, symbol='', program='A'):
        """Создать разрешённый синтетический файл блока, вернуть только запись RAW."""
        path = self.root / name
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return dict(id=path.stem, name=path.stem, owner='cpu', software_id=program,
                    project_id='p', path=str(path), metadata={'block_symbol': symbol})

    def test_only_selected_program_and_matched_declarations_supply_pins(self):
        raw = self.member('OB1.awl', 'NETWORK\nCALL "Valve" (Go := #m, OK := #q); NOP 0;\n'
                          'NETWORK\nA "State".On; = #q;')
        interface = 'FUNCTION_BLOCK "Valve"\nVAR_INPUT\nGo : BOOL;\nEND_VAR\nVAR_OUTPUT\nOK : BOOL;\nEND_VAR\nBEGIN\n'
        good = self.member('FB5.awl', interface, symbol='Valve')
        foreign = self.member('FB6.awl', interface, symbol='Valve', program='B')
        other = self.member('FC2.awl', 'FUNCTION "Unrelated" : VOID', symbol='Unrelated')
        db = self.member('DB9.awl', 'DATA_BLOCK "State"\nSTRUCT\nOn : BOOL; // <ok>\nEND_STRUCT;\nBEGIN\n',
                         symbol='State')
        with patch('factory_desktop.services.awl.preview.preview_raw', wraps=preview.preview_raw) as reader:
            model = prepare_artifact(raw, siblings=(foreign, other, good, db))['awl_model']
        self.assertEqual([call.args[0]['name'] for call in reader.call_args_list], ['FB5', 'DB9'])
        self.assertEqual([pin.direction for pin in model.networks[0].calls[0].pins], ['IN', 'OUT'])
        self.assertEqual(model.networks[1].symbols, (('"State".On', 'DB9 · <ok>'),))
        for peers in ((foreign,), (dict(foreign, software_id='A'), good)):
            self.assertFalse(prepare_artifact(raw, siblings=peers)['awl_model'].networks[0].circuits)
        Path(good['path']).write_text(interface.replace('Valve', 'Pump'), encoding='utf-8')
        self.assertFalse(prepare_artifact(raw, siblings=(good,))['awl_model'].networks[0].circuits)

    def test_corrupt_or_unavailable_peers_do_not_hide_original(self):
        raw = self.member('OB1.awl', 'NETWORK\nCALL "Valve" (Go := #a); NOP 0;')
        peer = self.member('FB9.awl', b'bad\x00data', symbol='Valve')
        for sibling in (peer, dict(peer, path=str(self.root / 'FB7.awl'))):
            result = prepare_artifact(raw, siblings=(sibling,))
            self.assertEqual(result['awl_model'].networks[0].status, Status.AMBIGUOUS)
            self.assertIn('Go := #a', result['text'])

    def test_no_diagram_on_opaque_truncated_or_multiblock_source(self):
        text = 'NETWORK\nA #x; = #q;'
        raw = self.member('FC1.awl', text)
        with patch('factory_desktop.ui.raw_preview.MAX_SELECTED_BYTES', len(text) - 1):
            partial = prepare_artifact(raw)
        self.assertTrue(partial['truncated'])
        self.assertNotIn('awl_model', partial)
        for data in (b'raw\x00NETWORK\n', b'\xffNETWORK', 'DATA_BLOCK DB 1\nEND_DATA_BLOCK',
                     text + '\nEND_FUNCTION\n' + text):
            result = prepare_artifact(self.member('FC1.awl', data))
            self.assertNotIn('awl_model', result)
        self.assertTrue(result['text'])
        self.assertIn('diagram_note', result)

    def test_classic_legacy_cp1251_and_cp1252_decode_without_ui_picker(self):
        """Полные блоки STEP 7 в CP1251/CP1252 открываются сразу, а чужие файлы остаются бинарными."""
        ru_bytes = 'FUNCTION FC 1 : VOID\nBEGIN\nNETWORK\nTITLE =Клапан\nA #x; = #q;\nEND_FUNCTION'.encode('cp1251')
        de_bytes = ('ORGANIZATION_BLOCK OB 1\nBEGIN\nNETWORK\nTITLE =Öffnen 20 °C\n'
                    'A #x; = #q;\nEND_ORGANIZATION_BLOCK').encode('cp1252')
        ru_raw = self.member('FC1.awl', ru_bytes)
        de_raw = self.member('OB1.awl', de_bytes)
        ru_result = prepare_artifact(ru_raw)
        de_result = prepare_artifact(de_raw)
        self.assertFalse(ru_result['binary'])
        self.assertFalse(de_result['binary'])
        self.assertEqual(ru_result['awl_model'].networks[0].title, 'Клапан')
        self.assertEqual(de_result['awl_model'].networks[0].title, 'Öffnen 20 °C')
        self.assertEqual(Path(ru_raw['path']).read_bytes(), ru_bytes)
        for path, content in [('FC1.xml', ru_bytes), ('FC1.awl', ru_bytes[:-2]), ('FC1.awl', b'\xff'),
                              ('FC1.awl', ru_bytes.replace(b'#x', b'\x00'))]:
            refused = prepare_artifact(self.member(path, content))
            self.assertTrue(refused['binary'])

    def test_tree_opens_legacy_block_and_peers_and_drops_stale_result(self):
        """Сымитировать отложенный ответ воркера после перехода на другой блок."""
        raw = self.member('OB1.awl', ('ORGANIZATION_BLOCK OB 1\nBEGIN\nNETWORK\nTITLE =Début\n'
                          'CALL "Valve" (Go := #a); NOP 0;\nNETWORK\nA "Tank".Temp; = #q;\n'
                          'END_ORGANIZATION_BLOCK').encode('cp1252'))
        fb = self.member('FB7.awl', ('FUNCTION_BLOCK "Valve"\nVAR_INPUT\nGo : BOOL; // Öffnen\nEND_VAR\n'
                         'BEGIN\nEND_FUNCTION_BLOCK').encode('cp1252'), symbol='Valve')
        db = self.member('DB9.awl', ('DATA_BLOCK "Tank"\nSTRUCT\nTemp : BOOL; // 20 °C\nEND_STRUCT;\n'
                         'BEGIN\nEND_DATA_BLOCK').encode('cp1252'), symbol='Tank')
        tasks = Mock()
        browser = RawBrowser(self.root, tasks)
        self.addCleanup(browser.close)
        self.assertFalse(hasattr(browser.preview, '_awl_encoding'))
        blocks = [dict(kind='block', id=r['id'], name=r['name'], preview=r) for r in (raw, fb, db)]
        program = dict(kind='program', id='A', name='Program', children=blocks)
        browser.set_catalog([dict(id='p', name='P', format='STEP7_CLASSIC')], [raw, fb, db], {'p': [program]})
        self.assertTrue(browser.select_raw('OB1'))
        browser._preview_timer.stop()
        browser._load_preview()
        work, done, _ = tasks.start.call_args.args
        result = work()
        done(result)
        model = browser.preview._logic_view._model
        self.assertEqual(model.networks[0].title, 'Début')
        self.assertEqual(model.networks[0].circuits[0].call.pins[0].direction, 'IN')
        self.assertEqual(model.networks[1].symbols, (('"Tank".Temp', 'DB9 · 20 °C'),))
        self.assertTrue(browser.select_raw('FB7'))
        done(result)
        self.assertTrue(browser.preview._logic_view.isHidden())

    def test_continuous_stream_filter_zoom_hover_and_mode_sync(self):
        """Все сети идут одним вертикальным потоком без полоски выбора сети."""
        source = ('// header\r\n' * 1999 + 'NETWORK\r\nTITLE =Первый\r\nA #go; = #q;\r\n'
                  'NETWORK\r\nTITLE =Переход\r\nJU unknown;\r\n'
                  'NETWORK\r\nTITLE =Пересылка\r\nL #level; T #level; NOP 0;\r\n')
        raw = self.member('FC1.stl', source)
        widget = RawPreview()
        self.addCleanup(widget.close)
        widget.resize(860, 560)
        widget.show()
        widget.show_artifact(raw, prepare_artifact(raw))
        self.app.processEvents()
        view = widget._logic_view
        self.assertFalse(hasattr(view, 'choice'))
        self.assertTrue(widget._awl.isVisible())
        self.assertTrue(view.stream.isHidden())
        self.assertEqual(widget.source_pager.text, source)

        # Переключение в LAD показывает все 3 сети единым вертикальным потоком.
        view.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertTrue(view.stream.isVisible())
        self.assertFalse(widget._awl.isVisible())
        self.assertFalse(widget.source_pager.isVisible())
        sections = view.sections()
        self.assertEqual([s.network.number for s in sections], [1, 2, 3])
        self.assertIsNotNone(sections[0].diagram_host)
        self.assertIsNone(sections[1].diagram_host)
        self.assertIsNotNone(sections[1]._awl_box)
        self.assertIsNotNone(sections[1]._awl_box._highlighter)
        self.assertIn('JU unknown', sections[1]._awl_box.toPlainText())
        # Подсветка синтаксиса встроенного AWL форматирует ключевое слово NETWORK.
        nw_formats = sections[1]._awl_box.document().firstBlock().layout().formats()
        self.assertTrue(nw_formats)
        self.assertIsNotNone(sections[2].diagram_host)

        # Сворачивание и разворачивание отдельной сети и всех сетей сразу.
        full_h = sections[0].height()
        sections[0].toggle_button.click()
        self.app.processEvents()
        self.assertTrue(sections[0].collapsed)
        self.assertLess(sections[0].height(), full_h)
        view.collapse_all_button.click()
        self.app.processEvents()
        self.assertTrue(all(s.collapsed for s in sections))
        view.expand_all_button.click()
        self.app.processEvents()
        self.assertTrue(all(not s.collapsed for s in sections))

        # Фильтр «Только AWL» оставляет в ленте только сеть 2, «Со схемой» — сети 1 и 3.
        view.filter.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual([s.network.number for s in view.sections()], [2])
        view.filter.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual([s.network.number for s in view.sections()], [1, 3])

        # Переключение в FBD перестраивает схемы без всплывающих окон и подсвечивает только повторяющийся операнд.
        QTest.mouseClick(view.tabs, Qt.MouseButton.LeftButton, pos=view.tabs.tabRect(2).center())
        self.app.processEvents()
        extra_windows = [tw for tw in self.app.topLevelWidgets() if tw.isVisible() and tw is not widget]
        self.assertEqual(extra_windows, [])
        third = view.sections()[-1]
        canvas = third.diagram_host.canvas
        self.assertIn('FBD', canvas.svg)
        point = canvas.port_widget_center(0)
        self.assertIsNotNone(point)
        QTest.mouseMove(canvas, point.toPoint())
        self.assertEqual(canvas._operand, '#level')

        # Масштаб меняет высоту схем и возвращается кнопкой 1:1.
        base_h = canvas.height()
        view.zoom_buttons[1].click()
        self.app.processEvents()
        self.assertGreater(canvas.height(), base_h)
        view.zoom_buttons[2].click()
        self.app.processEvents()
        self.assertEqual(canvas.height(), base_h)

        # Переключение обратно в AWL открывает редактор и сбрасывает поток при смене блока без всплывающих окон.
        view.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertTrue(widget._awl.isVisible())
        self.assertEqual(widget._awl.textCursor().block().text(), 'NETWORK')

        widget.source_pager.search.setText('level')
        widget.source_pager.find_next()
        self.assertEqual(view._current_network, 3)

        widget.show_artifact(raw, {'format': 'AWL', 'text': 'BEGIN\nEND_FUNCTION'})
        extra_after_switch = [tw for tw in self.app.topLevelWidgets() if tw.isVisible() and tw is not widget]
        self.assertEqual(extra_after_switch, [])
        self.assertTrue(view.isHidden())
        self.assertEqual(view.sections(), ())
        self.assertTrue(widget._awl.isVisible())

    def test_single_occurrence_numeric_literal_does_not_create_hover_hitbox(self):
        """Одиночная константа в MOVE не подсвечивается, а повторяющийся операнд имеет точный хитбокс."""
        raw = self.member('FC2.awl', 'NETWORK\nL 26215; T #out; NOP 0;\n')
        widget = RawPreview()
        self.addCleanup(widget.close)
        widget.resize(800, 420)
        widget.show()
        widget.show_artifact(raw, prepare_artifact(raw))
        view = widget._logic_view
        view.tabs.setCurrentIndex(1)
        self.app.processEvents()
        canvas = view.sections()[0].diagram_host.canvas
        self.assertTrue(canvas.ensure_rendered())
        self.assertEqual(canvas._ports, [])

    def test_form_feed_in_step7_comment_keeps_line_numbers(self):
        source = 'FUNCTION FC 1 : VOID\r\n//\f\r\nBEGIN\r\nNETWORK\r\nA #x; = #q;\r\nEND_FUNCTION'
        result = prepare_artifact(self.member('FC1.awl', source))
        self.assertEqual(result['text'], source)
        self.assertEqual(result['awl_model'].networks[0].start_line, 4)
        self.assertTrue(prepare_artifact(self.member('FC1.txt', source))['binary'])

    def test_stream_keeps_spacer_hidden_and_updates_across_themes(self):
        """Режим LAD/FBD удерживает нижний спейсер скрытым и перекрашивается во всех темах."""
        raw = self.member('FC1.awl', 'NETWORK\nA #a; = #q;\nNETWORK\nAN #b; S #s;\n')
        widget = RawPreview()
        self.addCleanup(widget.close)
        self.addCleanup(lambda: self.app.setStyleSheet(''))
        widget.resize(840, 520)
        widget.show()
        widget.show_artifact(raw, prepare_artifact(raw))
        self.app.processEvents()
        view = widget._logic_view
        view.tabs.setCurrentIndex(1)
        self.app.processEvents()
        widget._sync_body_spacer()
        self.app.processEvents()
        self.assertTrue(widget._body_spacer.isHidden())
        self.assertGreater(view.stream.height(), 280)
        canvas = view.sections()[0].diagram_host.canvas
        dark_flags = {}
        for name in ('light', 'dark', 'hybrid'):
            self.app.setStyleSheet(stylesheet(name))
            self.app.processEvents()
            self.assertTrue(canvas.ensure_rendered())
            dark_flags[name] = canvas._dark
        self.assertEqual(dark_flags, {'light': False, 'dark': True, 'hybrid': False})
