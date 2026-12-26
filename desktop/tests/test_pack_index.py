import hashlib,tempfile,unittest
from pathlib import Path
from coordinator.pack_catalog import initialise
from coordinator import pack_index as api

class IndexTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.cat=initialise(Path(self.tmp.name)/'Library')
  self.p=self.cat.register_project('PLC','TIA',{'fixture':'one'})['project_pack_id']
  self.data=b'<Document><SW.Blocks.FC ID="1"><Name>MotorStart</Name><!--keep--></SW.Blocks.FC></Document>'
  self.sha=hashlib.sha256(self.data).hexdigest()
  self.v=self.cat.add_version(self.p,'a'*64,{},'2026-11-21T00:00:00Z',100,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[self.sha]})['version_id']
  self.selection=[{'project_pack_id':self.p,'version_id':self.v}]
  self.obj=dict(object_id='FC1',project_pack_id=self.p,version_id=self.v,raw_sha256=self.sha,kind='XML',content=self.data,provenance={'member':'raw/FC1.xml'},dependencies=[])
 def test_build_search_source_provenance_and_manual_activation(self):
  index=api.build_index(self.cat,self.selection,[self.obj]);self.assertIsNone(api.get_active_index(self.cat))
  hit=api.search_index(self.cat,index['index_id'],'MotorStart',10)[0]
  self.assertEqual(hit['object_id'],'FC1');self.assertEqual(hit['provenance']['member'],'raw/FC1.xml')
  self.assertTrue(api.verify_index(self.cat,index['index_id']))
  api.activate_index(self.cat,index['index_id']);self.assertEqual(api.get_active_index(self.cat)['index_id'],index['index_id'])
  with self.assertRaises(ValueError):api.remove_index(self.cat,index['index_id'])
 def test_reuse_partial_missing_rollback_and_old_snapshot_preserved(self):
  first=api.build_index(self.cat,self.selection,[self.obj]);second=api.build_index(self.cat,self.selection,[self.obj],first['index_id'])
  self.assertEqual(second['reused'],1)
  partial=api.build_index(self.cat,self.selection,[],second['index_id']);self.assertEqual(partial['retained_missing'],1)
  self.assertEqual(api.search_index(self.cat,partial['index_id'],'MotorStart',10)[0]['source_status'],'MISSING_NOT_DELETED')
  api.activate_index(self.cat,first['index_id']);api.activate_index(self.cat,second['index_id']);api.rollback_index(self.cat)
  self.assertEqual(api.get_active_index(self.cat)['index_id'],first['index_id']);api.remove_index(self.cat,second['index_id'])
 def test_content_pin_foreign_selection_and_corruption_are_rejected(self):
  for change in ({'content':b'foreign'},{'raw_sha256':'b'*64},{'version_id':'00000000-0000-0000-0000-000000000000'}):
   with self.subTest(change=change),self.assertRaises(ValueError):api.build_index(self.cat,self.selection,[dict(self.obj,**change)])
  index=api.build_index(self.cat,self.selection,[self.obj]);path=self.cat.root/index['relative_path'];path.write_bytes(b'corrupt')
  with self.assertRaises(ValueError):api.search_index(self.cat,index['index_id'],'MotorStart',10)
 def test_cancel_leaves_no_snapshot_and_no_activation(self):
  with self.assertRaises(InterruptedError):api.build_index(self.cat,self.selection,[self.obj],cancel=lambda:True)
  self.assertEqual(api.list_indexes(self.cat),[]);self.assertIsNone(api.get_active_index(self.cat))
 def test_known_xml_keeps_ids_comments_unknown_schema_never_normalizes(self):
  from coordinator.pack_index import normalize_content
  text,signature,scope=normalize_content(self.data,'XML')
  self.assertIn('ID="1"',text);self.assertIn('<!--keep-->',text);self.assertEqual(scope,'SIEMENS_SW_BLOCKS_CANONICAL_V1')
  _,_,scope=normalize_content(b'<Unknown ID="1"/>','XML');self.assertEqual(scope,'RAW_BYTES_ONLY')
 def test_exact_managed_receipt_pin_membership(self):
  import json
  receipt={'schema':'factory-job-receipt-v2','result':{'files':[{'path':'raw/FC1.xml','sha256':self.sha}]}}
  data=json.dumps(receipt).encode();sha=hashlib.sha256(data).hexdigest();path=self.cat.root/'Catalog/Receipts'/f'{sha}.json';path.parent.mkdir();path.write_bytes(data)
  version=self.cat.add_version(self.p,sha,{},'2026-11-21T00:00:01Z',100,'VERIFIED','PARTIAL',metadata={'receipt_reference':{'path':path.relative_to(self.cat.root).as_posix(),'sha256':sha}})['version_id']
  selection=[dict(project_pack_id=self.p,version_id=version)];obj=dict(self.obj,version_id=version)
  self.assertEqual(api.build_index(self.cat,selection,[obj])['object_count'],1)
  with self.assertRaises(ValueError):api.build_index(self.cat,selection,[dict(obj,provenance={'member':'foreign.xml'})])
  indexed=api.build_index(self.cat,selection,[obj]);api.search_index(self.cat,indexed['index_id'],'MotorStart',10);path.write_bytes(b'changed-receipt')
  with self.assertRaises(ValueError):api.activate_index(self.cat,indexed['index_id'])
  with self.assertRaises(ValueError):api.search_index(self.cat,indexed['index_id'],'MotorStart',10)

 def test_same_raw_sha_reuses_across_selected_versions_and_keeps_new_provenance(self):
  first=api.build_index(self.cat,self.selection,[self.obj])
  version=self.cat.add_version(self.p,'c'*64,{},'2026-11-21T00:00:02Z',100,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[self.sha]})['version_id']
  second=api.build_index(self.cat,[dict(project_pack_id=self.p,version_id=version)],[dict(self.obj,version_id=version,provenance={'member':'new/FC1.xml'})],first['index_id'])
  self.assertEqual(second['reused'],1)
  hit=api.search_index(self.cat,second['index_id'],'MotorStart',10)[0]
  self.assertEqual(hit['version_id'],version);self.assertEqual(hit['provenance']['member'],'new/FC1.xml')
 def test_utf32_and_unreadable_object_report_without_losing_valid_objects(self):
  text='<Document><SW.Blocks.FC ID="2"><Name>WideMotor</Name></SW.Blocks.FC></Document>'
  raw=text.encode('utf-32');sha=hashlib.sha256(raw).hexdigest();bad=b'\xff\x00bad';badsha=hashlib.sha256(bad).hexdigest()
  version=self.cat.add_version(self.p,'d'*64,{},'2026-11-21T00:00:03Z',100,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[sha,badsha]})['version_id']
  objects=[dict(self.obj,version_id=version,content=raw,raw_sha256=sha),dict(self.obj,object_id='binary',version_id=version,content=bad,raw_sha256=badsha)]
  index=api.build_index(self.cat,[dict(project_pack_id=self.p,version_id=version)],objects)
  self.assertEqual(index['object_count'],1);self.assertEqual(len(index['skipped_objects']),1)
  self.assertEqual(api.search_index(self.cat,index['index_id'],'WideMotor',10)[0]['object_id'],'FC1')
 def test_changed_confirmed_parent_invalidates_child_without_inventing_new_links(self):
  old=b'ParentOld';new=b'ParentNew';oldsha=hashlib.sha256(old).hexdigest();newsha=hashlib.sha256(new).hexdigest()
  version=self.cat.add_version(self.p,'e'*64,{},'2026-11-21T00:00:04Z',100,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[self.sha,oldsha,newsha]})['version_id']
  selection=[dict(project_pack_id=self.p,version_id=version)]
  child=dict(self.obj,version_id=version,dependencies=[dict(object_id='Parent',raw_sha256=oldsha)])
  parent=dict(self.obj,object_id='Parent',version_id=version,kind='TEXT',content=old,raw_sha256=oldsha)
  first=api.build_index(self.cat,selection,[child,parent]);second=api.build_index(self.cat,selection,[child,dict(parent,content=new,raw_sha256=newsha)],first['index_id'])
  self.assertEqual(second['invalidated_dependencies'],1)
  self.assertEqual(api.search_index(self.cat,second['index_id'],'MotorStart',10)[0]['dependency_status'],'CHANGED_CONFIRMED_PARENT')

 def test_retained_missing_child_still_marks_confirmed_changed_parent(self):
  old=b'ParentOld';new=b'ParentNew';oldsha=hashlib.sha256(old).hexdigest();newsha=hashlib.sha256(new).hexdigest()
  version=self.cat.add_version(self.p,'f'*64,{},'2026-11-21T00:00:05Z',100,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[self.sha,oldsha,newsha]})['version_id']
  selection=[dict(project_pack_id=self.p,version_id=version)];child=dict(self.obj,version_id=version,dependencies=[dict(object_id='Parent',raw_sha256=oldsha)])
  parent=dict(self.obj,object_id='Parent',version_id=version,kind='TEXT',content=old,raw_sha256=oldsha)
  first=api.build_index(self.cat,selection,[child,parent]);second=api.build_index(self.cat,selection,[dict(parent,content=new,raw_sha256=newsha)],first['index_id'])
  self.assertEqual(second['retained_missing'],1);self.assertEqual(second['invalidated_dependencies'],1)
  hit=api.search_index(self.cat,second['index_id'],'MotorStart',10)[0]
  self.assertEqual(hit['source_status'],'MISSING_NOT_DELETED');self.assertEqual(hit['dependency_status'],'CHANGED_CONFIRMED_PARENT')

 def test_repeated_queries_reuse_verified_snapshot_hash_but_mutation_invalidates_it(self):
  from unittest.mock import patch
  index=api.build_index(self.cat,self.selection,[self.obj]);path=self.cat.root/index['relative_path']
  original=api.digest
  with patch.object(api,'digest',wraps=original) as hashed:
   self.assertEqual(len(api.search_index(self.cat,index['index_id'],'MotorStart',10)),1)
   self.assertEqual(len(api.search_index(self.cat,index['index_id'],'MotorStart',10)),1)
   self.assertEqual(sum(Path(call.args[0]).resolve()==path.resolve() for call in hashed.call_args_list),1)
   path.write_bytes(b'changed-index')
   with self.assertRaises(ValueError):api.search_index(self.cat,index['index_id'],'MotorStart',10)

 def test_partial_new_version_retains_absent_old_object_with_its_true_source(self):
  first=api.build_index(self.cat,self.selection,[self.obj])
  newer=self.cat.add_version(self.p,'1'*64,{},'2026-11-21T01:00:00Z',0,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[]})['version_id']
  second=api.build_index(self.cat,[dict(project_pack_id=self.p,version_id=newer)],[],first['index_id'])
  self.assertEqual(second['retained_missing'],1)
  hit=api.search_index(self.cat,second['index_id'],'MotorStart')[0];self.assertEqual(hit['version_id'],self.v);self.assertEqual(hit['source_status'],'MISSING_NOT_DELETED')
  self.assertIn(self.v,[selection['version_id'] for selection in second['retained_source_selections']]);self.assertTrue(api.verify_index(self.cat,second['index_id']))
 def test_complete_new_version_absence_records_metadata_without_deleting_old_snapshot(self):
  first=api.build_index(self.cat,self.selection,[self.obj])
  newer=self.cat.add_version(self.p,'2'*64,{},'2026-11-21T02:00:00Z',0,'VERIFIED','COMPLETE',metadata={'raw_sha256s':[]})['version_id']
  second=api.build_index(self.cat,[dict(project_pack_id=self.p,version_id=newer)],[],first['index_id'])
  self.assertEqual(second['object_count'],0);self.assertEqual(second['removed_objects'][0]['version_id'],self.v)
  self.assertEqual(len(api.search_index(self.cat,first['index_id'],'MotorStart')),1)
 def test_plain_text_kinds_reuse_exact_identity_bytes(self):
  data=b'Unchanged plain text';sha=__import__('hashlib').sha256(data).hexdigest()
  version=self.cat.add_version(self.p,'3'*64,{},'2026-11-21T03:00:00Z',100,'VERIFIED','PARTIAL',metadata={'raw_sha256s':[sha]})['version_id'];choices=[dict(project_pack_id=self.p,version_id=version)]
  for kind in ('AWL','TXT','CSV'):
   obj=dict(self.obj,version_id=version,content=data,raw_sha256=sha,kind=kind)
   first=api.build_index(self.cat,choices,[obj]);second=api.build_index(self.cat,choices,[obj],first['index_id']);self.assertEqual(second['reused'],1,kind)

 def test_same_size_snapshot_mutation_with_restored_mtime_never_hits_verified_cache(self):
  import os
  index=api.build_index(self.cat,self.selection,[self.obj]);path=self.cat.root/index['relative_path']
  self.assertEqual(len(api.search_index(self.cat,index['index_id'],'MotorStart')),1)
  before=path.stat();data=path.read_bytes();changed=data.replace(b'MotorStart',b'RotorStart');self.assertNotEqual(changed,data);self.assertEqual(len(changed),len(data))
  path.write_bytes(changed);os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
  self.assertEqual(path.stat().st_size,before.st_size);self.assertEqual(path.stat().st_mtime_ns,before.st_mtime_ns)
  with self.assertRaises(ValueError):api.search_index(self.cat,index['index_id'],'MotorStart')

 def test_unavailable_change_identity_bypasses_snapshot_cache(self):
  from unittest.mock import patch
  index=api.build_index(self.cat,self.selection,[self.obj]);path=self.cat.root/index['relative_path'];original=api.digest
  with patch.object(api,'_signature',return_value=None),patch.object(api,'digest',wraps=original) as hashed:
   api.search_index(self.cat,index['index_id'],'MotorStart');api.search_index(self.cat,index['index_id'],'MotorStart')
   self.assertEqual(sum(Path(call.args[0]).resolve()==path.resolve() for call in hashed.call_args_list),2)
