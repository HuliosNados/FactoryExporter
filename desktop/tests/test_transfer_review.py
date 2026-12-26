import copy,unittest
from factory_desktop.services.transfer_review import classify


class TransferReviewTests(unittest.TestCase):
    def setUp(self):self.project=dict(project_pack_id='p',display_name='КМ5',environment='TIA',source_identity={'source':'a'},versions=[{'receipt_sha256':'pin'}])
    def test_same_name_never_offers_identity_dependent_default(self):
        existing=dict(self.project,project_pack_id='other')
        self.assertEqual(classify(self.project,[existing])[::2],('NAME_ONLY','separate'))
    def test_complete_raw_duplicate_is_distinct_from_pdf_pending(self):
        self.assertEqual(classify(self.project,[self.project],['pin'])[0],'KNOWN_DATA')
        self.assertEqual(classify(self.project,[self.project],['pin'],True)[0],'SAME_PROJECT')
    def test_same_uuid_with_changed_origin_is_conflict(self):
        existing=copy.deepcopy(self.project);existing['source_identity']={'source':'foreign'}
        self.assertEqual(classify(self.project,[existing])[::2],('IDENTITY_CONFLICT','separate'))
