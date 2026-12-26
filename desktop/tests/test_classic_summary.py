"""Projects retain counts and controllers without loading every block table."""
import unittest
from unittest.mock import patch
import test_raw_artifacts as fixtures
from factory_desktop.services.classic_catalog import build_catalog
from factory_desktop.services import classic_history


class ClassicSummaryTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.RawArtifactsTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
    def test_summary_preserves_saved_counts_and_controllers_without_block_payloads(self):
        read=classic_history._read_pinned;names=[]
        def observe(path,*args,**kwargs):names.append(path.name);return read(path,*args,**kwargs)
        with patch.object(classic_history,'_read_pinned',side_effect=observe):
            catalog=build_catalog(self.fixture.workspace,self.fixture.rows,self.fixture.destination,include_history='summary')
        self.assertEqual(catalog['raws'],[])
        project=catalog['projects'][0]
        self.assertEqual(project['raw_count'],3);self.assertTrue(project['export_date'])
        self.assertTrue(project['components'])
        self.assertNotIn('BLOCK_EXPORT_STATUS.csv',names);self.assertNotIn('STEP7_HARDWARE_NETWORK.json',names)
        self.assertFalse(any(name.lower().endswith('.awl') for name in names))
    def test_full_history_explicit_route_keeps_existing_raw_api(self):
        catalog=build_catalog(self.fixture.workspace,self.fixture.rows,self.fixture.destination,include_history=True)
        self.assertEqual(len(catalog['raws']),3)

if __name__=='__main__':unittest.main()
