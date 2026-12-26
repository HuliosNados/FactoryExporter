"""Existing 8.3 names only: no source copies, alias creation or native calls."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class TiaPathsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def service(self):
        from coordinator import tia_paths
        return tia_paths

    def source(self):
        folder = self.root / 'Папка с пробелами #1'
        folder.mkdir()
        path = folder / 'ПЛК #1.ap15_1'
        path.write_bytes(b'synthetic project descriptor')
        return path

    def test_normal_source_preserves_unicode_and_never_requests_alias(self):
        service = self.service()
        path = str(self.source())
        with patch.object(service, '_short_directory', side_effect=AssertionError('unnecessary alias lookup')):
            self.assertEqual(service.select_open_path(path),
                             {'original_path': path, 'open_path': path, 'shortened': False})

    def test_identity_requires_existing_same_file_not_matching_bytes(self):
        service = self.service()
        path = self.source()
        other = self.root / path.name
        other.write_bytes(path.read_bytes())
        self.assertTrue(service.same_source_path(path, path))
        self.assertFalse(service.same_source_path(path, other))
        self.assertFalse(service.same_source_path(self.root / 'missing.ap14', self.root / 'missing.ap14'))
        if os.name == 'nt':
            self.assertTrue(service.same_source_path(path, str(path).upper().replace('\\', '/')))

    def test_long_path_without_short_alias_fails_with_precise_length(self):
        service = self.service()
        path = self.source()
        limit = len(str(path.parent)) - 1
        with patch.object(service, '_short_directory', return_value=str(path.parent)):
            with self.assertRaisesRegex(ValueError, rf'TIA_PROJECT_PATH_TOO_LONG.*{len(str(path.parent))}.*{limit}'):
                service.select_open_path(path, max_directory=limit)

    def test_alias_for_different_directory_is_rejected_even_if_descriptor_bytes_match(self):
        service = self.service()
        path = self.source()
        other = self.root / 'x'
        other.mkdir()
        (other / path.name).write_bytes(path.read_bytes())
        with patch.object(service, '_short_directory', return_value=str(other)):
            with self.assertRaisesRegex(ValueError, 'TIA_PROJECT_PATH_TOO_LONG'):
                service.select_open_path(path, max_directory=len(str(other)))

    def test_missing_source_fails_closed(self):
        service = self.service()
        with self.assertRaises((ValueError, OSError)):
            service.select_open_path(self.root / 'missing.ap14')

    def test_audit_identity_also_requires_same_container_directory(self):
        service = self.service()
        path = self.source()
        with patch.object(service.os.path, 'samefile', side_effect=[True, False]):
            self.assertFalse(service.same_source_path(path, path))

    def test_reparse_route_is_rejected_by_selection_and_audit(self):
        service = self.service()
        path = self.source()
        with patch.object(service, 'no_links', side_effect=ValueError('REPARSE_PATH')):
            self.assertFalse(service.same_source_path(path, path))
            with self.assertRaisesRegex(ValueError, 'REPARSE_PATH'):
                service.select_open_path(path)

    def test_unavailable_alias_reports_length_before_launch(self):
        service = self.service()
        path = self.source()
        with patch.object(service, '_short_directory', return_value=None):
            with self.assertRaisesRegex(ValueError, 'TIA_PROJECT_PATH_TOO_LONG'):
                service.select_open_path(path, max_directory=1)

    @unittest.skipUnless(os.name == 'nt', 'Windows existing 8.3 alias')
    def test_windows_existing_alias_preserves_descriptor_suffix_and_source_bytes(self):
        service = self.service()
        path = self.source()
        alias = service._short_directory(path.parent)
        if not alias or len(alias) >= len(str(path.parent)):
            self.skipTest('8.3 aliases are unavailable for this temporary directory')
        result = service.select_open_path(path, max_directory=len(alias))
        self.assertTrue(result['shortened'])
        self.assertEqual(Path(result['open_path']).suffix, '.ap15_1')
        self.assertTrue(service.same_source_path(path, result['open_path']))
        self.assertTrue(os.path.samefile(path.parent, Path(result['open_path']).parent))
        self.assertEqual(path.read_bytes(), b'synthetic project descriptor')


if __name__ == '__main__':
    unittest.main()
