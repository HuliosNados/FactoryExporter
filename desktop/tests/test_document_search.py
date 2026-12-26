import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator import pack_ocr
from test_pack_documents import pdf_bytes

class DocumentSearchTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name);self.cat=initialise(self.path/'Library');self.pid=self.cat.register_project('A','TIA',{'fixture':'A'})['project_pack_id'];self.docs=Documents(self.cat)
  source=self.path/'a.pdf';source.write_bytes(pdf_bytes('X3:14 -K12 I0.3'));self.rev=self.docs.import_pdf(source,project_ids=[self.pid]);self.rid=self.rev['revision_id']
 def test_selected_pdf_and_project_search_literal_symbols_no_auto_ocr(self):
  with patch.object(pack_ocr,'run_ocr',side_effect=AssertionError('automatic OCR')):
   result=self.docs.search_text('X3:14',revision_id=self.rid)
   self.assertEqual(len(result['hits']),1);self.assertEqual(result['hits'][0]['source'],'EMBEDDED_TEXT')
   self.assertTrue(result['hits'][0]['rectangles']);self.assertEqual(len(self.docs.search_text('-K12',project_id=self.pid)['hits']),1)
  self.assertFalse((self.docs.root/'Documents/OCR').exists())
 def test_prior_manual_ocr_search_verifies_job_and_result_provenance(self):
  with patch.object(pack_ocr,'find_tesseract',return_value=Path('fixture.exe')),patch.object(pack_ocr,'_recognize',return_value='SIMULATED OCR MATCH'):
   job=pack_ocr.run_ocr(self.docs,self.rid,pages=[0])
  hits=self.docs.search_text('OCR MATCH',revision_id=self.rid)['hits'];self.assertEqual(len(hits),1);hit=hits[0]
  self.assertEqual(hit['source'],'MANUAL_OCR');self.assertEqual(hit['rectangles'],[]);self.assertEqual(hit['job_id'],job['job_id']);self.assertEqual(hit['source_sha256'],self.rev['sha256'])
  self.docs.verify_search_hit(hit)
  from coordinator.files import read_json,atomic_json
  path=self.docs.root/f"Documents/OCR/{job['job_id']}/job.json";record=read_json(path);record['language']='changed';atomic_json(path,record)
  with self.assertRaises(ValueError):self.docs.verify_search_hit(hit)
 def test_highlight_maps_real_pdf_coordinates_after_rotation(self):
  hit=self.docs.search_text('X3:14',revision_id=self.rid)['hits'][0]
  for rotation in (0,90,180,270):
   boxes=self.docs.highlight_rectangles(hit,scale=1.0,rotation=rotation);self.assertTrue(boxes)
   self.assertTrue(all(box[2]>box[0] and box[3]>box[1] for box in boxes))

