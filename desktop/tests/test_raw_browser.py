import qt_cleanup
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtWidgets import QApplication

from factory_desktop.ui.raw_browser import RawBrowser, NODE_ROLE
from factory_desktop.workers.tasks import Tasks


class RawBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_machine_topology_preserves_project_boundaries_and_unlinked_devices(self):
        browser = RawBrowser(Path('.'), Tasks())
        projects = [{'id': pid, 'name': name, 'machine': 'MachineA'} for pid, name in
                    [('a', 'PLC A'), ('b', 'PLC B')]]
        topology = {'nodes': [{'id': 'pn', 'label': 'PROFINET', 'kind': 'network'},
                              {'id': 'device', 'label': 'G120', 'kind': 'device'},
                              {'id': 'cp', 'label': 'CP 343-1', 'kind': 'device'}],
                    'edges': [('pn', 'device')]}
        artifacts = {p['id']: [{'id': 'networks', 'name': 'Сети', 'kind': 'network',
                               'preview': {'topology': topology}}] for p in projects}
        browser.set_catalog(projects, [], artifacts)
        machine = browser.model.item(0)
        overview = browser._nodes[machine.data(NODE_ROLE)]['preview']['topology']
        self.assertEqual([group['title'] for group in overview['groups']], ['PLC A', 'PLC B'])
        self.assertEqual(overview['groups'][0]['edges'], [('pn', 'device')])
        self.assertEqual(overview['groups'][1]['nodes'][-1]['label'], 'CP 343-1')
        self.assertEqual(browser._nodes[machine.child(0).data(NODE_ROLE)]['preview']['topology'],
                         topology)
        browser.close()

    def test_machine_tree_orders_tables_before_numbered_blocks_and_retains_selection(self):
        with TemporaryDirectory() as directory:
            browser = RawBrowser(Path(directory), Tasks())
            project = {'id': 'project', 'name': 'PlantA', 'machine': 'Самостоятельный проект',
                       'path': r'C:\Projects\NS VS01 Line01\NS01 PLC\source.s7p', 'format': 'STEP7_CLASSIC'}
            raw = {'id': 'OB1', 'project_id': project['id'], 'name': 'OB1',
                   'owner': 'cpu-a', 'software_id': 'program-a'}
            browser.set_catalog([project], [raw])
            self.assertTrue(browser.select_raw('OB1'))

            blocks = [{'kind': 'block', 'id': name, 'name': name,
                       'preview': dict(raw, id=name, name=name)}
                      for name in ('DB10', 'FC2', 'DB2', 'OB1', 'FB1')]
            program = {'kind': 'program', 'id': 'program-a', 'name': 'Программа ПЛК', 'children': [
                *blocks, {'kind': 'table', 'id': 'xref', 'name': 'Кросс-референс',
                          'preview': {'title': 'Кросс-референс', 'columns': ['Адрес'], 'rows': [['M0.0']]}}
            ]}
            cpu = {'kind': 'controller', 'id': 'cpu-a', 'name': 'CPU 315', 'children': [program]}
            browser.set_catalog([project], [raw], {project['id']: [cpu]})
            machine = browser.model.item(0)
            self.assertEqual(machine.text(), 'VS01')
            self.assertEqual(machine.child(0).text(), 'НС01 · PlantA')
            program_item = machine.child(0).child(0).child(0)
            self.assertEqual([program_item.child(i).text() for i in range(program_item.rowCount())],
                             ['Кросс-референс', 'OB1', 'FB1', 'FC2', 'DB2', 'DB10'])
            self.assertEqual(browser.selected_raw()['id'], 'OB1')
            browser.search.setText('DB10')
            self.assertEqual(browser.proxy.rowCount(), 1)
            browser.search.setText('Несуществующий объект')
            self.assertEqual(browser.proxy.rowCount(), 0)
            browser.close()
