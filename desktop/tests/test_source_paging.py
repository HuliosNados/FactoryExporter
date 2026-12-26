import qt_cleanup,unittest,tempfile
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.raw_preview import RawPreview,prepare_artifact

class SourcePagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_selected_awl_keeps_all_lines_and_last_page_is_reachable(self):
        code=''.join(f'NETWORK // {i}\n' for i in range(8001))
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'FB1.awl';path.write_bytes(code.encode('utf-8'))
            with patch('factory_desktop.services.preview.APPROVED_ARTIFACT_ROOTS',(Path(folder),)):
                prepared=prepare_artifact({'path':str(path)})
        self.assertEqual(prepared['text'],code)
        widget=RawPreview();self.addCleanup(widget.close);widget.show_artifact({'name':'FB1'},prepared)
        self.assertLess(len(widget._awl.toPlainText()),len(code))
        widget.source_pager.page.setValue(widget.source_pager.page.maximum())
        self.assertIn('8000',widget._awl.toPlainText());self.assertGreater(widget._awl.line_offset,0)
    def test_large_single_line_xml_is_paged_and_search_reaches_later_text(self):
        text='<X>'+('a'*600000)+'Needle</X>'
        widget=RawPreview();self.addCleanup(widget.close)
        widget.show_artifact({'name':'FB1'},{'path':'FB1.xml','format':'XML','text':text,'truncated':False})
        self.assertLessEqual(len(widget._text.toPlainText()),200000)
        widget.source_pager.search.setText('Needle');widget.source_pager.find_next()
        self.assertIn('Needle',widget._text.toPlainText())
        self.assertGreater(widget.source_pager.page.value(),1)
        widget.source_pager.clear();widget.source_pager.show_page()
        self.assertEqual(widget.source_pager.page.maximum(),1);self.assertEqual(widget._text.toPlainText(),'')

if __name__=='__main__':unittest.main()
