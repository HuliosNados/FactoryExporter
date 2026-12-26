import qt_cleanup,unittest
from PySide6.QtWidgets import QApplication
class Deferred:
    def __init__(self):self.calls=[]
    def start(self,work,done,failed):self.calls.append((work,done,failed))
class DocumentBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_ignored_late_page_does_not_replace_current_document(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:None);self.addCleanup(widget.close)
        widget._revision='a';widget.render();widget._revision='b';widget.render()
        tasks.calls[0][1]({'pixels':bytes(4),'width':1,'height':1,'stride':4,'format':'BGRX','page_count':1})
        self.assertTrue(widget.image.pixmap().isNull())
    def test_no_automatic_pdf_ocr(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:None);self.addCleanup(widget.close)
        self.assertEqual(tasks.calls,[]);self.assertIn('OCR',widget.ocr.text())
    def test_project_switch_clears_old_pdf_and_stale_mutation_completion(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QTreeWidgetItem
        from PySide6.QtCore import Qt
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:None);self.addCleanup(widget.close)
        widget.refresh('A');widget._revision='old';widget._document='doc';widget.image.setPixmap(QPixmap(5,5))
        item=QTreeWidgetItem(['old']);item.setData(0,Qt.ItemDataRole.UserRole,{'revision_id':'old','document_id':'doc'});widget.tree.addTopLevelItem(item);widget.tree.setCurrentItem(item)
        widget.set_primary();mutation=tasks.calls[-1]
        widget.refresh('B')
        self.assertIsNone(widget._revision);self.assertIsNone(widget._document);self.assertTrue(widget.image.pixmap().isNull());self.assertEqual(widget.tree.topLevelItemCount(),0)
        count=len(tasks.calls);mutation[1](None)
        self.assertEqual(widget.project_id,'B');self.assertEqual(len(tasks.calls),count)
        mutation[2]('old-root-failure');self.assertNotIn('old-root-failure',widget.message.text())
    def test_write_provider_only_for_explicit_mutation_and_root_clear_invalidates_work(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        from PySide6.QtWidgets import QTreeWidgetItem
        from PySide6.QtCore import Qt
        class Docs:
            def __init__(self):self.writes=[]
            def list_documents(self,pid):return []
            def set_primary_revision(self,*args):self.writes.append(args)
        docs=Docs();calls=[];tasks=Deferred()
        widget=DocumentBrowser(tasks,lambda:docs,prepare_documents=lambda:(calls.append('prepare') or docs));self.addCleanup(widget.close)
        widget.refresh('A');tasks.calls[-1][1](tasks.calls[-1][0]());self.assertEqual(calls,[])
        item=QTreeWidgetItem(['doc']);item.setData(0,Qt.ItemDataRole.UserRole,{'revision_id':'r','document_id':'d'});widget.tree.addTopLevelItem(item);widget.tree.setCurrentItem(item)
        widget.set_primary();mutation=tasks.calls[-1];widget.clear_context()
        with self.assertRaises(InterruptedError):mutation[0]()
        self.assertEqual(calls,[]);self.assertEqual(docs.writes,[]);self.assertIsNone(widget.project_id)
    def test_unknown_project_is_human_empty_not_catalog_creation(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        from coordinator.pack_catalog import NotFound
        class Docs:
            def list_documents(self,pid):raise NotFound('CATALOG_ENTITY_NOT_FOUND')
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:Docs());self.addCleanup(widget.close)
        widget.refresh('missing');tasks.calls[-1][1](tasks.calls[-1][0]())
        self.assertIn('Документы ещё не добавлены',widget.message.text())
    def test_modal_import_does_not_attach_old_document_to_new_project(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        from PySide6.QtWidgets import QTreeWidgetItem
        from PySide6.QtCore import Qt
        from unittest.mock import patch
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:None);self.addCleanup(widget.close)
        widget.refresh('A');item=QTreeWidgetItem(['old']);item.setData(0,Qt.ItemDataRole.UserRole,{'document_id':'old-doc'});widget.tree.addTopLevelItem(item);widget.tree.setCurrentItem(item)
        def choose(*args):widget.refresh('B');return ('chosen.pdf','PDF')
        with patch('factory_desktop.ui.document_browser.QFileDialog.getOpenFileName',side_effect=choose):widget.import_pdf(True)
        self.assertEqual(widget.project_id,'B');self.assertEqual(len(tasks.calls),2)
    def test_corrupt_backend_is_not_silently_displayed_as_empty(self):
        from factory_desktop.ui.document_browser import DocumentBrowser
        from coordinator.pack_catalog import CatalogError
        class Docs:
            def list_documents(self,pid):raise CatalogError('CATALOG_CORRUPT')
        tasks=Deferred();widget=DocumentBrowser(tasks,lambda:Docs());self.addCleanup(widget.close);widget.refresh('A')
        with self.assertRaisesRegex(CatalogError,'CATALOG_CORRUPT'):tasks.calls[-1][0]()
if __name__=='__main__':unittest.main()
