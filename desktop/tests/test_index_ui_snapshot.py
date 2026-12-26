import qt_cleanup,unittest,copy
from unittest.mock import patch
from PySide6.QtWidgets import QApplication

class Deferred:
    def __init__(self):self.calls=[]
    def start(self,work,done,failed):self.calls.append((work,done,failed))

class IndexUiSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_build_uses_frozen_choices_when_user_changes_selection_before_worker_starts(self):
        from factory_desktop.ui.index_browser import IndexBrowser
        tasks=Deferred();choices=[{'project_pack_id':'old'}];seen=[]
        def prepare(snapshot):seen.extend(snapshot);return object()
        widget=IndexBrowser(tasks,lambda:None,lambda catalog,snapshot:snapshot,lambda catalog,selected:[],
            prepare_catalog=prepare,selection_snapshot=lambda:copy.deepcopy(choices));self.addCleanup(widget.close)
        widget.build_index();choices[:]=[{'project_pack_id':'new'}]
        with patch('coordinator.pack_index.build_index',return_value={}):tasks.calls[0][0]()
        self.assertEqual(seen,[{'project_pack_id':'old'}])
