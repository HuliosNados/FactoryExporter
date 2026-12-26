"""Compile a derived worker and exercise fake XML exporters, never Siemens."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from coordinator.tia_xml_attempts import read_attempts
from tools.build_tia_direct_worker import original_source

ROOT=Path(__file__).resolve().parents[2]
BASE=ROOT/'native/KT4_BULK_FIRST_0.2_CONTINUATION/src'
CSC=Path(os.environ.get('WINDIR','C:/Windows'))/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'

FIXTURE=r'''
using System;
using System.IO;
using System.Collections.Generic;
using System.Reflection;
using System.Web.Script.Serialization;
public class Exportable { public void Export(FileInfo file) { File.WriteAllText(file.FullName,"<root/>"); } }
public class Failing { public void Export(FileInfo file) { throw new IOException("controlled-failure"); } }
public class Unsupported { }
public class XmlContract {
 static Type T=typeof(KT4TiaLab.TiaWorker);
 static object Call(string name, params object[] args) {
  MethodInfo method=T.GetMethod(name,BindingFlags.NonPublic|BindingFlags.Static);
  if(method==null)throw new Exception("missing XML protocol: "+name);
  return method.Invoke(null,args);
 }
 static void Export(object obj,string oid,bool hidden) {
  var row=new Dictionary<string,object>{{"object_id",oid},{"native_path","/"+oid},
   {"attributes",new Dictionary<string,object>{{"IsKnowHowProtected",hidden}}},{"status","INVENTORIED_ONLY"}};
  Call("TryExport",obj,row);
 }
 public static int Main(string[] args) {
  T.GetField("JobDir",BindingFlags.NonPublic|BindingFlags.Static).SetValue(null,args[0]);
  Export(new Exportable(),"ok",false);
  Export(new Failing(),"retry",false);
  Export(new Exportable(),"retry",false);
  Export(new Unsupported(),"unattempted",false);
  Export(new Exportable(),"hidden",true);
  File.WriteAllText(Path.Combine(args[0],"closure.json"),new JavaScriptSerializer().Serialize(Call("XmlAttemptClosure")));
  return 0;
 }
}
'''


class XmlWorkerContractTests(unittest.TestCase):
    @unittest.skipUnless(CSC.is_file(),'Windows .NET Framework compiler required')
    def test_derived_worker_records_only_invocations_and_hash_closes_stream(self):
        original=(BASE/'TiaWorker.cs').read_text(encoding='utf-8-sig')
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); worker=root/'TiaWorker.cs'; fixture=root/'Fixture.cs'; exe=root/'contract.exe'
            worker.write_text(original_source(original),encoding='utf-8-sig')
            fixture.write_text(FIXTURE,encoding='utf-8')
            compile_run=subprocess.run([str(CSC),'/nologo','/target:exe','/platform:x64',
                '/reference:System.Web.Extensions.dll','/reference:System.Xml.Linq.dll',
                '/main:XmlContract','/out:'+str(exe),str(worker),str(BASE/'BulkFirst.cs'),
                str(BASE/'LegacyV13Acceptance.cs'),str(fixture)],capture_output=True,text=True,timeout=60)
            self.assertEqual(compile_run.returncode,0,compile_run.stdout+compile_run.stderr)
            result=subprocess.run([str(exe),str(root)],capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            closure=json.loads((root/'closure.json').read_text())
            projection=read_attempts((root/'xml_export_attempts.jsonl').read_bytes(),closure)
            self.assertTrue(projection['complete'])
            self.assertEqual(closure['started'],4)
            self.assertEqual(projection['attempted'],{('ok','XML_EXPORT'),('retry','XML_EXPORT'),('hidden','XML_EXPORT')})
            self.assertEqual(projection['succeeded']-projection['protected'],{('ok','XML_EXPORT'),('retry','XML_EXPORT')})
            self.assertEqual((BASE/'TiaWorker.cs').read_text(encoding='utf-8-sig'),original)


if __name__=='__main__':unittest.main()
