"""OCR control/sidecar tests. Engine calls are explicit test doubles, not qualification."""
import hashlib,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator import pack_ocr as api
from test_pack_documents import pdf_bytes

class PackOcrTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.parent=Path(self.temp.name)
  self.docs=Documents(initialise(self.parent/'Library'));self.source=self.parent/'source.pdf';self.source.write_bytes(pdf_bytes('SCAN FIXTURE'))
  self.revision=self.docs.import_pdf(self.source);self.rid=self.revision['revision_id'];self.before=self.source.read_bytes()
 def test_missing_engine_is_durable_human_status_and_never_touches_pdf(self):
  self.assertFalse((self.docs.root/'Documents/OCR').exists())
  with patch.object(api,'find_tesseract',return_value=None):job=api.run_ocr(self.docs,self.rid,pages=[0])
  self.assertEqual(job['status'],'ENGINE_UNAVAILABLE');self.assertIn('Tesseract',job['message'])
  self.assertEqual(api.get_job(self.docs,job['job_id'])['status'],'ENGINE_UNAVAILABLE');self.assertEqual(self.source.read_bytes(),self.before)
 def test_explicit_mocked_engine_creates_pinned_derived_text_without_auto_index(self):
  def recognize(engine,image,language,cancel):
   from PySide6.QtGui import QImage
   self.assertEqual(image.read_bytes()[:8],b'\x89PNG\r\n\x1a\n');self.assertFalse(QImage.fromData(image.read_bytes()).isNull());return 'SIMULATED OCR FIXTURE'
  with patch.object(api,'find_tesseract',return_value=Path('fixture-engine.exe')),patch.object(api,'_recognize',side_effect=recognize):job=api.run_ocr(self.docs,self.rid,pages=[0],language='eng')
  self.assertEqual(job['status'],'COMPLETED');result=api.read_result(self.docs,job['job_id'])
  self.assertEqual(result['pages'][0]['text'],'SIMULATED OCR FIXTURE');self.assertEqual(result['source_sha256'],self.revision['sha256'])
  self.assertEqual(self.source.read_bytes(),self.before);self.assertFalse((self.docs.root/'Indexes').exists())
 def test_cancel_and_engine_failure_are_durable_without_success_claim(self):
  cancelled=api.run_ocr(self.docs,self.rid,pages=[0],cancel=lambda:True);self.assertEqual(cancelled['status'],'CANCELLED')
  with patch.object(api,'find_tesseract',return_value=Path('fixture.exe')),patch.object(api,'_recognize',side_effect=RuntimeError('controlled-engine-failure')):failed=api.run_ocr(self.docs,self.rid,pages=[0])
  self.assertEqual(failed['status'],'FAILED');self.assertIn('controlled-engine-failure',failed['message']);self.assertEqual(self.source.read_bytes(),self.before)
 def test_sidecar_and_original_source_pin_are_checked_before_reading_derived_text(self):
  with patch.object(api,'find_tesseract',return_value=Path('fixture.exe')),patch.object(api,'_recognize',return_value='SIMULATED'):job=api.run_ocr(self.docs,self.rid,pages=[0])
  derived=self.docs.root/job['result_reference']['path'];before=derived.read_bytes();derived.write_bytes(b'corrupt')
  with self.assertRaises(ValueError):api.read_result(self.docs,job['job_id'])
  derived.write_bytes(before);self.docs.resolve_revision(self.rid).write_bytes(b'corrupt-pdf')
  with self.assertRaises(ValueError):api.read_result(self.docs,job['job_id'])
 def test_pages_and_language_are_validated_and_no_ocr_runs_on_invalid_request(self):
  with patch.object(api,'find_tesseract',return_value=Path('fixture.exe')),patch.object(api,'_recognize') as engine:
   invalid=api.run_ocr(self.docs,self.rid,pages=[999]);self.assertEqual(invalid['status'],'FAILED');engine.assert_not_called()
  with self.assertRaises(ValueError):api.run_ocr(self.docs,self.rid,pages=[0],language='eng;cmd')

 def test_abandoned_session_keeps_pinned_completed_page_without_claiming_running(self):
  from coordinator.files import atomic_json,read_json
  with patch.object(api,'find_tesseract',return_value=Path('fixture.exe')),patch.object(api,'_recognize',return_value='SIMULATED CHECKPOINT'):job=api.run_ocr(self.docs,self.rid,pages=[0])
  path=self.docs.root/'Documents/OCR'/job['job_id']/'job.json';record=read_json(path)
  record.update(status='RUNNING',owner_session='different-process-session');record.pop('result_reference',None);atomic_json(path,record)
  observed=api.get_job(self.docs,job['job_id']);self.assertEqual(observed['status'],'STATE_UNCONFIRMED')
  result=api.read_result(self.docs,job['job_id']);self.assertEqual(result['pages'][0]['text'],'SIMULATED CHECKPOINT');self.assertEqual(result['status'],'STATE_UNCONFIRMED')
