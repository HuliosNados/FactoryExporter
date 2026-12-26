"""Verified short project copies use temporary fixture folders only."""
import hashlib
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from coordinator.files import atomic_json,canonical,digest,read_json
from coordinator.tia_source_copies import create_verified_source_copy,verified_copy_aliases


def fixture_direct_manifest(source):
    source=Path(source)
    members=[(p.relative_to(source.parent).as_posix(),p.stat().st_size,digest(p))
             for p in source.parent.rglob('*') if p.is_file() and p.suffix!='.info']
    return {'complete':True,'errors':[],
            'direct_source_sha256':hashlib.sha256(canonical(sorted(members))).hexdigest()}


class TiaSourceCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.ws=self.base/'workspace'
        folder=self.base/'original project';folder.mkdir()
        self.source=folder/'Same Name.ap15_1';self.source.write_bytes(b'original descriptor')
        (folder/'System').mkdir();(folder/'System/PEData.plf').write_bytes(b'actual core fixture')
        (folder/'System/~PEData.1').write_bytes(b'portal sidecar too')
        (folder/'Same Name.info').write_bytes(b'info sidecar too')
        (folder/'empty directory').mkdir()
        self.target=self.ws/'source-projects/TIA/short'
        self.asset=str(uuid.uuid4());self.descriptor='descriptor-fixture'
        self.addCleanup(patch.stopall)
        patch('coordinator.tia_v17.direct_source_manifest',side_effect=fixture_direct_manifest).start()

    def create(self,target=None):
        return create_verified_source_copy(self.ws,self.source,target or self.target,
                                            descriptor_id=self.descriptor,asset_uuid=self.asset)

    def test_copy_preserves_all_bytes_sidecars_names_and_originals(self):
        before={p.relative_to(self.source.parent).as_posix():p.read_bytes()
                for p in self.source.parent.rglob('*') if p.is_file()}
        alias=self.create()
        self.assertEqual(Path(alias['copy_path']).name,self.source.name)
        self.assertEqual(alias['original_path'],str(self.source.resolve()))
        self.assertEqual(alias['descriptor_id'],self.descriptor)
        self.assertEqual(alias['asset_uuid'],self.asset)
        after={p.relative_to(self.target).as_posix():p.read_bytes()
               for p in self.target.rglob('*') if p.is_file()}
        self.assertEqual(after,before)
        self.assertTrue((self.target/'empty directory').is_dir())
        self.assertEqual(before,{p.relative_to(self.source.parent).as_posix():p.read_bytes()
                                  for p in self.source.parent.rglob('*') if p.is_file()})
        self.assertEqual(digest(self.ws/alias['proof']['path']),alias['proof']['sha256'])
        self.assertEqual(verified_copy_aliases(self.ws),[alias])

    def test_existing_target_and_outside_workspace_are_refused(self):
        self.target.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError,'TARGET_EXISTS'):self.create()
        with self.assertRaisesRegex(ValueError,'TARGET_BOUNDARY'):self.create(self.base/'outside')

    def test_source_change_during_copy_rejects_registration(self):
        from coordinator.backup import copy_verified
        changed=[]
        def copy_then_change(*args):
            copy_verified(*args)
            if not changed:
                changed.append(True)
                (self.source.parent/'Same Name.info').write_bytes(b'mutated sidecar')
        with patch('coordinator.backup.copy_verified',side_effect=copy_then_change):
            with self.assertRaisesRegex(ValueError,'SOURCE_CHANGED'):self.create()
        self.assertFalse(self.target.exists())
        self.assertFalse((self.ws/'config/tia_source_copies.json').exists())

    def test_alias_index_appends_without_overwriting_existing_proof(self):
        first=self.create();pin=first['proof']['sha256']
        second=self.create(self.ws/'source-projects/TIA/second')
        self.assertEqual(verified_copy_aliases(self.ws),[first,second])
        self.assertEqual(digest(self.ws/first['proof']['path']),pin)

    def test_modified_copy_descriptor_is_never_returned_as_verified(self):
        alias=self.create();Path(alias['copy_path']).write_bytes(b'changed descriptor')
        with self.assertRaisesRegex(ValueError,'DESCRIPTOR_CHANGED'):verified_copy_aliases(self.ws)

    def test_swapped_proof_or_identity_is_rejected(self):
        first=self.create();second=self.create(self.ws/'source-projects/TIA/second')
        index=read_json(self.ws/'config/tia_source_copies.json')
        index['aliases'][0]['proof']=second['proof'];atomic_json(self.ws/'config/tia_source_copies.json',index)
        with self.assertRaisesRegex(ValueError,'PROOF_CONTEXT'):verified_copy_aliases(self.ws)

    def test_rewritten_proof_without_matching_pin_and_bad_index_schema_reject(self):
        alias=self.create();(self.ws/alias['proof']['path']).write_text('{}',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'PROOF_CHANGED'):verified_copy_aliases(self.ws)
        atomic_json(self.ws/'config/tia_source_copies.json',{'schema':'wrong','aliases':[]})
        with self.assertRaisesRegex(ValueError,'INDEX_SCHEMA'):verified_copy_aliases(self.ws)

    def test_empty_index_and_invalid_asset_are_fail_closed(self):
        self.assertEqual(verified_copy_aliases(self.ws),[])
        with self.assertRaises(ValueError):
            create_verified_source_copy(self.ws,self.source,self.target,
                                        descriptor_id=self.descriptor,asset_uuid='machine-from-filename')

    def test_nonstrict_skips_only_changed_alias_preserving_independent_good_copy(self):
        first=self.create();second=self.create(self.ws/'source-projects/TIA/second')
        Path(first['copy_path']).write_bytes(b'Portal changed this one descriptor')
        with self.assertRaisesRegex(ValueError,'DESCRIPTOR_CHANGED'):verified_copy_aliases(self.ws)
        self.assertEqual(verified_copy_aliases(self.ws,strict=False),[second])
        atomic_json(self.ws/'config/tia_source_copies.json',{'schema':'bad','aliases':[]})
        with self.assertRaisesRegex(ValueError,'INDEX_SCHEMA'):verified_copy_aliases(self.ws,strict=False)

    def test_index_write_failure_leaves_no_trusted_alias_for_orphaned_copy(self):
        from coordinator.files import atomic_json as real_atomic
        def fail_index(path,*args,**kw):
            if str(path).endswith('tia_source_copies.json'):raise OSError('synthetic index failure')
            return real_atomic(path,*args,**kw)
        with patch('coordinator.tia_source_copies.atomic_json',side_effect=fail_index):
            with self.assertRaisesRegex(OSError,'synthetic'):self.create()
        self.assertTrue((self.target/self.source.name).is_file())
        self.assertEqual(verified_copy_aliases(self.ws),[])

    def test_rename_failure_cleans_only_its_staging_and_does_not_register(self):
        with patch('coordinator.tia_source_copies.os.rename',side_effect=OSError('synthetic rename failure')):
            with self.assertRaisesRegex(OSError,'synthetic'):self.create()
        self.assertFalse(self.target.exists())
        self.assertTrue(self.source.is_file())
        self.assertEqual(list((self.ws/'work/tia-copy-staging').iterdir()),[])
        self.assertEqual(verified_copy_aliases(self.ws),[])


if __name__=='__main__':unittest.main()
