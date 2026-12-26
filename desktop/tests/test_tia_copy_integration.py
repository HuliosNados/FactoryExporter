import csv
import tempfile
import unittest
from pathlib import Path
from coordinator.files import atomic_json,digest
from coordinator.tia_v17 import reviewed_source,project_request_v17
from factory_desktop.services.project_browser import scan_projects


class TiaCopyIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.ws=self.root/'workspace';self.ws.mkdir()
        self.source=self.root/'original'/'Line.ap17';self.source.parent.mkdir();self.source.write_bytes(b'original descriptor')
        (self.source.parent/'System').mkdir();(self.source.parent/'System/PEData.plf').write_bytes(b'original project data')
        self.asset='7d59c635-b50e-42c9-a1b5-d0e1de6b1939';self.key='reviewed-line'
        self.reg=self.ws/'registry.csv';self.bind=self.ws/'bindings.csv'
        for path,rows in [(self.reg,[dict(AssetUuid=self.asset,Status='ACTIVE',DisplayName='KM42')]),
            (self.bind,[dict(AssetUuid=self.asset,ProjectKey=self.key,ProjectPath=str(self.source),BindingStatus='REVIEWED')])]:
            with path.open('w',encoding='utf-8',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
        atomic_json(self.ws/'config/classic/identity.json',dict(registry=dict(path=self.reg.name,sha256=digest(self.reg)),bindings=dict(path=self.bind.name,sha256=digest(self.bind))))
        self.pins=(digest(self.reg),digest(self.bind))

    def copied(self):
        from coordinator.tia_source_copies import create_verified_source_copy
        alias=create_verified_source_copy(self.ws,self.source,self.ws/'source-projects/TIA/Line',descriptor_id=self.key,asset_uuid=self.asset)
        return Path(alias['copy_path'])

    def test_verified_copy_is_ready_and_uses_original_machine_without_registry_edit(self):
        copied=self.copied()
        caps={'tia':dict(apis={'17':'fixture'},openness_member=True,project_ready={'17':True})}
        result=scan_projects(self.ws,[self.source,copied],self.root/'output',capabilities=caps,include_raw=False)
        original=next(r for r in result['projects'] if r['path']==str(self.source))
        row=next(r for r in result['projects'] if r['path']==str(copied))
        self.assertTrue(row['ready'],row['issues']);self.assertEqual(row['machine'],'KM42')
        self.assertEqual(row['descriptor_id'],self.key);self.assertNotEqual(row['id'],original['id'])
        request=project_request_v17(row,self.ws)
        self.assertEqual(request['source']['path'],str(copied));self.assertEqual(request['identity']['asset_uuid'],self.asset)
        self.assertEqual(self.pins,(digest(self.reg),digest(self.bind)))
        self.assertEqual(row['metadata']['source_copy_proof_scope'],'CREATION_SNAPSHOT')

    def test_arbitrary_same_bytes_copy_without_proof_does_not_inherit_identity(self):
        other=self.ws/'source-projects/TIA/arbitrary';other.mkdir(parents=True)
        path=other/self.source.name;path.write_bytes(self.source.read_bytes())
        with self.assertRaisesRegex(ValueError,'REVIEWED_SOURCE_REQUIRED'):
            reviewed_source(self.ws,path,self.key,self.asset)

    def test_provenance_cannot_give_another_machine_identity(self):
        copied=self.copied()
        with self.assertRaisesRegex(ValueError,'REVIEWED_SOURCE_REQUIRED'):
            reviewed_source(self.ws,copied,'different-project',self.asset)

    def test_changed_copy_never_blocks_the_authoritative_original(self):
        copied=self.copied();copied.write_bytes(b'changed copy descriptor')
        caps={'tia':dict(apis={'17':'fixture'},openness_member=True,project_ready={'17':True})}
        rows=scan_projects(self.ws,[self.source,copied],self.root/'output',capabilities=caps,include_raw=False)['projects']
        original=next(row for row in rows if row['path']==str(self.source))
        changed=next(row for row in rows if row['path']==str(copied))
        self.assertTrue(original['ready'],original['issues'])
        self.assertTrue(changed['ready'],changed['issues'])
        self.assertEqual(changed['identity_status'],'PROJECT_ONLY')
        self.assertFalse(changed['metadata'].get('authoritative'))
        self.assertNotIn('SourceCopyProof',changed['metadata'])

    def test_creation_proof_is_not_a_claim_that_later_input_versions_are_identical(self):
        from coordinator.tia_source_copies import verified_copy_aliases
        copied=self.copied();initial=verified_copy_aliases(self.ws)[0]['container_manifest_sha256']
        (copied.parent/'System/PEData.plf').write_bytes(b'later copy version')
        caps={'tia':dict(apis={'17':'fixture'},openness_member=True,project_ready={'17':True})}
        row=scan_projects(self.ws,[copied],self.root/'output',capabilities=caps,include_raw=False)['projects'][0]
        request=project_request_v17(row,self.ws)
        self.assertNotEqual(initial,request['source']['container_manifest_sha256'])
        self.assertEqual(row['metadata']['source_copy_proof_scope'],'CREATION_SNAPSHOT')

    def test_scanner_explains_siemens_directory_limit_before_queue_submission(self):
        folder=self.root/('long_'+'x'*90)/('nested_'+'x'*45);folder.mkdir(parents=True)
        source=folder/'Long.ap17';source.write_bytes(b'fixture')
        result=scan_projects(self.ws,[source],self.root/'output',capabilities={'tia':{}},include_raw=False)
        row=result['projects'][0]
        self.assertFalse(row['ready']);self.assertIn('Siemens',row['issues']);self.assertIn('143',row['issues'])
        self.assertIn('папк',row['issues'].lower())


if __name__=='__main__':unittest.main()
