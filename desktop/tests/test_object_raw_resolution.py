import unittest
from factory_desktop.ui.details import resolve_raw

class ObjectRawResolutionTests(unittest.TestCase):
 def obj(self):return dict(id='obj-a',raw_id='source-a',owner='cpu-a',software_id='sw-a',occurrence_id='occ-a')
 def raw(self):return dict(id='raw-a',owner='cpu-a',occurrence_id='occ-a',metadata=dict(source_key='source-a',native_software_id='sw-a',object_id='obj-a'))
 def test_exact_owner_software_occurrence(self):
    raw=self.raw();self.assertIs(resolve_raw(self.obj(),[raw]),raw)
 def test_missing_ids_do_not_match_nulls(self):
    self.assertIsNone(resolve_raw(dict(id='another',owner='cpu-a'),[dict(id='raw-a',owner='cpu-a',metadata={})]))
 def test_other_occurrence_or_software_does_not_match(self):
    for key,value in [('occurrence_id','occ-b'),('software_id','sw-b'),('owner','cpu-b')]:
      obj=self.obj();obj[key]=value;self.assertIsNone(resolve_raw(obj,[self.raw()]))
 def test_ambiguous_context_requires_explicit_selection(self):
    raw=self.raw();other=self.raw();other['id']='raw-b';self.assertIsNone(resolve_raw(self.obj(),[raw,other]))
if __name__=='__main__':unittest.main()
