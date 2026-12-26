"""Index UI kit and build-panel layout; requires Qt (Windows or offscreen)."""
import os, unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.index_browser import IndexBrowser
from factory_desktop.ui.index_selection import IndexSelection
from factory_desktop.ui.theme import stylesheet
from factory_desktop.ui.ui_kit import MetricCard
from test_engineering_browser import Deferred

class UXIteration04(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def make(self):
        b=IndexBrowser(Deferred(),lambda:None,lambda c:[],lambda c,x:[])
        self.addCleanup(b.close);return b
    def test_creation_metrics_use_approved_card_and_preserve_counts(self):
        b=self.make();b.set_available_projects(136);b.set_selection_count(4,3,4,0)
        for theme in ('dark','light'):
            b.setStyleSheet(stylesheet(theme));b.resize(1100,700);b.show();self.app.processEvents()
            self.assertTrue(b.build_dialog.isHidden());b.new_snapshot.click()
            self.assertTrue(b.build_dialog.isVisible())
            self.assertEqual([v.text() for v in b.selection_metrics],['136','3','4'])
            self.assertTrue(all(isinstance(v.parentWidget(),MetricCard) for v in b.selection_metrics))
            self.assertTrue(all(b.build_dialog.isAncestorOf(v) for v in b.selection_metrics))
            b.build_dialog.reject()
    def test_build_closes_dialog_and_uses_one_progress_track(self):
        b=self.make();b.show();b.new_snapshot.click();b.build.click();run=b._build_run
        self.assertTrue(b.build_dialog.isHidden());self.assertFalse(b.source_progress.isHidden());self.assertTrue(b.bar.isHidden())
        b.show_progress(dict(run=run,stage='read',sources_done=2,sources_total=5,name='PLC · RAW',objects=17))
        self.assertEqual(b.source_progress.value(),2);self.assertTrue(b.bar.isHidden());self.assertIn('17',b.object_progress.text())
        b.show_progress(dict(run=run,stage='write',processed=15,total=20))
        self.assertTrue(b.source_progress.isHidden());self.assertFalse(b.bar.isHidden());self.assertEqual(b.bar.value(),15)
        b.stop.click();self.assertFalse(b.progress_detail.isHidden());self.assertIn('отмена',b.progress_detail.text())
        b.set_busy(False);self.assertTrue(b.build_panel.isHidden());self.assertTrue(b.build_dialog.isHidden())
        b.new_snapshot.click();self.assertTrue(b.build_dialog.isVisible())
    def test_compact_result_dismisses_without_changing_snapshot(self):
        b=self.make();b.snapshots.blockSignals(True);b.snapshots.addItem('Existing','old');b.snapshots.blockSignals(False)
        b._show_build_result('Снимок готов');self.assertFalse(b.build_result_panel.isHidden())
        b.dismiss_result.click();self.assertTrue(b.build_result_panel.isHidden());self.assertEqual(b.snapshots.currentData(),'old')
    def test_source_summary_counts_and_blocked_version_remains_unselectable(self):
        projects=[dict(project_pack_id='p',display_name='PLC',versions=[dict(receipt_sha256='a',exported_at='2026-11-21',is_primary=True),dict(receipt_sha256='b',exported_at='2026-11-20',raw_marker=dict(state='FAILED',reason='sha'))],documents=[])]
        w=IndexSelection(projects);self.addCleanup(w.close);w.select_all()
        self.assertEqual(w.choices(),[dict(project_pack_id='p',receipt_sha256='a')]);self.assertIn('RAW: 1',w.summary.text());self.assertIn('недоступно: 1',w.summary.text())
        w.tree.collapseAll();w.tree.expandAll();self.assertEqual(w.choices(),[dict(project_pack_id='p',receipt_sha256='a')])
