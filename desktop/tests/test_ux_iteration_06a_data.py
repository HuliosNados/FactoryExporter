"""Iteration 06a catalogue filtering/labels; no GUI dependencies."""
import unittest
from factory_desktop.ui.document_catalog_presentation import matches_document, document_details


class DocumentCataloguePresentationTests(unittest.TestCase):
    def setUp(self):
        self.document = dict(display_name='КМ5. Электросхема', category='ELECTRICAL',
                             category_label='Электрика / Главная', subcategory='Главная',
                             _ux_link_count=2, is_primary_document=True,
                             primary_revision_id='rev-002')
        self.revisions = [dict(source_name='KM5_2025.pdf'), dict(source_name='KM5_2026_FINAL.pdf')]

    def test_searches_name_category_subcategory_and_revision_filename(self):
        for term in ('электросхема', 'ЭЛЕКТРИКА', 'главная', 'final', '2025'):
            with self.subTest(term=term):
                self.assertTrue(matches_document(term, None, self.document, self.revisions))
        self.assertFalse(matches_document('гидравлика', None, self.document, self.revisions))

    def test_category_filter_is_strict_and_search_is_combined(self):
        self.assertTrue(matches_document('final', 'ELECTRICAL', self.document, self.revisions))
        self.assertFalse(matches_document('final', 'DRIVES', self.document, self.revisions))
        self.assertFalse(matches_document('missing', 'ELECTRICAL', self.document, self.revisions))
        self.assertTrue(matches_document('  ', 'ELECTRICAL', self.document, self.revisions))

    def test_empty_and_incomplete_metadata_remain_safe(self):
        self.assertTrue(matches_document('', None, {}, []))
        self.assertFalse(matches_document('нет', None, {}, []))
        self.assertEqual(document_details({}, 0), 'Категория не указана  ·  Редакций: 0')

    def test_status_does_not_claim_primary_without_confirmed_field(self):
        label = document_details(self.document, 2)
        self.assertIn('Основной документ',label)
        self.assertIn('Основная редакция назначена',label)
        self.assertIn('Привязок: 2',label)
        plain = dict(self.document, is_primary_document=False, primary_revision_id=None)
        self.assertNotIn('Основной',document_details(plain,2))
        self.assertNotIn('Основная',document_details(plain,2))


if __name__ == '__main__':
    unittest.main()
