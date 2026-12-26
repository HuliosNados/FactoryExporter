"""New UI-focused cases. Run on Windows with the desktop environment."""
import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from factory_desktop.ui.index_selection import IndexSelection,format_page_range,page_range
from factory_desktop.ui.engineering_browser import EngineeringBrowser
from factory_desktop.ui.pack_transfer import ClickChoice
from test_engineering_browser import Deferred

class ManualUXTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def browser(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        tasks=Deferred();browser=EngineeringBrowser(Path(temp.name),tasks);self.addCleanup(browser.close);return browser
    def version(self,key,date,primary=False,blocked=False):
        return dict(receipt_sha256=key,exported_at=date,is_primary=primary,raw_marker={'state':'FAILED','reason':'Bad marker'} if blocked else {})
    def selection(self,defaults=()):
        versions=[self.version('bad','2026-11-22',True,True),self.version('latest','2026-11-21'),self.version('old','2026-11-20')]
        dialog=IndexSelection([dict(project_pack_id='p1',display_name='A',versions=versions,documents=[dict(document_id='d',display_name='D',revisions=[dict(revision_id='r',created_at='2026-11-21',page_count=30)])]),dict(project_pack_id='p2',display_name='B',versions=[self.version('only','2026-11-20',True)])],defaults=defaults)
        self.addCleanup(dialog.close);return dialog
    def test_initial_catalogue_and_single_active_tab(self):
        b=self.browser();self.assertIs(b.stack.currentWidget(),b.catalogue)
        self.assertEqual([button.isChecked() for button in b.library_tabs],[True,False,False])
        b.show_transfer();b.show_transfer();self.assertEqual([button.isChecked() for button in b.library_tabs],[False,True,False])
    def test_index_reopens_without_losing_sources(self):
        b=self.browser();chosen=[{'project_pack_id':'p','receipt_sha256':'raw'}];b._index_choices=chosen
        with patch.object(b,'_select_index_sources') as selection:
            b.show_library_index();selection.assert_not_called()
            b.choose_library_index_sources();self.assertEqual(selection.call_args.args[1],chosen)
            b.show_catalogue();b.show_library_index();self.assertEqual(b._index_choices,chosen)
    def test_select_all_and_latest_never_check_failed_marker(self):
        d=self.selection();d.select_all();self.assertEqual({x.get('receipt_sha256') for x in d.choices()},{None,'latest','old','only'})
        d.select_latest();self.assertEqual({x.get('receipt_sha256') for x in d.choices()},{None,'latest','only'})
        d.select_primary();self.assertEqual(d.choices(),[{'project_pack_id':'p2','receipt_sha256':'only'}])
    def test_page_range_restored_when_reopening_dialog(self):
        d=self.selection([dict(project_pack_id='p1',revision_id='r',pages=[0,1,2,6])]);self.assertEqual(d.choices(),[dict(project_pack_id='p1',revision_id='r',pages=[0,1,2,6])]);self.assertEqual(page_range(format_page_range(range(500)),500),list(range(500)))
    def test_policy_wheel_is_ignored(self):
        from unittest.mock import Mock
        combo=ClickChoice();self.addCleanup(combo.close);combo.addItems(['one','two']);event=Mock();combo.wheelEvent(event);event.ignore.assert_called_once();self.assertEqual(combo.currentIndex(),0)
