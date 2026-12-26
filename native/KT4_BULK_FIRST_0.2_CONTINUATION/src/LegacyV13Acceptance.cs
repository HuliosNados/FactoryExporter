// V13 public read-only adapter. Included by TiaWorker through partial class.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Reflection;

namespace KT4TiaLab
{
    public static partial class TiaWorker
    {
        static int RootSurfaceBound(Dictionary<string,object> task,string key) {
            if(!task.ContainsKey(key) || !(task[key] is int) || (int)task[key]<1 || (int)task[key]>4)
                throw new InvalidOperationException("ROOT_SURFACE_BOUND_REQUIRED:"+key);
            if(!task.ContainsKey("read_names") || !(task["read_names"] is bool) || (bool)task["read_names"])
                throw new InvalidOperationException("ROOT_SURFACE_NAMES_FORBIDDEN");
            return (int)task[key];
        }
        static Dictionary<string,object> DiagnosticRootDeviceSurface(object root,Dictionary<string,object> task,Dictionary<string,object> row) {
            if(root!=Project)throw new InvalidOperationException("ROOT_SURFACE_REQUIRES_PROJECT");
            int devicesLimit=RootSurfaceBound(task,"device_limit"),itemsLimit=RootSurfaceBound(task,"item_limit");
            bool discoverSoftware=task.ContainsKey("discover_software_identity") && task["discover_software_identity"] is bool && (bool)task["discover_software_identity"];
            bool readDriveCount=!task.ContainsKey("read_drive_count") || !(task["read_drive_count"] is bool) || (bool)task["read_drive_count"];
            var result=D("name_getter_calls",0,"parameter_reads",0,"write_calls",0,
                "ordinal_is_persistent_identity",false,"all_project_coverage",false,"observations",new List<object>());
            Begin("ROOT_SURFACE_DEVICES_GETTER","/Project",row);
            object devices=Property(root,"Devices");result["native_device_count"]=Property(devices,"Count");
            var sequence=devices as IEnumerable;if(sequence==null)throw new InvalidOperationException("ROOT_SURFACE_DEVICES_NOT_ENUMERABLE");
            int di=0;
            foreach(object device in sequence) {
                if(di>=devicesLimit)break;
                var deviceObservation=D("local_device_ordinal",di++,"native_type",device.GetType().FullName,
                    "stable_identity_assigned",false);
                Append("DRIVE_SURFACE_OBSERVATIONS.jsonl",D("phase","DEVICE_PROXY_OBSERVED","observation",deviceObservation));
                Begin("ROOT_SURFACE_DEVICEITEMS_GETTER","/Project/Devices",row);
                object items=Property(device,"DeviceItems");deviceObservation["native_deviceitem_count"]=Property(items,"Count");
                int ii=0;var itemObservations=new List<object>();deviceObservation["items"]=itemObservations;
                if(items is IEnumerable)foreach(object item in (IEnumerable)items) {
                    if(ii>=itemsLimit)break;
                    var observation=D("local_item_ordinal",ii++,"native_type",item.GetType().FullName,"stable_identity_assigned",false);
                    Append("DRIVE_SURFACE_OBSERVATIONS.jsonl",D("phase","ITEM_PROXY_OBSERVED","device",deviceObservation,"item",observation));
                    foreach(string typeName in new string[]{"Siemens.Engineering.HW.Features.SoftwareContainer","Siemens.Engineering.MC.Drives.DriveObjectContainer"}) {
                        Type serviceType=FindType(typeName);if(serviceType==null){observation[typeName]=D("public_type_present",false);continue;}
                        Begin("ROOT_SURFACE_READ_ONLY_SERVICE",typeName,row);
                        object service=Service(item,serviceType);var serviceObservation=D("public_type_present",true,"native_service_present",service!=null);
                        observation[typeName]=serviceObservation;
                        Append("DRIVE_SURFACE_OBSERVATIONS.jsonl",D("phase","NATIVE_SERVICE_OBSERVED","device_local_ordinal",di-1,"item_local_ordinal",ii-1,"service_type",typeName,"result",serviceObservation));
                        if(service!=null && discoverSoftware && typeName.EndsWith("SoftwareContainer",StringComparison.Ordinal)) {
                            Begin("ROOT_SURFACE_SOFTWARE_TYPE",typeName,row);
                            object software=Property(service,"Software");
                            if(software!=null && (NativeIs(software,"Siemens.Engineering.SW.PlcSoftware") || NativeIs(software,"Siemens.Engineering.Hmi.HmiTarget"))) {
                                Begin("ROOT_SURFACE_KNOWN_SOFTWARE_OWNER_NAMES","/Project",row);
                                string deviceName=CampaignName(device,"/Project/Devices"),itemName=CampaignName(item,"/Project/Devices/DeviceItems");
                                result["name_getter_calls"]=Convert.ToInt32(result["name_getter_calls"])+2;
                                var softwareRoute=new List<Dictionary<string,object>>{
                                    D("nav","Devices","name",deviceName,"native_type",device.GetType().FullName),
                                    D("nav","DeviceItems","name",itemName,"native_type",item.GetType().FullName),
                                    D("nav","Service:SoftwareContainer"),D("nav","Software")};
                                Dictionary<string,object> softwareRow;string station,owner,program;
                                object verified=CampaignResolve(softwareRoute,out softwareRow,out station,out owner,out program);
                                if(verified.GetType().FullName!=software.GetType().FullName)throw new InvalidOperationException("ROOT_SOFTWARE_REVALIDATION_TYPE_CHANGED");
                                softwareRow["campaign_route"]=softwareRoute;softwareRow["native_export_available"]=false;softwareRow["native_leaf"]=false;
                                CampaignEmit(softwareRow);
                                Append("SOFTWARE_ROUTE_DISCOVERY.jsonl",D("source_sha256",R("descriptor_sha256"),"descriptor_id",DescriptorId,"route",softwareRoute,"software_row",softwareRow,
                                    "identity_verified_by_named_native_lookup",true,"device_ordinal_is_identity",false));
                                softwareRow=null;verified=null;
                            }
                            software=null;
                        }
                        if(service!=null && readDriveCount && typeName.EndsWith("DriveObjectContainer",StringComparison.Ordinal)) {
                            Begin("ROOT_SURFACE_DRIVEOBJECTS_COUNT",typeName,row);
                            object driveObjects=Property(service,"DriveObjects");serviceObservation["native_driveobject_count"]=Property(driveObjects,"Count");
                            serviceObservation["drive_parameters_read"]=false;driveObjects=null;
                        }
                        service=null;
                    }
                    itemObservations.Add(observation);
                    Append("DRIVE_SURFACE_OBSERVATIONS.jsonl",D("phase","ITEM_SERVICES_MEASURED","device_local_ordinal",di-1,"item",observation));
                }
                items=null;((List<object>)result["observations"]).Add(deviceObservation);
            }
            devices=null;return result;
        }
        static readonly HashSet<string> LegacyNavigators = new HashSet<string>(StringComparer.Ordinal) {
            "Devices", "DeviceFolders", "DeviceItems", "Extensions", "ProgramblockFolder", "ControllerDatatypeFolder",
            "ControllerTagFolder", "ExternalSourceFolder", "Blocks", "Folders", "SystemFolder", "Datatypes",
            "TagTables", "Tags", "Constants", "ExternalSources", "TagFolder", "ScreenFolder", "Screens", "Connections"
        };
        static string LegacyType(object obj) { return obj.GetType().FullName; }
        static string LegacyIdentity(List<Dictionary<string,object>> route) {
            var fields = new List<object>();
            foreach (var step in route) fields.Add(new object[] { Text(step["nav"]), Text(step["type"]),
                step.ContainsKey("name") ? Text(step["name"]) : null,
                step.ContainsKey("singleton") && step["singleton"] is bool && (bool)step["singleton"] });
            return "o_" + Hash(DescriptorId + "|V13_NATIVE_ROUTE|" + Json.Serialize(fields));
        }
        static object LegacyNavigator(object target, string nav) {
            if (!LegacyNavigators.Contains(nav)) throw new InvalidOperationException("V13_NAVIGATOR_NOT_ALLOWLISTED:" + nav);
            PropertyInfo prop = target.GetType().GetProperty(nav, BindingFlags.Public | BindingFlags.Instance);
            if (prop == null || !prop.CanRead || prop.GetIndexParameters().Length != 0)
                throw new MissingMemberException(target.GetType().FullName, nav);
            return prop.GetValue(target, null);
        }
        static object LegacyResolve(List<Dictionary<string,object>> route, out string controller, out string hmi) {
            object target = Project; controller = null; hmi = null;
            var prefix = new List<Dictionary<string,object>>();
            foreach (var step in route) {
                object value = LegacyNavigator(target, Text(step["nav"]));
                bool singleton = step.ContainsKey("singleton") && step["singleton"] is bool && (bool)step["singleton"];
                if (singleton) {
                    if (value == null || LegacyType(value) != Text(step["type"])) throw new InvalidOperationException("V13_SINGLETON_IDENTITY_CHANGED");
                    target = value;
                } else {
                    var collection = value as IEnumerable;
                    if (collection == null) throw new InvalidOperationException("V13_ROUTE_COLLECTION_MISSING");
                    object match = null; int seen = 0;
                    foreach (object candidate in collection) {
                        if (++seen > Math.Min(MaxObjects,512)) throw new InvalidOperationException("V13_ROUTE_RESOLUTION_BOUND_UNKNOWN");
                        if (LegacyType(candidate) == Text(step["type"]) && Text(Property(candidate,"Name")) == Text(step["name"])) {
                            if (match != null) throw new InvalidOperationException("V13_AMBIGUOUS_NATIVE_IDENTITY");
                            match = candidate;
                        }
                    }
                    if (match == null) throw new InvalidOperationException("V13_NATIVE_IDENTITY_NOT_FOUND");
                    target = match;
                }
                prefix.Add(step);
                Type plcType = FindType("Siemens.Engineering.HW.ControllerTarget");
                Type hmiType = FindType("Siemens.Engineering.Hmi.HmiTarget");
                if (plcType != null && plcType.IsInstanceOfType(target)) controller = LegacyIdentity(prefix);
                if (hmiType != null && hmiType.IsInstanceOfType(target)) hmi = LegacyIdentity(prefix);
            }
            return target;
        }
        static Dictionary<string,object> LegacyRecord(object obj, List<Dictionary<string,object>> route, string controller, string hmi) {
            var row = D("object_id", LegacyIdentity(route), "descriptor_id", DescriptorId,
                "source_sha256", R("descriptor_sha256"), "native_type", LegacyType(obj), "native_route", route,
                "name", Text(Property(obj,"Name")), "controller_id", controller, "hmi_id", hmi,
                "software_instance_id", null, "software_instance_basis", "V13_NO_DISTINCT_SOFTWARECONTAINER_OBSERVED",
                "number", Property(obj,"Number"), "block_type", Text(Property(obj,"Type")),
                "language", Text(Property(obj,"ProgrammingLanguage")), "status", "DISCOVERED");
            var navigators=new List<string>();
            foreach(PropertyInfo property in obj.GetType().GetProperties(BindingFlags.Public|BindingFlags.Instance))
                if(property.CanRead && property.GetIndexParameters().Length==0 && LegacyNavigators.Contains(property.Name)) navigators.Add(property.Name);
            row["available_navigators"]=navigators;
            row["native_export_available"]=obj.GetType().GetMethod("Export",new Type[]{typeof(string),FindType("Siemens.Engineering.ExportOptions")})!=null;
            row["know_how_protected"]=Property(obj,"IsKnowHowProtected");
            row["native_is_consistent"]=Property(obj,"IsConsistent");
            Type plc = FindType("Siemens.Engineering.HW.ControllerTarget"), hmiTarget = FindType("Siemens.Engineering.Hmi.HmiTarget");
            if (plc != null && plc.IsInstanceOfType(obj)) row["controller_id"] = row["object_id"];
            if (hmiTarget != null && hmiTarget.IsInstanceOfType(obj)) row["hmi_id"] = row["object_id"];
            return row;
        }
        static Dictionary<string,object> LegacyIdentityPage(object value,List<Dictionary<string,object>> route,string controller,string hmi,Dictionary<string,object> task) {
            if(Text(task["progress_schema"])!="V13_IDENTITY_RESUME_V1")throw new InvalidOperationException("V13_RESUME_SCHEMA_REQUIRED");
            foreach(string field in new string[]{"page_size","scan_limit","expected_native_count"})
                if(!(task[field] is int))throw new InvalidOperationException("V13_RESUME_INTEGER_REQUIRED:"+field);
            int pageSize=Convert.ToInt32(task["page_size"]),scanLimit=Convert.ToInt32(task["scan_limit"]);
            if(pageSize<1 || pageSize>24 || scanLimit<pageSize || scanLimit>256)throw new InvalidOperationException("V13_RESUME_BOUND_INVALID");
            var known=new HashSet<string>(StringComparer.Ordinal);
            if(task["known_ids"] is string || !(task["known_ids"] is IEnumerable))throw new InvalidOperationException("V13_KNOWN_ID_LIST_REQUIRED");
            foreach(object raw in (IEnumerable)task["known_ids"]) {
                string id=raw as string;
                if(id==null || id.Length!=66 || !id.StartsWith("o_",StringComparison.Ordinal))throw new InvalidOperationException("V13_KNOWN_ID_INVALID");
                for(int i=2;i<id.Length;i++)if("0123456789abcdef".IndexOf(id[i])<0)throw new InvalidOperationException("V13_KNOWN_ID_INVALID");
                if(!known.Add(id))throw new InvalidOperationException("V13_DUPLICATE_KNOWN_ID");
                if(known.Count>256)throw new InvalidOperationException("V13_KNOWN_ID_BOUND");
            }
            var sequence=value as IEnumerable;if(sequence==null)throw new InvalidOperationException("V13_RESUME_REQUIRES_COLLECTION");
            object count=Property(value,"Count");
            if(count==null || Convert.ToInt32(count)!=Convert.ToInt32(task["expected_native_count"]))throw new InvalidOperationException("V13_RESUME_NATIVE_COUNT_CHANGED");
            string nav=Text(task["navigator"]);var rows=new List<object>();var observed=new HashSet<string>(StringComparer.Ordinal);
            int scanned=0,matched=0;bool exhausted=true;
            foreach(object child in sequence) {
                if(scanned>=scanLimit){exhausted=false;break;}scanned++;
                Begin("V13_RESUME_NATIVE_NAME_IDENTITY",Json.Serialize(route),null);
                string name=Text(Property(child,"Name"));
                if(String.IsNullOrEmpty(name))throw new InvalidOperationException("V13_COLLECTION_NATIVE_NAME_UNAVAILABLE");
                var next=new List<Dictionary<string,object>>(route);next.Add(D("nav",nav,"type",LegacyType(child),"name",name));
                string id=LegacyIdentity(next);
                if(!observed.Add(id))throw new InvalidOperationException("V13_DUPLICATE_NATIVE_IDENTITY");
                if(known.Contains(id)){matched++;continue;}
                if(rows.Count>=pageSize){exhausted=false;break;}
                if(ObjectCount>=MaxObjects)throw new InvalidOperationException("V13_OBJECT_BOUND_UNKNOWN");
                rows.Add(LegacyRecord(child,next,controller,hmi));ObjectCount++;
            }
            Begin("V13_RESUME_CONFIRM_NATIVE_COUNT",Json.Serialize(route),null);
            object after=Property(value,"Count");
            if(after==null || Convert.ToInt32(after)!=Convert.ToInt32(count))throw new InvalidOperationException("V13_RESUME_NATIVE_COUNT_CHANGED");
            if(exhausted && matched!=known.Count)throw new InvalidOperationException("V13_RESUME_KNOWN_IDENTITY_MISSING");
            bool closed=exhausted && observed.Count==Convert.ToInt32(count) && known.Count+rows.Count==observed.Count;
            if(exhausted && !closed)throw new InvalidOperationException("V13_RESUME_NATIVE_COUNT_NOT_CLOSED");
            var witness=new List<string>(observed);witness.Sort(StringComparer.Ordinal);
            return D("route",route,"navigator",nav,"objects",rows,"status",closed?"IDENTITY_RECONCILED_CLOSED":"IDENTITY_PAGE_PARTIAL",
                "closed",closed,"native_count",count,"native_count_after",after,"enumeration_exhausted",exhausted,
                "known_ids_count",known.Count,"known_identity_matches",matched,"scanned_proxies",scanned,
                "observed_identity_ids",witness,"observed_identity_sha256",Hash(String.Join("\n",witness.ToArray())),
                "progress_schema","V13_IDENTITY_RESUME_V1","page_size",pageSize,"scan_limit",scanLimit,
                "offset_is_identity",false,"all_native_api_coverage",false);
        }
        static void LegacyRun() {
            if (R("portal_generation") != "13") throw new InvalidOperationException("V13_REQUEST_OTHER_GENERATION");
            var request = (Dictionary<string,object>)Request["legacy_v13"];
            if (Text(request["descriptor_id"]) != DescriptorId || Text(request["source_sha256"]) != R("descriptor_sha256"))
                throw new InvalidOperationException("V13_REQUEST_SOURCE_IDENTITY_MISMATCH");
            int taskCount = 0;
            foreach (object rawTask in (IEnumerable)request["tasks"]) {
                if (++taskCount > 24) throw new InvalidOperationException("V13_ACCEPTANCE_TASK_BOUND");
                var task = (Dictionary<string,object>)rawTask;
                var route = CampaignRoute(task["route"]);
                if (route.Count > 32) throw new InvalidOperationException("V13_ROUTE_DEPTH_BOUND");
                string controller, hmi;
                Begin("V13_BOUNDED_TASK", Json.Serialize(route), null);
                try {
                    object target = LegacyResolve(route, out controller, out hmi);
                    if (Text(task["action"]) == "CAPABILITIES") {
                        if(route.Count!=0)throw new InvalidOperationException("V13_CAPABILITIES_REQUIRE_ROOT");
                        var props=new List<object>();
                        foreach(PropertyInfo property in target.GetType().GetProperties(BindingFlags.Instance|BindingFlags.Public))
                            props.Add(D("name",property.Name,"type",property.PropertyType.FullName,"value_read",false));
                        var names=new List<object>();bool namesExhausted=true;
                        if(HasMethod(target,"GetAggregationNames")) {
                            Begin("V13_ROOT_PUBLIC_AGGREGATION_NAMES","/Project",null);
                            IEnumerable nativeNames=Invoke(target,"GetAggregationNames") as IEnumerable;
                            if(nativeNames!=null)foreach(object name in nativeNames){if(names.Count>=64){namesExhausted=false;break;}names.Add(Text(name));}
                        }
                        Append("LEGACY_V13_SCOPES.jsonl",D("route",route,"navigator",null,"objects",new List<object>(),"status","PUBLIC_METADATA_OBSERVED",
                            "closed",false,"native_count",null,"public_properties",props,"public_aggregation_names",names,"metadata_names_exhausted",namesExhausted,
                            "all_project_api_coverage",false,"export_calls",0,"property_values_read",false));
                    } else if (Text(task["action"]) == "EXPORT") {
                        var record = LegacyRecord(target, route, controller, hmi);
                        if (controller == null && hmi == null) throw new InvalidOperationException("V13_EXPORT_OWNER_NOT_PROVEN");
                        Type options = FindType("Siemens.Engineering.ExportOptions");
                        MethodInfo method = target.GetType().GetMethod("Export", new Type[] { typeof(string), options });
                        if (method == null) throw new MissingMethodException(LegacyType(target), "Export(string,ExportOptions)");
                        string dir = Path.Combine(JobDir, "raw", Text(record["object_id"])); Directory.CreateDirectory(dir);
                        string file = Path.Combine(dir, "native.xml");
                        Begin("V13_EXPORT", Json.Serialize(route), null);
                        method.Invoke(target, new object[] { file, Enum.Parse(options,"None") });
                        if(!File.Exists(file) || new FileInfo(file).Length==0) throw new IOException("V13_EXPORT_EMPTY_OR_MISSING_RAW");
                        record["raw_files"] = RawFiles(dir); record["status"] = "EXPORTED";
                        Append("LEGACY_V13_OBJECTS.jsonl", record); ObjectCount++;
                    } else if (Text(task["action"]) == "NAVIGATOR") {
                        string nav = Text(task["navigator"]);
                        object value = LegacyNavigator(target, nav);
                        if(task.ContainsKey("known_ids")) {
                            Append("LEGACY_V13_SCOPES.jsonl",LegacyIdentityPage(value,route,controller,hmi,task));
                            value=null;continue;
                        }
                        var collection = value as IEnumerable;
                        var result = D("route",route,"navigator",nav,"status","DISCOVERED","objects",new List<object>(),
                            "offset_is_identity",false,"all_native_api_coverage",false);
                        var rows = (List<object>)result["objects"];
                        if (value == null) { result["native_count"] = 0; result["closed"] = true; }
                        else if (collection == null) {
                            var next = new List<Dictionary<string,object>>(route); next.Add(D("nav",nav,"type",LegacyType(value),"singleton",true));
                            if (ObjectCount >= MaxObjects) throw new InvalidOperationException("V13_OBJECT_BOUND_UNKNOWN");
                            rows.Add(LegacyRecord(value,next,controller,hmi)); ObjectCount++; result["native_count"] = 1; result["closed"] = true;
                        } else {
                            object count = Property(value,"Count"); result["native_count"] = count;
                            int seen = 0; bool bounded = false; var keys = new HashSet<string>();
                            foreach (object child in collection) {
                                if (++seen > 24) { bounded = true; break; }
                                if (ObjectCount >= MaxObjects) throw new InvalidOperationException("V13_OBJECT_BOUND_UNKNOWN");
                                string name = Text(Property(child,"Name"));
                                if (String.IsNullOrEmpty(name)) throw new InvalidOperationException("V13_COLLECTION_NATIVE_NAME_UNAVAILABLE");
                                var next = new List<Dictionary<string,object>>(route); next.Add(D("nav",nav,"type",LegacyType(child),"name",name));
                                var record = LegacyRecord(child,next,controller,hmi);
                                if (!keys.Add(Text(record["object_id"]))) throw new InvalidOperationException("V13_DUPLICATE_IDENTITY");
                                rows.Add(record); ObjectCount++;
                            }
                            result["closed"] = !bounded && count != null && Convert.ToInt32(count) == rows.Count;
                            if (!(bool)result["closed"]) result["status"] = "BOUNDED_PARTIAL_UNKNOWN_REMAINDER";
                        }
                        Append("LEGACY_V13_SCOPES.jsonl",result);
                    } else throw new InvalidOperationException("V13_ACTION_NOT_READ_ONLY_ALLOWLISTED");
                } catch (Exception e) { Error(e,"V13_BOUNDED_TASK_FAILED",null,Json.Serialize(route),"UNSUPPORTED"); }
            }
            Gap("INVENTORIED_ONLY","V13_ACCEPTANCE_SCOPES_ONLY",null,"/Project","Only explicitly selected bounded legacy navigators; other scopes UNKNOWN.");
        }
    }
}
