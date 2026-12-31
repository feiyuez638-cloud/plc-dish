#!/usr/bin/env node
// Offline project MCP bridge (tia_apply writes changes) to TIA Portal V21 via Openness.
// Zero dependencies: MCP stdio transport is newline-delimited JSON-RPC, which is
// short enough to implement directly and avoids pulling an SDK into the runtime.
'use strict';

const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const EXE = path.join(__dirname, 'bin', 'TiaProbe.exe');
const PROJECT_ROOTS = (process.env.TIA_PROJECT_ROOTS || '').split(';').filter(Boolean);
const PROBE_TIMEOUT_MS = Number(process.env.TIA_PROBE_TIMEOUT_MS || 300000);

// --- probe invocation -------------------------------------------------------

function runProbe(args) {
  return new Promise((resolve, reject) => {
    if (!fs.existsSync(EXE)) {
      return reject(new Error(`TiaProbe.exe not built. Run build.ps1 first. Expected at ${EXE}`));
    }
    const child = spawn(EXE, args, { windowsHide: true });
    let out = '', err = '';
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`TiaProbe timed out after ${PROBE_TIMEOUT_MS}ms (cold TIA start can take ~20s; a hung Portal takes longer)`));
    }, PROBE_TIMEOUT_MS);

    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', d => { out += d; });
    child.stderr.on('data', d => { err += d; });
    child.on('error', e => { clearTimeout(timer); reject(e); });
    child.on('close', code => {
      clearTimeout(timer);
      const trimmed = out.trim();
      if (!trimmed) return reject(new Error(`TiaProbe exited ${code} with no output. stderr: ${err.trim() || '(empty)'}`));
      try { resolve(JSON.parse(trimmed)); }
      catch (e) { reject(new Error(`TiaProbe returned non-JSON (exit ${code}): ${trimmed.slice(0, 800)}`)); }
    });
  });
}

// --- project discovery (pure filesystem, no Portal needed) ------------------

const PROJECT_EXT = /\.(ap|zap)\d+$/i;

const SCAN_CEILING = 5000; // guard against a pathological tree, not the user's limit

// Scans the whole tree before sorting: truncating during the walk would return
// "the first N found" rather than "the N most recent".
function findProjects(roots, limit) {
  const hits = [];
  const seen = new Set();
  const walk = (dir, depth) => {
    if (hits.length >= SCAN_CEILING || depth > 8) return;
    let entries;
    try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
    for (const e of entries) {
      if (hits.length >= SCAN_CEILING) return;
      const full = path.join(dir, e.name);
      if (e.isDirectory()) {
        // TIA scatters large generated trees under these; nothing to find inside.
        if (/^(System|AdditionalFiles|IM|Logs|TMP|UserFiles|XRef)$/i.test(e.name)) continue;
        walk(full, depth + 1);
      } else if (PROJECT_EXT.test(e.name) && !seen.has(full)) {
        seen.add(full);
        let st; try { st = fs.statSync(full); } catch { continue; }
        hits.push({ path: full, sizeBytes: st.size, modified: st.mtime.toISOString() });
      }
    }
  };
  for (const r of roots) walk(r, 0);
  hits.sort((a, b) => b.modified.localeCompare(a.modified));
  return { total: hits.length, projects: hits.slice(0, limit) };
}

// --- tools ------------------------------------------------------------------

// Constraints learned the hard way on 2026-08-07. They live in the tool descriptions
// rather than in docs because a description is guaranteed to be read at call time.
const LOCKING = 'LOCKING: opens the project exclusively (Primary) — fails if that project ' +
  'is open in the TIA Portal GUI. Ask the user to close it first. Read-only tools ' +
  '(overview/blocks/tags/hmi) are also blocked by a GUI-held project: Openness cannot ' +
  'attach to a project TIA already has open, in any mode.';

const TOOLS = [
  {
    name: 'tia_find_projects',
    description: 'List TIA Portal project files (.ap21/.ap18/.zap*) found on disk, newest first. Pure filesystem scan — does not start TIA Portal, returns instantly. Use this to locate a project before calling the other tools.',
    inputSchema: {
      type: 'object',
      properties: {
        roots: { type: 'array', items: { type: 'string' }, description: `Directories to scan. Defaults to ${PROJECT_ROOTS.join(', ')}` },
        limit: { type: 'number', description: 'Max results (default 100)' },
      },
    },
  },
  {
    name: 'tia_instances',
    description: 'List currently running TIA Portal instances (pid, mode, which project each has open). Fast, does not start a new instance.',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'tia_overview',
    description: 'Open a project read-only and return its structure: devices, PLCs, block-group tree with block names/languages/numbers, tag-table count, subnets. Starts a headless TIA Portal — expect ~20s. Fails with "already opened by user" if the project is open in the TIA GUI.',
    inputSchema: {
      type: 'object',
      properties: { project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' } },
      required: ['project'],
    },
  },
  {
    name: 'tia_blocks',
    description: 'Like tia_overview but with full per-block detail: title, comment, header author/version, modified and code-modified timestamps, work memory, know-how-protection flag, plus PLC user data types. Read-only, ~20s.',
    inputSchema: {
      type: 'object',
      properties: { project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' } },
      required: ['project'],
    },
  },
  {
    name: 'tia_tags',
    description: 'Dump every PLC tag table with each tag name, data type, logical address (%I0.0 etc) and comment. Read-only, ~20s.',
    inputSchema: {
      type: 'object',
      properties: { project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' } },
      required: ['project'],
    },
  },
  {
    name: 'tia_export',
    description: 'Export blocks to files: Openness XML for every block, plus readable SCL/AWL source ' +
      'for blocks written in SCL or STL. LAD/FBD/GRAPH blocks have NO textual form — for those the XML ' +
      'is the only representation, do not expect .scl output. Know-how-protected blocks are skipped and ' +
      'reported. Writes only into outDir; the project is never modified and the response carries the ' +
      'project file stamp before/after as proof. ' + LOCKING,
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' },
        outDir: { type: 'string', description: 'Directory to write exports into (created if missing)' },
        blockFilter: { type: 'string', description: 'Optional case-insensitive substring; only blocks whose name contains it are exported. Omit to export everything.' },
      },
      required: ['project', 'outDir'],
    },
  },
  {
    name: 'tia_hmi',
    description: 'Read the HMI side (classic WinCC targets): screen list with folder paths, HMI tag tables ' +
      'with every tag, and connections. Read-only, ~30s. ' +
      'KNOWN LIMIT: on a PC-station running WinCC RT Advanced, connections come back EMPTY even though ' +
      'tags reference one (e.g. "HMI_连接_2") — the connection is defined at the device-configuration ' +
      'layer and Openness cannot see it. Consequence: newly imported HMI tags cannot resolve their PLC ' +
      'symbol and compile fails with "Invalid symbol assignment". Bind screen widgets to tags that ALREADY ' +
      'exist instead of creating new ones.',
    inputSchema: {
      type: 'object',
      properties: { project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' } },
      required: ['project'],
    },
  },
  {
    name: 'tia_export_hmi',
    description: 'Export HMI screens, tag tables and connections as XML. These files are the ONLY way to ' +
      'author screens: Openness has no Screen.Create and ships no HMI schema, so a new screen must be ' +
      'written by imitating an exported one. Screen XML shape: Document > Hmi.Screen.Screen > AttributeList ' +
      '(Name/Number/Width/Height) + ObjectList > Hmi.Screen.ScreenLayer > ObjectList > widgets ' +
      '(Hmi.Screen.TextField / Button / IOField / Rectangle / Circle). Widget text goes in a MultilingualText ' +
      'with XML-escaped "<body><p>text</p></body>". A widget binds to a tag via Hmi.Screen.Property ' +
      '(Name=ProcessValue) > Hmi.Dynamic.TagConnectionDynamic > LinkList > Tag TargetID="@OpenLink". ' +
      'Element IDs are hex and must be unique within the file. ' + LOCKING,
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' },
        outDir: { type: 'string', description: 'Directory to write exports into (created if missing)' },
        screenFilter: { type: 'string', description: 'Optional case-insensitive substring on screen name. Omit to export screens + tag tables + connections.' },
      },
      required: ['project', 'outDir'],
    },
  },
  {
    name: 'tia_apply',
    description: 'WRITE to a project from a plan file. Copies the whole project directory to a timestamped ' +
      'backup first and returns that path; the project is saved on success. Plan is JSON with any of: ' +
      '{plc, tagTables:[{name,tags:[{name,dataType,address,comment}]}], ' +
      'sclSources:[{file,group,keepSource}], blockXmls:[{file,group,override}], ' +
      'hmi, screenXmls:[{file,override}], hmiTagXmls:[{file,override}], deleteHmiTagTables:[name]}. ' +
      'NOTES: SCL files with non-ASCII identifiers are re-encoded to UTF-8-with-BOM automatically — ' +
      'TIA reads a BOM-less file as system ANSI and the import dies on mangled Chinese. ' +
      'HMI tag names must be unique across the WHOLE HMI target, not per table, and one duplicate ' +
      'aborts the entire table import. Existing PLC tags are skipped, not overwritten. ' + LOCKING,
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' },
        planFile: { type: 'string', description: 'Path to the JSON plan file described above' },
      },
      required: ['project', 'planFile'],
    },
  },
  {
    name: 'tia_compile',
    description: 'Compile PLCs and HMI targets. Returns per-target state (Success/Information/Warning/Error), ' +
      'error and warning counts, and a flattened message list where each row carries path + description — ' +
      'the path is the object tree (device > software > block > line) so a failure can be traced without ' +
      'reopening the project. Run this after every tia_apply: an import can succeed and still leave the ' +
      'project uncompilable. ~35s for a mid-size project. ' + LOCKING,
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' },
        target: { type: 'string', description: 'Optional case-insensitive substring to compile only matching PLC/HMI targets' },
      },
      required: ['project'],
    },
  },
  {
    name: 'tia_interfaces',
    description: 'Read interface configuration from the local project without scanning devices. ' + LOCKING,
    inputSchema: {
      type: 'object',
      properties: {
        project: { type: 'string', description: 'Full path to the .ap21/.ap18 file' },
      },
      required: ['project'],
    },
  },
];

async function callTool(name, args) {
  args = args || {};
  switch (name) {
    case 'tia_find_projects': {
      const roots = Array.isArray(args.roots) && args.roots.length ? args.roots : PROJECT_ROOTS;
      const limit = Number(args.limit) > 0 ? Number(args.limit) : 100;
      const { total, projects } = findProjects(roots, limit);
      return { ok: true, scannedRoots: roots, totalFound: total, returned: projects.length, projects };
    }
    case 'tia_instances':
      return runProbe(['instances']);
    case 'tia_overview':
      return runProbe(['overview', requireStr(args.project, 'project')]);
    case 'tia_blocks':
      return runProbe(['blocks', requireStr(args.project, 'project')]);
    case 'tia_tags':
      return runProbe(['tags', requireStr(args.project, 'project')]);
    case 'tia_export': {
      const a = ['export', requireStr(args.project, 'project'), requireStr(args.outDir, 'outDir')];
      if (args.blockFilter) a.push(String(args.blockFilter));
      return runProbe(a);
    }
    case 'tia_hmi':
      return runProbe(['hmi', requireStr(args.project, 'project')]);
    case 'tia_export_hmi': {
      const a = ['export-hmi', requireStr(args.project, 'project'), requireStr(args.outDir, 'outDir')];
      if (args.screenFilter) a.push(String(args.screenFilter));
      return runProbe(a);
    }
    case 'tia_apply':
      if (process.env.TIA_ENABLE_APPLY !== '1') throw new Error('tia_apply disabled by default; use an offline project copy');
      return runProbe(['apply', requireStr(args.project, 'project'), requireStr(args.planFile, 'planFile')]);
    case 'tia_compile': {
      const a = ['compile', requireStr(args.project, 'project')];
      if (args.target) a.push(String(args.target));
      return runProbe(a);
    }
    case 'tia_interfaces': {
      const a = ['interfaces', requireStr(args.project, 'project')];
      return runProbe(a);
    }
    default:
      throw new Error(`unknown tool: ${name}`);
  }
}

function requireStr(v, label) {
  if (typeof v !== 'string' || !v.trim()) throw new Error(`missing required argument: ${label}`);
  return v;
}

// --- JSON-RPC over stdio ----------------------------------------------------

const PROTOCOL_VERSION = '2024-11-05';

function send(msg) { process.stdout.write(JSON.stringify(msg) + '\n'); }
function reply(id, result) { send({ jsonrpc: '2.0', id, result }); }
function replyError(id, code, message) { send({ jsonrpc: '2.0', id, error: { code, message } }); }

async function handle(msg) {
  const { id, method, params } = msg;
  if (method === 'initialize') {
    const requested = params && params.protocolVersion;
    return reply(id, {
      protocolVersion: requested || PROTOCOL_VERSION,
      capabilities: { tools: {} },
      serverInfo: { name: 'tia-openness', version: '0.1.0' },
    });
  }
  if (method === 'notifications/initialized' || method === 'initialized') return;
  if (method === 'ping') return reply(id, {});
  if (method === 'tools/list') return reply(id, { tools: TOOLS });
  if (method === 'tools/call') {
    const toolName = params && params.name;
    try {
      const result = await callTool(toolName, params && params.arguments);
      return reply(id, { content: [{ type: 'text', text: JSON.stringify(result, null, 2) }] });
    } catch (e) {
      return reply(id, { content: [{ type: 'text', text: `ERROR: ${e.message}` }], isError: true });
    }
  }
  if (id !== undefined) replyError(id, -32601, `method not found: ${method}`);
}

let buffer = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => {
  buffer += chunk;
  let nl;
  while ((nl = buffer.indexOf('\n')) >= 0) {
    const line = buffer.slice(0, nl).trim();
    buffer = buffer.slice(nl + 1);
    if (!line) continue;
    let msg;
    try { msg = JSON.parse(line); }
    catch { continue; }
    Promise.resolve(handle(msg)).catch(e => {
      if (msg && msg.id !== undefined) replyError(msg.id, -32603, e.message);
    });
  }
});
process.stdin.on('end', () => process.exit(0));
