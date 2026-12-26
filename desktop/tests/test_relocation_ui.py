import qt_cleanup,unittest
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from unittest.mock import patch

class Deferred:
    def __init__(self):self.calls=[]
    def start(self,work,done,failed):self.calls.append((work,done,failed))

class RelocationUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def make(self):
        from factory_desktop.ui.library_relocation import LibraryRelocation
        tasks=Deferred();widget=LibraryRelocation(tasks,SimpleNamespace(root='C:/Old'),lambda version:[],lambda target:None,lambda cat:None);self.addCleanup(widget.close);return widget,tasks
    def test_copy_cannot_start_before_plan_is_verified(self):
        widget,tasks=self.make();widget.target.setText('C:/New');widget.start_copy();self.assertEqual(tasks.calls,[])
    def test_changing_target_discards_late_plan(self):
        widget,tasks=self.make();widget.target.setText('C:/New');widget.prepare_plan();widget.target.setText('C:/Other')
        tasks.calls[0][1]({'version_count':1,'file_count':1,'bytes':1,'document_count':0,'index_count':0})
        self.assertFalse(widget.copy_button.isEnabled())

if __name__=='__main__':unittest.main()
