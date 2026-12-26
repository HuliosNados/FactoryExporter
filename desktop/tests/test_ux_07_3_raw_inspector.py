"""Offscreen acceptance for the RAW tree filters and artifact header."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import qt_cleanup
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton

from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import RawPreview, check_artifact_hash
from factory_desktop.ui.window import MainWindow
from test_raw_lazy_ui import Deferred


def _node(kind, identifier, name, *children, **fields):
    """Build a synthetic tree entry without reading an export."""
    return dict(kind=kind, id=identifier, name=name, children=list(children), **fields)


def _labels(model, parent=None):
    """Collect labels on all materialized levels of the filtered tree."""
    rows = model.rowCount() if parent is None else model.rowCount(parent)
    labels = set()
    for row in range(rows):
        index = model.index(row, 0) if parent is None else model.index(row, 0, parent)
        if index.data():
            labels.add(index.data())
        labels.update(_labels(model, index))
    return labels


class RawInspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_chips_classify_classic_nodes_and_combine_with_text_search(self):
        browser = RawBrowser(Path('.'), Deferred())
        self.addCleanup(browser.close)
        artifacts = {
            'classic': [
                _node('controller', 'control', 'Controller fixture',
                      _node('program', 'program', 'Программа',
                            _node('block', 'fc', 'FC42 Match')),
                      _node('network', 'network', 'Сеть Match',
                            _node('device', 'drive', 'SINAMICS Match'))),
                _node('group', 'panel', 'Панели', _node('table', 'tag', 'Tag Match')),
            ]
        }
        browser.set_catalog([dict(id='classic', name='Classic fixture')], [], artifacts)
        self.assertTrue(browser.type_chips['Все'].isChecked())
        self.assertEqual(list(browser.type_chips), ['Все', 'PLC', 'HW', 'HMI', 'Drive'])
        browser.search.setText('Match')
        expected = {
            'Все': {'FC42 Match', 'Сеть Match', 'SINAMICS Match', 'Tag Match'},
            'PLC': {'FC42 Match'},
            'HW': {'Сеть Match'},
            'HMI': {'Tag Match'},
            'Drive': {'Сеть Match', 'SINAMICS Match'},
        }
        for chip, leaves in expected.items():
            with self.subTest(chip=chip):
                browser.type_chips[chip].click()
                visible = _labels(browser.proxy)
                self.assertEqual(visible & expected['Все'], leaves)
                self.assertIn('Classic fixture', visible)
                self.assertEqual(sum(b.isChecked() for b in browser.type_chips.values()), 1)
        self.assertIn('Controller fixture', _labels(browser.proxy))
        browser.search.setText('FC42')
        self.assertEqual(browser.proxy.rowCount(), 0)
        browser.type_chips['PLC'].click()
        self.assertIn('FC42 Match', _labels(browser.proxy))
        browser.search.clear()
        for chip, leaves in expected.items():
            with self.subTest(type_only=chip):
                browser.type_chips[chip].setChecked(True)
                self.assertEqual(_labels(browser.proxy) & expected['Все'], leaves)
        browser.search.setText('Сеть')
        self.assertIn('SINAMICS Match', _labels(browser.proxy))

    def test_hw_chip_keeps_cpu_stations_under_hardware_configuration(self):
        """Hardware stations with CPU in their name remain visible under HW."""
        browser = RawBrowser(Path('.'), Deferred())
        self.addCleanup(browser.close)
        stations = [
            _node('controller', 'im', 'IM- PN/DP On Board',
                  preview={'title': 'IM- PN/DP On Board', 'racks': [{'name': 'Rack 0', 'children': []}]}),
            _node('controller', 'cpu317', 'CPU 317 PN/DP',
                  preview={'title': 'CPU 317 PN/DP', 'racks': [{'name': 'Rack 0', 'children': []}]}),
            _node('controller', 'cpuf', 'CPU-F IM SAFETY',
                  preview={'title': 'CPU-F IM SAFETY', 'racks': [{'name': 'Rack 0', 'children': []}]}),
        ]
        artifacts = {
            'classic': [
                _node('hardware', 'hw', 'Аппаратная конфигурация', *stations),
                _node('program', 'prog', 'Программы', _node('block', 'fc1', 'FC1')),
            ]
        }
        browser.set_catalog([dict(id='classic', name='Classic fixture')], [], artifacts)
        browser.type_chips['HW'].click()
        root = browser.proxy.index(0, 0)
        browser.view.expand(root)
        hw_branch = browser.proxy.index(0, 0, root)
        browser.view.expand(hw_branch)
        visible = _labels(browser.proxy)
        for name in ('IM- PN/DP On Board', 'CPU 317 PN/DP', 'CPU-F IM SAFETY'):
            self.assertIn(name, visible)
        self.assertNotIn('FC1', visible)

    def test_tia_metadata_disambiguates_generic_tree_entries(self):
        browser = RawBrowser(Path('.'), Deferred())
        self.addCleanup(browser.close)
        native_types = {
            'PLC': 'Siemens.Engineering.SW.Blocks.PlcFb',
            'HW': 'Siemens.Engineering.HW.Device',
            'HMI': 'Siemens.Engineering.Hmi.Screen.Screen',
            'Drive': 'Siemens.Engineering.HW.DriveObject',
        }
        records = [
            dict(id=kind, name=f'Artifact {i}', project_id='tia', metadata=dict(tia_native_type=native))
            for i, (kind, native) in enumerate(native_types.items())
        ]
        browser.set_catalog([dict(id='tia', name='TIA fixture', format='TIA_PORTAL')], records)
        for record in records:
            with self.subTest(chip=record['id']):
                browser.type_chips[record['id']].click()
                browser.search.setText('Artifact')
                self.assertTrue(browser.select_raw(record['id']))
                self.assertIs(browser.selected_raw(), record)
                visible = _labels(browser.proxy)
                self.assertEqual({name for name in visible if name.startswith('Artifact ')}, {record['name']})

    def test_chips_preserve_lazy_expansion_and_filter_loaded_children(self):
        tasks = Deferred()
        browser = RawBrowser(Path('.'), tasks)
        self.addCleanup(browser.close)
        programs = _node('programs', 'programs', 'Программы', lazy={'kind': 'programs'})
        unknown = _node('group', 'pending', 'Deferred fixture', lazy={'kind': 'synthetic'})
        browser.set_component_loader(lambda spec: {'children': [
            _node('block', 'fc', 'FC42'), _node('device', 'd', 'Инвертор fixture'),
        ]})
        browser.set_catalog([dict(id='p', name='Project fixture')], [], {'p': [programs, unknown]})
        root = browser.proxy.index(0, 0)
        browser.view.expand(root)
        before = set(browser._expanded)
        browser.type_chips['Drive'].click()
        root = browser.proxy.index(0, 0)
        self.assertTrue(browser.view.isExpanded(root))
        self.assertEqual(_labels(browser.proxy), {'Project fixture', 'Deferred fixture', 'Загрузка…'})
        browser.search.setText('Absent fixture')
        self.assertEqual(browser.proxy.rowCount(), 0)
        browser.search.clear()
        root = browser.proxy.index(0, 0)
        self.assertFalse(tasks.calls)
        pending = browser.proxy.index(0, 0, root)
        self.assertTrue(browser.proxy.hasChildren(pending))
        browser.view.expand(pending)
        self.assertEqual(len(tasks.calls), 1)
        work, done, _, _ = tasks.calls[0]
        done(work())
        self.assertIn('Инвертор fixture', _labels(browser.proxy))
        self.assertNotIn('FC42', _labels(browser.proxy))
        browser.type_chips['Все'].click()
        self.assertLessEqual(before, browser._expanded)
        self.assertIn('FC42', _labels(browser.proxy))

    def _window(self):
        """Open the actual RAW page against a synthetic workspace."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        workspace = Path(temporary.name)
        window = MainWindow(workspace, auto_load=False)
        self.addCleanup(window.close)
        window.show_page(2)
        window.engineering_browser.stack.setCurrentWidget(window.raw_browser)
        window.show()
        return window, workspace

    def test_header_actions_verify_and_reset_across_selection_and_preview_load(self):
        window, workspace = self._window()
        browser = window.raw_browser
        preview = browser.preview
        path = workspace / 'fixture.awl'
        payload = b'NETWORK\n'
        path.write_bytes(payload)
        project = dict(id='p', name='Project fixture')
        raw = dict(id='raw', project_id='p', name='FC42', path=str(path),
                   sha256=hashlib.sha256(payload).hexdigest())
        folder = _node('controller', 'cpu', 'Controller fixture',
                       _node('block', raw['id'], raw['name'], preview=raw))
        browser.set_catalog([project], [raw], {'p': [folder]})
        browser.select_node(folder)
        self.assertTrue(window.raw_hash_button.isHidden())
        self.assertFalse(window.raw_check_button.isEnabled())
        self.assertIs(window.raw_hash_button, preview.raw_hash_button)
        self.assertIs(window.raw_check_button, preview.raw_check_button)
        page_layout = window.engineering_browser.parentWidget().layout()
        self.assertFalse(any(isinstance(page_layout.itemAt(i).layout(), QHBoxLayout)
                             for i in range(page_layout.count())))

        with patch.object(window, 'tasks', Deferred()) as tasks, \
                patch('factory_desktop.ui.window.show_text') as notify, \
                patch('factory_desktop.services.preview.APPROVED_ARTIFACT_ROOTS', (workspace,)):
            self.assertTrue(browser.select_raw('raw'))
            self.assertTrue(window.raw_hash_button.isVisible())
            self.assertTrue(window.raw_check_button.isEnabled())
            self.assertEqual(preview.receipt_badge.objectName(), 'statusPill')
            self.assertEqual(preview.receipt_badge.property('tone'), 'neutral')
            window.raw_hash_button.click()
            self.assertEqual(preview.receipt_badge.property('tone'), 'running')
            work, done, _, _ = tasks.calls[-1]
            done(work())
            self.assertEqual(preview.receipt_badge.text(), 'SHA-256 OK')
            self.assertEqual(preview.receipt_badge.property('tone'), 'ready')
            notify.assert_called_once()
            preview.show_artifact(raw, {'format': 'AWL', 'text': 'NETWORK\n'})
            self.assertEqual(preview.receipt_badge.text(), 'SHA-256 OK')

            path.write_bytes(b'changed\n')
            window.raw_hash_button.click()
            work, done, _, _ = tasks.calls[-1]
            done(work())
            self.assertEqual(preview.receipt_badge.text(), 'SHA-256 не совпал')
            self.assertEqual(preview.receipt_badge.property('tone'), 'error')
            window.raw_hash_button.click()
            work, done, _, _ = tasks.calls[-1]
            browser.select_node(folder)
            self.assertFalse(preview.receipt_badge.isVisible())
            browser.select_raw('raw')
            done(work())
            self.assertEqual(preview.receipt_badge.property('tone'), 'neutral')
            self.assertEqual(notify.call_count, 2)

            window.snapshot = {'projects': [dict(id='other', name='A fixture'), project], 'raws': [raw]}
            window.raw_check_button.click()
            self.assertEqual(window.pages.currentIndex(), 4)
            self.assertEqual(window.check_project.currentData()['id'], project['id'])
            self.assertEqual(window.check_raw.currentData(), raw['id'])

    def test_hash_without_comparison_digest_is_not_reported_as_matched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'fixture.awl'
            path.write_bytes(b'NETWORK\n')
            with patch('factory_desktop.services.preview.APPROVED_ARTIFACT_ROOTS', (root,)):
                tone, caption, _ = check_artifact_hash({}, {'path': str(path)}, workspace=root)
        self.assertEqual((tone, caption), ('partial', 'Нет SHA-256'))

    def test_tia_heading_keeps_receipt_status_when_switching_views(self):
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.show()
        raw = dict(name='Screen fixture', path='fixture.xml', metadata=dict(tia_native_type='Hmi.Screen'))
        preview.show_artifact(raw, dict(format='XML', text='<Screen/>', smart={'fields': []}))
        preview.set_hash_status('ready', 'SHA-256 OK')
        preview._tia_xml.click()
        self.assertTrue(preview._tia_header.isVisible())
        self.assertTrue(preview.raw_hash_button.isVisible())
        self.assertEqual(preview.receipt_badge.text(), 'SHA-256 OK')
        self.assertEqual(preview._tia_header_meta.toolTip(), 'XML · 1 строка · только чтение')
        self.assertTrue(preview._source_tools.isHidden())
        preview._tia_engineering.click()
        self.assertEqual(preview.receipt_badge.property('tone'), 'ready')

    def test_receipt_hash_checks_binary_payload_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.bin'
            payload = b'\x00\xff'
            path.write_bytes(payload)
            raw = dict(path=str(path), metadata={'pack_library_root': directory})
            member = (path, hashlib.sha256(payload).hexdigest(), len(payload))
            with patch('factory_desktop.services.pack_payloads.verify_portable_member', return_value=member):
                self.assertEqual(check_artifact_hash({}, raw, workspace=path.parent)[:2],
                                 ('ready', 'SHA-256 OK'))
                path.write_bytes(b'\x00\x01')
                self.assertEqual(check_artifact_hash({}, raw, workspace=path.parent)[:2],
                                 ('error', 'SHA-256 не совпал'))

    def test_controls_fit_both_themes_at_minimum_and_regular_window_sizes(self):
        window, workspace = self._window()
        browser = window.raw_browser
        preview = browser.preview
        raw = dict(id='raw', project_id='p', name='SyntheticLongObjectName' * 24,
                   path=str(workspace / 'fixture.awl'))
        browser.set_catalog([dict(id='p', name='Project fixture')], [raw])
        self.assertTrue(browser.select_raw(raw['id']))
        # Keep the header under test independent of the lazy preview timer.
        browser._preview_timer.stop()
        for theme in ('dark', 'light'):
            window.set_theme(theme)
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    window.resize(width, height)
                    self.app.processEvents()
                    self.assertTrue(browser._chip_strip.isHidden())
                    self.assertEqual((window.width(), window.height()), (width, height))
                    self.assertIn('…', preview._title.text())
                    self.assertEqual(preview._title.toolTip(), raw['name'])
                    for control in (preview.receipt_badge, window.raw_hash_button, window.raw_check_button):
                        self.assertTrue(control.isVisible())
                        self.assertTrue(preview.rect().contains(control.mapTo(preview, control.rect().bottomRight())))
                    left = preview.parentWidget().widget(0)
                    for control in (browser.search, browser.view, browser.count):
                        self.assertTrue(left.isAncestorOf(control))
                        self.assertTrue(control.isVisible())
                        self.assertTrue(left.rect().contains(control.mapTo(left, control.rect().bottomRight())))
                    self.assertEqual(browser.view.indentation(), 12)
                    self.assertLessEqual(browser.search.height(), 40)

                    preview.show_artifact(raw, dict(format='AWL', text='NETWORK\n' * 49))
                    self.app.processEvents()
                    self.assertTrue(preview._source_tools.isHidden())
                    self.assertEqual(preview._kind.toolTip(), 'AWL · 49 строк · только чтение')
                    self.assertLessEqual(preview._raw_actions.mapTo(preview, preview._raw_actions.rect().center()).y(),
                                         preview._kind.mapTo(preview, preview._kind.rect().bottomLeft()).y())
                    pager = preview.source_pager
                    self.assertTrue(pager.isVisible())
                    self.assertLessEqual(pager.height(), 44)
                    self.assertEqual((pager.previous.width(), pager.page.width(), pager.next.width()),
                                     (28, 54, 28))
                    controls = (pager.search, pager.count, pager.page, *pager.findChildren(QPushButton))
                    for control in controls:
                        self.assertTrue(control.isVisible())
                        self.assertTrue(pager.rect().contains(control.geometry()))
                        self.assertLessEqual(abs(control.geometry().center().y() - pager.rect().center().y()), 2)

    def test_source_pager_copies_the_entire_source_when_showing_a_later_page(self):
        """Find a match on page two and copy both pages through the pager button."""
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.show()
        first = 'NETWORK\n'
        text = first + 'TAIL MARKER\n'
        preview.show_artifact(dict(name='FC42'), dict(
            format='AWL', text=text, source_pages=[(0, len(first), 1), (len(first), len(text), 2)],
        ))
        pager = preview.source_pager
        pager.search.setText('TAIL')
        pager.search.returnPressed.emit()
        self.assertEqual(pager.page.value(), 2)
        self.assertEqual(preview._awl.textCursor().selectedText(), 'TAIL')
        self.assertEqual(pager.count.text(), 'Стр. 2 / 2 · стр. 2')
        copy = next(button for button in pager.findChildren(QPushButton) if button.text() == 'Копировать')
        self.assertEqual(copy.toolTip(), 'Копировать весь исходник')
        copy.click()
        self.assertEqual(self.app.clipboard().text(), text)

    def test_starter_files_branch_with_topology_does_not_enable_hw_chip(self):
        """Expanding STARTER archive files (e.g. TOPOLOGY.json) keeps the chip strip hidden."""
        browser = RawBrowser(Path('.'), Deferred())
        self.addCleanup(browser.close)
        artifacts = {
            'starter': [
                _node('drive', 'drive1', 'Drive_01', drive_identity='Drive_01'),
                _node('drive', 'files', 'Исходные файлы и XML',
                      _node('drive', 'reports', 'Отчёты STARTER',
                            _node('block', 'topo', 'TOPOLOGY.json',
                                  preview={'id': 'topo', 'name': 'TOPOLOGY.json'}))),
            ]
        }
        browser.set_catalog([dict(id='starter', name='DriveProject', format='STARTER')], [], artifacts,
                            pack_display_name='DriveProject')
        self.assertTrue(browser._chip_strip.isHidden())
        self.assertTrue(browser.type_chips['HW'].isHidden())

    def test_short_network_table_fits_rows_and_omits_empty_optional_columns(self):
        """Short tables end right after their rows and hide completely empty optional columns."""
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.resize(980, 700)
        preview.show()
        topology = {
            'title': '',
            'nodes': [
                {'id': 'cpu', 'label': 'CPU 315', 'role': 'controller', 'protocol': ''},
                *[{'id': f'd{i}', 'label': f'Node_{i}', 'role': 'device', 'protocol': 'PROFINET'} for i in range(4)],
            ],
            'edges': [],
        }
        preview.show_node({'kind': 'network', 'id': 'pn', 'name': 'PROFINET',
                           'preview': {'title': 'PROFINET', 'topology': topology}})
        preview.network_mode.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(preview._table.model().columns, ['Устройство', 'Протокол', 'Тип'])
        self.assertLess(preview._table.height(), 260)
        self.assertFalse(preview._body_spacer.isHidden())

    def test_tia_switch_stays_compact_and_skips_redundant_tagtable_name_card(self):
        """TIA view switch stays compact and redundant single-row Name cards are hidden on tables."""
        from factory_desktop.services.tia_smart import parse_document

        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.resize(980, 700)
        preview.show()
        tag_xml = ('<Document><SW.Tags.PlcTag><AttributeList>'
                   '<Name>STOP</Name><DataTypeName>Bool</DataTypeName><LogicalAddress>%I0.3</LogicalAddress>'
                   '</AttributeList></SW.Tags.PlcTag></Document>')
        raw_tag = {'id': 't1', 'name': 'STOP · PlcTag', 'path': 'C:/sealed/stop.xml',
                   'metadata': {'tia_inventory_status': 'VERIFIED', 'tia_native_type': 'Siemens.Engineering.SW.Tags.PlcTag'}}
        preview.show_artifact(raw_tag, {'format': 'XML', 'text': tag_xml, 'path': raw_tag['path'],
                                        'smart': parse_document(tag_xml, raw_tag['metadata']['tia_native_type'])})
        self.app.processEvents()
        self.assertLessEqual(preview._tia_switch.height(), 44)
        self.assertFalse(preview._body_spacer.isHidden())

        table_xml = ('<Document><SW.Tags.PlcTagTable><AttributeList><Name>IO_Tags</Name></AttributeList>'
                     '<ObjectList><SW.Tags.PlcTag><AttributeList><Name>RUN</Name><LogicalAddress>%I0.0</LogicalAddress>'
                     '<DataTypeName>Bool</DataTypeName></AttributeList></SW.Tags.PlcTag></ObjectList>'
                     '</SW.Tags.PlcTagTable></Document>')
        raw_tbl = {'id': 'tt1', 'name': 'IO_Tags · PlcTagTable', 'path': 'C:/sealed/io.xml',
                   'metadata': {'tia_inventory_status': 'VERIFIED', 'tia_native_type': 'Siemens.Engineering.SW.Tags.PlcTagTable'}}
        preview.show_artifact(raw_tbl, {'format': 'XML', 'text': table_xml, 'path': raw_tbl['path'],
                                        'smart': parse_document(table_xml, raw_tbl['metadata']['tia_native_type'])})
        self.app.processEvents()
        self.assertTrue(preview._cards.isHidden())
        self.assertLessEqual(preview._tia_switch.height(), 44)

    def test_empty_rack_hides_rail_and_selected_module_panel(self):
        """Empty station racks render a compact notice instead of a blank rail and empty module box."""
        preview = RawPreview()
        self.addCleanup(preview.close)
        preview.resize(980, 700)
        preview.show()
        preview.show_node({'kind': 'station', 'id': 'st1', 'name': 'Controller_1',
                           'preview': {'title': 'Controller_1', 'racks': [{'name': 'Rack_0', 'children': []}]}})
        self.app.processEvents()
        self.assertTrue(preview.rack_diagram.properties.isHidden())
        self.assertLess(preview.rack_diagram.rack_blocks.height(), 120)
