"""Receipt-backed RAW block labels, unavailable sources, and AWL rendering."""

import csv
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import qt_cleanup
import test_raw_lazy_parity as fixtures
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QTextCharFormat, QTextFormat
from PySide6.QtWidgets import QApplication, QLabel

from coordinator import files
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.theme import stylesheet
from test_raw_artifacts import nodes
from test_raw_lazy_ui import Deferred


_CPU_SYMBOLS = 'source/controllers/cpu/programs/one/SYMBOL_TABLE.asc'
_DERIVED_SYMBOLS = 'derived/SYMBOLS_PARSED.csv'


def _asc(symbol, address, comment=''):
    return f'126,{symbol:24}{address:12}{"":10}{comment}\n'


def _visible_labels(widget):
    return {label.text() for label in widget.findChildren(QLabel) if label.isVisible()}


class ClassicBlockTreeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fixture = fixtures.RawLazyParityTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture.f
        self.symbols = self.f.output / _CPU_SYMBOLS
        self.symbols.write_text(_asc('PumpReady', 'FC  01', 'Fixture comment')
                                + _asc('F_Count_DINT', 'FB014'), encoding='utf-16')

    def load(self, selected):
        pack, version, library = selected
        eager = load_saved_version(self.f.workspace, pack, version, [], library)
        lazy = self.fixture.component(selected, {'kind': 'programs'})
        return eager, lazy

    def assert_block_parity(self, eager, lazy):
        def block_leaves(roots):
            return {node['id']: node for node in nodes(roots) if node['kind'].startswith('block')}

        roots = eager['artifacts'][eager['projects'][0]['id']]
        actual = block_leaves(lazy['children'])
        self.assertEqual(block_leaves(roots), actual)
        self.assertEqual(eager['raws'], lazy['raws'])
        return actual

    def test_pinned_symbol_labels_apply_in_both_paths_and_stay_scoped(self):
        self.fixture.reseal()
        for portable in (False, True):
            with self.subTest(portable=portable):
                eager, lazy = self.load(self.fixture.selected(portable))
                blocks = self.assert_block_parity(eager, lazy)
                self.assertEqual(sorted(node['name'] for node in blocks.values()),
                                 ['FC1', 'FC1', 'FC1 · PumpReady'])
                leaf = next(node for node in blocks.values() if node['name'].endswith('PumpReady'))
                raw = leaf['preview']
                self.assertEqual(raw['name'], 'FC1')
                self.assertEqual(raw['metadata']['block_symbol'], 'PumpReady')
                self.assertEqual(raw['metadata']['block_comment'], 'Fixture comment')
                original = next(row for row in eager['raws'] if row['id'] == raw['id'])
                self.assertEqual((raw['path'], raw['sha256']), (original['path'], original['sha256']))

    def test_empty_asc_uses_only_the_matching_verified_derived_rows(self):
        self.symbols.write_text('', encoding='utf-16')
        (self.f.output / 'source/controllers/drive/programs/two/SYMBOL_TABLE.asc').write_text(
            _asc('FC1', 'FC001'), encoding='utf-16')
        self.f.write_csv(_DERIVED_SYMBOLS, [
            dict(SourceFile=r'controllers\cpu\programs\one\SYMBOL_TABLE.asc', Address='FC01',
                 Symbol='DerivedPump', Comment='From the same program'),
            dict(SourceFile=r'other\controllers\cpu\programs\one\SYMBOL_TABLE.asc', Address='FC1',
                 Symbol='WrongScope', Comment=''),
            dict(SourceFile=r'controllers\drive\programs\two\SYMBOL_TABLE.asc', Address='FC1',
                 Symbol='WrongTable', Comment=''),
        ])
        self.fixture.reseal()
        selected = self.fixture.selected()
        before, lazy = self.load(selected)
        leaves = self.assert_block_parity(before, lazy)
        self.assertEqual(sorted(node['name'] for node in leaves.values()),
                         ['FC1', 'FC1', 'FC1 · DerivedPump'])
        eager_roots = before['artifacts'][before['projects'][0]['id']]
        eager_program, lazy_program = (next(node for node in nodes(roots) if node['name'] == 'S7 Program')
                                       for roots in (eager_roots, lazy['children']))
        eager_table, = [node for node in eager_program['children'] if node['name'] == 'Таблица символов']
        lazy_tables = [node for node in lazy_program['children'] if 'символ' in node['name'].lower()]
        self.assertEqual(len(lazy_tables), 1)
        lazy_table = lazy_tables[0]
        self.assertEqual(lazy_table['name'], eager_table['name'])
        self.assertEqual(self.fixture.component(selected, lazy_table['lazy_preview'])['preview'],
                         eager_table['preview'])

        derived = self.f.output / _DERIVED_SYMBOLS
        self.overwrite_same_size(derived)
        after = self.fixture.component(selected, {'kind': 'programs'})
        self.assertFalse(any('DerivedPump' in node['name'] for node in nodes(after['children'])))

    @staticmethod
    def overwrite_same_size(path):
        before = path.stat()
        path.write_bytes(b' ' * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    def test_lazy_cache_revalidates_asc_even_with_same_size_and_write_time(self):
        def recorded_path(path):
            return '\\\\?\\' + str(path) if os.name == 'nt' and path == self.symbols else str(path)

        self.fixture.reseal(recorded_path)
        selected = self.fixture.selected()
        spec = {'kind': 'programs'}
        first = self.fixture.component(selected, spec)
        self.assertTrue(any(node['name'] == 'FC1 · PumpReady' for node in nodes(first['children'])))
        self.overwrite_same_size(self.symbols)
        second = self.fixture.component(selected, spec)
        self.assertEqual([node['name'] for node in nodes(second['children']) if node['kind'] == 'block'],
                         ['FC1', 'FC1', 'FC1'])

    def test_address_normalization_accepts_quoted_classic_asc_addresses(self):
        self.symbols.write_text(_asc('PumpReady', '"FC  01"'), encoding='utf-16')
        self.fixture.reseal()
        eager, lazy = self.load(self.fixture.selected())
        leaves = self.assert_block_parity(eager, lazy)
        self.assertIn('FC1 · PumpReady', [node['name'] for node in leaves.values()])

    def test_rejected_symbol_path_keeps_valid_blocks_without_reusing_cached_labels(self):
        self.fixture.reseal()
        selected = self.fixture.selected()
        _, before = self.load(selected)
        self.assertIn('FC1 · PumpReady', [node['name'] for node in nodes(before['children'])])
        no_links = files.no_links

        def reject_symbol_member(path):
            if Path(path) == self.symbols:
                raise ValueError('REPARSE_PATH')
            return no_links(path)

        # Exercise path rejection independently of the host's symlink privileges.
        with patch.object(files, 'no_links', side_effect=reject_symbol_member):
            eager, lazy = self.load(selected)
        leaves = self.assert_block_parity(eager, lazy)
        self.assertEqual([node['name'] for node in leaves.values()], ['FC1', 'FC1', 'FC1'])

    def add_unavailable_statuses(self):
        path = self.f.output / 'BLOCK_EXPORT_STATUS.csv'
        with path.open(encoding='utf-16', newline='') as stream:
            rows = [dict(row, Language='AWL') for row in csv.DictReader(stream)]
        for program, block, status, language in (
            ('one', 'FB14', 'PROTECTED', 'AWL'),
            ('one', 'FB2', 'MANUAL_REQUIRED_TRUNCATED_SOURCE', 'AWL'),
            ('one', 'OB9', 'NOT_FOUND', ''),
            ('one', 'DB3', 'RECOVERY_TIMEOUT', 'AWL'),
            ('one', 'SFB4', 'SKIPPED_SYSTEM', ''),
            ('empty', 'FB7', 'MANUAL_REQUIRED_SCL_SOURCE_UNAVAILABLE', 'SCL'),
        ):
            rows.append(dict(rows[0], ProgramInstanceId=program, Block=block, Status=status,
                             Language=language, Bytes='0'))
        self.f.write_csv(path.name, rows)
        self.fixture.reseal()

    def test_unavailable_blocks_are_visible_but_do_not_increase_the_file_count(self):
        self.add_unavailable_statuses()
        expected = {'FB14 · F_Count_DINT · Защищён', 'FB2 · Неполный', 'OB9 · Не найден',
                    'DB3 · Нет AWL', 'SFB4 · Системный', 'FB7 · Нет SCL'}
        for portable in (False, True):
            with self.subTest(portable=portable):
                selected = self.fixture.selected(portable)
                eager, lazy = self.load(selected)
                blocks = self.assert_block_parity(eager, lazy)
                unavailable = [node for node in blocks.values() if node['kind'] == 'block_unavailable']
                self.assertEqual({node['name'] for node in unavailable}, expected)
                self.assertTrue(all(not node['preview'].get('path') for node in unavailable))
                self.assertEqual(len(lazy['raws']), 3)
                pack, version, library = selected
                deferred = load_saved_version(self.f.workspace, pack, version, [], library, lazy=True)
                self.assertEqual(deferred['projects'][0]['raw_count'], 3)
                program = next(node for node in nodes(lazy['children'])
                               if node['name'] == 'Metadata-only program')
                self.assertIn('FB7 · Нет SCL', [node['name'] for node in program['children']])
                fields = dict(next(node['preview']['fields'] for node in unavailable
                                   if node['name'] == 'DB3 · Нет AWL'))
                self.assertIn('RECOVERY_TIMEOUT', fields['Статус выгрузки'])

    def test_tree_search_sorts_addresses_and_opens_the_unavailable_card(self):
        self.add_unavailable_statuses()
        pack, version, library = self.fixture.selected()
        deferred = load_saved_version(self.f.workspace, pack, version, [], library, lazy=True)
        tasks = Deferred()
        browser = RawBrowser(self.f.workspace, tasks)
        self.addCleanup(browser.close)
        browser.resize(1000, 620)
        browser.show()
        browser.set_component_loader(lambda spec: self.fixture.component((pack, version, library), spec))
        browser.set_catalog(deferred['projects'], deferred['raws'], deferred['artifacts'])
        browser.search.setText('F_Count_DINT')
        work, done, _, _ = tasks.calls[0]
        done(work())
        key = next((key for key, node in browser._nodes.items() if node['name'].startswith('FB14 ·')), None)
        self.assertIsNotNone(key)
        node = browser._nodes[key]
        browser.type_chips['PLC'].click()
        self.assertTrue(browser.select_node(node))
        self.assertIn('Know-How Protect', browser.view.currentIndex().data(Qt.ItemDataRole.ToolTipRole))
        self.assertIsNotNone(browser.view.currentIndex().data(Qt.ItemDataRole.ForegroundRole))
        self.assertEqual(browser.selected_raw(), {})
        self.assertTrue(browser.preview.raw_hash_button.isHidden())
        self.assertTrue(browser.preview.raw_check_button.isHidden())
        labels = _visible_labels(browser.preview)
        self.assertTrue({'Блок', 'Символ', 'Язык', 'Статус выгрузки',
                         'Почему исходник недоступен', 'Что можно сделать'} <= labels)
        self.assertTrue(any('COM API Siemens' in label for label in labels))
        browser.search.setText('FB14')
        self.assertTrue(browser.select_node(node))
        browser.search.clear()
        parent = browser.view.currentIndex().parent()
        labels = [browser.proxy.index(row, 0, parent).data() for row in range(browser.proxy.rowCount(parent))]
        self.assertEqual([label.split(' · ', 1)[0] for label in labels if label.startswith(
            ('OB', 'FB', 'FC', 'DB', 'SFB'))], ['OB9', 'FB2', 'FB14', 'FC1', 'DB3', 'SFB4'])

        raw = next(raw for raw in browser._available_raws.values() if raw['owner'] == 'cpu')
        self.assertTrue(browser.select_raw(raw['id']))
        browser._load_preview()
        work, done, _, _ = tasks.calls[-1]
        done(work())
        self.assertEqual(browser.preview._title.accessibleName(), 'FC1 · PumpReady')


class SourcePresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def preview(self):
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.resize(780, 520)
        preview.show()
        return preview

    def test_awl_formats_network_directive_types_labels_and_instructions(self):
        text = 'FUNCTION FC 1 : VOID\nNETWORK 1\nFlag: BOOL;\n_101: L 4 // DINT\n'
        preview = self.preview()
        for theme, colors in (
            ('dark', ('#5eead4', '#7dd3fc', '#2dd4bf', '#f0abfc', '#a5b4fc', '#fbbf24', '#86efac')),
            ('light', ('#005f56', '#1d4ed8', '#0f766e', '#7e22ce', '#4338ca', '#b45309', '#15803d')),
        ):
            with self.subTest(theme=theme):
                preview.setStyleSheet(stylesheet(theme))
                preview.show_artifact({'name': 'FC1'}, {'format': 'AWL', 'text': text})
                editor = preview._awl

                def token_format(line, token):
                    block = editor.document().findBlockByNumber(line)
                    start = block.text().index(token)
                    return next((QTextCharFormat(span.format) for span in block.layout().formats()
                                 if span.start <= start < span.start + span.length), None)

                tokens = [(1, 'NETWORK'), (0, 'FUNCTION'), (2, 'BOOL'), (3, '_101:'),
                          (3, 'L'), (3, '4'), (3, '// DINT')]
                for (line, token), ink in zip(tokens, colors):
                    fmt = token_format(line, token)
                    self.assertIsNotNone(fmt, token)
                    self.assertEqual(fmt.foreground().color().name(), ink, token)
                self.assertEqual(token_format(1, 'NETWORK').fontWeight(), QFont.Weight.Bold)

    def test_source_pager_retains_full_width_bands_during_search_and_retheme(self):
        preview = self.preview()
        first = 'NETWORK 1\nNETWORK 2\n'
        second = 'NETWORK 3\r\nTITLE = Пример 😀\r\nM001: L #Needle\r\n'
        text = first + second
        preview.setStyleSheet(stylesheet('dark'))
        preview.show_artifact({'name': 'FC1'}, dict(format='AWL', text=text,
                              source_pages=[(0, len(first), 1), (len(first), len(text), 3)]))
        pager, editor = preview.source_pager, preview._awl

        def selections():
            return [selection for selection in editor.extraSelections()
                    if selection.format.boolProperty(QTextFormat.Property.FullWidthSelection)]

        self.assertEqual([band.cursor.blockNumber() for band in selections()], [0, 1])
        pager.search.setText('Needle')
        pager.find_next()
        self.assertEqual(pager.page.value(), 2)
        for theme, color in (('dark', '#163a49'), ('light', '#e0f2f1')):
            with self.subTest(theme=theme):
                preview.setStyleSheet(stylesheet(theme))
                self.app.processEvents()
                band, = selections()
                self.assertEqual(band.cursor.blockNumber(), 0)
                self.assertEqual(band.format.background().color().name(), color)
                self.assertIn('Needle', [s.cursor.selectedText() for s in editor.extraSelections()])
                self.assertEqual(editor.textCursor().selectedText(), 'Needle')
        pager.previous.click()
        self.assertEqual(len(selections()), 2)
        self.assertEqual(len(editor.extraSelections()), 2)

    def test_tia_and_binary_fallbacks_explain_what_is_available(self):
        native = 'Siemens.Engineering.SW.Blocks.PlcFb'
        raw = dict(name='Tia fixture', id='fixture', project_id='tia', format='BIN', size=48,
                   metadata=dict(tia_native_type=native, tia_inventory_status='VERIFIED'))
        browser = RawBrowser(Path('.'), Deferred())
        self.addCleanup(browser.close)
        browser.resize(1000, 620)
        browser.show()
        browser.set_catalog([dict(id='tia', name='TIA', format='TIA_PORTAL')], [raw])
        self.assertTrue(browser.select_raw(raw['id']))
        labels = '\n'.join(_visible_labels(browser.preview))
        self.assertIn('описи TIA', labels)
        self.assertIn(native, labels)
        self.assertIn('BIN', labels)
        self.assertIn('48 байт', labels)
        self.assertTrue(browser.preview.raw_hash_button.isHidden())
        browser.preview.show_artifact(dict(raw, path='fixture.bin'), dict(binary=True, size=48, format='BIN'))
        labels = '\n'.join(_visible_labels(browser.preview))
        self.assertIn('бинарн', labels.lower())
        self.assertIn(native, labels)
        self.assertIn('48 байт', labels)
