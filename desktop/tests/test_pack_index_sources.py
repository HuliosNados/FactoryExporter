"""Verified PDF page and receipt-derived Classic CALL index sources; isolated roots."""
import csv,hashlib,io,json,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator import pack_index as api
from factory_desktop.services.pack_payloads import index_objects

def pdf_pages(texts):
 objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids ['+b' '.join(f'{4+n*2} 0 R'.encode() for n in range(len(texts)))+b'] /Count '+str(len(texts)).encode()+b' >>',b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
 for n,text in enumerate(texts):
  stream=('BT /F1 12 Tf 40 100 Td ('+text+') Tj ET').encode('ascii')
  objects.extend([b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 3 0 R >> >> /Contents '+str(5+n*2).encode()+b' 0 R >>',b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream'])
 data=b'%PDF-1.4\n';offsets=[]
 for n,obj in enumerate(objects,1):offsets.append(len(data));data+=f'{n} 0 obj\n'.encode()+obj+b'\nendobj\n'
 xref=len(data);data+=f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode()+b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets)
 return data+f'trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()

class IndexSourcesTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.parent=Path(self.temp.name);self.cat=initialise(self.parent/'Library')
  self.pid=self.cat.register_project('PLC','STEP7_CLASSIC',{'fixture':'index-sources'})['project_pack_id']
 def document(self):
  path=self.parent/'pages.pdf';path.write_bytes(pdf_pages(['DistinctFirst','','DistinctThird']));docs=Documents(self.cat)
  return docs.import_pdf(path,project_ids=[self.pid])
 def version(self,target=b'CALLEE ORIGINAL',duplicate=False,call_rows=None,structure_override=None):
  vid=str(uuid.uuid4());base=f'Project_Packs/{self.pid}/Versions/{vid}';folder=self.cat.root/base;folder.mkdir(parents=True)
  files={'source/controllers/c1/programs/p1/blocks/FC1.awl':b'CALL FC 2\n','source/controllers/c1/programs/p1/blocks/FC2.awl':target,'source/controllers/c2/programs/p1/blocks/FC3.awl':b'OTHER CONTROLLER'}
  if duplicate:files['source/controllers/c1/programs/p1/blocks/FC2.stl']=target
  stream=io.StringIO(newline='');writer=csv.DictWriter(stream,fieldnames=['SourceFile','Caller','CallType','TargetRaw','Target']);writer.writeheader()
  rows=[('FC 2','FC2','CALL'),('#dynamic','FC2','CALL'),('FC3','FC3','CALL'),('FC2','FC2','DYNAMIC')] if call_rows is None else call_rows
  for raw,target_value,kind in rows:writer.writerow(dict(SourceFile=r'controllers\c1\programs\p1\blocks\FC1.awl',Caller='FC1',CallType=kind,TargetRaw=raw,Target=target_value))
  files['derived/PROGRAM_STRUCTURE.csv']=(stream.getvalue() if structure_override is None else structure_override).encode('utf-16')
  refs=[];pins=[]
  for relative,data in files.items():
   path=folder/'raw'/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data);sha=hashlib.sha256(data).hexdigest();member=f'C:/Saved/{vid}/'+relative
   refs.append(dict(path='raw/'+relative,relative_path=relative,original_member=member,sha256=sha,bytes=len(data)));pins.append(dict(path=member,sha256=sha,bytes=len(data)))
  manifest=dict(schema='factory-portable-raw-v1',version_id=vid,files=refs);path=folder/'manifest.json';path.write_text(json.dumps(manifest),encoding='utf-8')
  return self.cat.add_version(self.pid,hashlib.sha256(vid.encode()).hexdigest(),{'kind':'portable_bundle','manifest_path':path.relative_to(self.cat.root).as_posix(),'manifest_sha256':hashlib.sha256(path.read_bytes()).hexdigest()},'2026-11-21T00:00:00Z',sum(len(v) for v in files.values()),'VERIFIED','PARTIAL',version_id=vid,metadata={'files':pins})
 def test_pdf_pages_are_verified_once_per_batch_and_do_not_share_one_cached_text(self):
  revision=self.document();choices=[dict(project_pack_id=self.pid,revision_id=revision['revision_id'])]
  from coordinator import pdf_engine
  with patch.object(pdf_engine,'extract_pages',wraps=pdf_engine.extract_pages) as extracted:
   objects=list(index_objects(self.cat,choices,self.parent));self.assertEqual(len(objects),3)
   first=api.build_index(self.cat,choices,objects);second=api.build_index(self.cat,choices,objects,first['index_id'])
   self.assertEqual(extracted.call_count,1)
  self.assertEqual(first['object_count'],2);self.assertEqual(len(first['document_gaps']),1);self.assertEqual(second['reused'],2)
  hit=api.search_index(self.cat,second['index_id'],'DistinctThird')[0]
  self.assertEqual(hit['provenance']['page_index'],2);self.assertNotIn('DistinctFirst',hit['text']);self.assertEqual(hit['raw_sha256'],revision['sha256'])
 def test_pdf_selection_rejects_forged_text_and_out_of_selection_pages(self):
  revision=self.document();all_choices=[dict(project_pack_id=self.pid,revision_id=revision['revision_id'])];objects=list(index_objects(self.cat,all_choices,self.parent));self.assertTrue(objects)
  choices=[dict(project_pack_id=self.pid,revision_id=revision['revision_id'],pages=[0])]
  with self.assertRaises(ValueError):api.build_index(self.cat,choices,[dict(objects[0],content='FORGED')])
  with self.assertRaises(ValueError):api.build_index(self.cat,choices,[objects[2]])
  self.assertEqual(len(list(index_objects(self.cat,choices,self.parent))),1)
 def test_classic_dependencies_require_pinned_static_same_program_unique_target(self):
  version=self.version();choices=[dict(project_pack_id=self.pid,version_id=version['version_id'])]
  objects=list(index_objects(self.cat,choices,self.parent));caller=next(o for o in objects if o['provenance']['relative_path'].endswith('FC1.awl'))
  self.assertEqual(len(caller['dependencies']),1);edge=caller['dependencies'][0]
  self.assertTrue(edge['object_id'].endswith('/c1/programs/p1/blocks/FC2.awl'));self.assertTrue(edge['provenance']['member'].endswith('derived/PROGRAM_STRUCTURE.csv'));self.assertEqual(edge['relationship'],'STATIC_CALL')
  ambiguous=self.version(duplicate=True);rows=list(index_objects(self.cat,[dict(project_pack_id=self.pid,version_id=ambiguous['version_id'])],self.parent));self.assertEqual(next(o for o in rows if o['provenance']['relative_path'].endswith('FC1.awl'))['dependencies'],[])
 def test_callee_change_invalidates_unchanged_caller_across_exact_raw_versions(self):
  old=self.version();choice=[dict(project_pack_id=self.pid,version_id=old['version_id'])];first=api.build_index(self.cat,choice,lambda:index_objects(self.cat,choice,self.parent))
  new=self.version(target=b'CALLEE CHANGED');choices=[dict(project_pack_id=self.pid,version_id=new['version_id'])];second=api.build_index(self.cat,choices,lambda:index_objects(self.cat,choices,self.parent),first['index_id'])
  hit=next(hit for hit in api.search_index(self.cat,second['index_id'],'CALL') if hit['provenance']['relative_path'].endswith('FC1.awl'))
  self.assertEqual(hit['dependency_status'],'CHANGED_CONFIRMED_PARENT');self.assertEqual(hit['processing'],'REPROCESSED');self.assertEqual(second['invalidated_dependencies'],1)

 def test_unproven_symbolic_or_indirect_raw_target_never_uses_a_numeric_fallback(self):
  version=self.version(call_rows=[('MW20','FC2','CALL'),('"Symbolic"','FC2','CALL')]);choices=[dict(project_pack_id=self.pid,version_id=version['version_id'])]
  caller=next(obj for obj in index_objects(self.cat,choices,self.parent) if obj['provenance']['relative_path'].endswith('FC1.awl'));self.assertEqual(caller['dependencies'],[])
  static=self.version(call_rows=[('','FC2','UC')]);choices=[dict(project_pack_id=self.pid,version_id=static['version_id'])]
  caller=next(obj for obj in index_objects(self.cat,choices,self.parent) if obj['provenance']['relative_path'].endswith('FC1.awl'));self.assertEqual(len(caller['dependencies']),1)
 def test_malformed_structure_csv_is_indexable_text_but_never_partial_edge_proof(self):
  text='SourceFile,Caller,CallType,TargetRaw,Target\ncontrollers/c1/programs/p1/blocks/FC1.awl,FC1,CALL,FC2,FC2\n"unfinished'
  version=self.version(structure_override=text);choices=[dict(project_pack_id=self.pid,version_id=version['version_id'])]
  objects=list(index_objects(self.cat,choices,self.parent));caller=next(obj for obj in objects if obj['provenance']['relative_path'].endswith('FC1.awl'))
  self.assertEqual(caller['dependencies'],[]);self.assertTrue(any(obj['kind']=='CSV' for obj in objects))

 def test_changed_unreadable_callee_still_invalidates_confirmed_caller(self):
  old=self.version();choices=[dict(project_pack_id=self.pid,version_id=old['version_id'])];first=api.build_index(self.cat,choices,lambda:index_objects(self.cat,choices,self.parent))
  new=self.version(target=b'\xffunreadable');choices=[dict(project_pack_id=self.pid,version_id=new['version_id'])];second=api.build_index(self.cat,choices,lambda:index_objects(self.cat,choices,self.parent),first['index_id'])
  caller=next(hit for hit in api.search_index(self.cat,second['index_id'],'CALL') if hit['provenance']['relative_path'].endswith('FC1.awl'))
  self.assertEqual(caller['dependency_status'],'CHANGED_CONFIRMED_PARENT');self.assertEqual(second['invalidated_dependencies'],1);self.assertEqual(len(second['skipped_objects']),1)
 def test_verified_pdf_text_preserves_literal_leading_unicode_bom(self):
  revision=self.document();choices=[dict(project_pack_id=self.pid,revision_id=revision['revision_id'],pages=[0])]
  with patch('coordinator.pdf_engine.extract_pages',return_value=[{'page_index':0,'page_number':1,'text':'\ufeffLiteralPageText'}]):
   objects=list(index_objects(self.cat,choices,self.parent));index=api.build_index(self.cat,choices,objects)
  self.assertEqual(api.search_index(self.cat,index['index_id'],'LiteralPageText')[0]['text'],'\ufeffLiteralPageText')

 def test_rebuilding_pdf_subset_never_retains_pages_the_user_excluded(self):
  revision=self.document();choices=[dict(project_pack_id=self.pid,revision_id=revision['revision_id'])]
  first=api.build_index(self.cat,choices,lambda:index_objects(self.cat,choices,self.parent))
  subset=[dict(project_pack_id=self.pid,revision_id=revision['revision_id'],pages=[0])]
  second=api.build_index(self.cat,subset,lambda:index_objects(self.cat,subset,self.parent),first['index_id'])
  self.assertEqual(second['object_count'],1);self.assertEqual(second['retained_missing'],0);self.assertEqual(api.search_index(self.cat,second['index_id'],'DistinctThird'),[])

 def test_unavailable_change_identity_bypasses_pdf_text_cache(self):
  from coordinator import pdf_engine
  revision=self.document()
  with patch.object(api,'_signature',return_value=None),patch.object(pdf_engine,'extract_pages',wraps=pdf_engine.extract_pages) as extracted:
   api.verified_pdf_pages(self.cat,revision['revision_id'],[0],project_pack_id=self.pid)
   api.verified_pdf_pages(self.cat,revision['revision_id'],[0],project_pack_id=self.pid)
   self.assertEqual(extracted.call_count,2)
