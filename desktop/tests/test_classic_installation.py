import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coordinator import classic_installation


class ClassicInstallationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows installation')
    def test_first_launch_checks_once_and_second_reuses_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(classic_installation, 'installation_matches', side_effect=[False, False, True]), patch(
                    'coordinator.classic_legacy._prepare_legacy_readiness', return_value={'status': 'PASS'}) as prepare:
                self.assertTrue(classic_installation.initialize_classic_installation(root))
                self.assertFalse(classic_installation.initialize_classic_installation(root))
                prepare.assert_called_once()
