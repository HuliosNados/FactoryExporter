import tempfile,threading,time,unittest
from pathlib import Path
from coordinator import pdf_engine as engine
from test_pack_documents import pdf_bytes

def many_pages(path,count=1143):
 import pypdfium2
 blank=pypdfium2.PdfDocument(pdf_bytes(''));text=pypdfium2.PdfDocument(pdf_bytes('X3:14 -K12 3123123'))
 document=pypdfium2.PdfDocument.new()
 try:
  if count>1:document.import_pages(blank,[0]*(count-1))
  document.import_pages(text,[0]);document.save(str(path))
 finally:document.close();blank.close();text.close()

class PdfSearchStreamTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name)/'pages.pdf'
 def test_1143_pages_yield_first_progress_lazily_and_find_literal_last_page(self):
  many_pages(self.path);started=time.monotonic();stream=engine.search_pages(self.path,'3123123');first=next(stream)
  self.assertEqual(first['page_index'],0);self.assertFalse(first['text_present']);self.assertIsNone(first['hit'])
  pages=[first,*stream];self.assertEqual(len(pages),1143);self.assertEqual(pages[-1]['page_number'],1143);self.assertTrue(pages[-1]['hit']['rectangles']);self.assertLess(time.monotonic()-started,15)
 def test_page_search_releases_native_lock_before_yield(self):
  many_pages(self.path,4);stream=engine.search_pages(self.path,'-K12');next(stream);done=threading.Event();errors=[]
  def render():
   try:engine.render_page(self.path,3,scale=.1)
   except Exception as error:errors.append(error)
   finally:done.set()
  thread=threading.Thread(target=render,daemon=True);thread.start()
  try:self.assertTrue(done.wait(2),'search monopolized global PDFium lock between pages');self.assertEqual(errors,[])
  finally:stream.close();thread.join(2)
 def test_cancel_stops_at_page_boundary_without_fake_completion(self):
  many_pages(self.path,20);cancel=threading.Event();stream=engine.search_pages(self.path,'X3:14',cancel=cancel.is_set);next(stream);cancel.set()
  with self.assertRaises(InterruptedError):next(stream)

