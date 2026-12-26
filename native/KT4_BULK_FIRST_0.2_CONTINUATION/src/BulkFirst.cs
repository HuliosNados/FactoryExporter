using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Xml;
using System.Xml.Linq;
namespace KT4TiaLab {
 public static partial class TiaWorker {
  static readonly Stopwatch BulkLifetime=Stopwatch.StartNew();
  static readonly Dictionary<string,object> BulkTimes=new Dictionary<string,object>();
  static readonly Dictionary<string,Dictionary<string,object>> BulkSeen=new Dictionary<string,Dictionary<string,object>>(StringComparer.Ordinal);
  static readonly Dictionary<string,Dictionary<string,object>> BulkTables=new Dictionary<string,Dictionary<string,object>>(StringComparer.Ordinal);
  static readonly HashSet<string> BulkSkip=new HashSet<string>(StringComparer.Ordinal);
  static bool BulkActive; static DateTime BulkPortalBegin; static int BulkPortalPid;
  static long BulkSoftPrivate; static int BulkDone,BulkCovered,BulkCheckpoint=16;
  [StructLayout(LayoutKind.Sequential)] struct BulkMem {
   public uint length,load; public ulong total,available,totalPage,availablePage,totalVirtual,availableVirtual,extended;
  }
  [DllImport("kernel32.dll",SetLastError=true)] static extern bool GlobalMemoryStatusEx(ref BulkMem memory);
  static bool BulkRequested() {
   if(Request==null || !Request.ContainsKey("campaign")) return false;
   var c=Request["campaign"] as Dictionary<string,object>;
   return c!=null && c.ContainsKey("bulk_first") && c["bulk_first"] is bool && (bool)c["bulk_first"];
  }
  static void BulkTime(string name,double ms) {
   if(!BulkRequested())return; object old; BulkTimes[name]=(BulkTimes.TryGetValue(name,out old) && old is double ? (double)old : 0.0)+ms;
  }
  static void BulkOnPortal(Process p) {
   if(!BulkRequested())return;BulkPortalPid=p.Id;
   double value=(p.StartTime.ToUniversalTime()-BulkPortalBegin).TotalMilliseconds;
   BulkTimes["portal_process_start_ms"]=value>=0?(object)value:"NOT_MEASURED";
  }
  static void BulkObserve(Dictionary<string,object> row) {
   if(!BulkActive || row==null)return;
   string id=Text(row["object_id"]);Dictionary<string,object> old;
   if(row.ContainsKey("identity_ambiguous_in_page") && row["identity_ambiguous_in_page"] is bool && (bool)row["identity_ambiguous_in_page"])
    throw new InvalidOperationException("BULK_AMBIGUOUS_NATIVE_IDENTITY");
   if(BulkSeen.TryGetValue(id,out old)) foreach(string k in new[]{"name","native_type","controller_or_hmi_id"})
    if(Text(old.ContainsKey(k)?old[k]:null)!=Text(row.ContainsKey(k)?row[k]:null))throw new InvalidOperationException("BULK_IDENTITY_COLLISION");
   if(BulkSeen.Count>=20000 && !BulkSeen.ContainsKey(id))throw new InvalidOperationException("BULK_METADATA_BOUND");
   BulkSeen[id]=row;
  }
  static void BulkExpected(Dictionary<string,object> task,Dictionary<string,object> row) {
   foreach(string k in new[]{"object_id","native_type","controller_or_hmi_id","program_instance_id"}) {
    string key="expected_"+k;
    if(task.ContainsKey(key) && Text(task[key])!=Text(row.ContainsKey(k)?row[k]:null))throw new InvalidOperationException("BULK_IDENTITY_MISMATCH:"+k);
   }
  }
  static object BulkInvoke(System.Reflection.MethodInfo method,object obj,object[] args) {
   Stopwatch watch=Stopwatch.StartNew();try{return method.Invoke(obj,args);}finally{BulkTime("native_export_ms",watch.Elapsed.TotalMilliseconds);}
  }
  static string BulkStopReason() {
   BulkMem mem=new BulkMem();mem.length=(uint)Marshal.SizeOf(typeof(BulkMem));
   if(!GlobalMemoryStatusEx(ref mem))return "MEMORY_OBSERVATION_FAILED";
   long own,portal=0;
   using(Process p=Process.GetCurrentProcess()){p.Refresh();own=p.PrivateMemorySize64;}
   if(BulkPortalPid>0)using(Process p=Process.GetProcessById(BulkPortalPid)) {
    if(p.HasExited)return "PORTAL_EXITED";p.Refresh();portal=p.PrivateMemorySize64;
   }
   if(BulkDone%BulkCheckpoint==0)Append("bulk_memory.jsonl",D("utc",Now(),"windows_used_bytes",mem.total-mem.available,
    "worker_private_bytes",own,"portal_private_bytes",portal,"sum_is_not_full_job_commit",true,"soft_private_stop_bytes",BulkSoftPrivate));
   return BulkPolicyStop((long)(mem.total-mem.available),own+portal,BulkSoftPrivate,BulkLifetime.Elapsed.TotalSeconds);
  }
  static string BulkPolicyStop(long windows,long observed,long soft,double seconds) {
   if(windows>=15000000000L)return "WINDOWS_SOFT_STOP_15GB";
   if(observed>=soft)return "OBSERVED_PRIVATE_SOFT_STOP";
   if(seconds>=540)return "SESSION_SOFT_TIME_STOP_540S";return null;
  }
  static int BulkPriority(Dictionary<string,object> row) {
   string t=Text(row["native_type"]);
   if(t.EndsWith("TagTable",StringComparison.Ordinal))return 0;
   if(t.Contains(".Blocks."))return 1;if(t.Contains(".Types."))return 2;
   if(t.EndsWith(".PlcTag",StringComparison.Ordinal)||t=="Siemens.Engineering.Hmi.Tag.Tag")return 9;
   return 3;
  }
  // Match the accepted Python tag index: unique scalar Name, no duplicate attributes.
  static HashSet<string> BulkTagNames(string file,string elementType) {
   if(new FileInfo(file).Length>8*1024*1024)throw new InvalidOperationException("BULK_TAG_XML_INDEX_BOUND");
   var counts=new Dictionary<string,int>(StringComparer.Ordinal);var good=new HashSet<string>(StringComparer.Ordinal);
   var settings=new XmlReaderSettings{DtdProcessing=DtdProcessing.Prohibit,XmlResolver=null,MaxCharactersInDocument=8*1024*1024};
   using(XmlReader reader=XmlReader.Create(file,settings)) {
    while(reader.Read())if(reader.NodeType==XmlNodeType.Element && reader.LocalName==elementType) {
     XElement tag;using(XmlReader subtree=reader.ReadSubtree())tag=XElement.Load(subtree);
     var attrs=tag.Elements().Where(x=>x.Name.LocalName=="AttributeList").SelectMany(x=>x.Elements()).ToList();
     var names=attrs.Where(x=>x.Name.LocalName=="Name" && !x.HasElements).ToList();
     string name=names.Count==1?names[0].Value:null;if(name==null)continue;
     if(!counts.ContainsKey(name))counts[name]=0;counts[name]++;
     if(!attrs.GroupBy(x=>x.Name.LocalName).Any(g=>g.Count()>1))good.Add(name);
    }
   }
   good.RemoveWhere(n=>counts[n]!=1);return good;
  }
  static void BulkTable(Dictionary<string,object> row) {
   string type=Text(row["native_type"]);
   if(Text(row["status"])!="EXPORTED" || (type!="Siemens.Engineering.SW.Tags.PlcTagTable" && type!="Siemens.Engineering.Hmi.Tag.TagTable"))return;
   foreach(Dictionary<string,object> file in (IEnumerable)row["raw_exports"]) {
    string path=Path.Combine(JobDir,Text(file["relative_path"]).Replace('/',Path.DirectorySeparatorChar));
    if(Path.GetExtension(path).ToLowerInvariant()!=".xml")continue;
    try {
     var names=BulkTagNames(path,type.Contains(".Hmi.")?"Hmi.Tag.Tag":"SW.Tags.PlcTag");
     BulkTables[Text(row["object_id"])]=D("names",names,"raw",file,"controller_or_hmi_id",row["controller_or_hmi_id"],"program_instance_id",row["program_instance_id"]);
    }catch(Exception e){Append("bulk_parent_content_gaps.jsonl",D("table_id",row["object_id"],"reason",Unwrap(e).Message));}
   }
  }
  static bool BulkCoveredByTable(Dictionary<string,object> task) {
   if(!task.ContainsKey("expected_parent_id") || !task.ContainsKey("expected_name"))return false;
   string type=Text(task["expected_native_type"]);
   if(type!="Siemens.Engineering.SW.Tags.PlcTag" && type!="Siemens.Engineering.Hmi.Tag.Tag")return false;
   Dictionary<string,object> parent;if(!BulkTables.TryGetValue(Text(task["expected_parent_id"]),out parent))return false;
   if(Text(parent["controller_or_hmi_id"])!=Text(task["expected_controller_or_hmi_id"]) || Text(parent["program_instance_id"])!=Text(task["expected_program_instance_id"]))return false;
   if(!((HashSet<string>)parent["names"]).Contains(Text(task["expected_name"])))return false;
   Append("bulk_table_members.jsonl",D("identity_key",task["expected_object_id"],"parent_table_identity",task["expected_parent_id"],"raw",parent["raw"],
    "source_sha256",R("descriptor_sha256"),"controller_or_hmi_id",parent["controller_or_hmi_id"],"program_instance_id",parent["program_instance_id"],"status","PARENT_RAW_CONTENT_PENDING_FINAL_AUDIT","native_object_export_performed",false));
   return true;
  }
  [MethodImpl(MethodImplOptions.NoInlining)] static void BulkOne(Dictionary<string,object> task) {
   string action=Text(task["action"]);var route=CampaignRoute(task["route"]);Dictionary<string,object> row;string s=null,o=null,p=null;
   if(action=="EXPORT" && BulkCoveredByTable(task)){BulkCovered++;return;}
   object obj=action=="EXPORT"?CampaignResolveExport(route,out row):CampaignResolve(route,out row,out s,out o,out p);
   BulkExpected(task,row);
   if(action=="EXPORT") {
    CampaignExports++;SoftwareTopic=obj.GetType().FullName.Contains(".Hmi.")?"HMI_SCREENS":"PLC_BLOCKS";
    TryExport(obj,row);
    if(CampaignEmitted.Contains(Text(row["object_id"])))Append("objects.jsonl",row);else CampaignEmit(row);
    BulkTable(row);
    Append("campaign_exports.jsonl",D("identity_key",row["object_id"],"route",route,"status",row["status"],"raw_exports",row["raw_exports"],"native_type",row["native_type"]));
   } else if(action=="SCAN" || action=="COLLECTION") {
    CampaignEmit(row);
    if(action=="SCAN")CampaignScan(obj,row,route,s,o,p);
    else CampaignScanCollection(obj,row,route,Text(task["navigator"]),Convert.ToInt32(task["offset"]),s,o,p);
   } else throw new InvalidOperationException("BULK_ACTION_INVALID");
  }
  static void BulkRun() {
   Campaign=(Dictionary<string,object>)Request["campaign"];
   if(Text(Campaign["descriptor_id"])!=DescriptorId || Text(Campaign["source_sha256"])!=R("descriptor_sha256"))throw new InvalidOperationException("BULK_SOURCE_MISMATCH");
   int limit=Convert.ToInt32(Campaign["bulk_operation_limit"]);BulkCheckpoint=Convert.ToInt32(Campaign["bulk_checkpoint_every"]);
   if(limit<1 || limit>8192 || BulkCheckpoint<1 || BulkCheckpoint>32)throw new InvalidOperationException("BULK_BOUNDS_INVALID");
   CampaignPageSize=24;CampaignInventoryOnly=true;BulkActive=true;CampaignExportLimit=limit;
   var guardian=Json.DeserializeObject(File.ReadAllText(Path.Combine(JobDir,"guardian.json"))) as Dictionary<string,object>;
   var policy=(Dictionary<string,object>)guardian["resource_policy"];BulkSoftPrivate=(long)(Convert.ToInt64(policy["job_memory_limit_bytes"])*0.85);
   var initialExports=new List<Dictionary<string,object>>();
   foreach(object key in (IEnumerable)Campaign["known_task_keys"])CampaignKnownTasks.Add(Text(key));
   foreach(object key in (IEnumerable)Campaign["skip_export_ids"])BulkSkip.Add(Text(key));
   foreach(Dictionary<string,object> t in (IEnumerable)Campaign["tasks"]) {
    if(Text(t["action"])=="EXPORT")initialExports.Add(t);else CampaignSchedule(t);
   }
   bool exportsScheduled=false;string stop="QUEUE_CLOSED_WITH_EXPLICIT_GAPS";
   while(BulkDone<limit && ObjectCount<MaxObjects) {
    string reason=BulkStopReason();if(reason!=null){stop=reason;break;}
    if(CampaignQueue.Count==0 && !exportsScheduled) {
     exportsScheduled=true;
     foreach(var t in initialExports)CampaignSchedule(t);
     foreach(var row in BulkSeen.Values.OrderBy(BulkPriority).ThenBy(x=>Text(x["native_path"]))) {
      string id=Text(row["object_id"]);if(BulkSkip.Contains(id) || !row.ContainsKey("native_export_available") || !(bool)row["native_export_available"])continue;
      string type=Text(row["native_type"]);if(!type.Contains(".SW.") && !type.Contains(".Hmi."))continue;
      if(R("portal_generation")=="13" && (!(row.ContainsKey("native_leaf") && (bool)row["native_leaf"]) && type!="Siemens.Engineering.SW.ControllerTagTableImplementation"))continue;
      CampaignSchedule(D("action","EXPORT","route",row["campaign_route"],"expected_object_id",id,"expected_native_type",type,
       "expected_parent_id",row["parent_id"],"expected_name",row["name"],"expected_controller_or_hmi_id",row["controller_or_hmi_id"],"expected_program_instance_id",row["program_instance_id"]));
     }
    }
    if(CampaignQueue.Count==0)break;
    var task=CampaignQueue.First.Value;CampaignQueue.RemoveFirst();string key=Text(task["task_key"]);
    if(CampaignKnownTasks.Contains(key))continue;
    Atomic("campaign_active_task.json",D("task",task,"started_utc",Now()));
    Stopwatch duration=Stopwatch.StartNew();
    try {
     BulkOne(task);
     Append("campaign_completed_tasks.jsonl",D("task_key",key,"task",task,"status","PROCESSED","utc",Now()));
    } catch(Exception e) {
     string message=Unwrap(e).Message;Error(e,"BULK_TASK_FAILED",key,CampaignPath(CampaignRoute(task["route"])),"EXPORT_FAILED");
     Append("campaign_completed_tasks.jsonl",D("task_key",key,"task",task,"status","FAILED_WITH_EVIDENCE","reason",message,"utc",Now()));
     stop=message.Contains("IDENTITY") || message.Contains("AMBIGUOUS")?"BLOCKED_IDENTITY_WITH_EVIDENCE":"UNHEALTHY_OPERATION_WITH_EVIDENCE";BulkDone++;break;
    }
    BulkDone++;Append("bulk_operations.jsonl",D("ordinal",BulkDone,"task_key",key,"action",task["action"],"duration_ms",duration.Elapsed.TotalMilliseconds,"export_attempts",CampaignExports,"parent_content_members",BulkCovered,"utc",Now()));
    Atomic("bulk_checkpoint.json",D("completed_operations",BulkDone,"export_attempts",CampaignExports,"parent_content_members",BulkCovered,"queued_tasks",CampaignQueue.Count,"source_sha256",R("descriptor_sha256"),"state","PROVISIONAL_UNTIL_SOURCE_CLEANUP_AND_RAW_AUDIT"));
    if(BulkDone%BulkCheckpoint==0){CampaignExportParent=CampaignExportComposition=null;GC.Collect();GC.WaitForPendingFinalizers();}
   }
   if(BulkDone>=limit && CampaignQueue.Count>0)stop="BOUNDED_OPERATION_LIMIT";
   if(ObjectCount>=MaxObjects)stop="BOUNDED_NATIVE_ROW_LIMIT";
   CampaignExportParent=CampaignExportComposition=null;BulkActive=false;
   Atomic("bulk_session_result.json",D("stop_reason",stop,"completed_operations",BulkDone,"native_export_attempts",CampaignExports,"parent_content_members",BulkCovered,
    "remaining_in_process",CampaignQueue.Count,"export_phase_scheduled",exportsScheduled,"maximum_cached_native_parents",1,"maximum_cached_native_compositions",1,
    "metadata_records",BulkSeen.Count,"gc_checkpoint_every",BulkCheckpoint,"all_project_api_complete",false,"utc",Now()));
  }
  static void BulkTimingFinish() {
   if(!BulkRequested())return;
   foreach(string key in new[]{"approval_wait_ms","raw_write_ms","project_close_ms","session_dispose_ms"})BulkTimes[key]="NOT_MEASURED";
   BulkTimes["worker_total_elapsed_ms"]=BulkLifetime.Elapsed.TotalMilliseconds;
   BulkTimes["native_export_ms_scope"]="EXPORT_API_INVOCATION_INCLUDES_VENDOR_INTERNAL_RAW_WRITE";
   BulkTimes["raw_sha_ms_scope"]="RAW_FILE_METADATA_AND_STREAMING_SHA256";
   BulkTimes["portal_process_start_ms_scope"]="OS_PROCESS_CREATION_SINCE_CONSTRUCTOR_CALL_NOT_READY_OR_APPROVAL_LATENCY";
   BulkTimes["close_dispose_policy"]="UNCHANGED_REGISTERED_OWN_JOB_GUARDIAN_TEARDOWN_NATIVE_CLOSE_SKIPPED_DUE_PRIOR_MEASURED_GROWTH";
   Atomic("bulk_timings.json",BulkTimes);
  }
 }
}
