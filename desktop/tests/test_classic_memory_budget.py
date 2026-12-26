"""COM catalogue admission uses a bounded budget; export/system reserves stay intact.

Temporary workspaces and a synthetic WinJob replace native process creation.
No real COM server, Siemens project or exporter is launched.
"""
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from coordinator import classic_execution, classic_legacy
from coordinator.files import atomic_json, read_json

MIB = 1024 ** 2


class ClassicMemoryBudgetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.jobs = []; self.launches = []; self.events = []

    def environment(self, available, *, running=False):
        """Use the real run_hidden lifecycle with only OS process/memory boundaries stubbed."""
        jobs, launches = self.jobs, self.launches
        exit_states = iter(running) if isinstance(running, list) else None
        class Job:
            def __init__(self, budget):
                jobs.append(budget)
                # Shadow HiddenJob.start at the instance boundary: never call CreateProcessW.
                self.start = self.launch
            def launch(self, executable, arguments, directory):
                launches.append((executable, arguments, directory))
                if '-OutFile' in arguments:
                    path = Path(arguments[arguments.index('-OutFile') + 1])
                    atomic_json(path, dict(schema='factory-classic-com-catalog-v1', complete=True,
                                           errors=[], reported_count=1, projects=[dict(Index=1, Name='Synthetic', LogPath='C:/Synthetic/project.s7p')]))
            def exited(self): return next(exit_states) if exit_states is not None else not running
            def exit_code(self): return 0
            def terminate_and_verify(self, timeout):
                return dict(assigned_processes_terminated=True, job_process_ids_after=[])
            def close(self): pass
        samples = iter(available if isinstance(available, list) else [available])
        stack = ExitStack(); self.addCleanup(stack.close)
        guard = SimpleNamespace(system_memory=lambda: dict(available_bytes=next(samples)))
        stack.enter_context(patch.dict(sys.modules, {'resource_guard': guard}))
        stack.enter_context(patch('coordinator.native_execution.helpers', return_value=(None, SimpleNamespace(WinJob=Job), None, None, None)))
        stack.enter_context(patch('coordinator.classic_legacy_overlay.verify_engine', return_value={}))

    def run_job(self, **kwargs):
        return classic_execution.run_hidden(Path('synthetic.exe'), [], self.root, self.root,
            lambda **event: self.events.append(event), lambda: False, **kwargs)

    def test_com_list_loads_with_1152_mib_and_caps_job_at_256_mib(self):
        self.environment(1152 * MIB)
        rows = classic_legacy.read_catalog(self.root)
        self.assertEqual(rows, [dict(Index=1, Name='Synthetic', LogPath='C:/Synthetic/project.s7p')])
        self.assertEqual(self.jobs, [256 * MIB])
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(list(self.root.glob('work/classic/catalog_*/OWNED_PROCESS_CLEANUP.json'))), 1)

    def test_export_still_requires_1536_mib_and_does_not_launch_at_1152(self):
        self.environment(1152 * MIB)
        with self.assertRaisesRegex(RuntimeError, 'CLASSIC_MEMORY_HEADROOM_REQUIRED'):
            self.run_job()
        self.assertEqual(self.jobs, [])
        self.assertEqual(self.launches, [])

    def test_catalogue_still_requires_768_mib_including_system_reserve(self):
        self.environment(767 * MIB)
        with self.assertRaisesRegex(RuntimeError, 'CLASSIC_MEMORY_HEADROOM_REQUIRED'):
            self.run_job(operation='catalog')
        self.assertEqual(self.launches, [])

    def test_catalogue_boundary_and_export_budget_are_separate(self):
        self.environment(768 * MIB)
        self.assertEqual(self.run_job(operation='catalog')['worker_exit'], 0)
        self.assertEqual(self.jobs, [256 * MIB])
        self.environment(2048 * MIB)
        self.assertEqual(self.run_job()['worker_exit'], 0)
        self.assertEqual(self.jobs[-1], 1536 * MIB)

    def test_catalogue_stops_and_proves_cleanup_when_system_reserve_is_exhausted(self):
        self.environment([1152 * MIB, 511 * MIB], running=True)
        with self.assertRaisesRegex(RuntimeError, 'CLASSIC_MEMORY_STOP'):
            self.run_job(operation='catalog')
        report = read_json(self.root / 'OWNED_PROCESS_CLEANUP.json')
        self.assertEqual(report['stop_reason'], 'MEMORY_STOP')
        self.assertTrue(report['assigned_processes_terminated'])
        self.assertIn({'owned_cleanup_proven': True}, self.events)

    def test_unknown_operation_cannot_silently_select_a_smaller_budget(self):
        self.environment(2048 * MIB)
        with self.assertRaisesRegex(ValueError, 'CLASSIC_MEMORY_OPERATION'):
            self.run_job(operation='typo')
        self.assertEqual(self.launches, [])

    def test_com_catalogue_can_complete_after_the_old_90_second_cutoff(self):
        self.environment([1152 * MIB, 1152 * MIB], running=[False, True, True])
        with patch.object(classic_execution.time, 'monotonic', side_effect=[0, 100]), \
             patch.object(classic_execution.time, 'sleep'):
            rows = classic_legacy.read_catalog(self.root)
        self.assertEqual(len(rows), 1)
        report = next(self.root.glob('work/classic/catalog_*/OWNED_PROCESS_CLEANUP.json'))
        self.assertIsNone(read_json(report)['stop_reason'])

    def test_allow_low_memory_setting_permits_export_below_1536_mib_when_confirmed(self):
        from coordinator.settings import set_allow_low_memory
        set_allow_low_memory(self.root, True)
        self.environment([800 * MIB, 400 * MIB], running=[False, True, True])
        result = self.run_job()
        self.assertEqual(result['worker_exit'], 0)
        self.assertEqual(self.jobs, [1536 * MIB])
        self.assertEqual(len(self.launches), 1)

    def test_small_ram_workstation_admits_classic_export_at_1024_mib_free(self):
        """A <=10 GiB workstation admits Classic export down to 1 GiB free RAM without flagging low-RAM override."""
        jobs, launches = self.jobs, self.launches
        class Job:
            def __init__(self, budget):
                jobs.append(budget)
                self.start = self.launch
            def launch(self, executable, arguments, directory):
                launches.append((executable, arguments, directory))
            def exited(self): return True
            def exit_code(self): return 0
            def terminate_and_verify(self, timeout):
                return dict(assigned_processes_terminated=True, job_process_ids_after=[])
            def close(self): pass
        guard = SimpleNamespace(system_memory=lambda: dict(available_bytes=1152 * MIB, total_bytes=7 * 1024 ** 3))
        with patch.dict(sys.modules, {'resource_guard': guard}), \
             patch('coordinator.native_execution.helpers', return_value=(None, SimpleNamespace(WinJob=Job), None, None, None)):
            result = self.run_job()
        self.assertEqual(result['worker_exit'], 0)
        self.assertEqual(self.jobs, [896 * MIB])
        self.assertEqual(len(self.launches), 1)


if __name__ == '__main__':
    unittest.main()
