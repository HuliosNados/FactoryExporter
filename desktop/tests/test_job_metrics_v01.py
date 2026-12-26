"""Pure projections preserve counter scope, unknown values and protected exclusions."""
import copy
import unittest

from factory_desktop.services.job_metrics import counts_from_status


def status(kind='NATIVE', **details):
    return {'job_id': 'fixture', 'execution_kind': kind, 'state': 'RUNNING', 'details': details}


class JobMetricsV01Tests(unittest.TestCase):
    def test_summary_excludes_protected_and_does_not_double_subtract_errors(self):
        summary = dict(total=20, protected=4, exported=9, remaining=3, unavailable=4, errors=2)
        actual = counts_from_status(status(), summary)
        self.assertEqual(actual, dict(total=16, success=9, errors=2, skipped=4, remaining=3,
                                      unit='блоков', protected_excluded=4))

    def test_missing_error_count_stays_unknown_even_if_summary_balances(self):
        summary = dict(total=8, protected=2, exported=4, remaining=1, unavailable=1)
        self.assertIsNone(counts_from_status(status(errors=99), summary)['errors'])

    def test_unknown_protection_prevents_claim_of_public_total(self):
        actual = counts_from_status(status(), dict(total=8, exported=4, remaining=1, unavailable=1))
        self.assertIsNone(actual['total'])
        self.assertIsNone(actual['protected_excluded'])

    def test_summary_zeroes_are_real_values(self):
        actual = counts_from_status(status(), dict(total=0, protected=0, exported=0, remaining=0, unavailable=0, errors=0))
        self.assertEqual([actual[key] for key in ('total', 'success', 'errors', 'skipped', 'remaining')], [0] * 5)

    def test_inconsistent_summary_does_not_publish_negative_or_invented_totals(self):
        actual = counts_from_status(status(), dict(total=3, protected=8, exported=1, remaining=0, unavailable=0))
        self.assertIsNone(actual['total'])
        self.assertEqual(actual['success'], 1)

    def test_classic_program_progress_cannot_be_total_of_exported_blocks(self):
        actual = counts_from_status(status(classic_job_path='work/classic/r1', progress_unit='программ STEP7',
                                          total=2, processed=1, exported=25, remaining=4, protected=3))
        self.assertIsNone(actual['total'])
        self.assertEqual(actual['success'], 25)
        self.assertEqual(actual['unit'], 'блоков')
        self.assertEqual(actual['protected_excluded'], 3)

    def test_classic_recovery_total_is_already_a_nonprotected_subset(self):
        actual = counts_from_status(status(classic_legacy_job_path='work/classic/legacy_r1',
                                          progress_unit='блоков довыгрузки', total=5, processed=2,
                                          exported=20, protected=8, errors=1, remaining=3))
        # Whole-project exported and selected recovery totals have different scope.
        self.assertIsNone(actual['total'])
        self.assertEqual(actual['success'], 20)
        self.assertEqual(actual['remaining'], 3)
        self.assertEqual(actual['errors'], 1)
        self.assertIsNone(actual['skipped'])
        self.assertEqual(actual['unit'], 'блоков')

    def test_tia_runtime_success_is_objects_not_xml_files_or_operations(self):
        actual = counts_from_status(status(tia_native_run=True, progress_unit='операций TIA',
                                          processed=36, total=40, exported=8, remaining=2))
        self.assertEqual(actual['unit'], 'объектов TIA')
        self.assertIsNone(actual['success'])
        self.assertIsNone(actual['total'])
        self.assertIsNone(actual['errors'])
        self.assertIsNone(actual['skipped'])

    def test_simulation_uses_coordinator_completed_semantics(self):
        actual = counts_from_status(status('SIMULATED', completed=3, total=7, remaining=4))
        self.assertEqual(actual['total'], 7)
        self.assertEqual(actual['success'], 3)
        self.assertEqual(actual['remaining'], 4)
        self.assertIsNone(actual['errors'])

    def test_explicit_tia_object_total_keeps_observed_object_unit(self):
        actual = counts_from_status(status(tia_native_run=True, progress_unit='объекты TIA',
                                          processed=12, total=20, exported=8, remaining=4))
        self.assertIsNone(actual['total'])
        self.assertIsNone(actual['success'])
        self.assertEqual(actual['unit'], 'объектов TIA')

    def test_validated_tia_counts_take_precedence_over_runtime_and_summary(self):
        expected=dict(total=None,success=3,errors=2,skipped=1,remaining=None,
                      unit='объектов TIA',protected_excluded=4)
        proven={**expected,'schema':'factory-tia-public-counts-v1','evidence':'VERIFIED_RECEIPT'}
        row=status(tia_native_run=True,exported=99,remaining=7,errors=15)
        row['tia_public_counts']=proven
        self.assertEqual(counts_from_status(row,dict(total=3,protected=0,exported=3)),expected)
        del row['tia_public_counts']
        row['details']['tia_public_counts']=proven
        self.assertEqual(counts_from_status(row),expected)

    def test_malformed_tia_public_counts_do_not_become_trusted_numbers(self):
        row=status(tia_native_run=True,exported=99,remaining=7)
        row['tia_public_counts']=dict(total=None,success=True,errors=2,skipped=1,
                                      remaining=None,unit='объектов TIA',protected_excluded=0)
        actual=counts_from_status(row)
        self.assertIsNone(actual['success'])
        self.assertIsNone(actual['remaining'])

    def test_live_journal_counts_are_valid_without_sealed_completion(self):
        counts=dict(total=None,success=7,errors=1,skipped=2,remaining=None,
                    unit='объектов TIA',protected_excluded=3,
                    schema='factory-tia-public-counts-v1',evidence='OBSERVED_NATIVE_JOURNAL')
        row=status(tia_native_run=True,tia_public_counts=counts)
        self.assertEqual(counts_from_status(row)['success'],7)
        counts['remaining']=2
        self.assertIsNone(counts_from_status(row)['success'])

    def test_embedded_summary_is_supported_and_null_unit_is_safe(self):
        row = status(progress_unit=None)
        self.assertEqual(counts_from_status(row)['unit'], 'объектов')
        row['worker_block_summary'] = dict(total=3, protected=1, exported=2, unavailable=0, remaining=0)
        self.assertEqual(counts_from_status(row)['total'], 2)

    def test_job_skip_outcome_is_not_one_skipped_block(self):
        actual = counts_from_status(status(outcome='SKIPPED'))
        self.assertIsNone(actual['skipped'])

    def test_invalid_numbers_and_input_objects_are_not_modified(self):
        row = status('SIMULATED', processed=True, total=-2, exported=2.5, protected='3', errors=False)
        original = copy.deepcopy(row)
        actual = counts_from_status(row)
        self.assertEqual(row, original)
        self.assertTrue(all(actual[key] is None for key in ('total', 'success', 'errors', 'skipped', 'remaining', 'protected_excluded')))


if __name__ == '__main__':
    unittest.main()
