// KT4_TIA_LAB 0.1.0. C# 5 / .NET Framework, x64. NO Siemens compile-time reference.
// One process, one PublicAPI directory, one copied source, no production integration.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Runtime.CompilerServices;
using System.Web.Script.Serialization;

namespace KT4TiaLab
{
    public static partial class TiaWorker
    {
        static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 64 * 1024 * 1024, RecursionLimit = 128 };
        static Dictionary<string, object> Request;
        static string JobDir, ApiDir, DescriptorId;
        static Assembly Engineering;
        static object Portal, Project;
        static Type EngObject, ServiceProvider;
        static int OperationNumber, ObjectCount, PlcCount, HmiCount, MaxObjects, MaxDepth;
        static int MaxPerNavigator = Int32.MaxValue;
        static int TagBatchStartIndex;
        static bool SoftwareOnly;
        static bool CompactProfile;
        static bool DeferPlcTagTables;
        static string SoftwareTopic = "ALL";
        static bool HadGaps, Fatal;
        static readonly Stopwatch HeartbeatClock = Stopwatch.StartNew();
        static long LastHeartbeatMs = -1000;
        static readonly Dictionary<string, PropertyInfo> PropertyLookupCache = new Dictionary<string, PropertyInfo>(StringComparer.Ordinal);
        static readonly Dictionary<string, int> ProfileExclusions = new Dictionary<string, int>(StringComparer.Ordinal);
        static readonly HashSet<string> CompactExcludedNavigators = new HashSet<string>(StringComparer.Ordinal) {
            "Graphics", "GraphicItems", "GraphicListFolder", "GraphicLists", "CycleFolder", "Cycles"
        };
        static bool PortalStartAttempted, PortalConstructed, PortalDisposed;
        static bool DiagnosticEnabled;
        static Dictionary<string, object> Diagnostic;
        static int DiagnosticOrdinal;
        static string DiagnosticExportOption;
        static string DiagnosticExportChoice(Dictionary<string, object> task)
        {
            string choice = task.ContainsKey("export_options") ? Text(task["export_options"]) : null;
            if (choice != null && choice != "None" && choice != "WithDefaults") throw new InvalidOperationException("DIAGNOSTIC_EXPORT_OPTION_INVALID");
            return choice;
        }
        static long DiagnosticProxyReturns;
        static readonly List<WeakReference> DiagnosticProxies = new List<WeakReference>();
        static readonly Dictionary<string, int> DiagnosticCalls = new Dictionary<string, int>();
        static object DiagnosticTrack(object value, string call)
        {
            if (!DiagnosticEnabled) return value;
            if (!DiagnosticCalls.ContainsKey(call)) DiagnosticCalls[call] = 0;
            DiagnosticCalls[call]++;
            if (value == null || !value.GetType().FullName.StartsWith("Siemens.Engineering.", StringComparison.Ordinal)) return value;
            DiagnosticProxyReturns++;
            foreach (WeakReference weak in DiagnosticProxies) if (Object.ReferenceEquals(weak.Target, value)) return value;
            if (DiagnosticProxies.Count >= 20000) throw new InvalidOperationException("DIAGNOSTIC_WEAK_TRACKER_BOUND");
            DiagnosticProxies.Add(new WeakReference(value)); return value;
        }
        static void DiagnosticMark(string phase, Dictionary<string, object> details)
        {
            if (!DiagnosticEnabled) return;
            int alive = 0; foreach (WeakReference weak in DiagnosticProxies) if (weak.IsAlive) alive++;
            Append("DIAGNOSTIC_MARKS.jsonl", D("utc", Now(), "phase", phase, "ordinal", DiagnosticOrdinal,
                "details", details, "managed_heap_bytes", GC.GetTotalMemory(false),
                "gc_gen0", GC.CollectionCount(0), "gc_gen1", GC.CollectionCount(1), "gc_gen2", GC.CollectionCount(2),
                "proxy_returns_observed", DiagnosticProxyReturns, "distinct_wrappers_observed", DiagnosticProxies.Count,
                "weak_wrappers_alive", alive, "native_server_object_count", null,
                "count_scope", "OBSERVED_CLIENT_WRAPPERS_NOT_VENDOR_INTERNAL_OBJECT_ALLOCATIONS",
                "strong_static_roots", D("project", Project != null, "portal", Portal != null,
                    "legacy_visited", Visited.Count, "legacy_hardware_queue", HardwareQueue.Count,
                    "export_parent", CampaignExportParent != null, "export_composition", CampaignExportComposition != null),
                "calls", new Dictionary<string, int>(DiagnosticCalls)));
        }
        static Dictionary<string, object> DiagnosticSurface(object obj, Dictionary<string, object> row)
        {
            var result = D("native_type", obj.GetType().FullName, "mutation_calls", 0);
            // Reflection records signatures only; unrelated native getters are never called.
            var properties = new List<object>(); var methods = new HashSet<string>();
            var contracts = new List<Type>();
            for (Type t = obj.GetType(); t != null; t = t.BaseType)
                if (t.IsPublic && !t.FullName.Contains(".Private.")) contracts.Add(t);
            foreach (Type t in obj.GetType().GetInterfaces())
                if (t.IsPublic && !t.FullName.Contains(".Private.")) contracts.Add(t);
            foreach (Type t in contracts)
            {
                foreach (PropertyInfo p in t.GetProperties()) properties.Add(D("contract", t.FullName, "name", p.Name, "type", p.PropertyType.FullName));
                foreach (MethodInfo m in t.GetMethods()) if (!m.IsSpecialName && m.DeclaringType != typeof(object)) methods.Add(m.ToString());
            }
            result["public_property_signatures"] = properties; result["public_method_signatures"] = new List<string>(methods).ToArray();
            foreach (string method in new [] { "GetCompositionInfos", "GetAttributeInfos", "GetServiceInfos", "GetInvocationInfos" })
            {
                if (!HasMethod(obj, method)) { result[method] = D("exposed", false); continue; }
                Begin("DIAGNOSTIC_SURFACE_" + method, Text(row["native_path"]), row);
                var descriptors = new List<object>(); bool exhausted = false;
                IEnumerable infos = Invoke(obj, method) as IEnumerable;
                if (infos == null) throw new InvalidOperationException("NATIVE_SURFACE_METADATA_NOT_ENUMERABLE:" + method);
                IEnumerator cursor = infos.GetEnumerator();
                try
                {
                    while (descriptors.Count < 128)
                    {
                        if (!cursor.MoveNext()) { exhausted = true; break; }
                        object info = cursor.Current; object type = Property(info, "Type");
                        descriptors.Add(D("name", Property(info, "Name"), "access_mode", Text(Property(info, "AccessMode")),
                            "type", type is Type ? ((Type)type).AssemblyQualifiedName : null));
                        info = null; type = null;
                    }
                }
                finally { var disposable = cursor as IDisposable; if (disposable != null) disposable.Dispose(); }
                result[method] = D("exposed", true, "exhausted", exhausted, "descriptor_limit", 128, "descriptors", descriptors);
                infos = null;
            }
            return result;
        }
        static object NetworkRead(object obj, string name, Dictionary<string, object> row)
        {
            Begin("DIAGNOSTIC_NETWORK_" + name, Text(row["native_path"]), row);
            return Property(obj, name);
        }
        static object NetworkScalar(object value)
        {
            if (value == null) return null;
            Type type = value.GetType();
            if (value is string || type.IsPrimitive || value is decimal) return value;
            if (value is System.Globalization.CultureInfo) return ((System.Globalization.CultureInfo)value).Name;
            if (type.IsEnum || value is Guid || value is DateTime) return Text(value);
            // Never enumerate or call ToString on complex native attribute values.
            return D("native_type", type.FullName, "value_not_read", true);
        }
        static Dictionary<string, object> NetworkReference(object target, Dictionary<string, object> row)
        {
            var chain = new List<object>(); var seen = new List<object>(); string end = "NULL", projectPath = null;
            while (target != null && chain.Count < 24)
            {
                bool cycle = false; foreach (object old in seen) if (Object.ReferenceEquals(old, target)) cycle = true;
                if (cycle) { end = "CYCLE"; break; }
                seen.Add(target);
                chain.Add(D("native_type", target.GetType().FullName, "name", NetworkRead(target, "Name", row)));
                if (NativeIs(target, "Siemens.Engineering.Project"))
                {
                    object value = NetworkRead(target, "Path", row);
                    projectPath = value is FileSystemInfo ? ((FileSystemInfo)value).FullName : value as string;
                    end = projectPath != null && String.Equals(Path.GetFullPath(projectPath), Path.GetFullPath(R("copy_path")), StringComparison.OrdinalIgnoreCase)
                        ? "PROJECT_ROOT" : "PROJECT_PATH_UNVERIFIED";
                    break;
                }
                if (Object.ReferenceEquals(target, Project)) { end = "PROJECT_ROOT"; break; }
                object owner = NetworkRead(target, "OwnedBy", row);
                target = owner ?? NetworkRead(target, "Parent", row);
            }
            if (target != null && chain.Count == 24 && end == "NULL") end = "DEPTH_LIMIT";
            seen.Clear(); target = null;
            return D("ancestry", chain, "termination", end, "project_path", projectPath, "ordinal_is_identity", false);
        }
        static object NetworkDeferredAttribute(object obj, string name)
        {
            // Metadata inspection does not invoke the property or native GetAttribute.
            PropertyInfo property = obj.GetType().GetProperty(name, BindingFlags.Instance | BindingFlags.Public);
            if (property == null) foreach (Type contract in obj.GetType().GetInterfaces())
            { property = contract.GetProperty(name); if (property != null) break; }
            Type declared = property == null ? null : property.PropertyType;
            bool scalar = declared == typeof(string) || (declared != null && (declared.IsPrimitive || declared.IsEnum)) ||
                declared == typeof(decimal) || declared == typeof(Guid) || declared == typeof(DateTime) || declared == typeof(CultureInfo);
            if (declared != null && declared != typeof(object) && !scalar)
                return D("declared_type", declared.FullName, "value_not_read", true, "getter_invoked", false,
                    "read_policy", "COMPLEX_PUBLIC_PROPERTY_TYPE_READ_ONLY_IN_SELECTED_BOUNDED_SCOPE");
            // These dynamic hardware attributes were observed as complex in the
            // pinned KM2 source. Skip them conservatively; do not invent a type.
            if ((name == "CommentML" || name == "MultilingualSupport") &&
                (NativeIs(obj, "Siemens.Engineering.HW.Device") || NativeIs(obj, "Siemens.Engineering.HW.DeviceItem")))
                return D("value_not_read", true, "getter_invoked", false,
                    "read_policy", "EXPLICIT_HARDWARE_COMPLEX_ATTRIBUTE_POLICY", "declared_type", null);
            return null;
        }
        static Dictionary<string, object> NetworkAttributes(object obj, Dictionary<string, object> row)
        {
            var values = new Dictionary<string, object>(); bool eof = false; int observed = 0;
            if (!HasMethod(obj, "GetAttributeInfos")) return D("exposed", false);
            Begin("DIAGNOSTIC_NETWORK_ATTRIBUTE_INFOS", Text(row["native_path"]), row);
            IEnumerable infos = Invoke(obj, "GetAttributeInfos") as IEnumerable;
            if (infos == null) throw new InvalidOperationException("NETWORK_ATTRIBUTE_INFOS_NOT_ENUMERABLE");
            IEnumerator cursor = infos.GetEnumerator();
            try
            {
                while (observed < 128)
                {
                    if (!cursor.MoveNext()) { eof = true; break; }
                    object info = cursor.Current; observed++;
                    string name = Text(Property(info, "Name")), access = Text(Property(info, "AccessMode"));
                    if (access.Contains("Read") && name.IndexOf("Password", StringComparison.OrdinalIgnoreCase) < 0 && name.IndexOf("Secret", StringComparison.OrdinalIgnoreCase) < 0)
                    {
                        if (name == "ConnectedPorts" || name == "Interface" || name == "ConnectedSubnet" || name == "IoSystem" || name == "ConnectedToIoSystem" || name == "ConnectedIoDevices" || name.EndsWith("Addresses", StringComparison.Ordinal))
                        { values[name] = D("value_kind", "READ_SEPARATELY_AS_BOUNDED_NATIVE_REFERENCE"); continue; }
                        object deferred = NetworkDeferredAttribute(obj, name);
                        if (deferred != null) { values[name] = deferred; info = null; continue; }
                        Begin("DIAGNOSTIC_NETWORK_ATTRIBUTE_" + name, Text(row["native_path"]), row);
                        values[name] = NetworkScalar(Invoke(obj, "GetAttribute", name));
                    }
                    info = null;
                }
            }
            finally { var disposable = cursor as IDisposable; if (disposable != null) disposable.Dispose(); }
            return D("values", values, "exhausted", eof, "observed", observed, "limit", 128);
        }
        static Dictionary<string, object> NetworkCollection(object obj, string name, bool linksOnly, Dictionary<string, object> row)
        {
            object nav = NetworkRead(obj, name, row); var values = new List<object>(); bool eof = false;
            if (nav == null) return D("exposed", false);
            object count = NetworkRead(nav, "Count", row); IEnumerable sequence = nav as IEnumerable;
            if (sequence == null) throw new InvalidOperationException("NETWORK_COLLECTION_NOT_ENUMERABLE:" + name);
            IEnumerator cursor = sequence.GetEnumerator();
            try
            {
                while (values.Count < 24)
                {
                    Begin("DIAGNOSTIC_NETWORK_ENUM_" + name, Text(row["native_path"]), row);
                    if (!cursor.MoveNext()) { eof = true; break; }
                    object child = DiagnosticTrack(cursor.Current, "NetworkEnumerator.Current");
                    var value = D("reference", NetworkReference(child, row));
                    if (!linksOnly)
                    {
                        value["attributes"] = NetworkAttributes(child, row);
                        if (name == "Nodes") value["connected_subnet"] = NetworkReference(NetworkRead(child, "ConnectedSubnet", row), row);
                        if (name == "Ports")
                        {
                            value["interface"] = NetworkReference(NetworkRead(child, "Interface", row), row);
                            // Exactly one association level; no recursive graph traversal.
                            value["connected_ports"] = NetworkCollection(child, "ConnectedPorts", true, row);
                        }
                        if (name == "IoControllers")
                        {
                            object system = NetworkRead(child, "IoSystem", row);
                            value["io_system"] = NetworkReference(system, row);
                            value["connected_io_devices"] = system == null ? null : NetworkCollection(system,"ConnectedIoDevices",true,row);
                            system = null;
                        }
                        if (name == "IoConnectors") value["connected_to_io_system"] = NetworkReference(NetworkRead(child,"ConnectedToIoSystem",row),row);
                    }
                    values.Add(value); child = null;
                }
            }
            finally { var disposable = cursor as IDisposable; if (disposable != null) disposable.Dispose(); }
            nav = null;
            return D("exposed", true, "native_count", count, "observed", values.Count,
                "exhausted", eof, "limit", 24, "objects", values);
        }
        static Dictionary<string, object> DiagnosticNetwork(object obj, Dictionary<string, object> row)
        {
            return D("interface", NetworkReference(obj, row), "attributes", NetworkAttributes(obj, row),
                "interface_type", NetworkScalar(NetworkRead(obj, "InterfaceType", row)),
                "interface_operating_mode", NetworkScalar(NetworkRead(obj, "InterfaceOperatingMode", row)),
                "nodes", NetworkCollection(obj, "Nodes", false, row),
                "ports", NetworkCollection(obj, "Ports", false, row),
                "io_controllers", NetworkCollection(obj,"IoControllers",false,row),
                "io_connectors", NetworkCollection(obj,"IoConnectors",false,row),
                "transfer_areas", NetworkCollection(obj,"TransferAreas",false,row),
                "addresses_read", false, "mutation_calls", 0);
        }
        static Dictionary<string, object> DiagnosticSubnets(Dictionary<string, object> row)
        {
            // A project-scoped association; child details remain bounded and read only.
            object nav = NetworkRead(Project,"Subnets",row); var subnetRows = new List<object>(); bool eof = false;
            if (!(nav is IEnumerable)) throw new InvalidOperationException("PROJECT_SUBNETS_NOT_ENUMERABLE");
            object count = NetworkRead(nav,"Count",row); IEnumerator cursor = ((IEnumerable)nav).GetEnumerator();
            try
            {
                while (subnetRows.Count < 24)
                {
                    Begin("DIAGNOSTIC_SUBNET_NEXT", Text(row["native_path"]), row);
                    if (!cursor.MoveNext()) { eof = true; break; }
                    object subnet = DiagnosticTrack(cursor.Current,"SubnetEnumerator.Current");
                    subnetRows.Add(D("reference",NetworkReference(subnet,row),"attributes",NetworkAttributes(subnet,row),
                        "nodes",NetworkCollection(subnet,"Nodes",true,row),"io_systems",NetworkCollection(subnet,"IoSystems",true,row)));
                    subnet = null;
                }
            }
            finally { var disposable = cursor as IDisposable; if (disposable != null) disposable.Dispose(); }
            nav = null;
            return D("subnets",subnetRows,"observed",subnetRows.Count,"native_count",count,"exhausted",eof,"limit",24);
        }
        static void DiagnosticRelease(bool clearCache)
        {
            if (clearCache) CampaignExportParent = CampaignExportComposition = null;
            DiagnosticMark("BEFORE_GC", D("clear_export_cache", clearCache));
            GC.Collect(); GC.WaitForPendingFinalizers(); GC.Collect();
            DiagnosticMark("AFTER_GC", D("clear_export_cache", clearCache));
        }
        static Dictionary<string, object> DiagnosticPublicScalars(object obj, Dictionary<string, object> row)
        {
            var values = new Dictionary<string, object>();
            foreach (string name in new [] {"Name","Identifier","Value","Number","ChannelNumber","Type"})
            {
                PropertyInfo property = obj.GetType().GetProperty(name,BindingFlags.Public|BindingFlags.Instance);
                if (property == null) foreach (Type contract in obj.GetType().GetInterfaces())
                { if (contract.IsPublic) { property = contract.GetProperty(name); if (property != null) break; } }
                if (property == null || !property.CanRead || property.GetIndexParameters().Length != 0) continue;
                Type type = property.PropertyType;
                if (type != typeof(string) && !type.IsPrimitive && !type.IsEnum && type != typeof(decimal))
                { values[name] = D("declared_type",type.FullName,"value_not_read",true); continue; }
                values[name] = D("declared_type",type.FullName,"value",NetworkScalar(NetworkRead(obj,name,row)));
            }
            return values;
        }
        static Dictionary<string, object> DiagnosticCollectionPage(object obj, string name, int offset, Dictionary<string, object> row)
        { return DiagnosticScopeCollectionPage(obj,name,offset,row,false); }
        static object SelectedRead(object obj, string name, Dictionary<string, object> row)
        {
            PropertyInfo p = obj.GetType().GetProperty(name,BindingFlags.Public|BindingFlags.Instance);
            if (p == null) foreach(Type contract in obj.GetType().GetInterfaces())
            { p = contract.GetProperty(name); if(p != null) break; }
            if(p != null && p.GetIndexParameters().Length == 0) return NetworkRead(obj,name,row);
            Begin("DIAGNOSTIC_SELECTED_ATTRIBUTE_"+name,Text(row["native_path"]),row);
            return Invoke(obj,"GetAttribute",name);
        }
        static Dictionary<string, object> SelectedChild(object child, bool metadata, Dictionary<string, object> row)
        {
            var result = D("reference",NetworkReference(child,row),"public_scalar_fields",DiagnosticPublicScalars(child,row));
            if(metadata) result["attributes"] = NetworkAttributes(child,row);
            if(NativeIs(child,"Siemens.Engineering.Language")) result["language_culture"] = NetworkScalar(SelectedRead(child,"Culture",row));
            if(NativeIs(child,"Siemens.Engineering.MultilingualTextItem"))
            {
                result["text"] = NetworkScalar(SelectedRead(child,"Text",row));
                object language = SelectedRead(child,"Language",row);
                result["language_culture"] = language == null ? null : NetworkScalar(SelectedRead(language,"Culture",row));
                language = null;
            }
            return result;
        }
        static Dictionary<string, object> SelectedPage(object nav, int offset, bool metadata, Dictionary<string, object> row)
        {
            if(offset < 0 || offset > 4096) throw new InvalidOperationException("SELECTED_PAGE_OFFSET_BOUND");
            var sequence = nav as IEnumerable;
            if(sequence == null) throw new InvalidOperationException("SELECTED_ASSOCIATION_NOT_ENUMERABLE");
            object count = NetworkRead(nav,"Count",row); int skipped = 0; bool eof = false;
            var values = new List<object>(); IEnumerator cursor = sequence.GetEnumerator();
            try
            {
                while(skipped < offset)
                { Begin("DIAGNOSTIC_SELECTED_SKIP",Text(row["native_path"]),row);if(!cursor.MoveNext()){eof=true;break;}skipped++; }
                while(!eof && values.Count < 24)
                {
                    Begin("DIAGNOSTIC_SELECTED_NEXT",Text(row["native_path"]),row);
                    if(!cursor.MoveNext()){eof=true;break;}
                    object child = DiagnosticTrack(cursor.Current,"SelectedAssociation.Current");
                    values.Add(SelectedChild(child,metadata,row));child=null;
                }
                if(!eof && values.Count==24)
                { Begin("DIAGNOSTIC_SELECTED_EOF",Text(row["native_path"]),row);eof=!cursor.MoveNext(); }
            }
            finally { var disposable=cursor as IDisposable;if(disposable!=null)disposable.Dispose(); }
            return D("native_count",count,"offset",offset,"skipped_prefix",skipped,"observed",values.Count,"exhausted",eof,
                "objects",values,"limit",24,"offset_is_identity",false);
        }
        static object SelectedIdentifier(object obj, int identifier, Dictionary<string, object> row)
        {
            object nav = NetworkRead(obj,"HwIdentifiers",row);object count = nav == null ? null : NetworkRead(nav,"Count",row);
            if(!(count is int) || (int)count > 24 || !(nav is IEnumerable))
                throw new InvalidOperationException("HW_IDENTIFIER_EXACT_LOOKUP_BOUND_OR_COUNT_UNKNOWN");
            object found = null;int observed=0;IEnumerator cursor=((IEnumerable)nav).GetEnumerator();
            try
            {
                while(observed < 24 && cursor.MoveNext())
                {
                    observed++;object candidate=DiagnosticTrack(cursor.Current,"SelectedIdentifier.Current");
                    object actual=SelectedRead(candidate,"Identifier",row);
                    if(Convert.ToInt64(actual,CultureInfo.InvariantCulture)==identifier)
                    { if(found!=null)throw new InvalidOperationException("HW_IDENTIFIER_NOT_UNIQUE");found=candidate; }
                    candidate=null;
                }
            }
            finally {var disposable=cursor as IDisposable;if(disposable!=null)disposable.Dispose();}
            if(found==null || observed!=(int)count)throw new InvalidOperationException("HW_IDENTIFIER_IDENTITY_OR_COUNT_CHANGED");
            return found;
        }
        static Dictionary<string,object> DiagnosticSelectedScope(object obj, Dictionary<string,object> task, Dictionary<string,object> row)
        {
            string name=Text(task["navigator"]),mode=Text(task["mode"]);int offset=Convert.ToInt32(task["offset"]);
            bool hardware=NativeIs(obj,"Siemens.Engineering.HW.Device") || NativeIs(obj,"Siemens.Engineering.HW.DeviceItem");
            bool languages=NativeIs(obj,"Siemens.Engineering.LanguageSettings");
            if(!(hardware && (name=="Container" || name=="Items" || name=="UnpluggedItems" || name=="CommentML" || name=="MultilingualSupport" || name=="HwIdentifierControllers")) &&
                !(languages && (name=="ActiveLanguages" || name=="EditingLanguage" || name=="ReferenceLanguage")))
                throw new InvalidOperationException("SELECTED_SCOPE_NOT_ALLOWED_ON_NATIVE_TYPE");
            if(mode!="PAGE" && mode!="SURFACE")throw new InvalidOperationException("SELECTED_SCOPE_MODE_INVALID");
            object selected=obj;
            var result=D("navigator",name,"mode",mode,"offset",offset,"mutation_calls",0,"recursive_graph_walk",false,
                "host_reference",NetworkReference(obj,row));
            if(name=="HwIdentifierControllers")
            {
                if(!task.ContainsKey("identifier"))throw new InvalidOperationException("HW_IDENTIFIER_SELECTOR_REQUIRED");
                int id=Convert.ToInt32(task["identifier"]);selected=SelectedIdentifier(obj,id,row);
                result["selected_identifier"]=id;result["selected_reference"]=NetworkReference(selected,row);
            }
            object target=SelectedRead(selected,name,row);result["target_exposed"]=target!=null;
            if(target==null){result["state"]="NATIVE_NULL";return result;}
            result["target_native_type"]=target.GetType().FullName;
            if(mode=="SURFACE")result["surface"]=DiagnosticSurface(target,row);
            else if(name=="Container" || name=="EditingLanguage" || name=="ReferenceLanguage")
                result["single_reference"]=SelectedChild(target,false,row);
            else
            {
                object nav=target;
                if(name=="CommentML")nav=NetworkRead(target,"Items",row);
                if(name=="MultilingualSupport")nav=NetworkRead(target,"Rows",row);
                result["page"]=SelectedPage(nav,offset,name=="MultilingualSupport",row);nav=null;
            }
            result["state"]="READ";target=selected=null;return result;
        }
        static Dictionary<string,object> DiagnosticRegisteredIdentifiers(object obj, Dictionary<string,object> task, Dictionary<string,object> row)
        {
            if(!NativeIs(obj,"Siemens.Engineering.HW.DeviceItem"))throw new InvalidOperationException("REGISTERED_IDENTIFIERS_DEVICE_ITEM_REQUIRED");
            int offset=Convert.ToInt32(task["offset"]);
            if(offset<0 || offset>4096)throw new InvalidOperationException("SELECTED_PAGE_OFFSET_BOUND");
            Begin("DIAGNOSTIC_HW_CONTROLLER_TYPED_SERVICE",Text(row["native_path"]),row);
            object service=Service(obj,FindType("Siemens.Engineering.HW.Features.HwIdentifierController"));
            var result=D("host_reference",NetworkReference(obj,row),"service_present",service!=null,"mutation_calls",0,"offset",offset);
            if(service!=null)
            {
                result["controller_reference"]=NetworkReference(service,row);
                object nav=NetworkRead(service,"RegisteredHwIdentifiers",row);
                if(nav==null)throw new InvalidOperationException("REGISTERED_HW_IDENTIFIERS_NATIVE_NULL");
                result["page"]=SelectedPage(nav,offset,false,row);nav=null;
                if(task.ContainsKey("link_identifier"))
                {
                    long identifier=Convert.ToInt64(task["link_identifier"]);
                    nav=NetworkRead(service,"RegisteredHwIdentifiers",row);
                    object count=NetworkRead(nav,"Count",row);
                    if(!(count is int) || (int)count>96 || !(nav is IEnumerable))throw new InvalidOperationException("REGISTERED_IDENTIFIER_LINK_SCAN_BOUND");
                    IEnumerator cursor=((IEnumerable)nav).GetEnumerator();int observed=0,matches=0;
                    try
                    {
                        while(observed<96 && cursor.MoveNext())
                        {
                            observed++;object child=DiagnosticTrack(cursor.Current,"RegisteredIdentifierExact.Current");
                            if(Convert.ToInt64(SelectedRead(child,"Identifier",row))==identifier)
                            {
                                matches++;
                                result["selected_link"]=D("selected_identifier",identifier,"selected_reference",NetworkReference(child,row),
                                    "page",SelectedPage(SelectedRead(child,"HwIdentifierControllers",row),0,false,row));
                            }
                            child=null;
                        }
                    }
                    finally{var disposable=cursor as IDisposable;if(disposable!=null)disposable.Dispose();}
                    if(observed!=(int)count || matches!=1)throw new InvalidOperationException("REGISTERED_IDENTIFIER_LINK_IDENTITY_OR_COUNT_CHANGED");
                    nav=null;
                }
            }
            service=null;return result;
        }
        static Dictionary<string,object> DiagnosticConnectionsProbe(object obj, Dictionary<string,object> task, Dictionary<string,object> row)
        {
            if(!NativeIs(obj,"Siemens.Engineering.Hmi.Communication.ConnectionComposition"))throw new InvalidOperationException("CONNECTION_COMPOSITION_TYPE_REQUIRED");
            var names=new List<object>();foreach(object name in (IEnumerable)task["names"])names.Add(name);
            if(names.Count<1 || names.Count>2)throw new InvalidOperationException("CONNECTION_FIND_BOUND");
            var found=new List<object>();
            foreach(object item in names)
            {
                string name=Text(item);Begin("DIAGNOSTIC_CONNECTION_FIND",Text(row["native_path"]),row);
                object connection=Invoke(obj,"Find",name);
                found.Add(D("requested_name",name,"found",connection!=null,"reference",connection==null?null:NetworkReference(connection,row),
                    "attributes",connection==null?null:NetworkAttributes(connection,row)));connection=null;
            }
            return D("native_count",NetworkRead(obj,"Count",row),"named_find_results",found,"mutation_calls",0,
                "names_are_xml_references_not_confirmed_cpu_bindings",true);
        }
        static Dictionary<string, object> DiagnosticScopeCollectionPage(object obj, string name, int offset, Dictionary<string, object> row, bool scoped)
        {
            if (offset < 0 || offset > 4096) throw new InvalidOperationException("DIAGNOSTIC_COMPOSITION_OFFSET_BOUND");
            bool selectedScope = scoped && (name == "HistoryEntries" || name == "HwUtilities" || name == "UsedProducts" || name == "Items" || name == "Languages");
            if (!selectedScope && name != "Channels" && name != "HwIdentifiers" && name != "UserConstants" && name != "SystemConstants")
                throw new InvalidOperationException("DIAGNOSTIC_COMPOSITION_NOT_SELECTED");
            object nav = NetworkRead(obj,name,row);
            if (nav == null && HasMethod(obj,"GetComposition")) nav = Invoke(obj,"GetComposition",name);
            if (nav == null) return D("exposed",false,"navigator",name);
            object count = NetworkRead(nav,"Count",row); IEnumerable sequence = nav as IEnumerable;
            if (sequence == null) throw new InvalidOperationException("DIAGNOSTIC_COMPOSITION_NOT_ENUMERABLE:"+name);
            IEnumerator cursor = sequence.GetEnumerator(); var values = new List<object>(); int skipped = 0; bool eof = false;
            try
            {
                while (skipped < offset)
                {
                    Begin("DIAGNOSTIC_COMPOSITION_SKIP_"+name,Text(row["native_path"]),row);
                    if (!cursor.MoveNext()) { eof = true; break; } skipped++;
                }
                while (!eof && values.Count < 24)
                {
                    Begin("DIAGNOSTIC_COMPOSITION_NEXT_"+name,Text(row["native_path"]),row);
                    if (!cursor.MoveNext()) { eof = true; break; }
                    object child = DiagnosticTrack(cursor.Current,"BoundedComposition.Current");
                    var value = D("reference",NetworkReference(child,row),"attributes",NetworkAttributes(child,row),
                        "public_scalar_fields",DiagnosticPublicScalars(child,row));
                    if (selectedScope && name == "Items")
                    {
                        object language = NetworkRead(child,"Language",row);
                        if (language == null && HasMethod(child,"GetAttribute")) language = Invoke(child,"GetAttribute","Language");
                        if (language != null && NativeIs(language,"Siemens.Engineering.Language"))
                            value["language_culture"] = NetworkScalar(Invoke(language,"GetAttribute","Culture"));
                        language = null;
                    }
                    values.Add(value);
                    child = null;
                }
                if (!eof && values.Count == 24)
                { Begin("DIAGNOSTIC_COMPOSITION_EOF_CHECK_"+name,Text(row["native_path"]),row); eof = !cursor.MoveNext(); }
            }
            finally { var disposable = cursor as IDisposable; if (disposable != null) disposable.Dispose(); }
            nav = null;
            return D("exposed",true,"navigator",name,"offset",offset,"skipped_prefix",skipped,"limit",24,
                "native_count",count,"observed",values.Count,"exhausted",eof,"objects",values,
                "ordinal_is_identity",false,"complex_values_recursively_read",false);
        }
        [MethodImpl(MethodImplOptions.NoInlining)]
        static void DiagnosticTask(Dictionary<string, object> task)
        {
            var route = CampaignRoute(task["route"]); Dictionary<string, object> row; string s, o, p;
            string action = Text(task["action"]);
            var timer = Stopwatch.StartNew();
            DiagnosticMark("BEFORE_RESOLVE", D("action", action, "route", route));
            object obj = action == "EXPORT" ? CampaignResolveExport(route, out row) : CampaignResolve(route, out row, out s, out o, out p);
            DiagnosticTrack(obj, "TaskResolved:" + action);
            DiagnosticMark("AFTER_RESOLVE", D("elapsed_ms", timer.Elapsed.TotalMilliseconds, "object_id", row["object_id"]));
            timer.Restart();
            if (action == "EXPORT")
            {
                SoftwareTopic = obj.GetType().FullName.Contains(".Hmi.") ? "HMI_SCREENS" : "PLC_BLOCKS";
                string previous = DiagnosticExportOption;
                try
                {
                    DiagnosticExportOption = DiagnosticExportChoice(task);
                    if (DiagnosticExportOption != null && !obj.GetType().FullName.Contains(".Hmi."))
                        throw new InvalidOperationException("DIAGNOSTIC_EXPLICIT_OPTION_REQUIRES_HMI");
                    TryExport(obj, row); CampaignEmit(row);
                }
                finally { DiagnosticExportOption = previous; }
            }
            else if (action == "COLLECTION")
            {
                // Explicit diagnostic page: no descendant scheduling or recursive hardware scan.
                string navName = Text(task["navigator"]); int offset = Convert.ToInt32(task["offset"]);
                Begin("DIAGNOSTIC_GET_COLLECTION", CampaignPath(route) + "/" + navName, row);
                object nav = Property(obj, navName);
                if (nav == null && HasMethod(obj, "GetComposition")) nav = Invoke(obj, "GetComposition", navName);
                object count = nav == null ? null : Property(nav, "Count");
                DiagnosticMark("AFTER_COLLECTION_GETTER", D("navigator", navName, "native_count", count));
                var enumerable = nav as IEnumerable;
                if (enumerable != null)
                {
                    IEnumerator it = enumerable.GetEnumerator(); int skipped = 0, observed = 0; bool eof = false;
                    try
                    {
                        while (skipped < offset) { if (!it.MoveNext()) { eof = true; break; } skipped++; }
                        while (!eof && observed < CampaignPageSize)
                        {
                            Begin("DIAGNOSTIC_ENUMERATION_NEXT", CampaignPath(route) + "/" + navName + "[" + (skipped+observed) + "]", row);
                            if (!it.MoveNext()) { eof = true; break; }
                            object child = DiagnosticTrack(it.Current, "Enumerator.Current");
                            bool optionalLabel = navName == "Ports" && task.ContainsKey("allow_unnamed_observations") && (bool)task["allow_unnamed_observations"];
                            string name;
                            if (optionalLabel)
                            {
                                // NetworkPort has no public Name in the pinned V17 API.
                                // Count/observe only: never invent a persistent child identity.
                                Begin("DIAGNOSTIC_OPTIONAL_LABEL", CampaignPath(route) + "/" + navName, row);
                                name = Property(child, "Name") as string;
                            }
                            else name = CampaignName(child, CampaignPath(route));
                            observed++;
                            DiagnosticMark("DISCOVERED_OBJECT", D("name", name, "native_type", child.GetType().FullName, "navigator", navName,
                                "observation_only", true, "stable_child_identity_assigned", false, "public_name_available", name != null));
                            child = null;
                        }
                    }
                    finally { var disposable = it as IDisposable; if (disposable != null) disposable.Dispose(); }
                    row["diagnostic_enumeration"] = D("skipped_prefix", skipped, "observed", observed, "eof", eof, "native_count", count);
                }
                nav = null;
            }
            else if (action == "SURFACE") row["diagnostic_surface"] = DiagnosticSurface(obj, row);
            else if (action == "ROOT_DEVICE_SURFACE") row["diagnostic_root_device_surface"] = DiagnosticRootDeviceSurface(obj,task,row);
            else if (action == "NETWORK") row["diagnostic_network"] = DiagnosticNetwork(obj, row);
            else if (action == "BOUNDED_ATTRIBUTES") row["diagnostic_bounded_attributes"] = NetworkAttributes(obj,row);
            else if (action == "SELECTED_SCOPE") row["diagnostic_selected_scope"] = DiagnosticSelectedScope(obj,task,row);
            else if (action == "CONNECTIONS_PROBE") row["diagnostic_connections_probe"] = DiagnosticConnectionsProbe(obj,task,row);
            else if (action == "REGISTERED_IDENTIFIERS") row["diagnostic_registered_identifiers"] = DiagnosticRegisteredIdentifiers(obj,task,row);
            else if (action == "BOUNDED_COLLECTION") row["diagnostic_extra_compositions"] = D(Text(task["navigator"]),
                DiagnosticCollectionPage(obj,Text(task["navigator"]),Convert.ToInt32(task["offset"]),row));
            else if (action == "SCOPE_PAGE")
            {
                row["diagnostic_native_reference"] = NetworkReference(obj,row);
                row["diagnostic_scope_page"] = DiagnosticScopeCollectionPage(obj,Text(task["navigator"]),Convert.ToInt32(task["offset"]),row,true);
            }
            else if (action == "REFERENCE")
            {
                row["diagnostic_native_reference"] = NetworkReference(obj,row);
                row["diagnostic_bounded_attributes"] = NetworkAttributes(obj,row);
            }
            else if (action == "HARDWARE_DETAIL")
            {
                bool item = NativeIs(obj,"Siemens.Engineering.HW.DeviceItem");
                if (!item && !NativeIs(obj,"Siemens.Engineering.HW.Device")) throw new InvalidOperationException("HARDWARE_DETAIL_TYPE_REQUIRED");
                row["diagnostic_bounded_attributes"] = NetworkAttributes(obj,row);
                var extra = D("HwIdentifiers",DiagnosticCollectionPage(obj,"HwIdentifiers",0,row));
                if (item) extra["Channels"] = DiagnosticCollectionPage(obj,"Channels",0,row);
                row["diagnostic_extra_compositions"] = extra;
            }
            else if (action == "SUBNETS")
            {
                if (route.Count != 0) throw new InvalidOperationException("SUBNETS_REQUIRE_PROJECT_SCOPE");
                row["diagnostic_subnets"] = DiagnosticSubnets(row);
            }
            else if (action == "ATTRIBUTES")
            {
                // Same read-only native attribute path as the legacy full walker, separately measured.
                bool old = SoftwareOnly; SoftwareOnly = false;
                try { row["diagnostic_attributes"] = Attributes(obj, row); }
                finally { SoftwareOnly = old; }
            }
            else if (action == "SERVICE")
            {
                Begin("DIAGNOSTIC_SERVICE", CampaignPath(route), row);
                object service = Service(obj, FindType(Text(task["service"])));
                row["diagnostic_service_present"] = service != null;
                DiagnosticMark("AFTER_SERVICE", D("present", service != null)); service = null;
            }
            else if (action != "LOOKUP") throw new InvalidOperationException("DIAGNOSTIC_ACTION_INVALID");
            Append("DIAGNOSTIC_OBJECT_RESULTS.jsonl", D("ordinal", DiagnosticOrdinal, "action", action,
                "route", route, "operation_elapsed_ms", timer.Elapsed.TotalMilliseconds, "row", row));
            DiagnosticMark("AFTER_OPERATION", D("action", action, "operation_elapsed_ms", timer.Elapsed.TotalMilliseconds,
                "object_id", row["object_id"], "status", row["status"]));
            obj = null;
        }
        static void DiagnosticHold(string phase, int seconds)
        { Begin("DIAGNOSTIC_IDLE_" + phase, "/", null); DiagnosticMark(phase, null); Thread.Sleep(seconds*1000); }
        static int RecoveryWaitSeconds(Dictionary<string,object> task)
        {
            if(!task.ContainsKey("seconds") || Convert.ToInt32(task["seconds"])!=45 ||
                !task.ContainsKey("purpose") || Text(task["purpose"])!="OWN_JOB_WATCHDOG_RECOVERY_VALIDATION")throw new InvalidOperationException("RECOVERY_WAIT_POLICY_INVALID");
            return 45;
        }
        static void ValidateDiagnosticSelection(Dictionary<string,object> selection,string descriptor,string sourceHash,string generation,string label)
        {
            var entries=selection["entries"] as ICollection;
            if(entries==null || entries.Count<1 || entries.Count>6 || Convert.ToInt32(selection["max_descriptors"])>6)
                throw new InvalidOperationException("CROSS_DIAGNOSTIC_SELECTION_BOUND");
            var seen=new HashSet<string>();int matches=0;
            foreach(object entry in entries)
            {
                var record=(Dictionary<string,object>)entry;var native=(Dictionary<string,object>)record["descriptor"];
                string id=Text(native["descriptor_id"]);
                if(!seen.Add(id))throw new InvalidOperationException("CROSS_DIAGNOSTIC_DUPLICATE_DESCRIPTOR");
                if(id!=descriptor)continue;
                if(Text(record["label"])!=label || Text(native["sha256"])!=sourceHash || Text(native["assumed_engineering_version"])!=generation)
                    throw new InvalidOperationException("CROSS_DIAGNOSTIC_SOURCE_OR_API_MISMATCH");
                matches++;
            }
            if(matches!=1)throw new InvalidOperationException("CROSS_DIAGNOSTIC_DESCRIPTOR_NOT_SELECTED");
        }
        static void ValidateDiagnosticScope()
        {
            // Optional diagnostic evidence follows one contract for every source.
            if(!Request.ContainsKey("cross_project_diagnostic_scope"))return;
            var scope=(Dictionary<string,object>)Request["cross_project_diagnostic_scope"];
            string path=Text(scope["selection_path"]);
            string logs=Path.Combine(LabRoot(), "logs");
            if(!Under(path,logs) || Path.GetFileName(path)!="CANARY_SELECTION.json")throw new InvalidOperationException("CROSS_DIAGNOSTIC_SELECTION_PATH");
            NoReparse(path);
            if(HashFile(path)!=Text(scope["selection_sha256"]))throw new InvalidOperationException("CROSS_DIAGNOSTIC_SELECTION_CHANGED");
            var selection=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(path,Encoding.UTF8));
            ValidateDiagnosticSelection(selection,DescriptorId,R("descriptor_sha256"),R("expected_version"),Text(scope["label"]));
        }
        static void DiagnosticRun()
        {
            CampaignPageSize = Convert.ToInt32(Diagnostic["page_size"]);
            int tasks = 0;
            DiagnosticTrack(Portal, "PortalRoot"); DiagnosticTrack(Project, "ProjectRoot");
            DiagnosticHold("OPEN_IDLE", 15);
            foreach (object item in (IEnumerable)Diagnostic["tasks"])
            {
                if (++tasks > 40) throw new InvalidOperationException("DIAGNOSTIC_TASK_LIMIT");
                DiagnosticOrdinal = tasks;
                var task = (Dictionary<string, object>)item;
                Begin("DIAGNOSTIC_TASK", CampaignPath(CampaignRoute(task["route"])), null);
                if(Text(task["action"])=="RECOVERY_WAIT")
                {
                    if(DescriptorId!="d_b11378cb835f26d1fde3909b" || CampaignRoute(task["route"]).Count!=0 || tasks!=4)
                        throw new InvalidOperationException("RECOVERY_WAIT_KM2_FOURTH_TASK_ONLY");
                    int seconds=RecoveryWaitSeconds(task);
                    DiagnosticHold("RECOVERY_VALIDATION_OWN_JOB_WAIT",seconds);
                    throw new InvalidOperationException("RECOVERY_WATCHDOG_DID_NOT_INTERRUPT_EXPECTED_WAIT");
                }
                DiagnosticTask(task);
                DiagnosticRelease(Diagnostic.ContainsKey("clear_cache_after_each") && (bool)Diagnostic["clear_cache_after_each"]);
                Begin("DIAGNOSTIC_IDLE_AFTER_OBJECT", "/", null); Thread.Sleep(1000);
            }
            DiagnosticRelease(true);
            DiagnosticHold("RELEASED_IDLE", 20);
        }
        static void DiagnosticGui()
        {
            string exe = Text(Diagnostic["gui_exe"]);
            if (!String.Equals(exe, @"C:\Program Files\Siemens\Automation\Portal V17\Bin\Siemens.Automation.Portal.exe", StringComparison.OrdinalIgnoreCase) ||
                HashFile(exe) != Text(Diagnostic["gui_exe_sha256"])) throw new InvalidOperationException("DIAGNOSTIC_GUI_BINARY_NOT_PINNED");
            Begin("GUI_PORTAL_START", "/", null); PortalStartAttempted = true;
            // Same executable + quoted project argument as installed .ap17 shell\TIAP17\command.
            // The caller records that registration; only our verified temporary copy is passed.
            using (Process child = Process.Start(new ProcessStartInfo(exe, "\"" + R("copy_path") + "\"") { UseShellExecute=false }))
            {
                IntPtr job = OpenJobObject(0x1 | 0x4, false, R("job_name"));
                if (job == IntPtr.Zero) throw new InvalidOperationException("GUI_JOB_HANDLE_MISSING");
                try
                {
                    bool inJob; if (!IsProcessInJob(child.Handle, job, out inJob) || !inJob)
                        throw new InvalidOperationException("GUI_CHILD_NOT_IN_OWN_JOB");
                    Atomic("portal_ownership.json", D("portal_pid", child.Id, "assigned_to_guardian_job", true,
                        "registered_before_open", true, "basis", "DIRECT_GUI_CHILD_HANDLE_INHERITED_OWN_JOB",
                        "portal_path", exe));
                }
                finally { CloseHandle(job); }
                PortalConstructed = true;
                Begin("GUI_WAIT_UI_OPEN_VERIFIED_COPY", R("copy_path"), null);
                Atomic("GUI_INSTRUCTIONS.json", D("copy_path", R("copy_path"), "portal_pid", child.Id,
                    "native_api_loaded", false, "automatic_enumeration", false));
                var timer = Stopwatch.StartNew();
                while (!File.Exists(Path.Combine(JobDir, "GUI_OPEN_CONFIRMED.json")))
                { if (timer.Elapsed.TotalSeconds > 240) throw new TimeoutException("GUI_OPEN_NOT_CONFIRMED"); Thread.Sleep(200); }
                DiagnosticHold("GUI_OPEN_IDLE", 30);
            }
        }
        static readonly Dictionary<object, string> Visited = new Dictionary<object, string>();
        sealed class HardwareVisit
        {
            public object Native;
            public string Path, Parent, Station, Program, Role;
            public int Depth;
        }
        static readonly Queue<HardwareVisit> HardwareQueue = new Queue<HardwareVisit>();
        static bool DrainingHardware;
        static readonly HashSet<string> Navigation = new HashSet<string>(StringComparer.Ordinal)
        {
            "Devices", "DeviceGroups", "UngroupedDevicesGroup", "Groups", "DeviceItems",
            "Subnets", "Nodes", "Ports", "IoSystems", "IoControllers", "IoConnectors", "Interfaces", "Addresses",
            "BlockGroup", "SystemBlockGroup", "SystemBlockGroups", "Blocks", "TypeGroup", "SystemTypeGroup", "SystemTypeGroups", "Types",
            "TagTableGroup", "TagTables", "Tags", "Constants", "TechnologyObjectGroup", "TechnologyObjects",
            "TechnologicalObjectGroup", "TechnologicalObjects",
            "SoftwareUnits", "SoftwareUnitGroups", "UnitGroups", "UnitBlockGroup", "UnitTypeGroup", "UnitTagTableGroup", "ExternalSourceGroup", "ExternalSources",
            "TagFolder", "ScreenFolder", "ScreenTemplateFolder", "TextListFolder", "GraphicListFolder",
            "VBScriptFolder", "VBScripts", "ScriptFolder", "Scripts", "ConnectionFolder", "Connections",
            "CycleFolder", "Cycles", "Folders", "Screens", "ScreenTemplates", "TextLists", "GraphicLists",
            "TextListEntries", "Entries", "ScreenItems", "Items", "Elements", "DiscreteAlarms", "AnalogAlarms",
            "AlarmClasses", "AlarmGroups", "AlarmFolder", "AlarmClassesFolder", "AlarmGroupFolder",
            "RecipeFolder", "Recipes", "RecipeElements", "RecipeDataRecords", "DataRecords",
            "GlobalScreen", "PermanentArea", "PopUpScreens", "SlideInScreens",
            "PopUpScreenFolder", "SlideInScreenFolder", "ScreenOverview", "UserFolders",
            "ScreenGlobalElements", "ScreenPopupFolder", "ScreenSlideinFolder", "ScreenPopups", "ScreenSlideins",
            "GraphicItems", "Graphics", "Events", "EventHandlers"
        };
        static readonly string[] HardwareServices = {
            "Siemens.Engineering.HW.Features.NetworkInterface"
        };
        static readonly string[] ImportantAttributes = {
            "Name", "Number", "ProgrammingLanguage", "BlockType", "TypeIdentifier", "OrderNumber",
            "PositionNumber", "FirmwareVersion", "Version", "IsKnowHowProtected", "IsConsistent",
            "Address", "LogicalAddress", "StartAddress", "IpAddress", "SubnetMask", "RouterAddress",
            "PnDeviceName", "ProfibusAddress", "InterfaceType", "Comment", "Author", "Title", "Family"
        };
        static readonly string[] EssentialAttributes = {
            "Name", "Number", "ProgrammingLanguage", "BlockType", "TypeIdentifier",
            "PositionNumber", "IsKnowHowProtected", "IsConsistent"
        };
        static readonly string[] NavigationPriority = {
            "Devices", "DeviceGroups", "UngroupedDevicesGroup", "DeviceItems", "Items",
            "TagFolder", "TagTableGroup", "TagTables", "Tags", "ScreenFolder", "Screens",
            "BlockGroup", "Blocks", "Folders", "Groups", "Connections"
        };
        static readonly Dictionary<string, string[]> TopicNavigation = new Dictionary<string, string[]> {
            { "HMI_TAGS", new [] { "TagFolder", "TagTables", "Tags", "Folders", "UserFolders", "Groups" } },
            { "HMI_SCREENS", new [] { "ScreenFolder", "ScreenTemplateFolder", "Screens", "ScreenTemplates", "ScreenItems", "Items", "Elements", "Folders", "UserFolders", "Groups", "GlobalScreen", "PermanentArea", "PopUpScreens", "SlideInScreens", "PopUpScreenFolder", "SlideInScreenFolder", "ScreenGlobalElements", "ScreenPopupFolder", "ScreenSlideinFolder", "ScreenPopups", "ScreenSlideins" } },
            { "HMI_CONNECTIONS", new [] { "Connections", "ConnectionFolder", "Folders", "Groups" } },
            { "HMI_ALARMS", new [] { "DiscreteAlarms", "AnalogAlarms", "AlarmClasses", "AlarmGroups", "AlarmFolder", "AlarmClassesFolder", "AlarmGroupFolder", "Folders", "Groups" } },
            { "HMI_TEXT_LISTS", new [] { "TextListFolder", "TextLists", "TextListEntries", "Entries", "Folders", "Groups" } },
            { "HMI_SCRIPTS", new [] { "VBScriptFolder", "VBScripts", "ScriptFolder", "Scripts", "Folders", "Groups" } },
            { "HMI_RECIPES", new [] { "RecipeFolder", "Recipes", "RecipeElements", "RecipeDataRecords", "DataRecords", "Folders", "Groups" } },
            { "PLC_BLOCKS", new [] { "BlockGroup", "SystemBlockGroup", "Blocks", "TypeGroup", "SystemTypeGroup", "Types", "Groups", "SoftwareUnits", "SoftwareUnitGroups", "UnitGroups", "UnitBlockGroup", "UnitTypeGroup" } },
            { "PLC_TAGS", new [] { "TagTableGroup", "TagTables", "Tags", "Constants", "Groups", "SoftwareUnits", "SoftwareUnitGroups", "UnitGroups", "UnitTagTableGroup" } }
        };

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        static extern IntPtr OpenJobObject(uint access, bool inherit, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool IsProcessInJob(IntPtr process, IntPtr job, out bool result);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool CloseHandle(IntPtr handle);

        static Dictionary<string, object> D(params object[] pairs)
        {
            var d = new Dictionary<string, object>();
            for (int i = 0; i < pairs.Length; i += 2) d[(string)pairs[i]] = pairs[i + 1];
            return d;
        }
        static string Text(object value) { return value == null ? null : Convert.ToString(value, CultureInfo.InvariantCulture); }
        static string R(string key) { return Request.ContainsKey(key) ? Text(Request[key]) : null; }
        static string Now() { return DateTime.UtcNow.ToString("o"); }
        static string Generation(string value)
        {
            Match m = Regex.Match(value ?? "", @"(\d{1,2})(?:[._](\d+))?");
            if (!m.Success) return null;
            int minor = m.Groups[2].Success ? Int32.Parse(m.Groups[2].Value) : 0;
            return Int32.Parse(m.Groups[1].Value).ToString() + (minor > 0 ? "." + minor.ToString() : "");
        }
        static string Hash(string text) { return HashBytes(Encoding.UTF8.GetBytes(text)); }
        static string HashBytes(byte[] bytes)
        {
            using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
        }
        static string HashFile(string file)
        {
            using (var h = SHA256.Create()) using (var f = File.OpenRead(file))
                return BitConverter.ToString(h.ComputeHash(f)).Replace("-", "").ToLowerInvariant();
        }
        static void Append(string filename, object data)
        {
            if(filename=="objects.jsonl" && BulkRequested())filename="bulk_object_observations.jsonl";
            if(filename=="campaign_inventory.jsonl")BulkObserve(data as Dictionary<string,object>);
            using (var w = new StreamWriter(Path.Combine(JobDir, filename), true, new UTF8Encoding(false)))
            { w.WriteLine(Json.Serialize(data)); w.Flush(); }
        }
        static void Atomic(string filename, object data)
        {
            string dest = Path.Combine(JobDir, filename), tmp = dest + ".tmp";
            File.WriteAllText(tmp, Json.Serialize(data), new UTF8Encoding(false));
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    if (File.Exists(dest)) File.Replace(tmp, dest, null); else File.Move(tmp, dest);
                    if (attempt > 0) Append("JOURNAL_SHARING_RETRIES.jsonl", D("utc",Now(),"file",filename,"retries",attempt));
                    break;
                }
                catch (IOException error)
                {
                    int code = error.HResult & 0xffff;
                    if ((code != 32 && code != 33) || attempt >= 100) throw;
                    // Keep the complete previous journal visible while a reader
                    // briefly holds a handle without FILE_SHARE_DELETE.
                    Thread.Sleep(10);
                }
            }
        }
        static void RecordProfileExclusion(string key)
        {
            int current;
            ProfileExclusions[key] = ProfileExclusions.TryGetValue(key, out current) ? current + 1 : 1;
        }
        static bool IsMicroPhase(string phase)
        {
            return phase == "PROPERTY_READ" || phase == "ATTRIBUTE_READ" || phase == "ATTRIBUTE_DISCOVERY"
                || phase == "NAVIGATOR_DISCOVERY" || phase == "ENUMERATE" || phase == "ESSENTIAL_PROPERTY_READ"
                || phase == "SKIP_TAG_BATCH_PREFIX" || phase == "CAMPAIGN_NAME_IDENTITY"
                || phase == "CAMPAIGN_FIND_EXACT_NAME" || phase == "CAMPAIGN_RESOLVE_ROUTE"
                || phase == "CAMPAIGN_ENUMERATE_IDENTITY";
        }
        static bool IsPlcTagTableObject(object obj)
        {
            if (obj == null) return false;
            return NativeIs(obj, "Siemens.Engineering.SW.Tags.PlcTagTable")
                || String.Equals(obj.GetType().FullName, "Siemens.Engineering.SW.Tags.PlcTagTable", StringComparison.Ordinal);
        }
        static bool IsHmiTagTableObject(object obj)
        {
            if (obj == null) return false;
            return NativeIs(obj, "Siemens.Engineering.Hmi.Tag.TagTable")
                || String.Equals(obj.GetType().FullName, "Siemens.Engineering.Hmi.Tag.TagTable", StringComparison.Ordinal);
        }
        static string CompactExcludedTypeCategory(object obj)
        {
            if (obj == null) return null;
            string t = obj.GetType().FullName ?? "";
            if (t.IndexOf("MultiLingualGraphic", StringComparison.Ordinal) >= 0) return "hmi_graphics";
            if (t.EndsWith(".Cycle", StringComparison.Ordinal) || t.IndexOf(".Hmi.Cycle.", StringComparison.Ordinal) >= 0) return "hmi_cycles";
            if (t.EndsWith(".GraphicList", StringComparison.Ordinal)) return "hmi_graphic_lists";
            return null;
        }
        static void Begin(string phase, string nativePath, Dictionary<string, object> record)
        {
            int op = ++OperationNumber;
            // High-frequency reflection/enumeration micro-phases only refresh the
            // watchdog heartbeat at most every 250 ms and do not flood events.jsonl.
            if (!DiagnosticEnabled && IsMicroPhase(phase))
            {
                long elapsed = HeartbeatClock.ElapsedMilliseconds;
                if (elapsed - LastHeartbeatMs < 250) return;
                LastHeartbeatMs = elapsed;
                Atomic("active_operation.json", D("operation_id", op, "phase", phase,
                    "native_path", nativePath, "started_utc", Now(), "object_record", record));
                return;
            }
            LastHeartbeatMs = HeartbeatClock.ElapsedMilliseconds;
            Atomic("active_operation.json", D("operation_id", op, "phase", phase,
                "native_path", nativePath, "started_utc", Now(), "object_record", record));
            Append("events.jsonl", D("utc", Now(), "event", "OPERATION_START", "phase", phase, "native_path", nativePath));
        }
        static void Gap(string status, string code, string id, string path, string message)
        {
            HadGaps = true;
            Append("gaps.jsonl", D("utc", Now(), "status", status, "code", code,
                "object_id", id, "native_path", path, "message", message));
        }
        static Exception Unwrap(Exception e)
        {
            while (e is TargetInvocationException && e.InnerException != null) e = e.InnerException;
            return e;
        }
        static string ClassifyError(Exception ex, string fallback)
        {
            string type = Unwrap(ex).GetType().FullName;
            if (type.IndexOf("Security", StringComparison.OrdinalIgnoreCase) >= 0 || type.IndexOf("Authentication", StringComparison.OrdinalIgnoreCase) >= 0)
                return "PROTECTED";
            if (ex is MissingMethodException || ex is NotSupportedException || Unwrap(ex) is NotSupportedException) return "UNSUPPORTED";
            return fallback;
        }
        static void Error(Exception ex, string code, string id, string path, string fallback)
        {
            ex = Unwrap(ex);
            Append("errors.jsonl", D("utc", Now(), "code", code, "status", ClassifyError(ex, fallback),
                "object_id", id, "native_path", path, "exception_type", ex.GetType().FullName,
                "hresult", ex.HResult, "message", ex.Message, "stack_trace", ex.StackTrace));
            Gap(ClassifyError(ex, fallback), code, id, path, ex.Message);
        }
        static bool Under(string path, string root)
        {
            return Path.GetFullPath(path).StartsWith(Path.GetFullPath(root).TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase);
        }
        static void NoReparse(string path)
        {
            string p = Path.GetFullPath(path);
            while (!String.IsNullOrEmpty(p))
            {
                if ((File.Exists(p) || Directory.Exists(p)) && (File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidOperationException("REPARSE_PATH:" + p);
                p = Path.GetDirectoryName(p);
            }
        }

        // Get explicit interface implementations through the interface MethodInfo.
        static object Invoke(object target, string name, params object[] args)
        {
            var methods = new List<MethodInfo>(target.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public));
            foreach (Type iface in target.GetType().GetInterfaces()) methods.AddRange(iface.GetMethods());
            foreach (MethodInfo method in methods)
            {
                if (method.Name != name || method.IsGenericMethodDefinition) continue;
                var pars = method.GetParameters();
                if (pars.Length != args.Length) continue;
                bool good = true;
                for (int i = 0; i < pars.Length; i++)
                    if (args[i] != null && !pars[i].ParameterType.IsInstanceOfType(args[i])) good = false;
                if (good) return DiagnosticTrack(method.Invoke(target, args), "Invoke:" + target.GetType().FullName + "." + name);
            }
            throw new MissingMethodException(target.GetType().FullName, name);
        }
        static bool HasMethod(object target, string name)
        {
            foreach (MethodInfo m in target.GetType().GetMethods()) if (m.Name == name) return true;
            foreach (Type i in target.GetType().GetInterfaces()) foreach (MethodInfo m in i.GetMethods()) if (m.Name == name) return true;
            return false;
        }
        static PropertyInfo ResolveProperty(Type type, string name)
        {
            string key = type.FullName + "|" + name;
            PropertyInfo p;
            if (PropertyLookupCache.TryGetValue(key, out p)) return p;
            p = type.GetProperty(name, BindingFlags.Instance | BindingFlags.Public);
            if (p != null && p.GetIndexParameters().Length != 0) p = null;
            if (p == null)
            {
                foreach (Type i in type.GetInterfaces())
                {
                    PropertyInfo ip = i.GetProperty(name);
                    if (ip != null && ip.GetIndexParameters().Length == 0) { p = ip; break; }
                }
            }
            PropertyLookupCache[key] = p;
            return p;
        }
        static object Property(object target, string name)
        {
            PropertyInfo p = ResolveProperty(target.GetType(), name);
            if (p != null) return DiagnosticTrack(p.GetValue(target, null), "Property:" + target.GetType().FullName + "." + name);
            return null;
        }
        static Type FindType(string name)
        {
            foreach (Assembly a in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type t = a.GetType(name, false);
                if (t != null) return t;
            }
            return null;
        }
        static bool NativeIs(object obj, string publicTypeName)
        {
            // Public API objects may use private implementation subclasses (DeviceImpl etc.).
            // Match the loaded API contract, never a short implementation name or label.
            Type contract = FindType(publicTypeName);
            return obj != null && contract != null && contract.IsInstanceOfType(obj);
        }
        static object Service(object obj, Type service)
        {
            if (service == null) return null;
            var methods = new List<MethodInfo>(obj.GetType().GetMethods());
            foreach (Type i in obj.GetType().GetInterfaces()) methods.AddRange(i.GetMethods());
            foreach (MethodInfo m in methods)
            {
                if (m.Name == "GetService" && m.IsGenericMethodDefinition && m.GetParameters().Length == 0)
                    return DiagnosticTrack(m.MakeGenericMethod(service).Invoke(obj, null), "Service:" + service.FullName);
            }
            return null;
        }
        static object Scalar(object value, int depth)
        {
            if (value == null) return null;
            if (depth > 3) return D("value_kind", "DEPTH_LIMIT", "native_type", value.GetType().FullName);
            Type t = value.GetType();
            if (value is string || t.IsPrimitive || value is decimal) return value;
            if (t.IsEnum || value is Guid || value is DateTime || value is TimeSpan) return Text(value);
            if (value is FileSystemInfo) return ((FileSystemInfo)value).FullName;
            if (value is IEnumerable)
            {
                var list = new List<object>();
                foreach (object element in (IEnumerable)value)
                {
                    if (list.Count == 256) { list.Add(D("value_kind", "VALUE_ARRAY_LIMIT")); break; }
                    list.Add(Scalar(element, depth + 1));
                }
                return list;
            }
            return D("value_kind", "NATIVE_REFERENCE_OR_COMPLEX_VALUE", "native_type", t.FullName, "display", Text(value));
        }
        static Dictionary<string, object> Attributes(object obj, Dictionary<string, object> row)
        {
            var attributes = new Dictionary<string, object>();
            string path = Text(row["native_path"]), id = Text(row["object_id"]);
            if (SoftwareOnly)
            {
                bool hardware = row["controller_or_hmi_id"] == null;
                row["attribute_scope"] = hardware ? "HARDWARE_NAME_ONLY" : "ESSENTIAL_PUBLIC_PROPERTIES_ONLY";
                Gap("UNSUPPORTED", "ATTRIBUTE_DISCOVERY_DEFERRED_SOFTWARE_BATCH", id, path,
                    "Unselected attributes are unknown; native GetAttributeInfos/GetAttribute not invoked in this resource-bounded batch");
                if (hardware && (SoftwareTopic.StartsWith("PLC_", StringComparison.Ordinal) ||
                                 SoftwareTopic.StartsWith("HMI_", StringComparison.Ordinal)))
                {
                    string deferred = SoftwareTopic.StartsWith("PLC_", StringComparison.Ordinal)
                        ? "HARDWARE_PROPERTIES_DEFERRED_PLC_SOFTWARE_BATCH" : "HARDWARE_PROPERTIES_DEFERRED_HMI_SOFTWARE_BATCH";
                    row["attribute_scope"] = deferred;
                    Gap("UNSUPPORTED", deferred, id, path,
                        "No hardware property getters loaded in this software batch; native path/type/container preserve identity, labels remain unknown");
                    return attributes;
                }
                if (Text(row["role"]) == "PROGRAM_INSTANCE")
                {
                    row["attribute_scope"] = "SOFTWARE_ROOT_ATTRIBUTES_DEFERRED";
                    Gap("UNSUPPORTED", "SOFTWARE_ROOT_ATTRIBUTES_DEFERRED", id, path,
                        "Owner and program identity come from native container/path; root property getters not loaded in this batch");
                    return attributes;
                }
                if (!hardware && SoftwareTopic == "PLC_BLOCKS")
                {
                    row["attribute_scope"] = "PLC_BLOCK_METADATA_DEFERRED_NATIVE_XML_BATCH";
                    Gap("UNSUPPORTED", "PLC_BLOCK_METADATA_DEFERRED_NATIVE_XML_BATCH", id, path,
                        "Block/type property getters not loaded before native Export; labels/protection/consistency remain unknown, native export enforces access");
                    return attributes;
                }
                if (!hardware && SoftwareTopic.StartsWith("HMI_", StringComparison.Ordinal))
                {
                    row["attribute_scope"] = "HMI_PUBLIC_PROPERTIES_DEFERRED_NATIVE_XML_BATCH";
                    Gap("UNSUPPORTED", "HMI_PUBLIC_PROPERTIES_DEFERRED_NATIVE_XML_BATCH", id, path,
                        "No public HMI property getters loaded before native export; names/protection remain unknown in normalized metadata");
                    return attributes;
                }
                foreach (string name in hardware ? new [] { "Name" } : EssentialAttributes)
                {
                    try
                    {
                        Begin("ESSENTIAL_PROPERTY_READ", path + "/@" + name, row);
                        object value = Property(obj, name);
                        if (value != null) attributes[name] = Scalar(value, 0);
                    }
                    catch (Exception e) { Error(e, "ESSENTIAL_PROPERTY_READ_FAILED", id, path + "/@" + name, "EXPORT_FAILED"); }
                }
                return attributes;
            }
            if (CompactProfile)
            {
                bool hardware = row["controller_or_hmi_id"] == null;
                row["attribute_scope"] = hardware ? "COMPACT_HARDWARE_PROPERTIES" : "COMPACT_ESSENTIAL_PROPERTIES";
                string[] list = hardware ? ImportantAttributes : EssentialAttributes;
                foreach (string name in list)
                {
                    if (ResolveProperty(obj.GetType(), name) == null) continue;
                    try
                    {
                        Begin("PROPERTY_READ", path + "/@" + name, row);
                        object v = Property(obj, name);
                        if (v != null) attributes[name] = Scalar(v, 0);
                    }
                    catch (Exception e) { Error(e, "PROPERTY_READ_FAILED", id, path + "/@" + name, "EXPORT_FAILED"); }
                }
                return attributes;
            }
            var supported = new HashSet<string>();
            if (HasMethod(obj, "GetAttributeInfos"))
            {
                try
                {
                    Begin("ATTRIBUTE_DISCOVERY", path, row);
                    var infos = Invoke(obj, "GetAttributeInfos") as IEnumerable;
                    if (infos != null) foreach (object info in infos)
                    {
                        string name = Text(Property(info, "Name")), mode = Text(Property(info, "AccessMode"));
                        if (name == null || mode == null || mode.IndexOf("Read", StringComparison.OrdinalIgnoreCase) < 0) continue;
                        supported.Add(name);
                        if (name.IndexOf("Password", StringComparison.OrdinalIgnoreCase) >= 0 || name.IndexOf("Secret", StringComparison.OrdinalIgnoreCase) >= 0)
                        { attributes[name] = D("value_kind", "SENSITIVE_ATTRIBUTE_NOT_READ"); continue; }
                        try { Begin("ATTRIBUTE_READ", path + "/@" + name, row); attributes[name] = Scalar(Invoke(obj, "GetAttribute", name), 0); }
                        catch (Exception e) { Error(e, "ATTRIBUTE_READ_FAILED", id, path + "/@" + name, "EXPORT_FAILED"); }
                    }
                }
                catch (Exception e) { Error(e, "ATTRIBUTE_DISCOVERY_FAILED", id, path, "EXPORT_FAILED"); }
            }
            foreach (string name in ImportantAttributes)
            {
                if (supported.Contains(name) || ResolveProperty(obj.GetType(), name) == null) continue;
                try
                {
                    Begin("PROPERTY_READ", path + "/@" + name, row);
                    object v = Property(obj, name);
                    if (v != null) attributes[name] = Scalar(v, 0);
                }
                catch (Exception e) { Error(e, "PROPERTY_READ_FAILED", id, path + "/@" + name, "EXPORT_FAILED"); }
            }
            return attributes;
        }
        static List<object> RawFiles(string directory)
        {
            Stopwatch bulkHash=Stopwatch.StartNew();
            var files = new List<object>();
            foreach (string file in Directory.GetFiles(directory, "*", SearchOption.AllDirectories))
                files.Add(D("relative_path", file.Substring(JobDir.Length + 1).Replace('\\', '/'),
                    "size_bytes", new FileInfo(file).Length, "sha256", HashFile(file)));
            BulkTime("raw_sha_ms",bulkHash.Elapsed.TotalMilliseconds);
            return files;
        }
        static void TryExport(object obj, Dictionary<string, object> row)
        {
            string id = Text(row["object_id"]), path = Text(row["native_path"]);
            bool protectedObject = false;
            var attrs = row["attributes"] as Dictionary<string, object>;
            if (attrs != null && attrs.ContainsKey("IsKnowHowProtected"))
                protectedObject = String.Equals(Text(attrs["IsKnowHowProtected"]), "True", StringComparison.OrdinalIgnoreCase);
            row["know_how_protected"] = SoftwareOnly && (attrs == null || !attrs.ContainsKey("IsKnowHowProtected")) ? (object)null : protectedObject;
            if (SoftwareOnly) row["protection_observation"] = row["know_how_protected"] == null ? "UNKNOWN_FLAG_NOT_EXPOSED_AS_PUBLIC_PROPERTY" : "NATIVE_PUBLIC_PROPERTY";
            row["body_readability"] = protectedObject ? "PROTECTED_OR_ENCRYPTED_NOT_PROVEN_READABLE" : "NOT_SEMANTICALLY_VALIDATED";
            if (CompactProfile)
            {
                string excludedCategory = CompactExcludedTypeCategory(obj);
                if (excludedCategory != null)
                {
                    row["status"] = "EXCLUDED_BY_PROFILE";
                    row["profile_exclusion"] = excludedCategory;
                    RecordProfileExclusion(excludedCategory);
                    return;
                }
            }
            if (SoftwareOnly && SoftwareTopic == "HMI_TAGS" && NativeIs(obj, "Siemens.Engineering.Hmi.Tag.TagTable"))
            {
                row["native_export_deferred"] = "AGGREGATE_TABLE_EXPORT_DEFERRED_HMI_TAG_BATCH";
                Gap("UNSUPPORTED", "AGGREGATE_TABLE_EXPORT_DEFERRED_HMI_TAG_BATCH", id, path,
                    "Whole-table export can load all tags; this batch walks/export tags individually within navigator bounds");
                return;
            }
            if (DeferPlcTagTables && NativeIs(obj, "Siemens.Engineering.SW.Tags.PlcTagTable"))
            {
                row["native_export_deferred"] = "AGGREGATE_PLC_TABLE_EXPORT_DEFERRED_TAG_BATCH";
                Gap("UNSUPPORTED", "AGGREGATE_PLC_TABLE_EXPORT_DEFERRED_TAG_BATCH", id, path,
                    "Whole PLC table export deferred; individual tags exported within navigator bounds");
                return;
            }
            var candidates = new List<MethodInfo>();
            foreach (MethodInfo m in obj.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance))
            {
                var p = m.GetParameters();
                if (m.Name == "Export" && p.Length >= 1 && (p[0].ParameterType == typeof(FileInfo) || (R("portal_generation")=="13" && p[0].ParameterType == typeof(string)))) candidates.Add(m);
            }
            MethodInfo selected = null;
            foreach (MethodInfo m in candidates)
            {
                var p = m.GetParameters();
                if (p.Length == 2 && p[1].ParameterType.IsEnum && p[1].ParameterType.FullName == "Siemens.Engineering.ExportOptions") { selected = m; break; }
                if (p.Length == 1) selected = m;
            }
            if (selected == null)
            {
                if (protectedObject) { row["status"] = "PROTECTED"; Gap("PROTECTED", "PROTECTED_BODY_NO_EXPORT_OVERLOAD", id, path, "No supported native export overload"); }
                else if (candidates.Count > 0) { row["status"] = "UNSUPPORTED"; Gap("UNSUPPORTED", "EXPORT_OVERLOAD_NOT_IMPLEMENTED", id, path, "Signature is not FileInfo[, ExportOptions]"); }
                else if (IsContentObject(obj)) { row["status"] = "UNSUPPORTED"; Gap("UNSUPPORTED", "NO_NATIVE_EXPORT_API", id, path, "Object inventoried; no native Export exposed"); }
                return;
            }
            string dir = Path.Combine(JobDir, "raw", id);
            Directory.CreateDirectory(dir);
            if (DiagnosticEnabled) { dir = Path.Combine(dir, "attempt_" + DiagnosticOrdinal); Directory.CreateDirectory(dir); }
            string destination = Path.Combine(dir, "native.xml");
            var args = new List<object> { selected.GetParameters()[0].ParameterType==typeof(string)?(object)destination:(object)new FileInfo(destination) };
            if (selected.GetParameters().Length == 2)
            {
                Type options = selected.GetParameters()[1].ParameterType;
                bool boundedHmi = SoftwareOnly && SoftwareTopic.StartsWith("HMI_", StringComparison.Ordinal);
                string option = DiagnosticEnabled && boundedHmi && DiagnosticExportOption != null ? DiagnosticExportOption : boundedHmi && Enum.IsDefined(options, "None") ? "None" :
                    Enum.IsDefined(options, "WithDefaults") ? "WithDefaults" : "None";
                if (!Enum.IsDefined(options, option)) throw new InvalidOperationException("DIAGNOSTIC_EXPORT_OPTION_NOT_EXPOSED");
                args.Add(Enum.Parse(options, option)); row["native_export_options"] = option;
                if (boundedHmi && option == "None") Gap("UNSUPPORTED", "HMI_DEFAULT_VALUES_DEFERRED_NATIVE_NONE_EXPORT", id, path,
                    "Native ExportOptions.None selected to avoid default expansion; omitted defaults remain unknown");
            }
            try
            {
                Begin("EXPORT", path, row);
                BulkInvoke(selected,obj,args.ToArray());
                var exports = RawFiles(dir);
                if (exports.Count == 0) throw new IOException("EXPORT_RETURNED_WITHOUT_FILES");
                bool nonempty = false;
                foreach (Dictionary<string, object> file in exports) if (Convert.ToInt64(file["size_bytes"]) > 0) nonempty = true;
                if (!nonempty) throw new IOException("EXPORT_RETURNED_ONLY_EMPTY_FILES");
                row["raw_exports"] = exports;
                row["status"] = "EXPORTED";
                if (protectedObject) Gap("PROTECTED", "NATIVE_BYTES_DO_NOT_PROVE_READABLE_PROTECTED_BODY", id, path, "Native bytes retained; protection is not bypassed");
            }
            catch (Exception e)
            {
                row["status"] = ClassifyError(e, protectedObject ? "PROTECTED" : "EXPORT_FAILED");
                // Keep partial files unchanged, but never count them as successful exports.
                row["partial_raw_files"] = RawFiles(dir);
                Error(e, "NATIVE_EXPORT_FAILED", id, path, Text(row["status"]));
            }
        }
        static bool IsContentObject(object obj)
        {
            string t = obj.GetType().FullName;
            string shortName = obj.GetType().Name;
            return t.Contains(".Blocks.") || t.Contains(".Types.") || shortName == "PlcTagTable" || shortName == "HmiTagTable"
                || shortName == "Screen" || shortName == "ScreenTemplate" || shortName == "TextList" || shortName == "VBScript"
                || shortName.IndexOf("Alarm", StringComparison.Ordinal) >= 0 || shortName.IndexOf("Recipe", StringComparison.Ordinal) >= 0
                || shortName.IndexOf("TechnologyObject", StringComparison.Ordinal) >= 0;
        }
        static Dictionary<string, object> Row(string path, string parent, string role, string station, string owner, string program, object native)
        {
            string id = "o_" + Hash(DescriptorId + "|" + path);
            return D("object_id", id, "parent_id", parent, "descriptor_id", DescriptorId, "native_path", path,
                "native_type", native == null ? null : native.GetType().FullName, "role", role,
                "station_id", station, "controller_or_hmi_id", owner, "program_instance_id", program,
                "status", "INVENTORIED_ONLY", "attributes", new Dictionary<string, object>(), "raw_exports", new List<object>());
        }
        static void Visit(object obj, string path, string parent, string station, string owner, string program, int depth, string explicitRole)
        {
            if (!SoftwareOnly || owner != null)
            { VisitCore(obj, path, parent, station, owner, program, depth, explicitRole); return; }
            if (obj == null) return;
            if (ObjectCount + HardwareQueue.Count >= MaxObjects || depth > MaxDepth)
            { Gap("UNSUPPORTED", "LAB_ENUMERATION_LIMIT", parent, path, "Hardware discovery queue bound reached; remaining owners unknown"); return; }
            HardwareQueue.Enqueue(new HardwareVisit { Native = obj, Path = path, Parent = parent,
                Station = station, Program = program, Depth = depth, Role = explicitRole });
            if (DrainingHardware) return;
            DrainingHardware = true;
            try
            {
                while (HardwareQueue.Count > 0)
                {
                    HardwareVisit next = HardwareQueue.Dequeue();
                    VisitCore(next.Native, next.Path, next.Parent, next.Station, null, next.Program, next.Depth, next.Role);
                }
            }
            finally { HardwareQueue.Clear(); DrainingHardware = false; }
        }
        static void VisitCore(object obj, string path, string parent, string station, string owner, string program, int depth, string explicitRole)
        {
            if (obj == null) return;
            if (ObjectCount >= MaxObjects || depth > MaxDepth)
            { Gap("UNSUPPORTED", "LAB_ENUMERATION_LIMIT", parent, path, "Configured bound reached; completeness remains unknown"); return; }
            string previous;
            if (Visited.TryGetValue(obj, out previous))
            { Append("associations.jsonl", D("from_id", parent, "to_id", previous, "native_path", path, "basis", "NATIVE_OBJECT_EQUALITY")); return; }
            string role = explicitRole ?? (NativeIs(obj, "Siemens.Engineering.HW.Device") ? "STATION_DEVICE" :
                NativeIs(obj, "Siemens.Engineering.HW.DeviceItem") ? "DEVICE_ITEM" : "OBJECT");
            var row = Row(path, parent, role, station, owner, program, obj);
            string id = Text(row["object_id"]);
            if (role == "STATION_DEVICE") { station = id; row["station_id"] = id; }
            if (role == "PROGRAM_INSTANCE") { program = id; row["program_instance_id"] = id; }
            Visited[obj] = id;
            ObjectCount++;
            row["attributes"] = Attributes(obj, row);
            var attrs = (Dictionary<string, object>)row["attributes"];
            row["name"] = attrs.ContainsKey("Name") ? attrs["Name"] : null;
            row["number"] = attrs.ContainsKey("Number") ? attrs["Number"] : null;
            row["language"] = attrs.ContainsKey("ProgrammingLanguage") ? attrs["ProgrammingLanguage"] : null;
            row["block_type"] = attrs.ContainsKey("BlockType") ? attrs["BlockType"] : (object)obj.GetType().Name;
            TryExport(obj, row);
            if (CompactProfile && Text(row["status"]) == "EXPORTED" && (IsPlcTagTableObject(obj) || IsHmiTagTableObject(obj)))
                row["children_covered_by_parent_export"] = true;
            Append("objects.jsonl", row); // parent record precedes child traversal; survives later timeout.
            if (role == "DEVICE_ITEM") DiscoverSoftware(obj, row, station, depth);
            if (role == "DEVICE_ITEM" && SoftwareOnly)
                Gap("UNSUPPORTED", "NETWORK_SERVICE_DEFERRED_SOFTWARE_BATCH", id, path, "Hardware network topology not loaded in this batch");
            if (role == "DEVICE_ITEM" && !SoftwareOnly) foreach (string serviceName in HardwareServices)
            {
                try
                {
                    Begin("NETWORK_SERVICE", path, row);
                    object service = Service(obj, FindType(serviceName));
                    if (service != null) Visit(service, path + "/Service:NetworkInterface", id, station, owner, program, depth + 1, "NETWORK_INTERFACE");
                }
                catch (Exception e) { Error(e, "NETWORK_SERVICE_FAILED", id, path, "EXPORT_FAILED"); }
            }
            Traverse(obj, row, station, owner, program, depth);
        }
        static void DiscoverSoftware(object item, Dictionary<string, object> itemRow, string station, int depth)
        {
            string path = Text(itemRow["native_path"]), id = Text(itemRow["object_id"]);
            try
            {
                Begin("SOFTWARE_SERVICE", path, itemRow);
                Type scType = FindType("Siemens.Engineering.HW.Features.SoftwareContainer");
                if (scType == null) { Gap("UNSUPPORTED", "SOFTWARE_CONTAINER_SERVICE_TYPE_MISSING", id, path, "PLC/HMI software discovery unavailable in this assembly"); return; }
                object container = Service(item, scType);
                if (container == null) return; // IO/rack items normally have no software container.
                object software = Property(container, "Software");
                if (software == null) { Gap("UNSUPPORTED", "SOFTWARE_CONTAINER_EMPTY", id, path, "Device item exposes container without software"); return; }
                string existingProgram;
                if (Visited.TryGetValue(software, out existingProgram))
                { Append("associations.jsonl", D("from_id", id, "to_id", existingProgram, "basis", "SAME_NATIVE_SOFTWARE_INSTANCE")); return; }
                string type = software.GetType().FullName;
                string role = NativeIs(software, "Siemens.Engineering.SW.PlcSoftware") ? "CONTROLLER" :
                              NativeIs(software, "Siemens.Engineering.Hmi.HmiTarget") || type.IndexOf("HmiUnified", StringComparison.Ordinal) >= 0 ? "HMI" : "UNSUPPORTED_SOFTWARE";
                string ownerPath = path + "/SoftwareContainerOwner";
                var ownerRow = Row(ownerPath, id, role, station, null, null, item);
                string ownerId = Text(ownerRow["object_id"]);
                ownerRow["controller_or_hmi_id"] = ownerId;
                ownerRow["attributes"] = itemRow["attributes"];
                ownerRow["software_native_type"] = type;
                ownerRow["identity_basis"] = "NATIVE_DEVICE_ITEM_SOFTWARE_CONTAINER_NOT_PROGRAM_NAME";
                Append("objects.jsonl", ownerRow); ObjectCount++;
                if (role == "CONTROLLER") PlcCount++;
                if (role == "HMI") HmiCount++;
                if (role == "UNSUPPORTED_SOFTWARE")
                { Gap("UNSUPPORTED", "SOFTWARE_TYPE_NOT_IN_FIRST_ADAPTER", ownerId, ownerPath, type); return; }
                if (role == "HMI") HmiRequestedCoverage(software, ownerId, ownerPath);
                if (SoftwareOnly && SoftwareTopic != "ALL" &&
                    ((SoftwareTopic.StartsWith("HMI_", StringComparison.Ordinal) && role != "HMI") ||
                     (SoftwareTopic.StartsWith("PLC_", StringComparison.Ordinal) && role != "CONTROLLER")))
                { Gap("UNSUPPORTED", "SOFTWARE_OWNER_DEFERRED_BY_TOPIC", ownerId, ownerPath, SoftwareTopic); return; }
                Visit(software, ownerPath + "/ProgramInstance", ownerId, station, ownerId, null, depth + 1, "PROGRAM_INSTANCE");
            }
            catch (Exception e) { Error(e, "SOFTWARE_DISCOVERY_FAILED", id, path, "EXPORT_FAILED"); }
        }
        static void HmiRequestedCoverage(object software, string owner, string path)
        {
            string[][] topics = {
                new [] { "TAGS", "TagFolder", "TagTables" }, new [] { "CONNECTIONS", "Connections", "ConnectionFolder" },
                new [] { "ALARMS", "DiscreteAlarms", "AnalogAlarms", "AlarmFolder" }, new [] { "SCREENS", "ScreenFolder" },
                new [] { "TEXT_LISTS", "TextListFolder", "TextLists" }, new [] { "SCRIPTS", "VBScriptFolder", "ScriptFolder", "Scripts" },
                new [] { "RECIPES", "RecipeFolder", "Recipes" }
            };
            var compositions = CompositionNames(software, owner, path, false);
            foreach (string[] topic in topics)
            {
                bool available = false;
                for (int i = 1; i < topic.Length; i++)
                    if (software.GetType().GetProperty(topic[i]) != null || compositions.Contains(topic[i])) available = true;
                Append("capabilities.jsonl", D("owner_id", owner, "topic", topic[0], "navigator_exposed", available,
                    "basis", "RUNTIME_API_SURFACE_NOT_CONTENT_COMPLETENESS"));
                if (!available) Gap("UNSUPPORTED", "HMI_TOPIC_NOT_EXPOSED:" + topic[0], owner, path, "No navigator in this runtime/device family");
            }
        }
        static HashSet<string> CompositionNames(object obj, string id, string path, bool fastReflection)
        {
            var names = new HashSet<string>(StringComparer.Ordinal);
            if (SoftwareOnly || fastReflection)
            {
                var types = new List<Type> { obj.GetType() };
                types.AddRange(obj.GetType().GetInterfaces());
                foreach (Type type in types) foreach (PropertyInfo property in type.GetProperties())
                    if (Navigation.Contains(property.Name) && property.GetIndexParameters().Length == 0) names.Add(property.Name);
                if (SoftwareOnly)
                    Gap("UNSUPPORTED", "COMPOSITION_DISCOVERY_DEFERRED_SOFTWARE_BATCH", id, path,
                        "Public/interface property metadata only; undiscovered native compositions remain unknown");
                return names;
            }
            if (!HasMethod(obj, "GetCompositionInfos")) return names;
            try
            {
                Begin("NAVIGATOR_DISCOVERY", path, null);
                var infos = Invoke(obj, "GetCompositionInfos") as IEnumerable;
                if (infos != null) foreach (object info in infos)
                { string name = Text(Property(info, "Name")); if (name != null) names.Add(name); }
            }
            catch (Exception e) { Error(e, "NAVIGATOR_DISCOVERY_FAILED", id, path, "EXPORT_FAILED"); }
            return names;
        }
        static List<string> OrderedNavigation(IEnumerable<string> names)
        {
            var ordered = new List<string>(names);
            ordered.Sort(delegate(string left, string right) {
                int a = Array.IndexOf(NavigationPriority, left), b = Array.IndexOf(NavigationPriority, right);
                if (a < 0) a = Int32.MaxValue;
                if (b < 0) b = Int32.MaxValue;
                return a == b ? StringComparer.Ordinal.Compare(left, right) : a.CompareTo(b);
            });
            return ordered;
        }
        static bool SelectedNavigation(string name, string owner)
        {
            if (!SoftwareOnly) return true;
            if (owner == null) return name == "Devices" || name == "DeviceGroups" || name == "UngroupedDevicesGroup"
                || name == "Groups" || name == "DeviceItems" || name == "Items";
            if (SoftwareTopic == "ALL") return true;
            return Array.IndexOf(TopicNavigation[SoftwareTopic], name) >= 0;
        }
        static void Traverse(object obj, Dictionary<string, object> row, string station, string owner, string program, int depth)
        {
            string path = Text(row["native_path"]), id = Text(row["object_id"]);
            bool fastReflection = CompactProfile && owner != null && Text(row["role"]) != "PROGRAM_INSTANCE";
            var names = CompositionNames(obj, id, path, fastReflection);
            foreach (PropertyInfo p in obj.GetType().GetProperties(BindingFlags.Public | BindingFlags.Instance))
                if (Navigation.Contains(p.Name) && p.GetIndexParameters().Length == 0) names.Add(p.Name);
            foreach (string name in OrderedNavigation(names))
            {
                if (CompactProfile)
                {
                    if (CompactExcludedNavigators.Contains(name))
                    {
                        RecordProfileExclusion("navigator:" + name);
                        continue;
                    }
                    if (name == "Tags" && row.ContainsKey("children_covered_by_parent_export") && (bool)row["children_covered_by_parent_export"])
                    {
                        RecordProfileExclusion(IsHmiTagTableObject(obj) ? "hmi_tag_tables_skip_child_tags" : "plc_tag_tables_skip_child_tags");
                        continue;
                    }
                }
                if (SoftwareOnly && owner == null && name == "Items" && names.Contains("DeviceItems"))
                {
                    Gap("UNSUPPORTED", "HARDWARE_ITEMS_DEFERRED_PREFER_DEVICEITEMS", id, path + "/Items",
                        "DeviceItems exposed; additional Items-only hardware content remains unknown in this batch");
                    continue;
                }
                if (!Navigation.Contains(name))
                {
                    Append("capabilities.jsonl", D("object_id", id, "navigator", name, "traversed", false));
                    // Native scope is bounded; non-target project libraries etc. remain explicit.
                    Gap("UNSUPPORTED", "NAVIGATOR_NOT_IN_LAB_ADAPTER", id, path + "/" + name, "Navigator recorded without invoking an arbitrary getter");
                    continue;
                }
                if (!SelectedNavigation(name, owner))
                {
                    Append("capabilities.jsonl", D("object_id", id, "navigator", name, "traversed", false,
                        "reason", "DEFERRED_BY_SOFTWARE_BATCH", "topic", SoftwareTopic));
                    Gap("UNSUPPORTED", "NAVIGATOR_DEFERRED_BY_SOFTWARE_BATCH", id, path + "/" + name,
                        "Unselected navigator getter not invoked; contents remain unknown");
                    continue;
                }
                try
                {
                    Begin("NAVIGATE", path + "/" + name, row);
                    object nav = Property(obj, name);
                    if (nav == null && HasMethod(obj, "GetComposition")) nav = Invoke(obj, "GetComposition", name);
                    if (nav == null)
                    { Append("capabilities.jsonl", D("object_id", id, "navigator", name, "traversed", true, "count", 0)); continue; }
                    var iterable = nav as IEnumerable;
                    if (iterable != null && !(nav is string))
                    {
                        bool tagPage = SoftwareOnly && owner != null && name == "Tags" &&
                            ((SoftwareTopic == "PLC_TAGS" && NativeIs(obj, "Siemens.Engineering.SW.Tags.PlcTagTable")) ||
                             (SoftwareTopic == "HMI_TAGS" && NativeIs(obj, "Siemens.Engineering.Hmi.Tag.TagTable")));
                        int start = tagPage ? TagBatchStartIndex : 0;
                        int n = 0, count = 0;
                        bool exhausted = false;
                        IEnumerator enumerator = iterable.GetEnumerator();
                        try
                        {
                            // Skip this copied snapshot's prefix without reading Current,
                            // attributes or exporting it. Positions are not cross-run identity.
                            while (n < start && ObjectCount < MaxObjects)
                            {
                                Begin("SKIP_TAG_BATCH_PREFIX", path + "/" + name + "[" + n + "]", row);
                                if (!enumerator.MoveNext()) { exhausted = true; break; }
                                n++;
                            }
                            while (!exhausted && count < MaxPerNavigator && ObjectCount + (SoftwareOnly && owner == null ? HardwareQueue.Count : 0) < MaxObjects)
                            {
                                Begin("ENUMERATE", path + "/" + name + "[" + n + "]", row);
                                if (!enumerator.MoveNext()) { exhausted = true; break; }
                                Visit(enumerator.Current, path + "/" + name + "[" + n + "]", id, station, owner, program, depth + 1, null);
                                n++; count++;
                            }
                        }
                        finally { var disposable = enumerator as IDisposable; if (disposable != null) disposable.Dispose(); }
                        if (start > 0)
                            Gap("UNSUPPORTED", "TAG_BATCH_PREFIX_DEFERRED", id, path + "/" + name,
                                "Prefix positions skipped without reading Current or exporting; order does not prove identity across separate runs");
                        if (count == MaxPerNavigator || ObjectCount + (SoftwareOnly && owner == null ? HardwareQueue.Count : 0) >= MaxObjects)
                            Gap("UNSUPPORTED", "LAB_NAVIGATOR_ENUMERATION_LIMIT", id, path + "/" + name,
                                "No extra MoveNext used to probe beyond the configured bound; remaining contents unknown");
                        Append("capabilities.jsonl", D("object_id", id, "navigator", name, "traversed", true, "count", count,
                            "start_index", start, "prefix_skipped_count", n - count, "next_enumeration_index", n,
                            "enumeration_exhausted", exhausted, "position_is_cross_run_identity", false));
                    }
                    else Visit(nav, path + "/" + name, id, station, owner, program, depth + 1, null);
                }
                catch (Exception e) { Error(e, "NAVIGATION_FAILED", id, path + "/" + name, "EXPORT_FAILED"); }
            }
        }
        // Campaign mode holds strings/rows, never a project-wide set of native proxies.
        // Collection offsets are observation cursors only. Export selection uses exact
        // named routes and verifies Name + runtime type after every resolution.
        static readonly HashSet<string> CampaignEmitted = new HashSet<string>(StringComparer.Ordinal);
        static readonly HashSet<string> CampaignScheduled = new HashSet<string>(StringComparer.Ordinal);
        static readonly HashSet<string> CampaignKnownTasks = new HashSet<string>(StringComparer.Ordinal);
        static readonly LinkedList<Dictionary<string, object>> CampaignQueue = new LinkedList<Dictionary<string, object>>();
        static Dictionary<string, object> Campaign;
        static int CampaignPageSize, CampaignExports, CampaignExportLimit, CampaignTaskLimit;
        static bool CampaignInventoryOnly;
        // Bounded per-session cache: one verified named parent and one composition,
        // never a table of all observed native objects.
        static object CampaignExportParent, CampaignExportComposition;
        static string CampaignExportParentPath, CampaignExportNavigator;
        static Dictionary<string, object> CampaignExportParentRow;
        static string CampaignExportStation, CampaignExportOwner, CampaignExportProgram;
        static List<Dictionary<string, object>> CampaignRoute(object value)
        {
            var result = new List<Dictionary<string, object>>();
            if (value != null) foreach (object v in (IEnumerable)value) result.Add((Dictionary<string, object>)v);
            return result;
        }
        static string CampaignPath(List<Dictionary<string, object>> route)
        {
            string path = "/Project";
            foreach (var step in route)
            {
                path += "/" + Uri.EscapeDataString(Text(step["nav"]));
                if (step.ContainsKey("name")) path += "{name=" + Uri.EscapeDataString(Text(step["name"])) +
                    ";type=" + Uri.EscapeDataString(Text(step["native_type"])) + "}";
            }
            return path;
        }
        static string CampaignTaskKey(Dictionary<string, object> task)
        {
            return Hash(Text(task["action"]) + "|" + CampaignPath(CampaignRoute(task["route"])) + "|" +
                (task.ContainsKey("navigator") ? Text(task["navigator"]) : "") + "|" +
                (task.ContainsKey("offset") ? Text(task["offset"]) : "0"));
        }
        static void CampaignSchedule(Dictionary<string, object> task)
        {
            string key = CampaignTaskKey(task); task["task_key"] = key;
            if (CampaignKnownTasks.Contains(key) || !CampaignScheduled.Add(key)) return;
            Append("campaign_tasks.jsonl", task);
            // The supervisor supplies an explicit bounded priority order. Newly
            // discovered descendants must not displace the requested owner work.
            CampaignQueue.AddLast(task);
        }
        static string CampaignName(object obj, string path)
        {
            Begin("CAMPAIGN_NAME_IDENTITY", path, null);
            if (NativeIs(obj, "Siemens.Engineering.Hmi.Screen.ScreenSlidein"))
            {
                object key = Property(obj, "SlideinType");
                if (key == null || !key.GetType().IsEnum || key.GetType().FullName != "Siemens.Engineering.Hmi.Screen.SlideinType" ||
                    !Enum.IsDefined(key.GetType(), key)) throw new InvalidOperationException("NATIVE_SLIDEIN_ENUM_IDENTITY_UNAVAILABLE");
                // This label encodes a public enum key, never a native Name or an ordinal.
                return "@SlideinType:" + Text(key);
            }
            object name = Property(obj, "Name");
            if (!(name is string)) throw new InvalidOperationException("NATIVE_NAME_IDENTITY_UNAVAILABLE:" + obj.GetType().FullName);
            return (string)name;
        }
        static Dictionary<string, object> CampaignRow(object obj, string path, string parent,
            ref string station, ref string owner, ref string program, string name)
        {
            string role = NativeIs(obj, "Siemens.Engineering.HW.Device") ? "STATION_DEVICE" :
                NativeIs(obj, "Siemens.Engineering.HW.DeviceItem") ? "DEVICE_ITEM" : "OBJECT";
            bool plc = NativeIs(obj, "Siemens.Engineering.SW.PlcSoftware") ||
                (R("portal_generation")=="13" && NativeIs(obj,"Siemens.Engineering.HW.ControllerTarget"));
            bool hmi = NativeIs(obj, "Siemens.Engineering.Hmi.HmiTarget");
            bool legacyTarget=R("portal_generation")=="13" && (plc || hmi);
            if(legacyTarget){role=plc?"CONTROLLER":"HMI";program=null;}
            else if (plc || hmi)
            {
                name = CampaignName(obj, path);
                var ownerRow = Row(path + "/Owner", parent, plc ? "CONTROLLER" : "HMI", station, null, null, obj);
                owner = Text(ownerRow["object_id"]); ownerRow["controller_or_hmi_id"] = owner;
                ownerRow["name"] = name; ownerRow["identity_basis"] = "SOURCE_BOUND_NAMED_NATIVE_CONTAINER_ROUTE";
                if (CampaignEmitted.Add(owner)) { Append("objects.jsonl", ownerRow); ObjectCount++; if (plc) PlcCount++; else HmiCount++; }
                parent = owner; role = "PROGRAM_INSTANCE";
            }
            if (path == "/Project") role = "PROJECT";
            var row = Row(path, parent, role, station, owner, program, obj);
            string id = Text(row["object_id"]);
            if (role == "STATION_DEVICE") { station = id; row["station_id"] = station; }
            if (role == "PROGRAM_INSTANCE") { program = id; row["program_instance_id"] = program; }
            if(legacyTarget){owner=id;row["controller_or_hmi_id"]=id;row["program_instance_id"]=null;
                row["software_instance_basis"]="V13_NO_DISTINCT_SOFTWARECONTAINER_OBSERVED";if(plc)PlcCount++;else HmiCount++;}
            row["name"] = name; row["identity_basis"] = "EXACT_NAME_TYPE_NAMED_PARENT_ROUTE_AND_SOURCE_SHA256";
            if (NativeIs(obj, "Siemens.Engineering.Hmi.Screen.ScreenSlidein"))
            {
                string label = CampaignName(obj, path);
                row["name"] = null; row["native_name_available"] = false; row["selector_label"] = label;
                row["native_key"] = D("attribute", "SlideinType", "type", "Siemens.Engineering.Hmi.Screen.SlideinType", "value", label.Substring(13));
                row["identity_basis"] = "EXACT_PUBLIC_ENUM_KEY_TYPE_PARENT_ROUTE_AND_SOURCE_SHA256";
            }
            row["campaign_identity_key"] = id; row["source_sha256"] = R("descriptor_sha256");
            return row;
        }
        static void CampaignEmit(Dictionary<string, object> row)
        {
            if (CampaignEmitted.Add(Text(row["object_id"]))) { Append("objects.jsonl", row); ObjectCount++; }
        }
        static bool CampaignNavigationAllowed(string name) {
            return R("portal_generation")=="13" ? LegacyNavigators.Contains(name) : Navigation.Contains(name);
        }
        static bool CampaignHasNavigableV13Property(object obj) {
            if(R("portal_generation")!="13")return false;
            foreach(PropertyInfo p in obj.GetType().GetProperties(BindingFlags.Public|BindingFlags.Instance))
                if(p.CanRead && p.GetIndexParameters().Length==0 && CampaignNavigationAllowed(p.Name))return true;
            return false;
        }
        static bool CampaignIsLeaf(object obj)
        {
            if(Object.ReferenceEquals(obj,Project) || CampaignHasNavigableV13Property(obj))return false;
            string shortName = obj.GetType().Name;
            if (shortName.IndexOf("Group", StringComparison.Ordinal) >= 0 || shortName.IndexOf("Folder", StringComparison.Ordinal) >= 0 ||
                NativeIs(obj, "Siemens.Engineering.SW.Tags.PlcTagTable") || NativeIs(obj, "Siemens.Engineering.Hmi.Tag.TagTable")) return false;
            return IsContentObject(obj) || NativeIs(obj, "Siemens.Engineering.SW.Tags.PlcTag") ||
                NativeIs(obj, "Siemens.Engineering.Hmi.Tag.Tag") || obj.GetType().FullName.Contains(".Hmi.Communication.Connection") ||
                (HasMethod(obj, "Export") && !NativeIs(obj, "Siemens.Engineering.HW.Device") && !NativeIs(obj, "Siemens.Engineering.HW.DeviceItem"));
        }
        static object CampaignFind(object composition, Dictionary<string, object> selector, string path)
        {
            if (composition == null) throw new InvalidOperationException("NAMED_COMPOSITION_UNAVAILABLE:" + path);
            string name = Text(selector["name"]), type = Text(selector["native_type"]);
            object found = null;
            Begin("CAMPAIGN_FIND_EXACT_NAME", path, null);
            bool namedFind = false;
            var findMethods = new List<MethodInfo>(composition.GetType().GetMethods());
            foreach (Type iface in composition.GetType().GetInterfaces()) findMethods.AddRange(iface.GetMethods());
            foreach (MethodInfo method in findMethods)
                if (method.Name == "Find" && method.GetParameters().Length == 1 && method.GetParameters()[0].ParameterType == typeof(string)) namedFind = true;
            Type enumKey = null;
            if (type == "Siemens.Engineering.Hmi.Screen.ScreenSlidein" && name.StartsWith("@SlideinType:", StringComparison.Ordinal))
                foreach (MethodInfo method in findMethods)
                    if (method.Name == "Find" && method.GetParameters().Length == 1 &&
                        method.GetParameters()[0].ParameterType.FullName == "Siemens.Engineering.Hmi.Screen.SlideinType")
                        enumKey = method.GetParameters()[0].ParameterType;
            if (enumKey != null) found = Invoke(composition, "Find", Enum.Parse(enumKey, name.Substring(13), false));
            else if (namedFind) found = Invoke(composition, "Find", name);
            else
            {
                // Bounded fallback: never assume an index identifies a native object.
                var iterable = composition as IEnumerable;
                if (iterable == null) throw new InvalidOperationException("NAMED_COMPOSITION_NOT_ENUMERABLE");
                IEnumerator it = iterable.GetEnumerator(); int n = 0;
                try
                {
                    while (n++ < 10000 && it.MoveNext())
                    {
                        object candidate = it.Current;
                        if (candidate.GetType().FullName == type && CampaignName(candidate, path) == name)
                        { if (found != null) throw new InvalidOperationException("AMBIGUOUS_NATIVE_NAME_ROUTE"); found = candidate; }
                    }
                    if (n > 10000) throw new InvalidOperationException("IDENTITY_LOOKUP_ENUMERATION_BOUND");
                }
                finally { var disposable = it as IDisposable; if (disposable != null) disposable.Dispose(); }
            }
            if (found == null || found.GetType().FullName != type || CampaignName(found, path) != name)
                throw new InvalidOperationException("NATIVE_IDENTITY_REVALIDATION_FAILED:" + path);
            return found;
        }
        static object CampaignResolve(List<Dictionary<string, object>> route,
            out Dictionary<string, object> row, out string station, out string owner, out string program)
        {
            object obj = Project; string parent = null, path = "/Project";
            station = owner = program = null;
            row = CampaignRow(obj, path, parent, ref station, ref owner, ref program, R("descriptor_id"));
            CampaignEmit(row);
            var prefix = new List<Dictionary<string, object>>();
            foreach (var step in route)
            {
                parent = Text(row["object_id"]); prefix.Add(step); path = CampaignPath(prefix);
                string nav = Text(step["nav"]); Begin("CAMPAIGN_RESOLVE_ROUTE", path, row);
                if (nav == "Service:SoftwareContainer") obj = Service(obj, FindType("Siemens.Engineering.HW.Features.SoftwareContainer"));
                else if (nav == "Service:NetworkInterface") obj = Service(obj, FindType("Siemens.Engineering.HW.Features.NetworkInterface"));
                else
                {
                    object composition = Property(obj, nav);
                    if (composition == null && HasMethod(obj, "GetComposition")) composition = Invoke(obj, "GetComposition", nav);
                    obj = step.ContainsKey("name") ? CampaignFind(composition, step, path) : composition;
                }
                if (obj == null) throw new InvalidOperationException("NATIVE_ROUTE_MISSING:" + path);
                string name = step.ContainsKey("name") ? Text(step["name"]) : null;
                row = CampaignRow(obj, path, parent, ref station, ref owner, ref program, name);
                // Final export row is emitted after its result; all ancestors first.
                if (prefix.Count != route.Count) CampaignEmit(row);
            }
            return obj;
        }
        static List<Dictionary<string, object>> CampaignChildRoute(List<Dictionary<string, object>> route, Dictionary<string, object> step)
        { var copy = new List<Dictionary<string, object>>(route); copy.Add(step); return copy; }
        static object CampaignResolveExport(List<Dictionary<string, object>> route, out Dictionary<string, object> row)
        {
            if (route.Count == 0 || !route[route.Count - 1].ContainsKey("name"))
            { string s, o, p; return CampaignResolve(route, out row, out s, out o, out p); }
            var parentRoute = new List<Dictionary<string, object>>(route); var selector = parentRoute[parentRoute.Count - 1];
            parentRoute.RemoveAt(parentRoute.Count - 1); string parentPath = CampaignPath(parentRoute);
            if (CampaignExportParent == null || CampaignExportParentPath != parentPath)
            {
                CampaignExportParent = CampaignExportComposition = null;
                CampaignExportParent = CampaignResolve(parentRoute, out CampaignExportParentRow,
                    out CampaignExportStation, out CampaignExportOwner, out CampaignExportProgram);
                CampaignEmit(CampaignExportParentRow); CampaignExportParentPath = parentPath; CampaignExportNavigator = null;
            }
            string nav = Text(selector["nav"]);
            if (CampaignExportComposition == null || CampaignExportNavigator != nav)
            {
                Begin("CAMPAIGN_EXPORT_COMPOSITION", parentPath + "/" + nav, CampaignExportParentRow);
                CampaignExportComposition = Property(CampaignExportParent, nav);
                if (CampaignExportComposition == null && HasMethod(CampaignExportParent, "GetComposition"))
                    CampaignExportComposition = Invoke(CampaignExportParent, "GetComposition", nav);
                CampaignExportNavigator = nav;
            }
            object child = CampaignFind(CampaignExportComposition, selector, CampaignPath(route));
            string station = CampaignExportStation, owner = CampaignExportOwner, program = CampaignExportProgram;
            row = CampaignRow(child, CampaignPath(route), Text(CampaignExportParentRow["object_id"]),
                ref station, ref owner, ref program, Text(selector["name"]));
            return child;
        }
        static void CampaignInlineCompletion(Dictionary<string, object> task)
        {
            string key = CampaignTaskKey(task); task["task_key"] = key;
            if (CampaignKnownTasks.Contains(key)) return;
            if (CampaignScheduled.Add(key)) Append("campaign_tasks.jsonl", task);
            Append("campaign_completed_tasks.jsonl", D("task_key", key, "task", task, "status", "PROCESSED",
                "inline_native_observation", true, "utc", Now()));
            CampaignKnownTasks.Add(key);
        }
        static void CampaignScanCollection(object obj, Dictionary<string, object> row,
            List<Dictionary<string, object>> route, string navName, int offset, string station, string owner, string program)
        {
            string path = CampaignPath(route), id = Text(row["object_id"]);
            var record = D("parent_identity_key", id, "native_path", path, "navigator", navName,
                "offset", offset, "position_is_identity", false, "source_sha256", R("descriptor_sha256"),
                "count", 0, "enumeration_exhausted", false, "native_count", null, "status", "RUNNING");
            Begin("CAMPAIGN_COLLECTION", path + "/" + navName, row);
            try
            {
                object nav = Property(obj, navName);
                if (nav == null && HasMethod(obj, "GetComposition")) nav = Invoke(obj, "GetComposition", navName);
                if (nav == null) { record["status"] = "EMPTY"; record["enumeration_exhausted"] = true; record["native_count"] = 0; Append("campaign_collections.jsonl", record); return; }
                IEnumerable iterable = nav as IEnumerable;
                if (iterable == null || nav is string)
                {
                    var childRoute = CampaignChildRoute(route, D("nav", navName));
                    var childRow = CampaignRow(nav, CampaignPath(childRoute), id, ref station, ref owner, ref program, null);
                    childRow["campaign_route"] = childRoute;
                    childRow["native_export_available"] = HasMethod(nav, "Export");
                    childRow["native_leaf"] = CampaignIsLeaf(nav);
                    childRow["parent_collection"] = D("parent_identity_key", id, "navigator", navName);
                    Append("campaign_inventory.jsonl", childRow);
                    if (!CampaignIsLeaf(nav)) CampaignSchedule(D("action", "SCAN", "route", childRoute));
                    record["status"] = "SINGLETON"; record["enumeration_exhausted"] = true; record["native_count"] = 1;
                    Append("campaign_collections.jsonl", record); return;
                }
                object countValue = Property(nav, "Count");
                int? nativeCount = countValue is int ? (int?)countValue : null;
                record["native_count"] = nativeCount;
                // Keep Count evidence even if a native getter later stalls or the
                // guardian stops this page. A RUNNING record never proves EOF.
                Append("campaign_collections.jsonl", record);
                IEnumerator it = iterable.GetEnumerator(); int n = 0, count = 0; bool exhausted = false;
                var names = new HashSet<string>(StringComparer.Ordinal);
                try
                {
                    while (n < offset) { if (!it.MoveNext()) { exhausted = true; break; } n++; }
                    while (!exhausted && count < CampaignPageSize && ObjectCount < MaxObjects)
                    {
                        Begin("CAMPAIGN_ENUMERATE_IDENTITY", path + "/" + navName + "[observation=" + n + "]", row);
                        if (!it.MoveNext()) { exhausted = true; break; }
                        object child = it.Current;
                        string name = CampaignName(child, path + "/" + navName), type = child.GetType().FullName;
                        var childRoute = CampaignChildRoute(route, D("nav", navName, "name", name, "native_type", type));
                        string childStation=station,childOwner=owner,childProgram=program;
                        var childRow = CampaignRow(child, CampaignPath(childRoute), id, ref childStation, ref childOwner, ref childProgram, name);
                        childRow["campaign_route"] = childRoute;
                        childRow["native_export_available"] = HasMethod(child, "Export");
                        childRow["native_leaf"] = CampaignIsLeaf(child);
                        childRow["observed_collection_index"] = n;
                        childRow["parent_collection"] = D("parent_identity_key", id, "navigator", navName);
                        bool unique = names.Add(name + "|" + type);
                        childRow["identity_ambiguous_in_page"] = !unique;
                        Append("campaign_inventory.jsonl", childRow);
                        if (!unique) Gap("INVENTORIED_ONLY", "CAMPAIGN_IDENTITY_COLLISION", Text(childRow["object_id"]), CampaignPath(childRoute), "Exact names/types collide in this native parent collection; do not resume export by this key");
                        else if (NativeIs(child, "Siemens.Engineering.HW.DeviceItem"))
                        {
                            // The currently observed child is the only native proxy
                            // retained here. Avoid resolving this same ancestry in a
                            // later session just to discover an empty hardware leaf.
                            var inlineTask = D("action", "SCAN", "route", childRoute);
                            if (!CampaignKnownTasks.Contains(CampaignTaskKey(inlineTask)))
                            { CampaignScan(child, childRow, childRoute, childStation, childOwner, childProgram); CampaignInlineCompletion(inlineTask); }
                        }
                        else if (!CampaignIsLeaf(child)) CampaignSchedule(D("action", "SCAN", "route", childRoute));
                        count++; n++;
                        child = null;
                    }
                    if (nativeCount.HasValue && n == nativeCount.Value)
                    { Begin("CAMPAIGN_CONFIRM_COLLECTION_END", path + "/" + navName, row); exhausted = !it.MoveNext(); }
                }
                finally { var disposable = it as IDisposable; if (disposable != null) disposable.Dispose(); }
                record["count"] = count; record["next_offset"] = n; record["enumeration_exhausted"] = exhausted;
                record["status"] = exhausted ? "EXHAUSTED_PAGE" : "PARTIAL_PAGE";
                Append("campaign_collections.jsonl", record);
                if (!exhausted) CampaignSchedule(D("action", "COLLECTION", "route", route, "navigator", navName, "offset", n));
            }
            catch (Exception e)
            {
                record["status"] = "FAILED"; record["reason"] = Unwrap(e).Message;
                Append("campaign_collections.jsonl", record); throw;
            }
        }
        static void CampaignScan(object obj, Dictionary<string, object> row, List<Dictionary<string, object>> route,
            string station, string owner, string program)
        {
            string path = CampaignPath(route), id = Text(row["object_id"]);
            bool content = CampaignIsLeaf(obj);
            row["campaign_route"] = route; row["native_export_available"] = HasMethod(obj, "Export");
            row["native_leaf"] = content;
            Append("campaign_inventory.jsonl", row); CampaignEmit(row);
            if (content)
            {
                Append("campaign_capabilities.jsonl", D("object_identity_key", id, "content_object", true,
                    "export_method_present", HasMethod(obj, "Export"), "native_type", obj.GetType().FullName));
                // Screen/tag XML carries nested events/items; native child enumeration remains
                // a separate task, not silently claimed complete by a successful parent export.
                return;
            }
            if (NativeIs(obj, "Siemens.Engineering.HW.DeviceItem"))
            {
                Begin("CAMPAIGN_SOFTWARE_SERVICE", path, row);
                object service = Service(obj, FindType("Siemens.Engineering.HW.Features.SoftwareContainer"));
                if (service != null)
                {
                    var serviceRoute = CampaignChildRoute(route, D("nav", "Service:SoftwareContainer"));
                    CampaignSchedule(D("action", "SCAN", "route", CampaignChildRoute(serviceRoute, D("nav", "Software"))));
                }
                Append("campaign_capabilities.jsonl", D("object_identity_key", id, "software_container_present", service != null));
                service = null;
            }
            var names = new HashSet<string>(StringComparer.Ordinal);
            foreach (Type type in new [] { obj.GetType() }) foreach (PropertyInfo p in type.GetProperties())
            {
                if(R("portal_generation")=="13" && Navigation.Contains(p.Name) && !LegacyNavigators.Contains(p.Name))
                    Gap("UNSUPPORTED","V13_NATIVE_PROPERTY_OUTSIDE_SOFTWARE_ADAPTER",id,path+"/"+p.Name,"Public property observed; no getter/enumeration or identity assigned. Hardware/detail family remains unknown.");
                if (CampaignNavigationAllowed(p.Name) && p.GetIndexParameters().Length == 0) names.Add(p.Name);
            }
            foreach (Type type in obj.GetType().GetInterfaces()) foreach (PropertyInfo p in type.GetProperties())
                if (CampaignNavigationAllowed(p.Name) && p.GetIndexParameters().Length == 0) names.Add(p.Name);
            if (HasMethod(obj, "GetCompositionInfos"))
            {
                Begin("CAMPAIGN_COMPOSITION_METADATA", path, row);
                IEnumerable infos = Invoke(obj, "GetCompositionInfos") as IEnumerable;
                if (infos != null) foreach (object info in infos)
                {
                    string name = Text(Property(info, "Name"));
                    if (name == null) continue;
                    Append("campaign_capabilities.jsonl", D("object_identity_key", id, "native_composition", name,
                        "adapter_supported", CampaignNavigationAllowed(name)));
                    if (CampaignNavigationAllowed(name)) names.Add(name);
                    else Gap("UNSUPPORTED", "CAMPAIGN_COMPOSITION_NO_DOCUMENTED_ADAPTER", id, path + "/" + name, "Native metadata observed; unselected getter not invoked");
                }
            }
            foreach (string navName in OrderedNavigation(names))
            {
                bool hardware = owner == null;
                if (hardware && navName == "DeviceItems")
                {
                    Begin("CAMPAIGN_CHECK_EMPTY_HARDWARE_CHILDREN", path + "/DeviceItems", row);
                    object children = Property(obj, "DeviceItems");
                    IEnumerable iterable = children as IEnumerable;
                    object count = children == null ? null : Property(children, "Count");
                    if (iterable != null && count is int && (int)count == 0)
                    {
                        IEnumerator it = iterable.GetEnumerator(); bool empty;
                        try { empty = !it.MoveNext(); }
                        finally { var disposable = it as IDisposable; if (disposable != null) disposable.Dispose(); }
                        if (empty)
                        {
                            Append("campaign_collections.jsonl", D("parent_identity_key", id, "native_path", path,
                                "navigator", navName, "offset", 0, "native_count", 0, "count", 0,
                                "enumeration_exhausted", true, "status", "EXHAUSTED_EMPTY",
                                "source_sha256", R("descriptor_sha256"), "position_is_identity", false));
                            CampaignInlineCompletion(D("action", "COLLECTION", "route", route, "navigator", navName, "offset", 0));
                            continue;
                        }
                    }
                }
                if (hardware && !(R("portal_generation")=="13" && (navName=="DeviceFolders" || navName=="Extensions")) && navName != "Devices" && navName != "DeviceGroups" && navName != "UngroupedDevicesGroup" &&
                    navName != "Groups" && navName != "DeviceItems")
                {
                    Append("campaign_capabilities.jsonl", D("object_identity_key", id, "navigator", navName,
                        "status", "DEFERRED_HARDWARE_PHASE", "full_enumeration", false));
                    continue;
                }
                CampaignSchedule(D("action", "COLLECTION", "route", route, "navigator", navName, "offset", 0));
            }
        }
        static void CampaignRun()
        {
            if(BulkRequested()){BulkRun();return;}
            Campaign = (Dictionary<string, object>)Request["campaign"];
            if (Text(Campaign["descriptor_id"]) != DescriptorId || Text(Campaign["source_sha256"]) != R("descriptor_sha256"))
                throw new InvalidOperationException("CAMPAIGN_SOURCE_MISMATCH");
            CampaignPageSize = Convert.ToInt32(Campaign["page_size"]);
            CampaignExportLimit = Convert.ToInt32(Campaign["export_limit"]);
            CampaignTaskLimit = Campaign.ContainsKey("task_limit") ? Convert.ToInt32(Campaign["task_limit"]) : 12;
            CampaignInventoryOnly = Text(Campaign["mode"]) == "INVENTORY";
            if (CampaignPageSize < 1 || CampaignPageSize > 128 || CampaignExportLimit < 1 || CampaignExportLimit > 32 ||
                CampaignTaskLimit < 1 || CampaignTaskLimit > 32)
                throw new InvalidOperationException("CAMPAIGN_BOUNDS_INVALID");
            if (Campaign.ContainsKey("known_task_keys")) foreach (object key in (IEnumerable)Campaign["known_task_keys"]) CampaignKnownTasks.Add(Text(key));
            foreach (object task in (IEnumerable)Campaign["tasks"]) CampaignSchedule((Dictionary<string, object>)task);
            int processedTasks = 0;
            while (CampaignQueue.Count > 0 && ObjectCount < MaxObjects && CampaignExports < CampaignExportLimit && processedTasks < CampaignTaskLimit)
            {
                var task = CampaignQueue.First.Value; CampaignQueue.RemoveFirst(); string key = Text(task["task_key"]);
                if (CampaignKnownTasks.Contains(key)) continue;
                processedTasks++;
                Atomic("campaign_active_task.json", D("task", task, "started_utc", Now()));
                try
                {
                    var route = CampaignRoute(task["route"]); Dictionary<string, object> row; string station, owner, program;
                    string action = Text(task["action"]);
                    object obj;
                    if (action == "EXPORT") { obj = CampaignResolveExport(route, out row); station = owner = program = null; }
                    else obj = CampaignResolve(route, out row, out station, out owner, out program);
                    if (action == "EXPORT")
                    {
                        CampaignExports++; SoftwareTopic = obj.GetType().FullName.Contains(".Hmi.") ? "HMI_SCREENS" : "PLC_BLOCKS";
                        TryExport(obj, row); CampaignEmit(row);
                        Append("campaign_exports.jsonl", D("identity_key", Text(row["object_id"]), "route", route,
                            "status", row["status"], "raw_exports", row["raw_exports"], "native_type", row["native_type"]));
                    }
                    else if (action == "COLLECTION")
                    { CampaignEmit(row); CampaignScanCollection(obj, row, route, Text(task["navigator"]), Convert.ToInt32(task["offset"]), station, owner, program); }
                    else if (action == "SCAN") CampaignScan(obj, row, route, station, owner, program);
                    else throw new InvalidOperationException("CAMPAIGN_TASK_ACTION_INVALID");
                    Append("campaign_completed_tasks.jsonl", D("task_key", key, "task", task, "status", "PROCESSED", "utc", Now()));
                    obj = null;
                }
                catch (Exception e)
                {
                    Error(e, "CAMPAIGN_TASK_FAILED", key, CampaignPath(CampaignRoute(task["route"])), "EXPORT_FAILED");
                    Append("campaign_completed_tasks.jsonl", D("task_key", key, "task", task, "status", "FAILED_WITH_EVIDENCE", "reason", Unwrap(e).Message, "utc", Now()));
                }
                GC.Collect(); GC.WaitForPendingFinalizers();
            }
            CampaignExportParent = CampaignExportComposition = null;
            Atomic("campaign_batch_result.json", D("pending_in_process", CampaignQueue.Count, "native_rows", ObjectCount,
                "export_attempts", CampaignExports, "retained_native_proxy_table_used", false,
                "maximum_cached_native_parents", 1, "maximum_cached_native_compositions", 1,
                "position_is_identity", false, "finished_utc", Now()));
        }
        static void RegisterPortal()
        {
            Begin("PORTAL_REGISTRATION", "/", null);
            object current = Invoke(Portal, "GetCurrentProcess");
            int pid = PortalProcessId(current);
            using (Process p = Process.GetProcessById(pid))
            {
                // Do not attach to a user's running session: only the instance just constructed by this worker.
                if (p.StartTime.ToUniversalTime() < Process.GetCurrentProcess().StartTime.ToUniversalTime().AddSeconds(-1))
                    throw new InvalidOperationException("PORTAL_PREDATES_OWN_WORKER");
                IntPtr job = OpenJobObject(0x1 | 0x4, false, R("job_name"));
                if (job == IntPtr.Zero) throw new InvalidOperationException("GUARDIAN_JOB_NOT_ACCESSIBLE:" + Marshal.GetLastWin32Error());
                try
                {
                    bool inJob;
                    if (!IsProcessInJob(p.Handle, job, out inJob)) throw new InvalidOperationException("PORTAL_JOB_QUERY_FAILED");
                    if (!inJob && !AssignProcessToJobObject(job, p.Handle))
                    {
                        // Exact API-owned instance handle, before project open. No global process-name termination.
                        p.Kill();
                        throw new InvalidOperationException("PORTAL_JOB_ASSIGNMENT_FAILED:" + Marshal.GetLastWin32Error());
                    }
                    BulkOnPortal(p);
                    Atomic("portal_ownership.json", D("portal_pid", pid, "portal_start_utc", p.StartTime.ToUniversalTime().ToString("o"),
                        "portal_path", Text(Property(current, "Path")), "assigned_to_guardian_job", true,
                        "basis", "NEW_TIA_PORTAL_INSTANCE_GET_CURRENT_PROCESS", "registered_before_open", true));
                }
                finally { CloseHandle(job); }
            }
        }
        static int PortalProcessId(object current)
        {
            // Installed Siemens API documentation exposes Id, not ID. Never turn a missing member into PID 0.
            if (current == null) throw new InvalidOperationException("PORTAL_PROCESS_INFO_MISSING");
            object value = Property(current, "Id");
            if (value == null && R("portal_generation") == "13")
            {
                // V13 public TiaPortalProcess exposes Process rather than Id.
                Process nativeProcess = Property(current, "Process") as Process;
                if (nativeProcess != null) value = nativeProcess.Id;
            }
            if (value == null) throw new MissingMemberException(current.GetType().FullName, "Id");
            int pid = Convert.ToInt32(value);
            if (pid <= 0 || pid == Process.GetCurrentProcess().Id)
                throw new InvalidOperationException("INVALID_API_OWNED_PORTAL_PROCESS_ID");
            return pid;
        }
        static Assembly LoadPinned(string path, string hash, string expectedVersion, bool main)
        {
            if (String.IsNullOrEmpty(path)) return null;
            NoReparse(path);
            if (!String.Equals(Path.GetDirectoryName(Path.GetFullPath(path)), ApiDir, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("ASSEMBLY_OUTSIDE_SELECTED_API_DIRECTORY");
            if (!String.IsNullOrEmpty(hash) && HashFile(path) != hash) throw new InvalidOperationException("ASSEMBLY_HASH_CHANGED");
            AssemblyName name = AssemblyName.GetAssemblyName(path);
            string token = BitConverter.ToString(name.GetPublicKeyToken()).Replace("-", "").ToLowerInvariant();
            bool legacyHmi = !main && R("portal_generation") == "13" && name.Name == "Siemens.Engineering.Hmi" &&
                name.Version.ToString() == "1.2.0.0" && token == "37b6e3a80df0900f";
            if (token != "d29ec89bac048f84" && !legacyHmi) throw new InvalidOperationException("UNEXPECTED_SIEMENS_ASSEMBLY_TOKEN");
            if (!String.IsNullOrEmpty(expectedVersion) && name.Version.ToString() != expectedVersion)
                throw new InvalidOperationException("ASSEMBLY_VERSION_MISMATCH");
            return Assembly.LoadFrom(path);
        }
        static Assembly Resolve(object sender, ResolveEventArgs args)
        {
            var requested = new AssemblyName(args.Name);
            if (!requested.Name.StartsWith("Siemens.Engineering", StringComparison.Ordinal)) return null;
            string file = Path.Combine(ApiDir, requested.Name + ".dll");
            if (!File.Exists(file)) return null;
            AssemblyName actual = AssemblyName.GetAssemblyName(file);
            if (requested.Version != null && requested.Version != actual.Version) throw new InvalidOperationException("CROSS_VERSION_DEPENDENCY_BLOCKED");
            return LoadPinned(file, null, actual.Version.ToString(), false);
        }
        static bool LegacyNoModeMetadata(string generation, string version, bool hasPrimary, bool hasMode)
        {
            // Exact installed V15 API metadata: Open(FileInfo), no mode enum or IsPrimary.
            // No Primary assertion is made. Full verified copy remains the isolation boundary.
            return generation == "15" && version == "15.0.0.0" && !hasPrimary && !hasMode;
        }
        static string CopyOpenMode()
        {
            string requested = R("copy_open_mode") ?? "SECONDARY";
            if (requested != "SECONDARY" && requested != "PRIMARY")
                throw new InvalidOperationException("INVALID_COPY_PROJECT_OPEN_MODE");
            return requested;
        }
        static object OpenExact(object composition, bool archive, string copy)
        {
            if (R("portal_generation") == "13")
            {
                if (archive) throw new NotSupportedException("V13_RETRIEVE_NOT_IMPLEMENTED");
                return Invoke(composition, "Open", copy);
            }
            string method = archive ? "Retrieve" : "Open";
            string requested = CopyOpenMode() == "PRIMARY" ? "Primary" : "Secondary";
            Type mode = FindType("Siemens.Engineering.ProjectOpenMode");
            if (mode != null && Enum.IsDefined(mode, requested))
            {
                // RequestChecks permits only the verified temporary source copy in this job.
                // Secondary is read-only; explicit Primary enables native exports on that copy.
                object openMode = Enum.Parse(mode, requested);
                try
                {
                    if (archive) return Invoke(composition, method, new FileInfo(copy), new DirectoryInfo(Path.Combine(JobDir, "retrieved_copy")), null, openMode);
                    return Invoke(composition, method, new FileInfo(copy), null, openMode);
                }
                catch (MissingMethodException) { /* Older API: full copy still protects source. */ }
            }
            if (archive) return Invoke(composition, method, new FileInfo(copy), new DirectoryInfo(Path.Combine(JobDir, "retrieved_copy")));
            return Invoke(composition, method, new FileInfo(copy));
        }
        static void RequireOpenContract(Type composition, bool archive)
        {
            // Check the adapter's exact fallback overload before constructing a heavy Portal.
            string method = archive ? "Retrieve" : "Open";
            Type[] parameters = archive ? new Type[] { typeof(FileInfo), typeof(DirectoryInfo) }
                                        : new Type[] { typeof(FileInfo) };
            if (R("portal_generation") == "13")
            {
                if (archive) throw new NotSupportedException("V13_RETRIEVE_NOT_IMPLEMENTED");
                parameters = new Type[] { typeof(string) };
            }
            if (composition == null || composition.GetMethod(method, parameters) == null)
                throw new MissingMethodException(composition == null ? "Portal.Projects" : composition.FullName, method);
        }
        static void LogCaxMessages(object composition, string id, string path, int depth)
        {
            var messages = composition as IEnumerable;
            if (messages == null) return;
            if (depth > MaxDepth)
            { Gap("UNSUPPORTED", "CAX_MESSAGE_DEPTH_LIMIT", id, path, "Remaining transfer messages unknown"); return; }
            int n = 0;
            foreach (object message in messages)
            {
                if (++n > MaxObjects)
                { Gap("UNSUPPORTED", "CAX_MESSAGE_COUNT_LIMIT", id, path, "Remaining transfer messages unknown"); break; }
                Begin("CAX_RESULT_MESSAGE", path, null);
                Append("errors.jsonl", D("utc", Now(), "object_id", id, "native_path", path,
                    "code", "CAX_NATIVE_MESSAGE", "transfer_state", Text(Property(message, "State")),
                    "message", Text(Property(message, "Message")), "native_datetime", Text(Property(message, "DateTime")),
                    "error_count", Property(message, "ErrorCount"), "warning_count", Property(message, "WarningCount"),
                    "message_depth", depth));
                LogCaxMessages(Property(message, "Messages"), id, path, depth + 1);
            }
        }
        static void ExportCax()
        {
            string projectId = "o_" + Hash(DescriptorId + "|/Project");
            string path = "/Project/CAxHardware";
            var row = Row(path, projectId, "NATIVE_HARDWARE_EXPORT", null, null, null, Project);
            string id = Text(row["object_id"]);
            try
            {
                Begin("CAX_SERVICE", path, row);
                Type caxType = FindType("Siemens.Engineering.Cax.CaxProvider");
                string caxDll = Path.Combine(ApiDir, "Siemens.Engineering.Cax.dll");
                if (caxType == null && File.Exists(caxDll))
                {
                    LoadPinned(caxDll, null, AssemblyName.GetAssemblyName(caxDll).Version.ToString(), false);
                    caxType = FindType("Siemens.Engineering.Cax.CaxProvider");
                }
                object cax = Service(Project, caxType);
                if (cax == null)
                {
                    row["status"] = "UNSUPPORTED";
                    Gap("UNSUPPORTED", "CAX_PROVIDER_NOT_AVAILABLE", id, path, "Hardware metadata inventory retained");
                }
                else
                {
                    string dir = Path.Combine(JobDir, "raw", id);
                    Directory.CreateDirectory(dir);
                    var file = new FileInfo(Path.Combine(dir, "hardware.aml"));
                    var log = new FileInfo(Path.Combine(dir, "native_cax.log"));
                    Begin("CAX_EXPORT", path, row);
                    object result;
                    try { result = Invoke(cax, "Export", Project, file, log); }
                    catch (MissingMethodException) { result = Invoke(cax, "Export", Project, file); }
                    if (result is bool && !(bool)result) throw new IOException("CAX_EXPORT_RETURNED_FALSE_READ_NATIVE_LOG");
                    if (!(result is bool) && result != null)
                    {
                        row["transfer_state"] = Scalar(Property(result, "State"), 0);
                        row["transfer_error_count"] = Scalar(Property(result, "ErrorCount"), 0);
                        row["transfer_warning_count"] = Scalar(Property(result, "WarningCount"), 0);
                        LogCaxMessages(Property(result, "Messages"), id, path, 0);
                        object errorCount = Property(result, "ErrorCount");
                        if (errorCount != null && Convert.ToInt32(errorCount) > 0) throw new IOException("CAX_TRANSFER_REPORTED_ERRORS");
                    }
                    file.Refresh();
                    if (!file.Exists || file.Length == 0) throw new IOException("CAX_EXPORT_WITHOUT_NONEMPTY_AML");
                    row["raw_exports"] = RawFiles(dir);
                    row["status"] = "EXPORTED";
                    row["coverage_note"] = "CAx does not export all HMI/drive devices. Separate native walks remain necessary. Native log retained unmodified.";
                }
            }
            catch (Exception e)
            {
                row["status"] = ClassifyError(e, "EXPORT_FAILED");
                string dir = Path.Combine(JobDir, "raw", id);
                if (Directory.Exists(dir)) row["partial_raw_files"] = RawFiles(dir);
                Error(e, "CAX_EXPORT_FAILED", id, path, Text(row["status"]));
            }
            Append("objects.jsonl", row); ObjectCount++;
        }
        // Workspace paths are per-request. No workstation account or drive is
        // part of the worker protocol; local and UNC absolute roots are valid.
        static string LabRoot()
        {
            string root = R("workspace_root");
            if (String.IsNullOrEmpty(root) || !Path.IsPathRooted(root))
                throw new InvalidOperationException("WORKSPACE_ROOT_REQUIRED");
            return Path.Combine(Path.GetFullPath(root), "KT4_TIA_LAB");
        }
        static bool OriginalSource() { return R("source_mode") == "ORIGINAL"; }
        static string OpenSourcePath() { return OriginalSource() ? R("source_path") : R("copy_path"); }
        static void RequestChecks(string requestFile)
        {
            JobDir = Path.GetDirectoryName(Path.GetFullPath(requestFile));
            string lab = LabRoot();
            if (!Under(JobDir, Path.Combine(lab, "runs"))) throw new InvalidOperationException("REQUEST_OUTSIDE_LAB_RUNS");
            NoReparse(JobDir);
            string source = OpenSourcePath();
            if (OriginalSource())
            {
                string generation = R("portal_generation");
                if (R("kind") != "PROJECT" || !Path.IsPathRooted(source) || Under(source, lab) ||
                    !String.Equals(Path.GetExtension(source), ".ap" + generation.Replace(".", "_"), StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException("DIRECT_TIA_PROJECT_REQUIRED");
            }
            else if (!Under(source, Path.Combine(JobDir, "source_copy")))
                throw new InvalidOperationException("OPEN_PATH_NOT_VERIFIED_COPY");
            NoReparse(source);
            if (R("kind") != "PROJECT" && R("kind") != "ARCHIVE") throw new InvalidOperationException("DESCRIPTOR_KIND_UNSUPPORTED");
            if (HashFile(source) != R("descriptor_sha256")) throw new InvalidOperationException("SOURCE_DESCRIPTOR_HASH_MISMATCH");
            if (R("expected_version") != R("portal_generation")) throw new InvalidOperationException("EXACT_PORTAL_GENERATION_REQUIRED");
            if (Request.ContainsKey("open_only") && !(Request["open_only"] is bool))
                throw new InvalidOperationException("INVALID_OPEN_ONLY_FLAG");
            if (Request.ContainsKey("open_only") && (bool)Request["open_only"] && Request.ContainsKey("campaign"))
                throw new InvalidOperationException("OPEN_ONLY_EXCLUDES_CAMPAIGN");
            CopyOpenMode(); // Validate before loading API or constructing a Portal.
            TraversalPolicy();
            DescriptorId = R("descriptor_id");
            MaxObjects = Convert.ToInt32(Request["max_native_objects"]);
            MaxDepth = Convert.ToInt32(Request["max_navigation_depth"]);
            ApiDir = Path.GetDirectoryName(Path.GetFullPath(R("engineering_dll_path")));
        }
        static void TraversalPolicy()
        {
            string scope = R("traversal_scope") ?? "FULL";
            string topic = R("software_topic") ?? "ALL";
            string profile = R("export_profile") ?? "FULL";
            if (profile != "FULL" && profile != "COMPACT") throw new InvalidOperationException("INVALID_EXPORT_PROFILE");
            CompactProfile = profile == "COMPACT";
            if (scope != "FULL" && scope != "SOFTWARE") throw new InvalidOperationException("INVALID_TRAVERSAL_SCOPE");
            if (topic != "ALL" && !TopicNavigation.ContainsKey(topic)) throw new InvalidOperationException("INVALID_SOFTWARE_TOPIC");
            if (scope == "FULL" && topic != "ALL") throw new InvalidOperationException("SOFTWARE_TOPIC_REQUIRES_SOFTWARE_SCOPE");
            if (Request.ContainsKey("defer_plc_tag_tables") && !(Request["defer_plc_tag_tables"] is bool))
                throw new InvalidOperationException("INVALID_PLC_TABLE_DEFERRAL");
            DeferPlcTagTables = Request.ContainsKey("defer_plc_tag_tables") && (bool)Request["defer_plc_tag_tables"];
            if (DeferPlcTagTables && (scope != "SOFTWARE" || topic != "PLC_TAGS"))
                throw new InvalidOperationException("PLC_TABLE_DEFERRAL_REQUIRES_PLC_TAGS_BATCH");
            if (Request.ContainsKey("tag_batch_start_index") && !(Request["tag_batch_start_index"] is int))
                throw new InvalidOperationException("INVALID_TAG_BATCH_START_INDEX");
            TagBatchStartIndex = Request.ContainsKey("tag_batch_start_index") ? (int)Request["tag_batch_start_index"] : 0;
            if (TagBatchStartIndex < 0 || TagBatchStartIndex > 100000 ||
                (TagBatchStartIndex > 0 && (scope != "SOFTWARE" || (topic != "PLC_TAGS" && topic != "HMI_TAGS") ||
                    (topic == "PLC_TAGS" && !DeferPlcTagTables))))
                throw new InvalidOperationException("TAG_BATCH_START_REQUIRES_INDIVIDUAL_TAG_BATCH");
            int limit = Request.ContainsKey("max_objects_per_navigator") ? Convert.ToInt32(Request["max_objects_per_navigator"]) : Int32.MaxValue;
            if (limit < 1 || (Request.ContainsKey("max_objects_per_navigator") && limit > 100000))
                throw new InvalidOperationException("INVALID_NAVIGATOR_OBJECT_LIMIT");
            SoftwareOnly = scope == "SOFTWARE"; SoftwareTopic = topic; MaxPerNavigator = limit;
        }
        static int InspectPortals()
        {
            // Read-only API process listing. NEVER construct, Attach or Dispose a Portal/process-info object.
            string lab = Path.Combine(LabRoot(), "runs");
            if (!Under(JobDir, lab)) return 65;
            NoReparse(JobDir);
            Atomic("portal_lifecycle.json", D("portal_start_attempted", false, "portal_constructed", false,
                "portal_disposed", false, "readonly_process_inspection", true, "utc", Now()));
            try
            {
                ApiDir = Path.GetDirectoryName(Path.GetFullPath(R("engineering_dll_path")));
                AppDomain.CurrentDomain.AssemblyResolve += Resolve;
                Begin("LOAD_API_METADATA", "/", null);
                Engineering = LoadPinned(R("engineering_dll_path"), R("engineering_dll_sha256"), R("assembly_version"), true);
                Type portalType = Engineering.GetType("Siemens.Engineering.TiaPortal", true);
                MethodInfo getProcesses = portalType.GetMethod("GetProcesses", BindingFlags.Public | BindingFlags.Static,
                    null, Type.EmptyTypes, null);
                if (getProcesses == null) throw new MissingMethodException(portalType.FullName, "GetProcesses");
                Begin("READ_ONLY_GET_PROCESSES", "/", null);
                var portals = new List<object>();
                foreach (object current in (IEnumerable)getProcesses.Invoke(null, null))
                    portals.Add(D("id", PortalProcessId(current), "path", Text(Property(current, "Path")),
                        "mode", Text(Property(current, "Mode")), "project_path", Text(Property(current, "ProjectPath"))));
                Atomic("portal_inspection.json", D("run_state", "COMPLETED", "api_id", R("api_id"),
                    "assembly_version", R("assembly_version"), "portals", portals, "utc", Now(),
                    "portal_create_calls", 0, "attach_calls", 0, "dispose_calls", 0, "project_open_calls", 0));
                return 0;
            }
            catch (Exception error)
            {
                error = Unwrap(error);
                Atomic("portal_inspection.json", D("run_state", "FAILED", "utc", Now(),
                    "exception_type", error.GetType().FullName, "message", error.Message, "hresult", error.HResult));
                return 2;
            }
        }
        [STAThread]
        public static int Main(string[] args)
        {
            if (args.Length == 1 && args[0] == "--capabilities")
            {
                Console.WriteLine(Json.Serialize(D("protocol_version", 2, "capabilities", new string[]{"workspace_paths", "project_only"})));
                return 0;
            }
            if (args.Length == 1 && args[0] == "--self-test-child") { Thread.Sleep(Timeout.Infinite); return 0; }
            if (args.Length < 2 || args[0] != "--request") return 64;
            string requestFile = Path.GetFullPath(args[1]);
            JobDir = Path.GetDirectoryName(requestFile);
            Request = Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(requestFile, Encoding.UTF8));
            if (args.Length == 3 && args[2] == "--inspect-portals") return InspectPortals();
            bool selfTest = args.Length == 3 && args[2] == "--self-test-hang";
            if (args.Length == 3 && (args[2] == "--self-test-memory" || args[2] == "--self-test-memory-paced"))
            {
                string lab = Path.Combine(LabRoot(), "runs");
                if (!Under(JobDir, lab)) return 65;
                NoReparse(JobDir);
                bool paced=args[2]=="--self-test-memory-paced";
                Atomic("self_test_memory_policy.json",D("allocation_chunk_bytes",paced?4*1024*1024:32*1024*1024,
                    "pause_ms",paced?250:30,"scenario",paced?"PACED_EARLY_STOP":"BURST_ALLOCATION", "native_limits_changed",false,"siemens_assemblies_loaded",0));
                var retained = new List<byte[]>();
                long allocated = 0;
                bool limited = false;
                try
                {
                    for (int n = 0; n < (paced?128:16); n++)
                    {
                        var data = new byte[(paced?4:32) * 1024 * 1024];
                        for (int i = 0; i < data.Length; i += 4096) data[i] = 1;
                        retained.Add(data); allocated += data.Length;
                        Thread.Sleep(paced?250:30);
                    }
                }
                catch (OutOfMemoryException) { limited = true; }
                Atomic("self_test_memory.json", D("memory_limit_enforced", limited, "allocated_bytes", allocated,
                    "worker_pid", Process.GetCurrentProcess().Id, "siemens_assemblies_loaded", 0));
                GC.KeepAlive(retained);
                return limited ? 0 : 2;
            }
            if (selfTest)
            {
                // Only watchdog fixture. No Siemens assembly or source read.
                string lab = Path.Combine(LabRoot(), "runs");
                if (!Under(JobDir, lab)) return 65;
                NoReparse(JobDir);
                Process child = Process.Start(new ProcessStartInfo(Assembly.GetExecutingAssembly().Location, "--self-test-child") { UseShellExecute = false });
                Atomic("self_test_child.json", D("child_pid", child.Id, "worker_pid", Process.GetCurrentProcess().Id));
                Begin("SELF_TEST_HANG", "/", null);
                Thread.Sleep(Timeout.Infinite); return 0;
            }
            string finalStatus = "INVENTORIED_ONLY";
            try
            {
                RequestChecks(requestFile);
                if (args.Length == 3 && args[2] == "--validate-request") return 0;
                DiagnosticEnabled = Request.ContainsKey("memory_diagnostic");
                if (DiagnosticEnabled)
                {
                    Diagnostic = (Dictionary<string, object>)Request["memory_diagnostic"];
                    int diagnosticPage = Convert.ToInt32(Diagnostic["page_size"]);
                    ValidateDiagnosticScope();
                    if (diagnosticPage < 1 || diagnosticPage > 128 ||
                        ((ICollection)Diagnostic["tasks"]).Count > 40) throw new InvalidOperationException("DIAGNOSTIC_SCOPE_INVALID");
                }
                Atomic("traversal_policy.json", D("scope", SoftwareOnly ? "SOFTWARE" : "FULL", "software_topic", SoftwareTopic,
                    "export_profile", CompactProfile ? "COMPACT" : "FULL",
                    "max_objects_per_navigator", MaxPerNavigator, "attribute_scope", SoftwareOnly ? "HARDWARE_DEFERRED_FOR_PLC_AND_HMI_SOFTWARE_DEFERRED_ROOT_HMI_PLC_BLOCKS_ESSENTIAL_PLC_TAG_CONTENT" : CompactProfile ? "COMPACT_ESSENTIAL_PROPERTIES" : "NATIVE_ATTRIBUTE_DISCOVERY",
                    "hardware_order", SoftwareOnly ? "BREADTH_FIRST_OWNER_DISCOVERY" : "DEPTH_FIRST",
                    "hmi_export_options_policy", SoftwareOnly ? "NONE_WITH_DEFAULT_VALUES_DEFERRED" : "WITH_DEFAULTS_WHEN_EXPOSED",
                    "defer_plc_tag_tables", DeferPlcTagTables,
                    "tag_batch_start_index", TagBatchStartIndex, "tag_batch_position_is_cross_run_identity", false,
                    "completeness", "UNSELECTED_OR_BOUNDED_AREAS_REMAIN_UNKNOWN"));
                Directory.CreateDirectory(Path.Combine(JobDir, "raw"));
                Directory.CreateDirectory(Path.Combine(JobDir, "retrieved_copy"));
                if (DiagnosticEnabled && Text(Diagnostic["scenario"]) == "GUI_OPEN") { DiagnosticGui(); return 0; }
                Stopwatch bulkInit=Stopwatch.StartNew();
                Begin("LOAD_API", "/", null);
                AppDomain.CurrentDomain.AssemblyResolve += Resolve;
                Engineering = LoadPinned(R("engineering_dll_path"), R("engineering_dll_sha256"), R("assembly_version"), true);
                LoadPinned(R("hmi_dll_path"), R("hmi_dll_sha256"), R("hmi_assembly_version"), false);
                EngObject = Engineering.GetType("Siemens.Engineering.IEngineeringObject", true);
                ServiceProvider = Engineering.GetType("Siemens.Engineering.IEngineeringServiceProvider", R("portal_generation") != "13");
                Type portalType = Engineering.GetType("Siemens.Engineering.TiaPortal", true);
                Type portalMode = Engineering.GetType("Siemens.Engineering.TiaPortalMode", true);
                bool archive = R("kind") == "ARCHIVE";
                Begin("VALIDATE_API_CONTRACT", "/", null);
                PropertyInfo projectsProperty = portalType.GetProperty("Projects");
                RequireOpenContract(projectsProperty == null ? null : projectsProperty.PropertyType, archive);
                Atomic("api_contract.json", D("api_id", R("api_id"), "archive", archive,
                    "copy_open_mode_requested", CopyOpenMode(),
                    "required_open_overload_present", true, "portal_started_at_check", false,
                    "scope", "LOADED_ASSEMBLY_METHOD_METADATA_ONLY_NOT_OPEN_OR_EXPORT_PROOF"));
                BulkTime("openness_initialization_ms",bulkInit.Elapsed.TotalMilliseconds);
                BulkPortalBegin=DateTime.UtcNow;Stopwatch bulkConstructor=Stopwatch.StartNew();
                Begin("PORTAL_START", "/", null);
                // Construct a new private instance. NEVER GetProcesses().Attach to user's Portal.
                PortalStartAttempted = true;
                Atomic("portal_lifecycle.json", D("portal_start_attempted", true, "portal_constructed", false,
                    "portal_disposed", false, "utc", Now()));
                Portal = Activator.CreateInstance(portalType, new object[] { Enum.Parse(portalMode, "WithoutUserInterface") });
                PortalConstructed = true;
                Atomic("portal_lifecycle.json", D("portal_start_attempted", true, "portal_constructed", true,
                    "portal_disposed", false, "utc", Now()));
                BulkTime("portal_constructor_total_ms",bulkConstructor.Elapsed.TotalMilliseconds);
                RegisterPortal(); // hard gate BEFORE any project open/retrieve
                Stopwatch bulkOpen=Stopwatch.StartNew();
                Begin(archive ? "RETRIEVE" : "OPEN", "/", null);
                Project = OpenExact(Property(Portal, "Projects"), archive, OpenSourcePath());
                BulkTime("project_open_ms",bulkOpen.Elapsed.TotalMilliseconds);
                if (Project == null) throw new IOException("OPEN_RETURNED_NULL_PROJECT");
                string actualVersion = Text(Property(Project, "Version"));
                object isPrimary = Property(Project, "IsPrimary");
                Atomic("project_metadata.json", D("descriptor_id", DescriptorId, "project_name", Text(Property(Project, "Name")),
                    "native_project_version", actualVersion, "native_version_generation", Generation(actualVersion), "source_assumed_version", R("expected_version"),
                    "native_project_path", Text(Property(Project, "Path")), "copy_opened", !OriginalSource(), "source_opened", OriginalSource(),
                    "opener_api_id", R("api_id"), "assembly_version", R("assembly_version"),
                    "copy_open_mode_requested", CopyOpenMode(), "native_project_is_primary", isPrimary));
                bool legacyOpenMode = R("portal_generation") == "13" ||
                    (R("portal_generation") == "14" && Engineering.GetName().Version.ToString() == "14.0.1.0" &&
                    Engineering.GetType("Siemens.Engineering.Project",true).GetProperty("IsPrimary") == null) ||
                    LegacyNoModeMetadata(R("portal_generation"), Engineering.GetName().Version.ToString(),
                        Engineering.GetType("Siemens.Engineering.Project",true).GetProperty("IsPrimary") != null,
                        Engineering.GetType("Siemens.Engineering.ProjectOpenMode") != null);
                if (CopyOpenMode() == "PRIMARY" && !legacyOpenMode && (!(isPrimary is bool) || !(bool)isPrimary))
                    throw new InvalidOperationException("COPY_PRIMARY_NOT_CONFIRMED");
                if (legacyOpenMode) Atomic("legacy_open_mode_proof.json", D("generation",R("portal_generation"),
                    "is_primary_exposed",false,"mode_selection_available",false,"verified_copy_only",true,
                    "native_open_success",true,"primary_mode_claimed",false));
                if (R("portal_generation") == "13")
                    Gap("INVENTORIED_ONLY", "V13_LEGACY_OPEN_NO_PRIMARY_MODE_METADATA", null, "/Project", "Public ProjectAggregation.Open(string) on verified copy; IsPrimary and Version not exposed.");
                if (Generation(actualVersion) != null && Generation(actualVersion) != R("expected_version"))
                    throw new InvalidOperationException("NATIVE_PROJECT_VERSION_MISMATCH");
                if (Generation(actualVersion) == null) Gap("INVENTORIED_ONLY", "PROJECT_VERSION_NOT_EXPOSED", null, "/Project", "Descriptor version remains an assumption; native metadata did not confirm it");
                bool openOnly = Request.ContainsKey("open_only") && Request["open_only"] is bool && (bool)Request["open_only"];
                if (openOnly) Atomic("open_only_proof.json", D("project_opened", true, "enumeration_calls", 0, "export_calls", 0,
                    "upgrade_calls", 0, "save_calls", 0, "compile_calls", 0, "scope", "NATIVE_OPEN_METADATA_AND_CLEANUP_ONLY"));
                else if (Request.ContainsKey("legacy_v13")) LegacyRun();
                else if (DiagnosticEnabled) DiagnosticRun();
                else if (Request.ContainsKey("campaign")) CampaignRun();
                else Visit(Project, "/Project", null, null, null, null, 0, "PROJECT");
                if (openOnly) { }
                else if (Request.ContainsKey("legacy_v13")) { }
                else if (DiagnosticEnabled) DiagnosticMark("DIAGNOSTIC_FINISHED_NO_CAX", null);
                else if (SoftwareOnly) Gap("UNSUPPORTED", "CAX_DEFERRED_SOFTWARE_BATCH", null, "/Project", "Hardware CAx not invoked in software export batch");
                else ExportCax();
            }
            catch (Exception e)
            {
                Fatal = true;
                finalStatus = ClassifyError(e, Project == null ? "OPEN_FAILED" : "EXPORT_FAILED");
                Error(e, "WORKER_FATAL", null, "/", finalStatus);
            }
            finally
            {
                bool guardianCampaignCleanup = ((Project != null && (Request.ContainsKey("campaign") || Request.ContainsKey("legacy_v13") ||
                    (Request.ContainsKey("open_only") && Request["open_only"] is bool && (bool)Request["open_only"]))) || DiagnosticEnabled) &&
                    File.Exists(Path.Combine(JobDir, "portal_ownership.json"));
                if (guardianCampaignCleanup)
                {
                    // Native Close caused verified memory growth after successful
                    // KM2 checkpoints. Exit the worker and let its already registered
                    // guardian terminate exactly its own Job. No Save/Close/Dispose
                    // graph expansion is needed for a disposable verified copy.
                    Atomic("campaign_cleanup_policy.json", D("cleanup", "REGISTERED_OWN_JOB_GUARDIAN_AFTER_CHECKPOINT",
                        "native_close_skipped", true, "native_dispose_skipped", true,
                        "termination_proof_required_from_supervisor", true, "utc", Now()));
                }
                else
                {
                    try { if (Project != null) { Begin("CLOSE_COPY", "/", null); Invoke(Project, "Close"); } }
                    catch (Exception e) { Error(e, "CLOSE_FAILED", null, "/", "EXPORT_FAILED"); }
                    try { if (Portal != null) { Begin("PORTAL_DISPOSE", "/", null); ((IDisposable)Portal).Dispose(); PortalDisposed = true; } }
                    catch (Exception e) { Error(e, "DISPOSE_FAILED", null, "/", "EXPORT_FAILED"); }
                }
                Atomic("portal_lifecycle.json", D("portal_start_attempted", PortalStartAttempted,
                    "portal_constructed", PortalConstructed, "portal_disposed", PortalDisposed, "utc", Now(),
                    "note", "Dispose return alone is not a verified process-termination proof"));
                BulkTimingFinish();
                Atomic("worker_result.json", D("run_state", Fatal ? "FAILED" : HadGaps ? "COMPLETED_WITH_GAPS" : "COMPLETED",
                    "status", finalStatus, "native_objects", ObjectCount, "controller_count", PlcCount, "hmi_count", HmiCount,
                    "finished_utc", Now(), "version_isolated", true, "source_writes", 0,
                    "project_save_calls", 0, "project_compile_calls", 0, "download_calls", 0,
                    "export_profile", CompactProfile ? "COMPACT" : "FULL",
                    "profile_exclusions", new Dictionary<string, int>(ProfileExclusions)));
            }
            return Fatal ? 2 : 0;
        }
    }
}
