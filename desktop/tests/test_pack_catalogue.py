import os,time,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QSignalSpy,QTest
from factory_desktop.ui.pack_catalogue import PackCatalogue,SystemEditor
from factory_desktop.ui.pack_catalogue_view import ROLE

def fixtures():
    projects=[dict(project_pack_id=f'p{n}',display_name=f'KM{n}',environment='TIA',version_count=2,size_bytes=100) for n in range(100)]
    systems=[dict(system_id='s1',display_name='КТС-1',member_project_pack_ids=['p5','p63','p90']),
             dict(system_id='s2',display_name='Вентиляция',member_project_pack_ids=['p5']),
             dict(system_id='s3',display_name='Экструзионная линия',member_project_pack_ids=['p2','p10']),
             dict(system_id='s4',display_name='Пустая',member_project_pack_ids=[])]
    return projects,systems

class CatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.w=PackCatalogue();self.w.resize(1000,600);self.w.show();self.addCleanup(self.w.close)
        self.projects,self.systems=fixtures();self.w.set_catalog(self.projects,self.systems)
    def select_system(self, sid):
        """Select a system by its canonical ID, independently of display order."""
        systems = self.w.system_list
        item = next(systems.item(i) for i in range(systems.count()) if systems.item(i).data(ROLE) == sid)
        systems.setCurrentItem(item)

    def test_membership_slices_partition_canonical_projects(self):
        self.assertEqual(self.w.model.rowCount(), 100)
        self.w.slice_list.setCurrentRow(2)
        self.assertEqual(self.w.model.rowCount(), 95)
        self.assertNotIn('KM5', [row['display_name'] for row in self.w.model.rows])
        self.w.slice_list.setCurrentRow(1)
        self.assertEqual(self.w.model.rowCount(), 5)
        self.assertEqual(sum(row['project_pack_id'] == 'p5' for row in self.w.model.rows), 1)

    def test_system_match_shows_full_naturally_sorted_members(self):
        self.w.search.setText('экструзионная')
        self.assertEqual([row['display_name'] for row in self.w.model.rows], ['KM2', 'KM10'])

    def test_duplicate_visual_routes_emit_same_canonical_id(self):
        opened = QSignalSpy(self.w.open_project)
        for sid in ('s1', 's2'):
            self.select_system(sid)
            self.w.project_table.selectRow(0)
            QTest.keyClick(self.w.project_table, Qt.Key.Key_Return)
            self.assertEqual(self.w.selected_route(), ('project', 'p5', sid))
        self.assertEqual(opened.count(), 2)
        self.assertEqual(opened.at(0), ['p5'])
        self.assertEqual(opened.at(1), ['p5'])

    def test_refresh_preserves_selection_and_empty_system_can_be_edited(self):
        self.select_system('s1')
        self.w.project_table.selectRow(0)
        self.w.set_catalog(self.projects, self.systems)
        self.assertEqual(self.w.selected_route(), ('project', 'p5', 's1'))
        self.assertEqual(self.w.project_table.currentIndex().data(ROLE)['project_pack_id'], 'p5')
        self.select_system('s4')
        self.assertEqual(self.w.model.rowCount(), 0)
        self.assertTrue(self.w.system_header.isVisible())
        edited = QSignalSpy(self.w.edit_system)
        from PySide6.QtWidgets import QPushButton
        next(b for b in self.w.system_header.findChildren(QPushButton) if b.text() == 'Изменить').click()
        self.assertEqual(edited.at(0), ['s4'])

    def test_search_is_in_memory_and_context_counts_are_unique(self):
        start=time.perf_counter()
        for _ in range(20):self.w.search.setText('KM5');self.w.search.clear()
        self.assertLess(time.perf_counter()-start,3)
        self.w.search.setText('KM5');self.assertIn('11',self.w.count_label.text())
    def test_create_requires_windows_safe_name_and_member_update_may_be_empty(self):
        d=SystemEditor(self.projects);self.addCleanup(d.close);spy=QSignalSpy(d.save_requested)
        from factory_desktop.ui.pack_catalogue import valid_system_name
        for name in ('','../bad','CON','bad.','bad:name','COM¹','😀'*128):
            self.assertFalse(valid_system_name(name))
            d.name_edit.setText(name);d.submit();self.assertEqual(spy.count(),0)
        d.name_edit.setText('New');d.submit();self.assertEqual(spy.count(),0)
        d.project_list.item(0).setCheckState(Qt.CheckState.Checked);d.submit();self.assertEqual(spy.count(),1)
        self.assertEqual(spy.at(0)[0]['member_project_pack_ids'],['p0'])
        e=SystemEditor(self.projects,existing_system=self.systems[0]);self.addCleanup(e.close);saved=QSignalSpy(e.save_requested)
        for n in range(e.project_list.count()):e.project_list.item(n).setCheckState(Qt.CheckState.Unchecked)
        e.submit();self.assertEqual(saved.at(0)[0]['system_id'],'s1');self.assertEqual(saved.at(0)[0]['member_project_pack_ids'],[])
        e.show_error('Недоступно');self.assertEqual(e.error_label.text(),'Недоступно')

    def test_hidden_selection_is_restored_after_search(self):
        self.select_system('s1')
        self.w.project_table.selectRow(0)
        self.w.search.setText('KM99')
        self.assertFalse(self.w.project_actions.isEnabled())
        self.w.search.clear()
        self.assertEqual(self.w.selected_route(), ('project', 'p5', 's1'))
        self.assertTrue(self.w.project_actions.isEnabled())
