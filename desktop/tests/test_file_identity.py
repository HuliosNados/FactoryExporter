import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from coordinator.file_identity import change_signature


class FileIdentityTests(unittest.TestCase):
    def test_same_size_restored_mtime_changes_token(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'данные.txt';path.write_bytes(b'first')
            info=path.stat();before=change_signature(path)
            self.assertIsNotNone(before)
            path.write_bytes(b'other');os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns))
            after=change_signature(path)
            self.assertEqual(before[:2],after[:2]);self.assertNotEqual(before,after)

    def test_equal_metadata_does_not_hide_content_change(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'file';path.write_bytes(b'first')
            token=(5,100,200,300)
            with patch('coordinator.file_identity._metadata_signature',return_value=token):
                before=change_signature(path)
                self.assertEqual(before,change_signature(path))
                path.write_bytes(b'other')
                after=change_signature(path)
            self.assertEqual(before[:4],after[:4])
            self.assertNotEqual(before,after)

    def test_metadata_change_during_hash_prohibits_reuse(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'file';path.write_bytes(b'first')
            with patch('coordinator.file_identity._metadata_signature',side_effect=[(5,1,2,3),(5,1,4,3)]):
                self.assertIsNone(change_signature(path))

    @unittest.skipUnless(os.name=='nt','Windows metadata API')
    def test_unavailable_probe_prohibits_caching(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'file';path.write_bytes(b'x')
            with patch('coordinator.file_identity._windows_change_time',return_value=None):
                self.assertIsNone(change_signature(path))

    def test_missing_file_has_no_token(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(change_signature(Path(root)/'missing'))
