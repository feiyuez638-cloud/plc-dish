'use strict';
const {spawnSync} = require('node:child_process');
const assert = require('node:assert/strict');
const requests = [
  ['initialize', {}],
  ['tools/list', {}],
  ['tools/call', {name:'tia_apply', arguments:{}}],
  ['tools/call', {name:'tia_find_projects', arguments:{}}],
  ['tools/call', {name:'nonexistent', arguments:{}}]
];
const input = requests.map(([method,params],id) =>
  JSON.stringify({jsonrpc:'2.0',id,method,params})).join('\n')+'\n';
const run = spawnSync(process.execPath,['server.js'],{
  cwd:__dirname,input,encoding:'utf8',timeout:5000,
  env:{...process.env,TIA_ENABLE_APPLY:'0',TIA_PROJECT_ROOTS:''}
});
assert.equal(run.status,0,run.stderr);
const responses = new Map(run.stdout.trim().split('\n').map(line=>{
  const msg=JSON.parse(line);
  return [msg.id,msg.result];
}));
assert.equal(responses.size,5);
assert.equal(responses.get(0).serverInfo.name,'tia-openness');
const tools=responses.get(1).tools;
assert.equal(tools.length,11);
assert.equal(new Set(tools.map(t=>t.name)).size,11);
assert.ok(tools.every(t=>t.inputSchema.type==='object'));
assert.match(responses.get(2).content[0].text,/disabled by default/);
assert.ok(!responses.get(3).isError);
assert.equal(responses.get(4).isError,true);
console.log('PASS: 5 JSON-RPC requests, 11 distinct tools, no TIA process required');
