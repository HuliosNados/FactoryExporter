"""Pure/PDFium regression for one-pass fit rendering (without Qt)."""
import tempfile
import unittest
from pathlib import Path

from coordinator import pdf_engine


class OnePassPdfFitTests(unittest.TestCase):
    def test_fit_scale_width_window_rotation_clamps(self):
        self.assertEqual(pdf_engine._fit_scale(600,800,(624,824),'width',0),1.0)
        self.assertEqual(pdf_engine._fit_scale(600,800,(624,424),'window',0),0.5)
        self.assertEqual(pdf_engine._fit_scale(600,800,(824,624),'width',90),1.0)
        self.assertEqual(pdf_engine._fit_scale(600,800,(824,324),'window',90),0.5)
        self.assertEqual(pdf_engine._fit_scale(600,800,(30000,30000),'window',0),4)
        self.assertEqual(pdf_engine._fit_scale(600,800,(5,5),'window',0),.05)

    def test_invalid_viewport_is_explicit_not_implicit(self):
        for bad in ((0,800), (float('nan'),900), (800,), '800x900'):
            with self.subTest(bad=bad), self.assertRaises(pdf_engine.PdfError):
                pdf_engine._fit_scale(600,800,bad,'window',0)

    def test_real_pdfium_uses_fit_before_allocating_raster(self):
        if not pdf_engine.available():self.skipTest('PDFium not installed')
        from test_pack_documents import pdf_bytes
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'safety_view_test.pdf'
            path.write_bytes(pdf_bytes('PDF VIEWER FIT TEST'))
            first=pdf_engine.render_page(path,0,fit_mode='window',viewport=(324,124))
            self.assertEqual(first['render_scale'],.5)
            self.assertEqual(tuple(first['page_size']),(300.0,200.0))
            self.assertEqual((first['width'],first['height']),(150,100))
            turned=pdf_engine.render_page(path,0,rotation=90,fit_mode='width',viewport=(224,324))
            self.assertEqual(turned['render_scale'],1.0)
            self.assertEqual((turned['width'],turned['height']),(200,300))

if __name__=='__main__':unittest.main()
