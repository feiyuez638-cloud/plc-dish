// Write side of TiaProbe: tag tables, tags, SCL/XML block import.
// Every write path runs only after BackupProject() has copied the whole project
// directory; the caller gets that path back so a bad apply is one copy away from undone.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Web.Script.Serialization;
using Siemens.Engineering;
using Siemens.Engineering.SW;
using Siemens.Engineering.SW.Blocks;
using Siemens.Engineering.SW.ExternalSources;
using Siemens.Engineering.SW.Tags;
using Siemens.Engineering.Hmi;

static partial class TiaProbe
{
    static string BackupProject(string projectPath)
    {
        string srcDir = Path.GetDirectoryName(projectPath);
        string dstDir = srcDir + ".backup-" + DateTime.Now.ToString("yyyyMMdd-HHmmss");
        Directory.CreateDirectory(dstDir);
        foreach (string dir in Directory.GetDirectories(srcDir, "*", SearchOption.AllDirectories))
            Directory.CreateDirectory(dir.Replace(srcDir, dstDir));
        foreach (string f in Directory.GetFiles(srcDir, "*", SearchOption.AllDirectories))
            File.Copy(f, f.Replace(srcDir, dstDir), true);
        return dstDir;
    }

    // --- tiny JSON plan reader -------------------------------------------------

    static Dictionary<string, object> ReadPlan(string planFile)
    {
        var js = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
        return js.Deserialize<Dictionary<string, object>>(File.ReadAllText(planFile, System.Text.Encoding.UTF8));
    }
    static string Str(Dictionary<string, object> d, string key)
    {
        object v; return d.TryGetValue(key, out v) && v != null ? v.ToString() : null;
    }
    static bool Bool(Dictionary<string, object> d, string key, bool dflt)
    {
        object v; if (!d.TryGetValue(key, out v) || v == null) return dflt;
        bool b; return bool.TryParse(v.ToString(), out b) ? b : dflt;
    }
    static List<string> StrArr(Dictionary<string, object> d, string key)
    {
        object v;
        if (!d.TryGetValue(key, out v) || v == null) return new List<string>();
        var list = v as System.Collections.ArrayList;
        if (list == null) return new List<string>();
        return list.Cast<object>().Where(o => o != null).Select(o => o.ToString()).ToList();
    }

    static List<Dictionary<string, object>> Arr(Dictionary<string, object> d, string key)
    {
        object v;
        if (!d.TryGetValue(key, out v) || v == null) return new List<Dictionary<string, object>>();
        var list = v as System.Collections.ArrayList;
        if (list == null) return new List<Dictionary<string, object>>();
        return list.Cast<object>().OfType<Dictionary<string, object>>().ToList();
    }

    // --- apply -----------------------------------------------------------------

    static Dictionary<string, object> Apply(Project project, string planFile)
    {
        var plan = ReadPlan(planFile);
        string plcName = Str(plan, "plc");
        var plcs = AllPlcs(project).ToList();
        if (plcs.Count == 0) throw new Exception("project has no PLC");
        PlcSoftware plc = plcName == null
            ? plcs[0]
            : plcs.FirstOrDefault(p => string.Equals(p.Name, plcName, StringComparison.OrdinalIgnoreCase));
        if (plc == null)
            throw new Exception("PLC '" + plcName + "' not found. Available: " + string.Join(", ", plcs.Select(p => p.Name)));

        var report = new Dictionary<string, object> { { "plc", plc.Name } };
        report["tagTables"] = ApplyTagTables(plc, Arr(plan, "tagTables"));
        report["sclSources"] = ApplySclSources(plc, Arr(plan, "sclSources"));
        report["blockXmls"] = ApplyBlockXmls(plc, Arr(plan, "blockXmls"));

        var screenXmls = Arr(plan, "screenXmls");
        var hmiTagXmls = Arr(plan, "hmiTagXmls");
        DeleteList = StrArr(plan, "deleteHmiTagTables");
        if (screenXmls.Count > 0 || hmiTagXmls.Count > 0 || DeleteList.Count > 0)
            report["hmi"] = ApplyHmi(project, Str(plan, "hmi"), screenXmls, hmiTagXmls);
        return report;
    }

    // Screens and HMI tags have no Create() in Openness - XML import is the only authoring
    // path, which is why these take file paths rather than object descriptions.
    static List<string> DeleteList = new List<string>();

    static Siemens.Engineering.Hmi.Tag.TagTable FindHmiTagTable(Siemens.Engineering.Hmi.Tag.TagSystemFolder f, string name)
    {
        foreach (Siemens.Engineering.Hmi.Tag.TagTable t in f.TagTables)
            if (string.Equals(t.Name, name, StringComparison.OrdinalIgnoreCase)) return t;
        foreach (Siemens.Engineering.Hmi.Tag.TagUserFolder sub in f.Folders)
        {
            var hit = FindHmiTagTableUser(sub, name);
            if (hit != null) return hit;
        }
        return null;
    }
    static Siemens.Engineering.Hmi.Tag.TagTable FindHmiTagTableUser(Siemens.Engineering.Hmi.Tag.TagUserFolder f, string name)
    {
        foreach (Siemens.Engineering.Hmi.Tag.TagTable t in f.TagTables)
            if (string.Equals(t.Name, name, StringComparison.OrdinalIgnoreCase)) return t;
        foreach (Siemens.Engineering.Hmi.Tag.TagUserFolder sub in f.Folders)
        {
            var hit = FindHmiTagTableUser(sub, name);
            if (hit != null) return hit;
        }
        return null;
    }

    static Dictionary<string, object> ApplyHmi(Project project, string hmiName,
        List<Dictionary<string, object>> screenXmls, List<Dictionary<string, object>> tagXmls)
    {
        var hmis = AllHmis(project).ToList();
        if (hmis.Count == 0) throw new Exception("project has no classic HMI target");
        var hmi = hmiName == null
            ? hmis[0]
            : hmis.FirstOrDefault(h => string.Equals(h.Name, hmiName, StringComparison.OrdinalIgnoreCase));
        if (hmi == null)
            throw new Exception("HMI '" + hmiName + "' not found. Available: " + string.Join(", ", hmis.Select(h => h.Name)));

        var report = new Dictionary<string, object> { { "hmi", hmi.Name } };

        // Deletions run first so a re-import of the same names does not collide:
        // HMI tag names are unique across the whole HMI target, not per table.
        var deleted = new List<object>();
        foreach (string name in DeleteList)
        {
            var e = new Dictionary<string, object> { { "tagTable", name } };
            try
            {
                var tt = FindHmiTagTable(hmi.TagFolder, name);
                if (tt == null) e["result"] = "not found";
                else { tt.Delete(); e["result"] = "deleted"; }
            }
            catch (Exception ex) { e["error"] = ex.Message; }
            deleted.Add(e);
        }
        if (deleted.Count > 0) report["deletedTagTables"] = deleted;

        var screenResults = new List<object>();
        foreach (var spec in screenXmls)
        {
            string file = Str(spec, "file");
            var e = new Dictionary<string, object> { { "file", file } };
            if (string.IsNullOrEmpty(file) || !File.Exists(file)) e["error"] = "screen xml not found";
            else
            {
                try
                {
                    var opts = Bool(spec, "override", true) ? ImportOptions.Override : ImportOptions.None;
                    var imported = hmi.ScreenFolder.Screens.Import(new FileInfo(file), opts);
                    e["imported"] = imported.Select(s => (object)s.Name).ToList();
                }
                catch (Exception ex)
                {
                    e["error"] = ex.Message;
                    if (ex.InnerException != null) e["inner"] = ex.InnerException.Message;
                }
            }
            screenResults.Add(e);
        }
        report["screens"] = screenResults;

        var tagResults = new List<object>();
        foreach (var spec in tagXmls)
        {
            string file = Str(spec, "file");
            var e = new Dictionary<string, object> { { "file", file } };
            if (string.IsNullOrEmpty(file) || !File.Exists(file)) e["error"] = "tag xml not found";
            else
            {
                try
                {
                    var opts = Bool(spec, "override", true) ? ImportOptions.Override : ImportOptions.None;
                    var imported = hmi.TagFolder.TagTables.Import(new FileInfo(file), opts);
                    e["imported"] = imported.Select(t => (object)t.Name).ToList();
                }
                catch (Exception ex)
                {
                    e["error"] = ex.Message;
                    if (ex.InnerException != null) e["inner"] = ex.InnerException.Message;
                }
            }
            tagResults.Add(e);
        }
        report["tagTables"] = tagResults;
        return report;
    }

    static List<object> ApplyTagTables(PlcSoftware plc, List<Dictionary<string, object>> specs)
    {
        var outp = new List<object>();
        foreach (var spec in specs)
        {
            string tableName = Str(spec, "name");
            if (string.IsNullOrEmpty(tableName)) continue;
            var entry = new Dictionary<string, object> { { "table", tableName } };
            try
            {
                PlcTagTable table = plc.TagTableGroup.TagTables.Find(tableName);
                if (table == null)
                {
                    table = plc.TagTableGroup.TagTables.Create(tableName);
                    entry["created"] = true;
                }
                else entry["created"] = false;

                var added = new List<object>();
                var skipped = new List<object>();
                foreach (var t in Arr(spec, "tags"))
                {
                    string name = Str(t, "name");
                    string dataType = Str(t, "dataType");
                    string address = Str(t, "address");
                    if (string.IsNullOrEmpty(name)) continue;
                    if (table.Tags.Find(name) != null)
                    {
                        skipped.Add(new Dictionary<string, object> { { "name", name }, { "reason", "already exists" } });
                        continue;
                    }
                    try
                    {
                        PlcTag tag = string.IsNullOrEmpty(dataType) || string.IsNullOrEmpty(address)
                            ? table.Tags.Create(name)
                            : table.Tags.Create(name, dataType, address);
                        string comment = Str(t, "comment");
                        if (!string.IsNullOrEmpty(comment)) SetComment(tag.Comment, comment);
                        added.Add(new Dictionary<string, object> {
                            { "name", name }, { "dataType", dataType }, { "address", address } });
                    }
                    catch (Exception ex)
                    {
                        skipped.Add(new Dictionary<string, object> { { "name", name }, { "reason", ex.Message } });
                    }
                }
                entry["added"] = added;
                entry["addedCount"] = added.Count;
                entry["skipped"] = skipped;
            }
            catch (Exception ex) { entry["error"] = ex.Message; }
            outp.Add(entry);
        }
        return outp;
    }

    // MultilingualText has no Create for its items - the project languages decide what
    // exists, so we write into whatever items are already there.
    static void SetComment(MultilingualText text, string value)
    {
        try { foreach (MultilingualTextItem item in text.Items) item.Text = value; }
        catch { /* comment is best-effort; never fail a tag over it */ }
    }

    // TIA reads a BOM-less source with the system ANSI codepage, so a UTF-8 file with
    // Chinese identifiers arrives mojibake'd and the import fails on syntax. UTF-8 + BOM
    // and GBK both import correctly; adding the BOM is the non-lossy fix.
    static string EnsureDecodableEncoding(string file)
    {
        byte[] bytes = File.ReadAllBytes(file);
        bool hasBom = bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF;
        if (hasBom) return file;
        bool allAscii = bytes.All(b => b < 0x80);
        if (allAscii) return file;

        string tmp = Path.Combine(Path.GetTempPath(),
            "tiaprobe_" + Guid.NewGuid().ToString("N").Substring(0, 8) + Path.GetExtension(file));
        File.WriteAllText(tmp, new System.Text.UTF8Encoding(false).GetString(bytes),
            new System.Text.UTF8Encoding(true));
        return tmp;
    }

    static List<object> ApplySclSources(PlcSoftware plc, List<Dictionary<string, object>> specs)
    {
        var outp = new List<object>();
        foreach (var spec in specs)
        {
            string file = Str(spec, "file");
            var entry = new Dictionary<string, object> { { "file", file } };
            if (string.IsNullOrEmpty(file) || !File.Exists(file))
            {
                entry["error"] = "source file not found";
                outp.Add(entry); continue;
            }
            string sourceName = Str(spec, "name") ?? Path.GetFileNameWithoutExtension(file);
            string groupName = Str(spec, "group");
            bool keepSource = Bool(spec, "keepSource", false);
            try
            {
                string importFile = EnsureDecodableEncoding(file);
                if (importFile != file) entry["reencoded"] = "added UTF-8 BOM";

                var before = new List<PlcBlock>();
                CollectBlocks(plc.BlockGroup, before);

                PlcExternalSource existing = plc.ExternalSourceGroup.ExternalSources.Find(sourceName);
                if (existing != null) existing.Delete();
                PlcExternalSource src = plc.ExternalSourceGroup.ExternalSources.CreateFromFile(sourceName, importFile);

                if (string.IsNullOrEmpty(groupName)) src.GenerateBlocksFromSource();
                else
                {
                    PlcBlockUserGroup grp = plc.BlockGroup.Groups.Find(groupName)
                                            ?? plc.BlockGroup.Groups.Create(groupName);
                    src.GenerateBlocksFromSource(grp, GenerateBlockOption.None);
                }
                if (!keepSource) src.Delete();

                var after = new List<PlcBlock>();
                CollectBlocks(plc.BlockGroup, after);
                var beforeNames = new HashSet<string>(before.Select(b => b.Name));
                entry["generated"] = after.Where(b => !beforeNames.Contains(b.Name))
                    .Select(b => (object)new Dictionary<string, object> {
                        { "name", b.Name }, { "kind", b.GetType().Name },
                        { "language", b.ProgrammingLanguage.ToString() }, { "number", b.Number } }).ToList();
                entry["group"] = groupName;
                entry["sourceKept"] = keepSource;
            }
            catch (Exception ex)
            {
                entry["error"] = ex.Message;
                if (ex.InnerException != null) entry["inner"] = ex.InnerException.Message;
            }
            outp.Add(entry);
        }
        return outp;
    }

    static List<object> ApplyBlockXmls(PlcSoftware plc, List<Dictionary<string, object>> specs)
    {
        var outp = new List<object>();
        foreach (var spec in specs)
        {
            string file = Str(spec, "file");
            var entry = new Dictionary<string, object> { { "file", file } };
            if (string.IsNullOrEmpty(file) || !File.Exists(file))
            {
                entry["error"] = "xml file not found";
                outp.Add(entry); continue;
            }
            try
            {
                ImportOptions opts = Bool(spec, "override", false) ? ImportOptions.Override : ImportOptions.None;
                string groupName = Str(spec, "group");
                PlcBlockGroup target = plc.BlockGroup;
                if (!string.IsNullOrEmpty(groupName))
                    target = plc.BlockGroup.Groups.Find(groupName) ?? plc.BlockGroup.Groups.Create(groupName);

                IList<PlcBlock> imported = target.Blocks.Import(new FileInfo(file), opts);
                entry["imported"] = imported.Select(b => (object)new Dictionary<string, object> {
                    { "name", b.Name }, { "kind", b.GetType().Name },
                    { "language", b.ProgrammingLanguage.ToString() }, { "number", b.Number } }).ToList();
            }
            catch (Exception ex)
            {
                entry["error"] = ex.Message;
                if (ex.InnerException != null) entry["inner"] = ex.InnerException.Message;
            }
            outp.Add(entry);
        }
        return outp;
    }
}
