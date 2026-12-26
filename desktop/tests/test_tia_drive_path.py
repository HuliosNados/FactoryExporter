"""Session DOS drive tests; no native export or project copies."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class TiaDrivePathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name).resolve() / 'ПЛК #1.ap15_1'
        self.source.write_bytes(b'synthetic')

    def service(self):
        from coordinator import tia_drive_path
        return tia_drive_path

    def mapping(self, service, *, identical=True):
        self.definitions = {}
        self.calls = []
        def define(drive, target, remove=False):
            self.calls.append((drive, target, remove))
            if remove:
                self.definitions.pop(drive, None)
            else:
                self.definitions[drive] = [target]
        stack = __import__('contextlib').ExitStack()
        stack.enter_context(patch.object(service, '_logical_drives', return_value=0))
        stack.enter_context(patch.object(service, '_query_device', side_effect=lambda d: self.definitions.get(d, [])))
        stack.enter_context(patch.object(service, '_define_device', side_effect=define))
        stack.enter_context(patch.object(service, '_same_route', return_value=identical))
        return stack

    def test_context_maps_original_directory_and_preserves_filename(self):
        service = self.service()
        with self.mapping(service):
            with service.source_drive_path(self.source) as route:
                self.assertEqual(route['source_original_path'], str(self.source))
                self.assertEqual(route['source_path_route'], 'DOS_DRIVE')
                self.assertEqual(Path(route['source_path']).name, self.source.name)
                self.assertEqual(len(self.definitions), 1)
                self.assertEqual(route['source_mode'], 'ORIGINAL')
            self.assertFalse(self.definitions)
        self.assertEqual([call[2] for call in self.calls], [False, True])

    def test_cleanup_runs_when_native_caller_raises(self):
        service = self.service()
        with self.mapping(service):
            with self.assertRaisesRegex(RuntimeError, 'caller failed'):
                with service.source_drive_path(self.source):
                    raise RuntimeError('caller failed')
            self.assertFalse(self.definitions)

    def test_identity_failure_removes_only_created_mapping(self):
        service = self.service()
        with self.mapping(service, identical=False):
            with self.assertRaisesRegex(ValueError, 'TIA_DOS_DRIVE_IDENTITY'):
                with service.source_drive_path(self.source):
                    self.fail('unverified route yielded')
            self.assertFalse(self.definitions)

    def test_foreign_mapping_after_yield_is_not_removed(self):
        service = self.service()
        with self.mapping(service):
            with self.assertRaisesRegex(ValueError, 'TIA_DOS_DRIVE_OWNERSHIP'):
                with service.source_drive_path(self.source):
                    self.definitions[next(iter(self.definitions))] = [r'\??\C:\foreign']
            self.assertEqual(len(self.definitions), 1)
        self.assertEqual([call[2] for call in self.calls], [False])

    def test_creation_collision_rolls_back_our_top_mapping_without_removing_foreign(self):
        service = self.service()
        definitions = {}
        foreign = r'\??\C:\foreign'
        removed = []
        def define(drive, target, remove=False):
            if remove:
                removed.append(target)
                self.assertEqual(definitions[drive][0], target)
                definitions[drive].pop(0)
            else:
                definitions[drive] = [target, foreign]
        with patch.object(service, '_logical_drives', return_value=0), \
             patch.object(service, '_query_device', side_effect=lambda d: definitions.get(d, [])), \
             patch.object(service, '_define_device', side_effect=define):
            with self.assertRaisesRegex(ValueError, 'TIA_DOS_DRIVE_OWNERSHIP'):
                with service.source_drive_path(self.source):
                    self.fail('colliding route yielded')
        self.assertEqual(len(removed), 1)
        self.assertEqual(list(definitions.values()), [[foreign]])

    def test_all_drives_in_use_never_creates_mapping(self):
        service = self.service()
        with patch.object(service, '_logical_drives', return_value=(1 << 26) - 1), \
             patch.object(service, '_define_device') as define:
            with self.assertRaisesRegex(ValueError, 'TIA_DOS_DRIVE_UNAVAILABLE'):
                with service.source_drive_path(self.source):
                    self.fail('no free drive')
        define.assert_not_called()

    def test_query_failure_does_not_assume_unused_drive(self):
        service = self.service()
        with patch.object(service, '_logical_drives', return_value=0), \
             patch.object(service, '_query_device', side_effect=OSError('access denied')), \
             patch.object(service, '_define_device') as define:
            with self.assertRaises(OSError):
                with service.source_drive_path(self.source):
                    self.fail('query failure accepted')
        define.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows session DOS namespace')
    def test_real_windows_fixture_samefile_and_exact_cleanup(self):
        service = self.service()
        with service.source_drive_path(self.source) as route:
            drive = route['source_path'][:2]
            self.assertTrue(os.path.samefile(self.source, route['source_path']))
            self.assertTrue(os.path.samefile(self.source.parent, Path(route['source_path']).parent))
            self.assertEqual(Path(route['source_path']).read_bytes(), b'synthetic')
        self.assertEqual(service._query_device(drive), [])
        self.assertEqual(self.source.read_bytes(), b'synthetic')


if __name__ == '__main__':
    unittest.main()
