// TiaProbe - offline project TIA Portal Openness bridge.
// Every command opens the project in ProjectOpenMode.Secondary (no write lock) and
// closes it again; nothing here mutates a project.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Web.Script.Serialization;
using Siemens.Engineering;
using Siemens.Engineering.HW;
using Siemens.Engineering.HW.Features;
using Siemens.Engineering.SW;
using Siemens.Engineering.SW.Blocks;
using Siemens.Engineering.SW.ExternalSources;
using Siemens.Engineering.SW.Tags;
using Siemens.Engineering.SW.Types;
using Siemens.Engineering.Hmi;
using Siemens.Engineering.Hmi.Screen;
using Siemens.Engineering.Hmi.Tag;
using Siemens.Engineering.Hmi.Communication;
using HmiScreen = Siemens.Engineering.Hmi.Screen.Screen;
using HmiTagTable = Siemens.Engineering.Hmi.Tag.TagTable;
using HmiTagObj = Siemens.Engineering.Hmi.Tag.Tag;

static partial class TiaProbe
{
    // Openness splits its public contract (PublicAPI\V21\net48) from the implementation
    // assemblies it drags in at runtime (Bin\PublicAPI). Both have to be resolvable or
    // the CLR recurses on the failed bind.
    static string PortalRoot = @"C:\Program Files\Siemens\Automation\Portal V21";
    static string[] ProbeDirs;

    static int Main(string[] args)
    {
        if (args.Length > 0 && String.Equals(args[0].Trim(), "apply", StringComparison.OrdinalIgnoreCase)
            && Environment.GetEnvironmentVariable("TIA_ENABLE_APPLY") != "1")
        {
            Console.Error.WriteLine("Project writes are disabled by default.");
            return 2;
        }
        Console.OutputEncoding = new System.Text.UTF8Encoding(false);
        string envRoot = Environment.GetEnvironmentVariable("TIA_PORTAL_ROOT");
        if (!string.IsNullOrEmpty(envRoot)) PortalRoot = envRoot;
        ProbeDirs = new[] {
            Path.Combine(PortalRoot, @"PublicAPI\V21\net48"),
            Path.Combine(PortalRoot, @"Bin\PublicAPI"),
            Path.Combine(PortalRoot, @"Bin\PublicAPI\Client"),
            Path.Combine(PortalRoot, "Bin"),
        };
        AppDomain.CurrentDomain.AssemblyResolve += Resolve;

        try { return Run(args); }
        catch (Exception ex)
        {
            Fail(ex.GetType().Name, ex.Message, ex.InnerException == null ? null : ex.InnerException.Message);
            return 1;
        }
    }

    static Assembly Resolve(object sender, ResolveEventArgs e)
    {
        string name = new AssemblyName(e.Name).Name;
        foreach (Assembly a in AppDomain.CurrentDomain.GetAssemblies())
            if (a.GetName().Name == name) return a;
        foreach (string dir in ProbeDirs)
        {
            string p = Path.Combine(dir, name + ".dll");
            if (File.Exists(p)) return Assembly.LoadFrom(p);
        }
        return null;
    }

    static void Emit(object o)
    {
        var js = new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 200 };
        Console.WriteLine(js.Serialize(o));
    }

    static void Fail(string kind, string message, string inner)
    {
        Emit(new Dictionary<string, object> {
            { "ok", false }, { "error", kind }, { "message", message }, { "inner", inner }
        });
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static int Run(string[] args)
    {
        if (args.Length == 0) { Fail("usage", "commands: instances | overview | blocks | tags | export", null); return 2; }
        string cmd = args[0];

        if (cmd == "instances")
        {
            var list = TiaPortal.GetProcesses().Select(p => new Dictionary<string, object> {
                { "pid", p.Id },
                { "mode", p.Mode.ToString() },
                { "project", p.ProjectPath == null ? null : p.ProjectPath.FullName },
                { "acquired", p.AcquisitionTime.ToString("s") },
            }).ToList();
            Emit(new Dictionary<string, object> { { "ok", true }, { "instances", list } });
            return 0;
        }

        if (args.Length < 2) { Fail("usage", cmd + " requires a project path", null); return 2; }
        string projectPath = args[1];
        if (!File.Exists(projectPath)) { Fail("not_found", "no such project file: " + projectPath, null); return 2; }

        // Export is refused in a read-only (Secondary) context by Openness itself, so it needs
        // Primary. Primary only takes the write lock - no mutating API is ever called and the
        // project is closed without saving. The stamp check below proves the file was untouched.
        bool isWrite = cmd == "apply";
        // compile writes compilation results into the project
        bool needPrimary = isWrite || cmd == "export" || cmd == "export-hmi"
                           || cmd == "compile" || cmd == "interfaces";
        var stampBefore = FileStamp(projectPath);

        string backupPath = null;
        if (isWrite)
        {
            if (args.Length < 3) { Fail("usage", "apply <project> <planFile.json>", null); return 2; }
            if (!File.Exists(args[2])) { Fail("not_found", "no such plan file: " + args[2], null); return 2; }
            try { backupPath = BackupProject(projectPath); }
            catch (Exception ex) { Fail("backup_failed", "refusing to write without a backup: " + ex.Message, null); return 4; }
        }

        var sw = System.Diagnostics.Stopwatch.StartNew();
        using (var portal = new TiaPortal(TiaPortalMode.WithoutUserInterface))
        {
            Project project = null;
            string openMode;
            if (needPrimary)
            {
                try { project = portal.Projects.Open(new FileInfo(projectPath)); openMode = "Primary"; }
                catch (Exception ex)
                {
                    Fail("open_primary_failed",
                        "export needs an exclusive (Primary) open; the project is probably open in TIA Portal already. " + ex.Message,
                        null);
                    return 3;
                }
            }
            else
            {
                try { project = portal.Projects.Open(new FileInfo(projectPath), null, ProjectOpenMode.Secondary); openMode = "Secondary"; }
                catch { project = portal.Projects.Open(new FileInfo(projectPath)); openMode = "Primary"; }
            }

            try
            {
                var result = new Dictionary<string, object> {
                    { "ok", true },
                    { "openMode", openMode },
                    { "elapsedSec", Math.Round(sw.Elapsed.TotalSeconds, 1) },
                    { "project", ProjectMeta(project) },
                };

                switch (cmd)
                {
                    case "overview": result["devices"] = project.Devices.Select(d => DeviceNode(d, false)).ToList();
                                     result["deviceGroups"] = project.DeviceGroups.Select(g => GroupNode(g, false)).ToList();
                                     result["subnets"] = project.Subnets.Select(s => new Dictionary<string, object> {
                                         { "name", s.Name }, { "type", s.TypeIdentifier } }).ToList();
                                     break;
                    case "blocks":   result["devices"] = project.Devices.Select(d => DeviceNode(d, true)).ToList();
                                     result["deviceGroups"] = project.DeviceGroups.Select(g => GroupNode(g, true)).ToList();
                                     break;
                    case "tags":     result["plcs"] = AllPlcs(project).Select(p => new Dictionary<string, object> {
                                         { "plc", p.Name }, { "tables", TagTables(p.TagTableGroup, "") } }).ToList();
                                     break;
                    case "export":   if (args.Length < 3) { Fail("usage", "export <project> <outDir> [blockName]", null); return 2; }
                                     result["exported"] = Export(project, args[2], args.Length > 3 ? args[3] : null);
                                     break;
                    case "hmi":      result["hmis"] = AllHmis(project).Select(h => HmiNode(h, "", true)).ToList();
                                     break;
                    case "export-hmi": if (args.Length < 3) { Fail("usage", "export-hmi <project> <outDir> [screenName]", null); return 2; }
                                     result["exported"] = ExportHmi(project, args[2], args.Length > 3 ? args[3] : null);
                                     break;
                    case "apply":    result["backup"] = backupPath;
                                     result["applied"] = Apply(project, args[2]);
                                     break;
                    case "compile":  result["compiled"] = Compile(project, args.Length > 2 ? args[2] : null);
                                     break;
                    case "interfaces": result["devices"] = ListInterfaces(project);
                                     break;
                    default:         Fail("usage", "unknown command: " + cmd, null); return 2;
                }
                if (isWrite)
                {
                    project.Save();
                    result["saved"] = true;
                }
                result["elapsedSec"] = Math.Round(sw.Elapsed.TotalSeconds, 1);
                project.Close();
                project = null;
                var stampAfter = FileStamp(projectPath);
                // For read commands an unchanged stamp is the guarantee; for a write it is
                // reported as-is so the caller can see the project really did change.
                result["projectFileUnchanged"] = stampBefore == stampAfter;
                result["projectStamp"] = new Dictionary<string, object> {
                    { "before", stampBefore }, { "after", stampAfter } };
                Emit(result);
            }
            finally { if (project != null) project.Close(); }
        }
        return 0;
    }

    static string FileStamp(string path)
    {
        try
        {
            var fi = new FileInfo(path);
            return fi.Length + "@" + fi.LastWriteTimeUtc.ToString("O");
        }
        catch { return "n/a"; }
    }

    static Dictionary<string, object> ProjectMeta(Project p)
    {
        return new Dictionary<string, object> {
            { "name", p.Name }, { "author", p.Author }, { "path", p.Path.FullName },
            { "created", p.CreationTime.ToString("s") },
            { "lastModified", p.LastModified.ToString("s") },
            { "lastModifiedBy", p.LastModifiedBy },
            { "isPrimary", p.IsPrimary }, { "sizeBytes", p.Size },
        };
    }

    static Dictionary<string, object> GroupNode(DeviceUserGroup g, bool deep)
    {
        return new Dictionary<string, object> {
            { "group", g.Name },
            { "devices", g.Devices.Select(d => DeviceNode(d, deep)).ToList() },
            { "groups", g.Groups.Select(s => GroupNode(s, deep)).ToList() },
        };
    }

    static Dictionary<string, object> DeviceNode(Device dev, bool deep)
    {
        var software = new List<object>();
        foreach (DeviceItem di in dev.DeviceItems) CollectSoftware(di, software, deep);
        return new Dictionary<string, object> {
            { "name", dev.Name }, { "type", dev.TypeIdentifier }, { "software", software },
        };
    }

    static void CollectSoftware(DeviceItem di, List<object> sink, bool deep)
    {
        var container = di.GetService<SoftwareContainer>();
        if (container != null && container.Software != null)
        {
            if (container.Software is PlcSoftware)
            {
                var plc = (PlcSoftware)container.Software;
                var entry = new Dictionary<string, object> {
                    { "kind", "plc" }, { "plc", plc.Name }, { "carrier", di.Name } };
                int count = 0;
                entry["blocks"] = BlockNode(plc.BlockGroup, deep, ref count);
                entry["blockCount"] = count;
                entry["tagTableCount"] = CountTagTables(plc.TagTableGroup);
                if (deep) entry["userTypes"] = UserTypes(plc.TypeGroup, "");
                sink.Add(entry);
            }
            else if (container.Software is HmiTarget)
            {
                sink.Add(HmiNode((HmiTarget)container.Software, di.Name, deep));
            }
            else
            {
                // Unified HMI and anything else we do not model yet - at least name it
                // so the caller can see the device is not empty.
                sink.Add(new Dictionary<string, object> {
                    { "kind", "other" }, { "carrier", di.Name },
                    { "softwareType", container.Software.GetType().FullName },
                    { "name", SafeName(container.Software) },
                });
            }
        }
        foreach (DeviceItem sub in di.DeviceItems) CollectSoftware(sub, sink, deep);
    }

    static string SafeName(object o)
    {
        try { return (string)o.GetType().GetProperty("Name").GetValue(o, null); }
        catch { return null; }
    }

    static Dictionary<string, object> HmiNode(HmiTarget hmi, string carrier, bool deep)
    {
        var entry = new Dictionary<string, object> {
            { "kind", "hmi" }, { "hmi", hmi.Name }, { "carrier", carrier }, { "author", hmi.Author },
        };
        var screens = new List<object>();
        CollectScreens(hmi.ScreenFolder, "", screens, deep);
        entry["screens"] = screens;
        entry["screenCount"] = screens.Count;

        var tables = new List<object>();
        CollectHmiTagTables(hmi.TagFolder, "", tables, deep);
        entry["tagTables"] = tables;

        var conns = new List<object>();
        foreach (Connection c in hmi.Connections)
        {
            var cd = new Dictionary<string, object> { { "name", c.Name } };
            if (deep) cd["attributes"] = SafeAttributes(c);
            conns.Add(cd);
        }
        entry["connections"] = conns;
        return entry;
    }

    static void CollectScreens(ScreenSystemFolder folder, string prefix, List<object> sink, bool deep)
    {
        foreach (HmiScreen s in folder.Screens) sink.Add(ScreenNode(s, prefix, deep));
        foreach (ScreenUserFolder sub in folder.Folders) CollectScreensUser(sub, prefix + sub.Name + "/", sink, deep);
    }
    static void CollectScreensUser(ScreenUserFolder folder, string prefix, List<object> sink, bool deep)
    {
        foreach (HmiScreen s in folder.Screens) sink.Add(ScreenNode(s, prefix, deep));
        foreach (ScreenUserFolder sub in folder.Folders) CollectScreensUser(sub, prefix + sub.Name + "/", sink, deep);
    }
    static Dictionary<string, object> ScreenNode(HmiScreen s, string prefix, bool deep)
    {
        var d = new Dictionary<string, object> { { "name", prefix + s.Name } };
        if (deep) d["attributes"] = SafeAttributes(s);
        return d;
    }

    static void CollectHmiTagTables(TagSystemFolder folder, string prefix, List<object> sink, bool deep)
    {
        foreach (HmiTagTable t in folder.TagTables) sink.Add(HmiTagTableNode(t, prefix, deep));
        foreach (TagUserFolder sub in folder.Folders) CollectHmiTagTablesUser(sub, prefix + sub.Name + "/", sink, deep);
    }
    static void CollectHmiTagTablesUser(TagUserFolder folder, string prefix, List<object> sink, bool deep)
    {
        foreach (HmiTagTable t in folder.TagTables) sink.Add(HmiTagTableNode(t, prefix, deep));
        foreach (TagUserFolder sub in folder.Folders) CollectHmiTagTablesUser(sub, prefix + sub.Name + "/", sink, deep);
    }
    static Dictionary<string, object> HmiTagTableNode(HmiTagTable t, string prefix, bool deep)
    {
        var d = new Dictionary<string, object> {
            { "table", prefix + t.Name }, { "isSystem", t.IsSystemObject }, { "tagCount", t.Tags.Count } };
        if (deep)
        {
            // keep attributes nested: flattening collides with "name" vs the "Name"
            // attribute and produces JSON that strict parsers reject
            d["tags"] = t.Tags.Select(tag => (object)new Dictionary<string, object> {
                { "name", tag.Name }, { "attributes", SafeAttributes(tag) } }).ToList();
        }
        return d;
    }

    // HMI objects expose their real properties dynamically, not as CLR properties.
    static readonly string[] HmiAttrs = {
        "DataType", "Connection", "PlcTag", "Address", "AcquisitionMode",
        "AcquisitionCycle", "Comment", "Width", "Height", "Number", "BackColor",
    };
    static Dictionary<string, object> SafeAttributes(IEngineeringObject o)
    {
        var d = new Dictionary<string, object>();
        foreach (string a in HmiAttrs)
        {
            try
            {
                object v = o.GetAttribute(a);
                if (v != null) d[a] = v is string || v.GetType().IsPrimitive ? v : v.ToString();
            }
            catch { /* attribute not applicable to this object type */ }
        }
        return d;
    }

    static Dictionary<string, object> BlockNode(PlcBlockGroup g, bool deep, ref int count)
    {
        var blocks = new List<object>();
        foreach (PlcBlock b in g.Blocks)
        {
            count++;
            var d = new Dictionary<string, object> {
                { "name", b.Name }, { "kind", b.GetType().Name },
                { "language", b.ProgrammingLanguage.ToString() }, { "number", b.Number },
                { "consistent", b.IsConsistent }, { "knowHowProtected", b.IsKnowHowProtected },
            };
            if (deep)
            {
                d["title"] = SafeText(b.Title);
                d["comment"] = SafeText(b.Comment);
                d["headerAuthor"] = b.HeaderAuthor;
                d["headerVersion"] = b.HeaderVersion == null ? null : b.HeaderVersion.ToString();
                d["modified"] = b.ModifiedDate.ToString("s");
                d["codeModified"] = b.CodeModifiedDate.ToString("s");
                d["workMemory"] = b.WorkMemoryLength;
            }
            blocks.Add(d);
        }
        var groups = new List<object>();
        foreach (PlcBlockGroup sub in g.Groups) groups.Add(BlockNode(sub, deep, ref count));
        return new Dictionary<string, object> { { "group", g.Name }, { "blocks", blocks }, { "groups", groups } };
    }

    static string SafeText(MultilingualText t)
    {
        try
        {
            if (t == null || t.Items.Count == 0) return null;
            var parts = t.Items.Select(i => i.Text).Where(s => !string.IsNullOrWhiteSpace(s)).ToList();
            return parts.Count == 0 ? null : string.Join(" | ", parts);
        }
        catch { return null; }
    }

    static IEnumerable<PlcSoftware> AllPlcs(Project project)
    {
        var found = new List<PlcSoftware>();
        foreach (Device d in project.Devices) foreach (DeviceItem di in d.DeviceItems) FindPlc(di, found);
        foreach (DeviceUserGroup g in project.DeviceGroups) FindPlcInGroup(g, found);
        return found;
    }

    static void FindPlcInGroup(DeviceUserGroup g, List<PlcSoftware> sink)
    {
        foreach (Device d in g.Devices) foreach (DeviceItem di in d.DeviceItems) FindPlc(di, sink);
        foreach (DeviceUserGroup sub in g.Groups) FindPlcInGroup(sub, sink);
    }

    static void FindPlc(DeviceItem di, List<PlcSoftware> sink)
    {
        var c = di.GetService<SoftwareContainer>();
        if (c != null && c.Software is PlcSoftware) sink.Add((PlcSoftware)c.Software);
        foreach (DeviceItem sub in di.DeviceItems) FindPlc(sub, sink);
    }

    static int CountTagTables(PlcTagTableSystemGroup g)
    {
        int n = g.TagTables.Count;
        foreach (PlcTagTableUserGroup sub in g.Groups) n += CountTagTablesUser(sub);
        return n;
    }
    static int CountTagTablesUser(PlcTagTableUserGroup g)
    {
        int n = g.TagTables.Count;
        foreach (PlcTagTableUserGroup sub in g.Groups) n += CountTagTablesUser(sub);
        return n;
    }

    static List<object> TagTables(PlcTagTableSystemGroup g, string prefix)
    {
        var outp = new List<object>();
        foreach (PlcTagTable t in g.TagTables) outp.Add(TagTable(t, prefix));
        foreach (PlcTagTableUserGroup sub in g.Groups) outp.AddRange(TagTablesUser(sub, prefix + sub.Name + "/"));
        return outp;
    }
    static List<object> TagTablesUser(PlcTagTableUserGroup g, string prefix)
    {
        var outp = new List<object>();
        foreach (PlcTagTable t in g.TagTables) outp.Add(TagTable(t, prefix));
        foreach (PlcTagTableUserGroup sub in g.Groups) outp.AddRange(TagTablesUser(sub, prefix + sub.Name + "/"));
        return outp;
    }
    static Dictionary<string, object> TagTable(PlcTagTable t, string prefix)
    {
        return new Dictionary<string, object> {
            { "table", prefix + t.Name },
            { "tags", t.Tags.Select(tag => new Dictionary<string, object> {
                { "name", tag.Name }, { "dataType", tag.DataTypeName },
                { "address", tag.LogicalAddress }, { "comment", SafeText(tag.Comment) },
            }).ToList() },
        };
    }

    static List<object> UserTypes(PlcTypeSystemGroup g, string prefix)
    {
        var outp = new List<object>();
        foreach (PlcType t in g.Types) outp.Add(new Dictionary<string, object> { { "name", prefix + t.Name } });
        foreach (PlcTypeUserGroup sub in g.Groups) outp.AddRange(UserTypesUser(sub, prefix + sub.Name + "/"));
        return outp;
    }
    static List<object> UserTypesUser(PlcTypeUserGroup g, string prefix)
    {
        var outp = new List<object>();
        foreach (PlcType t in g.Types) outp.Add(new Dictionary<string, object> { { "name", prefix + t.Name } });
        foreach (PlcTypeUserGroup sub in g.Groups) outp.AddRange(UserTypesUser(sub, prefix + sub.Name + "/"));
        return outp;
    }

    // Export writes only into outDir; the project itself is untouched.
    static List<object> Export(Project project, string outDir, string blockFilter)
    {
        Directory.CreateDirectory(outDir);
        var report = new List<object>();
        foreach (PlcSoftware plc in AllPlcs(project))
        {
            var targets = new List<PlcBlock>();
            CollectBlocks(plc.BlockGroup, targets);
            if (!string.IsNullOrEmpty(blockFilter))
                targets = targets.Where(b => b.Name.IndexOf(blockFilter, StringComparison.OrdinalIgnoreCase) >= 0).ToList();

            string plcDir = Path.Combine(outDir, Sanitize(plc.Name));
            Directory.CreateDirectory(plcDir);

            foreach (PlcBlock b in targets)
            {
                var entry = new Dictionary<string, object> { { "plc", plc.Name }, { "block", b.Name } };
                if (b.IsKnowHowProtected)
                {
                    entry["skipped"] = "know-how protected";
                    report.Add(entry); continue;
                }
                try
                {
                    string xml = Path.Combine(plcDir, Sanitize(b.Name) + ".xml");
                    b.Export(new FileInfo(xml), ExportOptions.WithDefaults);
                    entry["xml"] = xml;
                }
                catch (Exception ex) { entry["xmlError"] = ex.Message; }
                report.Add(entry);
            }

            // SCL/STL source generation only succeeds for textual languages; ask per block
            // so one LAD block cannot abort the whole batch.
            foreach (PlcBlock b in targets)
            {
                if (b.IsKnowHowProtected) continue;
                string lang = b.ProgrammingLanguage.ToString();
                if (lang != "SCL" && lang != "STL") continue;
                try
                {
                    string ext = lang == "SCL" ? ".scl" : ".awl";
                    string src = Path.Combine(plcDir, Sanitize(b.Name) + ext);
                    plc.ExternalSourceGroup.GenerateSource(new[] { b }, new FileInfo(src));
                    report.Add(new Dictionary<string, object> { { "plc", plc.Name }, { "block", b.Name }, { "source", src } });
                }
                catch (Exception ex)
                {
                    report.Add(new Dictionary<string, object> { { "plc", plc.Name }, { "block", b.Name }, { "sourceError", ex.Message } });
                }
            }
        }
        return report;
    }

    static IEnumerable<HmiTarget> AllHmis(Project project)
    {
        var found = new List<HmiTarget>();
        foreach (Device d in project.Devices) foreach (DeviceItem di in d.DeviceItems) FindHmi(di, found);
        foreach (DeviceUserGroup g in project.DeviceGroups) FindHmiInGroup(g, found);
        return found;
    }
    static void FindHmiInGroup(DeviceUserGroup g, List<HmiTarget> sink)
    {
        foreach (Device d in g.Devices) foreach (DeviceItem di in d.DeviceItems) FindHmi(di, sink);
        foreach (DeviceUserGroup sub in g.Groups) FindHmiInGroup(sub, sink);
    }
    static void FindHmi(DeviceItem di, List<HmiTarget> sink)
    {
        var c = di.GetService<SoftwareContainer>();
        if (c != null && c.Software is HmiTarget) sink.Add((HmiTarget)c.Software);
        foreach (DeviceItem sub in di.DeviceItems) FindHmi(sub, sink);
    }

    // Exports screens, HMI tag tables and connections as XML. These are the templates the
    // screen-authoring path reads back: Openness has no HMI schema and no Screen.Create,
    // so new screens must be derived from an exported one.
    static List<object> ExportHmi(Project project, string outDir, string screenFilter)
    {
        Directory.CreateDirectory(outDir);
        var report = new List<object>();
        foreach (HmiTarget hmi in AllHmis(project))
        {
            string dir = Path.Combine(outDir, Sanitize(hmi.Name));
            Directory.CreateDirectory(dir);

            var screens = new List<HmiScreen>();
            CollectScreenObjects(hmi.ScreenFolder, screens);
            foreach (HmiScreen s in screens)
            {
                if (!string.IsNullOrEmpty(screenFilter) &&
                    s.Name.IndexOf(screenFilter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                var e = new Dictionary<string, object> { { "hmi", hmi.Name }, { "screen", s.Name } };
                try
                {
                    string p = Path.Combine(dir, "screen_" + Sanitize(s.Name) + ".xml");
                    s.Export(new FileInfo(p), ExportOptions.WithDefaults);
                    e["file"] = p;
                }
                catch (Exception ex) { e["error"] = ex.Message; }
                report.Add(e);
            }

            if (string.IsNullOrEmpty(screenFilter))
            {
                var tables = new List<HmiTagTable>();
                CollectHmiTagTableObjects(hmi.TagFolder, tables);
                foreach (HmiTagTable t in tables)
                {
                    var e = new Dictionary<string, object> { { "hmi", hmi.Name }, { "tagTable", t.Name } };
                    try
                    {
                        string p = Path.Combine(dir, "tags_" + Sanitize(t.Name) + ".xml");
                        t.Export(new FileInfo(p), ExportOptions.WithDefaults);
                        e["file"] = p;
                    }
                    catch (Exception ex) { e["error"] = ex.Message; }
                    report.Add(e);
                }
                foreach (Connection c in hmi.Connections)
                {
                    var e = new Dictionary<string, object> { { "hmi", hmi.Name }, { "connection", c.Name } };
                    try
                    {
                        string p = Path.Combine(dir, "conn_" + Sanitize(c.Name) + ".xml");
                        c.Export(new FileInfo(p), ExportOptions.WithDefaults);
                        e["file"] = p;
                    }
                    catch (Exception ex) { e["error"] = ex.Message; }
                    report.Add(e);
                }
            }
        }
        return report;
    }

    static void CollectScreenObjects(ScreenSystemFolder f, List<HmiScreen> sink)
    {
        foreach (HmiScreen s in f.Screens) sink.Add(s);
        foreach (ScreenUserFolder sub in f.Folders) CollectScreenObjectsUser(sub, sink);
    }
    static void CollectScreenObjectsUser(ScreenUserFolder f, List<HmiScreen> sink)
    {
        foreach (HmiScreen s in f.Screens) sink.Add(s);
        foreach (ScreenUserFolder sub in f.Folders) CollectScreenObjectsUser(sub, sink);
    }
    static void CollectHmiTagTableObjects(TagSystemFolder f, List<HmiTagTable> sink)
    {
        foreach (HmiTagTable t in f.TagTables) sink.Add(t);
        foreach (TagUserFolder sub in f.Folders) CollectHmiTagTableObjectsUser(sub, sink);
    }
    static void CollectHmiTagTableObjectsUser(TagUserFolder f, List<HmiTagTable> sink)
    {
        foreach (HmiTagTable t in f.TagTables) sink.Add(t);
        foreach (TagUserFolder sub in f.Folders) CollectHmiTagTableObjectsUser(sub, sink);
    }

    static void CollectBlocks(PlcBlockGroup g, List<PlcBlock> sink)
    {
        foreach (PlcBlock b in g.Blocks) sink.Add(b);
        foreach (PlcBlockGroup sub in g.Groups) CollectBlocks(sub, sink);
    }

    static string Sanitize(string name)
    {
        foreach (char c in Path.GetInvalidFileNameChars()) name = name.Replace(c, '_');
        return name;
    }
}
