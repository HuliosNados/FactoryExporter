"""Actual Windows long-path IO through the central file boundary, no registry edits."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coordinator.files import atomic_json,digest,no_links,publish_bytes,read_json,shared_read,within


class LongFileIOTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='fe-long-io-')
        self.root=no_links(self.temp.name).resolve()
        self.addCleanup(self.cleanup_fixture)
        relative='/'.join('segment_'+str(i)+'_'+'x'*34 for i in range(8))
        self.directory=within(self.root,relative)
        self.assertGreater(len(str(self.directory)),300)

    def cleanup_fixture(self):
        # Delete only paths enumerated inside this test's own unique directory,
        # through the same long-path boundary; no recursive shell operation.
        for p in sorted(self.root.rglob('*'),key=lambda item:len(item.parts),reverse=True):
            if not p.is_relative_to(self.root):raise AssertionError('fixture cleanup escaped root')
            if p.is_dir():p.rmdir()
            else:p.unlink()
        self.temp.cleanup()

    def test_immutable_link_publish_and_conflict_beyond_max_path(self):
        path=self.directory/('a'*64+'.xml')
        publish_bytes(path,b'<real-test-fixture/>',immutable=True)
        self.assertEqual(digest(path),hashlib.sha256(b'<real-test-fixture/>').hexdigest())
        publish_bytes(path,b'<real-test-fixture/>',immutable=True)
        with self.assertRaisesRegex(ValueError,'IMMUTABLE_CONTENT_CONFLICT'):
            publish_bytes(path,b'changed',immutable=True)
        self.assertEqual(path.read_bytes(),b'<real-test-fixture/>')
        self.assertFalse(list(self.directory.glob('.fe-*.tmp')))

    def test_classic_manifest_includes_files_below_a_long_output_path(self):
        from coordinator.classic_legacy import _output_files

        parent = within(self.root, 'x' * (246 - len(str(self.root)) - 1))
        file = parent / 'blocks' / 'FB12345.awl'
        publish_bytes(parent / 'index.csv', b'index', immutable=True)
        publish_bytes(file, b'synthetic block', immutable=True)
        self.assertEqual({row['path'] for row in _output_files(self.root)},
                         {str(file), str(parent / 'index.csv')})

    def test_mutable_replace_read_json_and_shared_read_beyond_max_path(self):
        path=self.directory/'snapshot.json'
        atomic_json(path,{'version':1})
        atomic_json(path,{'version':2,'name':'Проверка'})
        self.assertEqual(read_json(path),{'version':2,'name':'Проверка'})
        with shared_read(Path(str(path))) as stream:
            self.assertEqual(stream.read(),path.read_bytes())
        self.assertEqual(digest(Path(str(path))),hashlib.sha256(path.read_bytes()).hexdigest())

    def test_path_display_and_relative_provenance_stay_ordinary(self):
        self.directory.mkdir(parents=True)
        path=no_links(self.directory/'file.json')
        self.assertFalse(str(path).startswith('\\\\?\\'))
        self.assertEqual(path.relative_to(self.root).as_posix(),self.directory.relative_to(self.root).as_posix()+'/file.json')
        self.assertEqual(type(path.parent),type(path))
        self.assertEqual(type(path.resolve()),type(path))
        self.assertFalse(str(path.resolve()).startswith('\\\\?\\'))
        if os.name=='nt':self.assertTrue(os.fspath(path).startswith('\\\\?\\'))
        else:self.assertEqual(os.fspath(path),str(path))

    @unittest.skipUnless(os.name=='nt','Windows namespace contract')
    def test_incoming_extended_path_is_normalized_without_provenance_alias(self):
        self.directory.mkdir(parents=True)
        extended='\\\\?\\'+str(self.directory)
        path=no_links(extended)
        self.assertEqual(str(path),str(self.directory))
        self.assertTrue(path.is_dir())
        # Exercise UNC spelling without probing an external network share.
        unc=type(self.root)('\\\\?\\UNC\\server\\share\\'+'x'*260)
        self.assertEqual(str(unc),'\\\\server\\share\\'+'x'*260)
        self.assertEqual(os.fspath(unc),'\\\\?\\UNC\\server\\share\\'+'x'*260)
        with self.assertRaisesRegex(ValueError,'PATH_NAMESPACE'):
            no_links('\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy1')

    def test_reparse_check_uses_extended_io_and_fails_closed(self):
        self.directory.mkdir(parents=True)
        original=type(self.root).lstat
        calls=[]
        class Reparse:
            st_mode=0
            st_file_attributes=0x400
        def inspect(path,*args,**kwargs):
            calls.append(os.fspath(path))
            if str(path)==str(self.directory):return Reparse()
            return original(path,*args,**kwargs)
        with patch.object(type(self.root),'lstat',inspect):
            with self.assertRaisesRegex(ValueError,'REPARSE_PATH'):
                no_links(self.directory/'new.json')
        if os.name=='nt':self.assertTrue(any(call.startswith('\\\\?\\') for call in calls))


if __name__=='__main__':unittest.main()
