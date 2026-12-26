"""Targeted Qt regression cases for the approved Iteration 02 UX. Windows/offscreen."""
import os, unittest, tempfile
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from factory_desktop.ui.index_browser import IndexBrowser
from factory_desktop.ui.engineering_browser import EngineeringBrowser
from factory_desktop.ui.pack_transfer import PackTransfer
from test_engineering_browser import Deferred

class UXIteration02(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def test_selection_and_snapshot_controls_are_separate(self):
        b=IndexBrowser(Deferred(),lambda:None,lambda c:[],lambda c,x:[]);self.addCleanup(b.close)
        self.assertIs(b.build.parentWidget(),b.choose_sources.parentWidget())
        self.assertIs(b.snapshots.parentWidget(),b.activate.parentWidget())
        self.assertIsNot(b.build.parentWidget(),b.activate.parentWidget())
        b.set_available_projects(135);b.set_selection_count(4,3,3,1)
        self.assertEqual([x.text() for x in b.selection_metrics],['135','3','4'])
        self.assertIn('PDF-редакций: 1',b.selection_info.text());self.assertFalse(b.activate.isEnabled())
    def test_existing_index_entry_does_not_force_source_dialog(self):
        with tempfile.TemporaryDirectory() as d:
            w=EngineeringBrowser(Path(d),Deferred());self.addCleanup(w.close)
            w._catalog=object();w._packs={'p':{}}
            with patch.object(w.index_browser,'refresh') as refresh,patch.object(w,'choose_library_index_sources') as chooser:
                w.show_library_index();refresh.assert_called_once();chooser.assert_not_called()
                on_empty=refresh.call_args.kwargs['on_empty'];on_empty();on_empty();chooser.assert_called_once()
    def test_export_empty_and_compact_result(self):
        b=PackTransfer(Deferred(),lambda:None,lambda x:None,lambda c,v:[]);self.addCleanup(b.close)
        b.refresh([dict(project_pack_id='p',display_name='PLC',versions=[],version_count=1)],[])
        self.assertFalse(b.export.isEnabled());self.assertIn('Выберите',b.export_summary.text())
        b.export_tree.topLevelItem(0).setCheckState(0,Qt.CheckState.Checked);self.assertTrue(b.export.isEnabled())
        b._begin();self.assertFalse(b.progress_panel.isHidden());b.finished('Архив сохранён',archive='test.zip',summary='test.zip · 1 проект')
        self.assertTrue(b.progress_panel.isHidden());self.assertFalse(b.result_panel.isHidden());self.assertEqual(b.result_summary.text(),'test.zip · 1 проект');self.assertTrue(b.export.isEnabled())
        b.dismiss_result.click();self.assertTrue(b.result_panel.isHidden())
    def test_index_progress_counts_and_ignores_old_events(self):
        b=IndexBrowser(Deferred(),lambda:None,lambda c:[],lambda c,x:[]);self.addCleanup(b.close)
        b.build_index();run=b._build_run
        self.assertEqual(b.bar.maximum(),0)
        b.show_progress(dict(run=run,stage='read',sources_done=1,sources_total=3,name='PLC · RAW',objects=17))
        self.assertEqual(b.source_progress.value(),1);self.assertEqual(b.source_progress.maximum(),3);self.assertIn('17',b.object_progress.text())
        b.show_progress(dict(run=run-1,stage='write',processed=99,total=100));self.assertIn('17',b.object_progress.text())
        b.show_progress(dict(run=run,stage='write',processed=20,total=100));self.assertEqual(b.bar.value(),20);self.assertIn('20 / 100',b.object_progress.text())
        b.set_busy(False);self.assertTrue(b.build_panel.isHidden());self.assertFalse(b.timer.isActive())
