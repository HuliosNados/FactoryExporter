import unittest
from factory_desktop.services.statistics import compute_statistics

class SummaryStatisticsTests(unittest.TestCase):
    def test_deferred_raw_counts_remain_visible_without_claiming_unique_bytes(self):
        stats=compute_statistics({'projects':[{'id':'p','raw_count':12,'_raw_catalog_deferred':True}], 'raws':[]})
        self.assertEqual(stats['total_raws'],12);self.assertEqual(stats['projects_with_raw'],1)
        self.assertEqual(stats['projects_without_raw'],0)
        self.assertIsNone(stats['unique_raw_files']);self.assertIsNone(stats['raw_size_bytes'])
    def test_full_records_keep_existing_unique_file_statistics(self):
        stats=compute_statistics({'projects':[{'id':'p'}],'raws':[{'id':'r','project_id':'p','sha256':'a','size':30}]})
        self.assertEqual(stats['total_raws'],1);self.assertEqual(stats['unique_raw_files'],1);self.assertEqual(stats['raw_size_bytes'],30)
