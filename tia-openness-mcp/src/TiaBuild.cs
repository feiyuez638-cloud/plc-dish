// Compile and read offline interface configuration.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Siemens.Engineering;
using Siemens.Engineering.Compiler;
using Siemens.Engineering.Connection;
using Siemens.Engineering.Download;
using Siemens.Engineering.Download.Configurations;
using Siemens.Engineering.HW;
using Siemens.Engineering.HW.Features;
using Siemens.Engineering.SW;
using Siemens.Engineering.Hmi;

static partial class TiaProbe
{
    // --- compile ---------------------------------------------------------------

    static List<object> Compile(Project project, string filter)
    {
        var results = new List<object>();
        foreach (var target in CompileTargets(project))
        {
            string name = target.Key;
            if (!string.IsNullOrEmpty(filter) && name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
            var entry = new Dictionary<string, object> { { "target", name } };
            try
            {
                ICompilable c = target.Value.GetService<ICompilable>();
                if (c == null) { entry["skipped"] = "not compilable"; results.Add(entry); continue; }
                CompilerResult r = c.Compile();
                entry["state"] = r.State.ToString();
                entry["errors"] = r.ErrorCount;
                entry["warnings"] = r.WarningCount;
                var msgs = new List<object>();
                FlattenMessages(r.Messages, msgs, 0);
                entry["messages"] = msgs;
            }
            catch (Exception ex)
            {
                entry["error"] = ex.Message;
                if (ex.InnerException != null) entry["inner"] = ex.InnerException.Message;
            }
            results.Add(entry);
        }
        return results;
    }

    static Dictionary<string, IEngineeringServiceProvider> CompileTargets(Project project)
    {
        var map = new Dictionary<string, IEngineeringServiceProvider>();
        foreach (PlcSoftware p in AllPlcs(project)) if (!map.ContainsKey(p.Name)) map[p.Name] = p;
        foreach (HmiTarget h in AllHmis(project)) if (!map.ContainsKey(h.Name)) map[h.Name] = h;
        return map;
    }

    // Compiler messages nest arbitrarily deep; flatten with a depth marker so the caller
    // sees which block a given error belongs to without walking a tree.
    static void FlattenMessages(CompilerResultMessageComposition msgs, List<object> sink, int depth)
    {
        if (msgs == null || depth > 6) return;
        foreach (CompilerResultMessage m in msgs)
        {
            // Success rows are noise once the counts are already reported.
            if (m.State != CompilerResultState.Error && m.State != CompilerResultState.Warning && depth > 0) continue;
            sink.Add(new Dictionary<string, object> {
                { "depth", depth }, { "state", m.State.ToString() }, { "path", m.Path },
                { "description", m.Description }, { "errors", m.ErrorCount }, { "warnings", m.WarningCount },
            });
            FlattenMessages(m.Messages, sink, depth + 1);
        }
    }

    // --- connection discovery --------------------------------------------------

    static List<object> ListInterfaces(Project project)
    {
        var outp = new List<object>();
        foreach (Device dev in project.Devices) CollectDownloadable(dev, outp);
        foreach (DeviceUserGroup g in project.DeviceGroups) CollectDownloadableGroup(g, outp);
        return outp;
    }
    static void CollectDownloadableGroup(DeviceUserGroup g, List<object> sink)
    {
        foreach (Device d in g.Devices) CollectDownloadable(d, sink);
        foreach (DeviceUserGroup sub in g.Groups) CollectDownloadableGroup(sub, sink);
    }
    static void CollectDownloadable(Device dev, List<object> sink)
    {
        foreach (DeviceItem di in AllItems(dev))
        {
            DownloadProvider dp = null;
            try { dp = di.GetService<DownloadProvider>(); } catch { }
            if (dp == null) continue;

            // Most of this tree is lazily built by TIA and any level can come back null
            // for a device that has never been configured online. Probe defensively.
            var entry = new Dictionary<string, object> { { "device", dev.Name }, { "deviceItem", di.Name } };
            ConnectionConfiguration conf = null;
            try { conf = dp.Configuration; } catch (Exception ex) { entry["configurationError"] = ex.Message; }
            if (conf == null) { entry["modes"] = new List<object>(); sink.Add(entry); continue; }
            try { entry["configured"] = conf.IsConfigured; } catch { }

            var modes = new List<object>();
            try
            {
                foreach (ConfigurationMode mode in conf.Modes)
                {
                    var pcIfaces = new List<object>();
                    try
                    {
                        foreach (ConfigurationPcInterface pc in mode.PcInterfaces)
                        {
                            var pcd = new Dictionary<string, object> { { "name", pc.Name }, { "number", pc.Number } };
                            try
                            {
                                pcd["targetInterfaces"] = pc.TargetInterfaces.Select(t => (object)new Dictionary<string, object> {
                                    { "name", t.Name },
                                    { "addresses", SafeAddresses(t) } }).ToList();
                            }
                            catch (Exception ex) { pcd["targetInterfacesError"] = ex.Message; }
                            try { pcd["subnets"] = pc.Subnets.Select(s => (object)s.Name).ToList(); }
                            catch (Exception ex) { pcd["subnetsError"] = ex.Message; }
                            pcIfaces.Add(pcd);
                        }
                    }
                    catch (Exception ex) { pcIfaces.Add(new Dictionary<string, object> { { "error", ex.Message } }); }
                    modes.Add(new Dictionary<string, object> { { "mode", mode.Name }, { "pcInterfaces", pcIfaces } });
                }
            }
            catch (Exception ex) { entry["modesError"] = ex.Message; }
            entry["modes"] = modes;
            sink.Add(entry);
        }
    }
    static List<object> SafeAddresses(ConfigurationTargetInterface t)
    {
        var outp = new List<object>();
        try { foreach (ConfigurationAddress a in t.Addresses) outp.Add(a.Address ?? a.Name); }
        catch { }
        return outp;
    }

    static IEnumerable<DeviceItem> AllItems(Device dev)
    {
        var all = new List<DeviceItem>();
        foreach (DeviceItem di in dev.DeviceItems) Walk(di, all);
        return all;
    }
    static void Walk(DeviceItem di, List<DeviceItem> sink)
    {
        sink.Add(di);
        foreach (DeviceItem sub in di.DeviceItems) Walk(sub, sink);
    }

}
