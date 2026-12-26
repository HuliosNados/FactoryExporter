import qt_cleanup,unittest
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.version_compare import VersionComparison


class Immediate:
    def start(self,work,done,failed):done(work())


class VersionComparePagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_large_diff_can_find_last_change_without_unbounded_editor_text(self):
        old=dict(name='FB1',sha256='a');new=dict(old,sha256='b')
        widget=VersionComparison('.',Immediate(),[old],[new],False);self.addCleanup(widget.close)
        left='\n'.join('old'+str(n) for n in range(8000));right='\n'.join('new'+str(n) for n in range(8000))
        def read(raw,*args,**kwargs):return dict(text=left if raw['sha256']=='a' else right)
        with patch('factory_desktop.ui.version_compare.preview_raw',side_effect=read):widget.select(widget.tree.topLevelItem(0))
        self.assertGreater(widget.pager.page.maximum(),1);self.assertLessEqual(len(widget.diff.toPlainText()),200000)
        widget.pager.search.setText('new7999');widget.pager.find_next();self.assertIn('new7999',widget.diff.toPlainText())
