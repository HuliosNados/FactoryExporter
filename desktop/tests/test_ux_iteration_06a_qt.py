"""Manual/Windows offscreen regression: document catalogue after UX 06a."""
import os, unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from test_document_browser import Deferred
from factory_desktop.ui.document_browser import DocumentBrowser


class Docs:
    def list_documents(self,pid=None):
        return [dict(document_id='elec',display_name='Электросхемы KM5'),
                dict(document_id='drive',display_name='Приводной механизм')]
    def get_category(self,did):
        return dict(category='ELECTRICAL' if did=='elec' else 'DRIVES',subcategory='Главная' if did=='elec' else '')
    def get_primary_document(self,*args,**kwargs):
        return dict(document_id='elec') if args and args[-2:] == ('ELECTRICAL','Главная') else None
    def list_revisions(self,did):
        base='KM5_2026.pdf' if did=='elec' else 'SINAMICS_G120.pdf'
        return [dict(document_id=did,revision_id=did+'-rev',source_name=base,created_at='2026-11-22',page_count=3,size_bytes=10240)]
    def list_links(self,did):
        return [dict(project_pack_id='A',primary_revision_id=did+'-rev')]


class DocumentCatalogueQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.tasks=Deferred();self.w=DocumentBrowser(self.tasks,lambda:Docs());self.addCleanup(self.w.close)
        self.w.refresh('A',owner_name='KM5');work,ready,_=self.tasks.calls[-1];ready(work())
    def test_metadata_category_filter_and_revision_expansion(self):
        self.assertEqual(self.w.catalog_scope.text(),'Project Pack: KM5')
        self.assertEqual(self.w.tree.topLevelItemCount(),2)
        self.w.category_filter.setCurrentIndex(self.w.category_filter.findData('ELECTRICAL'))
        self.assertEqual(self.w.catalog_count.text(),'Документов: 1 / 2  ·  редакций: 1')
        item=self.w.tree.topLevelItem(0);self.assertFalse(item.isHidden())
        self.w.tree.setCurrentItem(item);self.assertTrue(self.w.open_document.isEnabled())
        self.assertIn('Привязок: 1',self.w.document_detail_meta.text())
        self.w.revisions_button.click();self.assertTrue(item.isExpanded())
        self.assertEqual(item.child(0).text(2),'2026-11-22 · основная')
    def test_filename_search_and_filter_work_together_without_writing(self):
        self.w.catalog_search.setText('SINAMICS')
        self.assertTrue(self.w.tree.topLevelItem(0).isHidden())
        self.assertFalse(self.w.tree.topLevelItem(1).isHidden())
        self.w.category_filter.setCurrentIndex(self.w.category_filter.findData('ELECTRICAL'))
        self.assertIn('Документов: 0 / 2',self.w.catalog_count.text())
        self.assertEqual(len(self.tasks.calls),1)
    def test_980_width_is_not_constrained_by_catalogue_controls(self):
        self.w.resize(980,740);self.w.show();self.app.processEvents()
        self.assertLessEqual(self.w.minimumSizeHint().width(),980)


if __name__=='__main__':unittest.main()
