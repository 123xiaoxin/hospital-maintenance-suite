import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

const dir=mkdtempSync(join(tmpdir(),'maintenance-test-'));
process.env.MAINTENANCE_DATA_DIR=dir;
const {server,validateImport,parseCSV}=await import('../server.mjs');
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
after(()=>new Promise(resolve=>server.close(resolve)));
const origin=`http://127.0.0.1:${server.address().port}`;
const header='device_id,timestamp,point,value,unit\n';
const row='AHU-08,2026-09-28T08:00:00+08:00,送风温度,19.5,°C\n';
async function request(path,data,extra={}){const r=await fetch(origin+'/api/'+path,data?{method:'POST',headers:{'Content-Type':'application/json',...extra},body:JSON.stringify(data)}:{});return {status:r.status,data:await r.json()};}

test('CSV preserves quoted fields and rejects malformed input',()=>{
  assert.deepEqual(parseCSV('a,"b,c","d""e"\r\n'),[['a','b,c','d"e']]);
  assert.throws(()=>parseCSV('a,"unclosed'));
  assert.throws(()=>validateImport(header+row,[],[]),/设备编号不存在/);
  assert.throws(()=>validateImport(header+row.replace('19.5','NaN'),[{id:'AHU-08'}],[]),/有限数字/);
  assert.throws(()=>validateImport(header+row.replace('+08:00',''),[{id:'AHU-08'}],[]),/时区/);
  assert.throws(()=>validateImport(header+row.replace('2026-09-28','2026-02-30'),[{id:'AHU-08'}],[]),/日期或时间无效/);
  assert.throws(()=>validateImport(header+row+row.replace('°C','°F'),[{id:'AHU-08'}],[]),/单位必须一致/);
});

test('real workflow is persisted, imports atomic, demo isolated, notes verified',async()=>{
  assert.equal((await request('state')).data.devices.length,0);
  const d=await request('devices',{id:'AHU-08',name:'8号机组',location:'',model:'',notes:''});assert.equal(d.status,201);
  assert.equal((await request('devices',d.data)).status,400);
  const failed=await request('import',{csv:header+row+row.replace('19.5','oops')});assert.equal(failed.status,400);
  assert.equal((await request('state')).data.samples.length,0);
  assert.deepEqual((await request('import',{csv:header+row+row})).data,{imported:1,skipped:1});
  assert.deepEqual((await request('import',{csv:header+row.replace('2026-09-28T08:00:00+08:00','2026-09-28T00:00:00Z')})).data,{imported:0,skipped:1});
  const note=await request('notes',{deviceId:d.data.id,phenomenon:'通讯中断',hypothesis:'待查',conclusion:''});assert.equal(note.status,201);
  assert.equal((await request('notes/resolve',{id:note.data.id,conclusion:''})).status,400);
  assert.equal((await request('notes/resolve',{id:note.data.id,conclusion:'测试验证结论'})).status,200);
  const real=(await request('state')).data;assert.equal(real.notes[0].status,'resolved');assert.equal(real.samples.length,1);
  assert.equal((await request('state?mode=demo')).data.devices[0].id,'DEMO-AHU08');
  const disk=JSON.parse(readFileSync(join(dir,'workbench.json'),'utf8'));assert.equal(disk.samples.length,1);assert.equal(disk.notes[0].conclusion,'测试验证结论');
  assert.equal((await request('devices',{id:'BAD',name:'bad',location:'',model:'',notes:''},{Origin:'https://example.com'})).status,400);
});
