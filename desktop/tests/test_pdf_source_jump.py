import qt_cleanup,unittest
from PySide6.QtWidgets import QApplication

class Deferred:
    def __init__(self):self.calls=[]
    def start(self,work,done,failed):self.calls.append((work,done,failed))

class PdfSourceJumpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_requested_revision_and_page_open_after_metadata_arrives(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:None);self.addCleanup(widget.close)
        widget.refresh('p',open_revision_id='r',page_index=2)
        tasks.calls[0][1]([({'document_id':'d','display_name':'Diagram'},[{'document_id':'d','revision_id':'r','source_name':'Diagram.pdf','created_at':'2026-11-21','page_count':4}],[])])
        self.assertEqual(widget._revision,'r');self.assertEqual(widget.page.value(),3);self.assertEqual(len(tasks.calls),2)
