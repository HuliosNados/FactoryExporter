"""Offline vertical slice from historical receipt to portable viewer and index."""
import hashlib,json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from coordinator.files import canonical
from coordinator.pack_catalog import initialise,Catalog
from factory_desktop.services.pack_sources import scan_saved_packs,register_saved_packs
from factory_desktop.services.pack_payloads import resolve_payloads,index_objects
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.services.preview import preview_raw

class LibraryRoundtripTests(unittest.TestCase):
    def test_receipt_system_pdf_transfer_relocation_preview_and_index(self):
        from coordinator.pack_documents import Documents
        from coordinator.pack_transfer import export_packs,import_packs
        from coordinator.pack_index import build_index,search_index,activate_index,get_active_index
        from test_pack_documents import pdf_bytes
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);workspace=root/'Workspace';workspace.mkdir();destination=root/'Legacy';destination.mkdir()
            job='868a9420-49f8-43d4-95e8-451d35b37ae5';member=f'state/jobs/tia_v17/{job}/FB20.xml'
            raw=workspace/member;raw.parent.mkdir(parents=True);raw.write_bytes(b'<Document><SW.Blocks.FB ID="20"><Name>MotorStart</Name></SW.Blocks.FB></Document>')
            pin=hashlib.sha256(raw.read_bytes()).hexdigest();request=dict(source=dict(format='TIA_PORTAL',path='C:/Source/PLC.ap17',exact_version='17',display_name='КМ5'),identity={'scope':'PROJECT_ONLY'},delivery={'destination':str(destination)})
            receipt=dict(schema='factory-job-receipt-v2',job_id=job,execution_kind='NATIVE',native_verified=True,audit={'kind':'NATIVE','verified':True},request=request,
                         result={'schema':'factory-tia-v17-result-v1','files':[dict(path=member,sha256=pin,bytes=raw.stat().st_size)]})
            receipt_path=workspace/f'state/jobs/receipts/{job}.json';receipt_path.parent.mkdir();receipt_path.write_bytes(canonical(receipt))
            details=dict(sealed=True,cleanup_proven=True,receipt={'path':receipt_path.relative_to(workspace).as_posix(),'sha256':hashlib.sha256(receipt_path.read_bytes()).hexdigest()})
            with closing(sqlite3.connect(workspace/'state/jobs/queue.sqlite')) as db:
                db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
                db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(job,'PARTIAL',json.dumps(request),json.dumps(details),'2026-11-21T00:00:00Z'))
                db.commit()
            catalog=initialise(root/'LibraryA');register_saved_packs(catalog,scan_saved_packs(workspace,destination));pack=catalog.list_projects()[0];pid=pack['project_pack_id']
            system=catalog.create_system('Линия 1',[pid]);docs=Documents(catalog);pdf=root/'Схема.pdf';pdf.write_bytes(pdf_bytes('Motor drawing'))
            revision=docs.import_pdf(pdf,project_ids=[pid]);docs.set_primary_revision(pid,revision['document_id'],revision['revision_id'])
            archive=root/'bundle.zip';export_packs(catalog,archive,[],system_ids=[system['system_id']],version_ids='all',resolver=lambda v:list(resolve_payloads(catalog,v,workspace)))
            target=initialise(root/'LibraryB');report=import_packs(target,archive);self.assertEqual(report['errors'],[])
            moved=root/'Библиотека 你好';target.root.rename(moved);target=Catalog(moved);project=target.get_project(pid);version=target.list_versions(pid)[0]
            self.assertEqual(target.list_systems()[0]['member_project_pack_ids'],[pid]);self.assertEqual(Documents(target).extract_text(revision['revision_id'])['status'],'EXTRACTED')
            data=load_saved_version(root/'MissingWorkspace',project,version,[],library_root=moved)
            self.assertEqual(len(data['raws']),1);preview=preview_raw(data['raws'][0]);self.assertIn('MotorStart',preview['text']);self.assertNotIn('error',preview)
            selections=[dict(project_pack_id=pid,version_id=version['version_id'])];index=build_index(target,selections,lambda:index_objects(target,selections,root/'MissingWorkspace'))
            hit=search_index(target,index['index_id'],'MotorStart')[0];self.assertEqual(hit['provenance']['member'],member)
            self.assertIsNone(get_active_index(target));activate_index(target,index['index_id']);self.assertEqual(get_active_index(target)['index_id'],index['index_id'])
            Path(data['raws'][0]['path']).write_bytes(b'changed');self.assertIn('error',preview_raw(data['raws'][0]))
            self.assertEqual(hashlib.sha256(raw.read_bytes()).hexdigest(),pin)

if __name__=='__main__':unittest.main()
