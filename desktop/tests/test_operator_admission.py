import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from factory_desktop.services.operator_jobs import add_projects


class OperatorAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.ws=self.root/'workspace'
        self.project={'id':'p','name':'PLC','path':str(self.root/'sources/p.ap17'),'ready':True}
    def test_trial_batch_cannot_bypass_previous_single_canary_gate(self):
        one={**self.project,'readiness_code':'READY_FOR_TRIAL'}
        with patch('factory_desktop.services.operator_jobs.bound_project_request') as bound:
            with self.assertRaisesRegex(ValueError,'один небольшой'):
                add_projects(self.ws,[one,self.project],destination=self.root/'exports')
            bound.assert_not_called()
    def test_missing_destination_fails_before_binding(self):
        with patch('factory_desktop.services.operator_jobs.bound_project_request') as bound:
            with self.assertRaisesRegex(ValueError,'папку выгрузки'):add_projects(self.ws,[self.project])
            bound.assert_not_called()
    def test_destination_cannot_be_inside_another_configured_source(self):
        other=self.root/'other_source';other.mkdir()
        with patch('factory_desktop.services.operator_jobs.bound_project_request') as bound:
            with self.assertRaisesRegex(ValueError,'OVERLAP'):
                add_projects(self.ws,[self.project],destination=other/'exports',sources=[other])
            bound.assert_not_called()
        self.assertFalse((other/'exports').exists())
