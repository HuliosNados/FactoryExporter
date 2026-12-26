"""UI kit pilot checks; run in the existing Windows Qt environment."""
import os, unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication, QLabel, QWidget, QVBoxLayout
from PySide6.QtTest import QSignalSpy
from factory_desktop.ui.theme import stylesheet
from factory_desktop.ui.pack_catalogue_view import ProjectLink
from factory_desktop.ui.project_pack_view import ProjectPackView
from factory_desktop.ui.index_browser import IndexBrowser
from test_engineering_browser import Deferred

class UXIteration03(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def test_project_card_open_action_and_status(self):
        row=ProjectLink(dict(display_name='KM5',environment='TIA_PORTAL',version_count=2,completeness='PARTIAL'))
        self.addCleanup(row.close)
        for theme in ('dark','light'):
            row.setStyleSheet(stylesheet(theme));row.resize(700,70);row.show();self.app.processEvents()
            self.assertEqual(row.findChild(QLabel,'kitStatus').text(),'● Частичная')
            self.assertLess(row.open_button.geometry().right(),row.width())
            self.assertGreaterEqual(row.height(),66)
        spy=QSignalSpy(row.activated);row.open_button.click();self.assertEqual(spy.count(),1)
    def test_primary_status_is_separate_with_semantic_tone(self):
        w=ProjectPackView();self.addCleanup(w.close)
        w.set_pack(dict(display_name='PLC',environment='STEP7_CLASSIC',versions=[dict(exported_at='2026-11-12T16:51:00',is_primary=True,receipt_sha256='a')]))
        label=w.findChild(QLabel,'kitStatus');self.assertIsNotNone(label)
        self.assertEqual(label.text(),'● Основная версия');self.assertEqual(label.property('tone'),'primary')
    def test_index_overview_metrics_are_scrollable_when_space_is_limited(self):
        w=IndexBrowser(Deferred(),lambda:None,lambda c:[],lambda c,x:[]);self.addCleanup(w.close)
        w.resize(1000,620);w.show();w.preview_stack.setCurrentIndex(0);w.build_panel.show();self.app.processEvents()
        self.assertIs(w.overview_scroll.widget(),w.overview)
        w.overview_scroll.setFixedHeight(100);self.app.processEvents()
        self.assertGreater(w.overview_scroll.verticalScrollBar().maximum(),0)
        for label in w.metric_values:self.assertGreaterEqual(label.parentWidget().height(),88)
