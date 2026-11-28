import http from 'node:http';
import { readFileSync, writeFileSync, renameSync, mkdirSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join, dirname } from 'node:path';
import { randomUUID } from 'node:crypto';

const root = dirname(fileURLToPath(import.meta.url));
const dataDir = process.env.MAINTENANCE_DATA_DIR || join(root, 'data');
mkdirSync(dataDir, {recursive:true});
const dbFile = join(dataDir, 'workbench.json');
const initial = {devices:[], samples:[], notes:[], settings:{software:'', controller:'', method:'unknown', notes:''}};
let db = existsSync(dbFile) ? JSON.parse(readFileSync(dbFile, 'utf8')) : initial;
function save(next) { writeFileSync(dbFile+'.tmp', JSON.stringify(next, null, 2), 'utf8'); renameSync(dbFile+'.tmp', dbFile); db = next; }
function check(ok, message) { if (!ok) throw new Error(message); }
function str(value, name, max=200, required=true) { check(typeof value === 'string', `${name}格式不正确`); const s=value.trim(); check((!required || s.length>0) && s.length<=max, `${name}不能为空或超过${max}字`); return s; }

export function parseCSV(text) {
  text = text.replace(/^\uFEFF/, '');
  const rows=[]; let row=[], cell='', quoted=false, afterQuote=false;
  for(let i=0;i<text.length;i++) {
    const c=text[i];
    if(quoted) { if(c==='"') { if(text[i+1]==='"'){cell+='"';i++;}else{quoted=false;afterQuote=true;} } else cell+=c; }
    else if(c===',') {row.push(cell);cell='';afterQuote=false;}
    else if(c==='\n'||c==='\r') { if(c==='\r'&&text[i+1]==='\n')i++; row.push(cell);if(row.some(v=>v.trim()))rows.push(row);row=[];cell='';afterQuote=false;}
    else if(c==='"') {check(cell===''&&!afterQuote,'CSV 引号格式错误');quoted=true;}
    else {check(!afterQuote,'CSV 引号后存在多余字符');cell+=c;}
  }
  check(!quoted,'CSV 存在未闭合的引号');row.push(cell);if(row.some(v=>v.trim()))rows.push(row);
  return rows;
}
export function validateImport(text, devices, existing) {
  const rows=parseCSV(text); const header=rows.shift();
  check(header?.join(',')==='device_id,timestamp,point,value,unit','表头应为 device_id,timestamp,point,value,unit');
  check(rows.length>0&&rows.length<=10000,'每次请导入 1–10000 行数据');
  const ids=new Set(devices.map(d=>d.id)); const keys=new Set(existing.map(s=>`${s.deviceId}|${s.timestamp}|${s.point}`));
  const units=new Map(existing.map(s=>[`${s.deviceId}|${s.point}`,s.unit]));
  let skipped=0; const samples=[];
  rows.forEach((r,i)=>{
    const line=`第 ${i+2} 行：`;check(r.length===5,line+'应有 5 列');
    const [id,time,point,value,unit]=r.map(v=>v.trim());
    check(ids.has(id),line+'设备编号不存在，请先添加设备');
    check(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})$/.test(time)&&Number.isFinite(Date.parse(time)),line+'时间需包含时区，例如 2026-09-28T08:00:00+08:00');
    const year=Number(time.slice(0,4)),month=Number(time.slice(5,7)),day=Number(time.slice(8,10));
    const leap=year%4===0&&(year%100!==0||year%400===0);
    check(month>=1&&month<=12&&day>=1&&day<=[31,leap?29:28,31,30,31,30,31,31,30,31,30,31][month-1]&&Number(time.slice(11,13))<24&&Number(time.slice(14,16))<60&&Number(time.slice(17,19))<60,line+'日期或时间无效');
    const timestamp=new Date(time).toISOString();
    check(point.length>0&&point.length<=80,line+'点位名称应为 1–80 字');
    check(value!==''&&Number.isFinite(Number(value)),line+'测量值必须为有限数字');
    check(unit.length>0&&unit.length<=20,line+'请填写单位（最多 20 字）');
    const unitKey=`${id}|${point}`;check(!units.has(unitKey)||units.get(unitKey)===unit,line+'同一设备点位的单位必须一致');units.set(unitKey,unit);
    const key=`${id}|${timestamp}|${point}`;
    if(keys.has(key)){skipped++;return;} keys.add(key);
    samples.push({deviceId:id,timestamp,point,value:Number(value),unit,source:'csv'});
  });
  check(existing.length+samples.length<=100000,'原型最多保存 10 万条测量值，请先备份或升级存储');
  return {samples,skipped};
}
const demoStart = Math.floor(Date.now()/3600000)*3600000;
function demo() {
  const devices=[{id:'DEMO-AHU08',name:'8号机组 · 示例',location:'机房位置待确认',model:'控制器型号待核实',notes:'仅用于演示，不代表现场配置。'}];
  const samples=[];
  for(let i=0;i<145;i++)for(const [point,unit,base,amp] of [['送风温度','°C',19,1.6],['回风温度','°C',26,1.1],['相对湿度','%',56,5]]){
    samples.push({deviceId:'DEMO-AHU08',timestamp:new Date(demoStart-(144-i)*600000).toISOString(),point,unit,value:Number((base+amp*Math.sin(i/11)+(i>98&&i<112?amp*1.5:0)).toFixed(1)),source:'demo'});
  }
  return {devices,samples,settings:db.settings,notes:[{id:'demo-note',deviceId:'DEMO-AHU08',phenomenon:'示例：送风温度出现一段上升',hypothesis:'运行工况变化，原因待核查',conclusion:'尚无已验证结论',status:'pending',createdAt:new Date(demoStart-3600000).toISOString()}],mode:'demo'};
}
function json(res,status,body){res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});res.end(JSON.stringify(body));}
async function body(req) { const chunks=[];let bytes=0;for await(const chunk of req){bytes+=chunk.length;check(bytes<=4000000,'请求过大，请使用小于 3 MB 的文件');chunks.push(chunk);}return JSON.parse(Buffer.concat(chunks).toString('utf8')); }
const staticFiles={'/':'index.html','/app.js':'app.js','/style.css':'style.css','/favicon.svg':'favicon.svg'};
export const server=http.createServer(async(req,res)=>{
  try{
    const host=req.headers.host;
    if(!/^127\.0\.0\.1:\d+$/.test(host||''))return json(res,403,{error:'请使用 127.0.0.1 本地地址访问'});
    const url=new URL(req.url,`http://${host}`);
    if(req.method==='GET'&&url.pathname==='/api/state')return json(res,200,url.searchParams.get('mode')==='demo'?demo():{...db,mode:'real'});
    if(req.method==='GET'&&url.pathname==='/api/export') {res.writeHead(200,{'Content-Type':'application/json; charset=utf-8','Content-Disposition':'attachment; filename="maintenance-backup.json"','Cache-Control':'no-store'});return res.end(JSON.stringify({...db,exportedAt:new Date().toISOString()},null,2));}
    if(req.method==='POST'&&url.pathname.startsWith('/api/')){
      check(!req.headers.origin||req.headers.origin===`http://${host}`,'请求来源不允许');
      check(req.headers['content-type']?.startsWith('application/json'),'请使用 JSON 请求');
      const b=await body(req);
      if(url.pathname==='/api/devices'){
        const d={id:str(b.id,'设备编号',60),name:str(b.name,'设备名称',100),location:str(b.location,'位置',100,false),model:str(b.model,'型号',100,false),notes:str(b.notes,'备注',1000,false)};
        check(/^[A-Za-z0-9_-]+$/.test(d.id),'设备编号只支持字母、数字、短横线和下划线');check(!db.devices.some(x=>x.id===d.id),'设备编号已存在');
        save({...db,devices:[...db.devices,d]});return json(res,201,d);
      }
      if(url.pathname==='/api/notes'){
        check(db.devices.some(d=>d.id===b.deviceId),'请先选择已登记的设备');
        const n={id:randomUUID(),deviceId:b.deviceId,phenomenon:str(b.phenomenon,'观察现象',2000),hypothesis:str(b.hypothesis,'怀疑原因',2000,false),conclusion:str(b.conclusion,'验证结论',2000,false),status:'pending',createdAt:new Date().toISOString()};
        save({...db,notes:[n,...db.notes]});return json(res,201,n);
      }
      if(url.pathname==='/api/notes/resolve'){
        const n=db.notes.find(x=>x.id===b.id);check(n,'记录不存在');const conclusion=str(b.conclusion,'验证结论',2000);
        save({...db,notes:db.notes.map(x=>x.id===b.id?{...x,conclusion,status:'resolved',resolvedAt:new Date().toISOString()}:x)});return json(res,200,{ok:true});
      }
      if(url.pathname==='/api/import'){
        check(typeof b.csv==='string','请提供 CSV 内容');check(Buffer.byteLength(b.csv,'utf8')<=3000000,'CSV 文件超过 3 MB');const result=validateImport(b.csv,db.devices,db.samples);
        save({...db,samples:[...db.samples,...result.samples].sort((a,b)=>a.timestamp.localeCompare(b.timestamp))});return json(res,200,{imported:result.samples.length,skipped:result.skipped});
      }
      if(url.pathname==='/api/settings'){
        check(['unknown','export','api','gateway'].includes(b.method),'接入方式无效');
        const settings={software:str(b.software,'监控软件',200,false),controller:str(b.controller,'控制器',200,false),method:b.method,notes:str(b.notes,'接入备注',3000,false)};
        save({...db,settings});return json(res,200,settings);
      }
      return json(res,404,{error:'接口不存在'});
    }
    if(req.method==='GET'&&staticFiles[url.pathname]){
      const f=staticFiles[url.pathname];const type=f.endsWith('.js')?'text/javascript':f.endsWith('.css')?'text/css':f.endsWith('.svg')?'image/svg+xml':'text/html';
      res.writeHead(200,{'Content-Type':type+'; charset=utf-8','Cache-Control':'no-cache','X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"});return res.end(readFileSync(join(root,'public',f)));
    }
    json(res,404,{error:'页面不存在'});
  }catch(e){json(res,400,{error:e instanceof SyntaxError?'内容格式不正确':e.message});}
});
if(process.argv[1]&&fileURLToPath(import.meta.url)===process.argv[1]){
  server.listen(Number(process.env.MAINTENANCE_PORT||8765),'127.0.0.1',()=>console.log(`维保工作台：http://127.0.0.1:${server.address().port}`));
}
