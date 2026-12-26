import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coordinator.classic_legacy import _owned_output
from coordinator.classic_legacy_overlay import _phase1
from coordinator.files import atomic_json, digest


class IncrementalRecoveryTests(unittest.TestCase):
    def test_interrupted_refresh_admits_hash_verified_history_without_restoring_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'project.s7p'
            destination = root / 'exports'
            output = destination / 'run'
            history = output / '.legacy_history'
            run_id = 'a' * 32
            archived = history / run_id
            archived.mkdir(parents=True)
            target = {'ProjectPath': str(source), 'ProjectLogPath': str(source.parent)}
            atomic_json(output / 'STEP7_COM_TARGET.json', target)
            atomic_json(archived / 'STEP7_COM_TARGET.json', target)
            atomic_json(history / 'HISTORY_OWNER.json', {
                'schema': 'factory-classic-output-history-owner-v1', 'ProjectPath': str(source)})
            marker = {'RunId': 'b' * 32, 'RunStartedUtc': '2026-11-13T00:00:00+00:00',
                      'RecoveryPhase': 'PHASE2_COMPLETE', 'SourceRunId': 'c' * 32, 'InputHashes': {}}
            names = ('STEP7_PROGRAM_INSTANCES.csv', 'BLOCK_METADATA.csv', 'BLOCK_EXPORT_STATUS.csv')
            for name in names:
                (archived / name).write_text('fixture', encoding='utf-8')
                marker['InputHashes'][name] = digest(archived / name)
            atomic_json(archived / 'STEP7_EXPORT_COMPLETE.json', marker)
            members = [{'path': p.name, 'bytes': p.stat().st_size, 'sha256': digest(p)}
                       for p in archived.iterdir()]
            atomic_json(archived / 'HISTORY_MANIFEST.json', {
                'schema': 'factory-classic-output-history-v1', 'RunId': run_id,
                'ProjectPath': str(source), 'completed': True, 'files': members})
            with patch('coordinator.classic_execution.completion', return_value={'allowed': True, 'exit_code': 22}):
                state = {'LastExportPath': str(output)}
                self.assertEqual(_owned_output(state, source, destination), output)
                self.assertFalse((output / 'STEP7_EXPORT_COMPLETE.json').exists())
                (archived / 'BLOCK_METADATA.csv').write_text('changed', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'CLASSIC_LEGACY_UNVERIFIED_OUTPUT'):
                    _owned_output(state, source, destination)

    def test_generated_phase1_filters_unassigned_before_committing_target_queue(self):
        phase1 = _phase1()
        self.assertIn('Where-Object { $_.ControllerId }', phase1)
        self.assertIn("$_.Status -in @('RECOVERY_QUEUED','RECOVERY_IDENTITY_UNRESOLVED')", phase1)
