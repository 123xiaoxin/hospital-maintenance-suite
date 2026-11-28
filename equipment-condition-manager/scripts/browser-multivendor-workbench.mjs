import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdirSync,mkdtempSync,writeFileSync} from 'node:fs';
import {join,dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawn,execFileSync} from 'node:child_process';
import net from 'node:net';

const root=dirname(dirname(fileURLToPath(import.meta.url))),workspace=dirname(root),workbench=join(workspace,'wechat-maintenance-monitor');
const {chromium}=createRequire(join(workspace,'maintenance-app','package.json'))('@playwright/test');
const tempRoot=join(root,'.test-temp');mkdirSync(tempRoot,{recursive:true});
const temp=mkdtempSync(join(tempRoot,'ecm-workbench-multivendor-')),db=join(temp,'ecm.sqlite3'),workDb=join(temp,'records.sqlite3');
const artifact=join(root,'artifacts','multivendor-workbench-'+new Date().toISOString().replace(/[:.]/g,'-'));mkdirSync(artifact,{recursive:true});
const checks=[],errors=[],consoleErrors=[],requests=[],processes=[],delay=ms=>new Promise(r=>setTimeout(r,ms));
const environment={...process.env,PYTHONUTF8:'1',TEMP:tempRoot,TMP:tempRoot};
async function allocate(){const server=net.createServer();await new Promise(r=>server.listen(0,'127.0.0.1',r));const p=server.address().port;await new Promise(r=>server.close(r));assert.ok(![8766,8767].includes(p));return p;}
const ecmPort=await allocate(),workPort=await allocate(),ecmUrl=`http://127.0.0.1:${ecmPort}`,workUrl=`http://127.0.0.1:${workPort}`;
let browser,page,ecm,work,token,point;
function start(kind){const process=spawn('python',kind==='ecm'?['-m','ecm.server','--port',String(ecmPort),'--db',db]:['server.py','--port',String(workPort),'--db',workDb],{cwd:kind==='ecm'?root:workbench,env:{...environment,...(kind==='workbench'?{ECM_ENABLED:'true',ECM_API_URL:ecmUrl}:{})},windowsHide:true,stdio:['ignore','pipe','pipe']});process.logs='';for(const stream of [process.stdout,process.stderr])stream.on('data',b=>process.logs+=b);processes.push(process);return process;}
async function ready(url,route){for(let i=0;i<100;i++){try{if((await fetch(url+route)).ok)return;}catch{}await delay(100);}throw new Error('服务未就绪 '+url);}
async function get(url,path){const r=await fetch(url+path),body=await r.json();assert.equal(r.status,200,JSON.stringify(body));return body;}
async function post(path,body={}){const r=await fetch(ecmUrl+'/api/v1'+path,{method:'POST',headers:{'Content-Type':'application/json','X-ECM-Token':token},body:JSON.stringify(body)}),data=await r.json();assert.equal(r.status,200,JSON.stringify(data));return data;}
async function stopECM(){await post('/shutdown');for(let i=0;i<70;i++){try{await fetch(ecmUrl+'/api/v1/health');}catch{return;}await delay(100);}throw new Error('隔离 ECM 未停止');}
const pass=name=>checks.push({name,status:'PASS'});
const snapshot=async name=>page.screenshot({path:join(artifact,name),fullPage:true});
async function refresh(){const pending=page.waitForResponse(r=>r.url().includes('/api/ecm/field?')&&r.request().method()==='GET');await page.locator('[data-action="field-tab"][data-tab="trend"]').click();const data=await(await pending).json();await page.waitForFunction(({unavailable,count})=>Boolean(fieldState.serviceUnavailable)===unavailable&&(unavailable?Boolean(document.querySelector('.ecm-plugin-offline')):document.querySelectorAll('svg.field-chart circle').length===count),{unavailable:Boolean(data.serviceUnavailable),count:(data.samples||[]).filter(s=>Number.isFinite(s.value)&&s.quality!=='bad').length});}
async function save(){await page.locator('#saveButton').click();await page.locator('#modalBackdrop').waitFor({state:'hidden'});}

try{
  ecm=start('ecm');await ready(ecmUrl,'/api/v1/health');token=(await get(ecmUrl,'/api/v1/session')).token;
  const discovered=await post('/discovery/run',{provider_id:'simulation_siemens',config:{site_id:'workbench-browser'}});
  await post('/discovery/batches/'+discovered.batch_id+'/adopt');
  await post('/simulation/collect',{site_id:'workbench-browser',authorized:true});await post('/simulation/collect',{site_id:'workbench-browser',authorized:true});
  point=(await get(ecmUrl,'/api/v1/points')).items.find(p=>p.native_tag==='LabFloat100');assert.ok(point);
  const original=(await get(ecmUrl,'/api/v1/points/'+encodeURIComponent(point.id)+'/readings')).items;
  assert.equal(original.length,2);assert.ok(original.every(r=>r.unit===''&&r.semantic_status==='UNVERIFIED'&&r.sample_origin==='SIMULATED'));
  work=start('workbench');await ready(workUrl,'/api/health');
  const plugin=await get(workUrl,'/api/ecm/status');assert.ok(plugin.enabled&&plugin.online&&plugin.read_only);assert.equal(plugin.service_url,ecmUrl);pass('两个随机本机服务独立运行，工作台仅以 HTTP GET 读取 ECM');
  browser=await chromium.launch({channel:'msedge',headless:true});page=await browser.newPage({viewport:{width:1440,height:1000}});
  page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error')consoleErrors.push(m.text());});
  page.on('request',r=>{const u=new URL(r.url());if(u.protocol.startsWith('http')){assert.equal(u.origin,workUrl);requests.push({method:r.method(),path:u.pathname});}});
  await page.goto(workUrl);await page.getByRole('heading',{name:'今日',exact:true}).waitFor();await page.locator('[data-view="field"]').click();await page.locator('#fieldDevice').selectOption(point.device_id);await page.locator('#fieldPoint').selectOption(point.id);await page.locator('svg.field-chart').waitFor();
  assert.match(await page.locator('.ecm-plugin-quality').textContent(),/SIMULATED/);assert.match(await page.locator('.ecm-plugin-quality').textContent(),/UNVERIFIED/);assert.match(await page.locator('.chart-caption').textContent(),/未知单位/);
  assert.equal(await page.locator('svg.field-chart circle').count(),2);const firstTitles=await page.locator('svg.field-chart circle title').allTextContents();assert.ok(firstTitles.every(t=>t.includes('未知单位')&&t.includes('SIMULATED')&&t.includes('UNVERIFIED')&&t.includes('映射版本 1')));await snapshot('simulated-unverified.png');pass('真实工作台曲线和最新样本显示 SIMULATED/UNVERIFIED、未知单位、版本 1');
  await post('/points/'+encodeURIComponent(point.id)+'/semantics',{expected_mapping_version:point.mapping_version,status:'VERIFIED',semantic_key:'workbench_lab_temperature',quantity:'temperature',unit:'degC',reviewer:'隔离工作台验收人',evidence:[{kind:'simulated_manual_binding',reference:'workbench-lab-only'}]});
  await post('/simulation/collect',{site_id:'workbench-browser',authorized:true});await post('/simulation/collect',{site_id:'workbench-browser',authorized:true});await refresh();
  const rows=(await get(workUrl,'/api/ecm/field?deviceId='+encodeURIComponent(point.device_id)+'&point='+encodeURIComponent(point.id)+'&hours=0')).samples;
  assert.deepEqual(rows.filter(r=>r.mapping_version===1).map(({timestamp,...r})=>r),original);
  assert.ok(rows.some(r=>r.mapping_version===2&&r.unit==='degC'&&r.semantic_status==='VERIFIED'));
  const titles=await page.locator('svg.field-chart circle title').allTextContents();assert.ok(titles.some(t=>t.includes('未知单位')&&t.includes('UNVERIFIED')&&t.includes('映射版本 1')));assert.ok(titles.some(t=>t.includes('degC')&&t.includes('VERIFIED')&&t.includes('映射版本 2')));
  const path=await page.locator('svg.field-chart path.line').getAttribute('d');assert.equal((path.match(/M/g)||[]).length,2);assert.equal((path.match(/L/g)||[]).length,2);await snapshot('semantic-history-versions.png');pass('人工绑定后新旧版本均实际显示各自单位和语义，曲线在版本变化处断段');

  // Committed isolated laboratory rows exercise actual API quality gaps.
  execFileSync('python',['-c',`import sys
from datetime import datetime,timedelta,timezone
from ecm.storage import Store
with Store(sys.argv[1]) as store:
 p=store.point(sys.argv[2]); base=datetime.now(timezone.utc)
 for n,(quality,value) in enumerate([('bad',None),('uncertain',21.1),('good',21.2),('stale',21.3),('good',21.4)]):
  when=(base+timedelta(seconds=n+1)).isoformat().replace('+00:00','Z')
  store.insert_readings([{'idempotency_key':'workbench-quality-'+str(n),'point_id':p['id'],'device_id':p['device_id'],'source_id':p['source_id'],'observed_at':when,'value':value,'raw_value':value,'unit':p['unit'],'quality':quality,'mapping_version':p['mapping_version'],'raw_type':'Float'}])
`,db,point.id],{cwd:root,env:environment,windowsHide:true});
  await refresh();const gapPath=await page.locator('svg.field-chart path.line').getAttribute('d');assert.equal((gapPath.match(/M/g)||[]).length,6);assert.equal((gapPath.match(/L/g)||[]).length,2);assert.equal(await page.locator('svg.field-chart circle').count(),8);const gapTitles=await page.locator('svg.field-chart circle title').allTextContents();assert.ok(gapTitles.some(t=>t.includes('质量 uncertain')));assert.ok(gapTitles.some(t=>t.includes('质量 stale')));await snapshot('quality-history-gaps.png');pass('真实 bad/uncertain/stale 历史在曲线断段，坏值未绘为零');

  // Each boundary matters independently even if a future adapter sends a
  // semantic/unit change without incrementing mapping_version.
  const boundaries=await page.evaluate(()=>{const saved=fieldState;const t=i=>new Date(Date.UTC(2026,9,9,0,i)).toISOString();try{fieldState={ecm:true,samples:[{timestamp:t(0),value:1,unit:'',mapping_version:1,semantic_status:'UNVERIFIED',quality:'good'},{timestamp:t(1),value:2,unit:'degC',mapping_version:1,semantic_status:'UNVERIFIED',quality:'good'},{timestamp:t(2),value:3,unit:'degC',mapping_version:1,semantic_status:'VERIFIED',quality:'good'},{timestamp:t(3),value:4,unit:'degC',mapping_version:2,semantic_status:'VERIFIED',quality:'good'}],count:4,pointNames:{}};const holder=document.createElement('div');holder.innerHTML=chartField();return holder.querySelector('path.line').getAttribute('d');}finally{fieldState=saved;}});assert.equal((boundaries.match(/M/g)||[]).length,4);assert.equal((boundaries.match(/L/g)||[]).length,0);pass('浏览器绘图分别对单位、语义状态及映射版本边界断线');

  await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));await snapshot('workbench-mobile-provenance.png');await page.setViewportSize({width:1440,height:1000});pass('来源与语义文字在 390px 页面无横向溢出');
  await stopECM();assert.equal((await get(workUrl,'/api/ecm/status')).online,false);await refresh().catch(async()=>{});await page.locator('.ecm-plugin-offline').waitFor();assert.match(await page.locator('.ecm-plugin-offline').textContent(),/工单.*工作日志/);await snapshot('ecm-offline.png');pass('ECM 实际停止后工作台清楚显示离线降级');
  await page.locator('[data-view="ledger"]').click();await page.locator('[data-action="tab"][data-tab="orders"]').click();await page.getByRole('button',{name:'新增工单',exact:true}).click();await page.locator('#field-fault').fill('ECM 停止期间隔离演练工单');await page.locator('#field-date').fill('2026-10-09');await save();let state=(await get(workUrl,'/api/state')).state;assert.equal(state.orders.length,1);assert.equal(state.orders[0].status,'待处理');pass('ECM 停止期间通过真实网页新建并保存工单');
  await page.locator('[data-action="edit"][data-collection="orders"]').click();await page.locator('#field-status').selectOption('已完成');await page.locator('#field-result').fill('本机隔离演练已处理并复核');await save();state=(await get(workUrl,'/api/state')).state;assert.equal(state.orders[0].status,'已完成');assert.equal(state.orders[0].result,'本机隔离演练已处理并复核');pass('ECM 停止期间通过真实网页完成工单并保留处理结果');
  await page.locator('[data-view="logs"]').click();await page.getByRole('button',{name:'写工作日志',exact:true}).click();await page.locator('#field-date').fill('2026-10-09');await page.locator('#field-title').fill('ECM 离线维保记录');await page.locator('#field-content').fill('独立工况服务停止时，维保工单和工作日志仍已实际保存。');await page.locator('#field-orderIds').selectOption(state.orders[0].id);await save();state=(await get(workUrl,'/api/state')).state;assert.equal(state.logs.length,1);assert.deepEqual(state.logs[0].orderIds,[state.orders[0].id]);pass('ECM 停止期间工作日志实际保存并关联已完成工单');
  ecm=start('ecm');await ready(ecmUrl,'/api/v1/health');token=(await get(ecmUrl,'/api/v1/session')).token;await page.locator('[data-view="field"]').click();await page.locator('svg.field-chart').waitFor();await page.locator('#fieldDevice').selectOption(point.device_id);await page.locator('#fieldPoint').selectOption(point.id);await page.waitForFunction(()=>document.querySelectorAll('svg.field-chart circle').length===8);assert.equal((await get(workUrl,'/api/ecm/status')).online,true);assert.equal(await page.locator('svg.field-chart circle').count(),8);assert.match(await page.locator('.ecm-plugin-quality').textContent(),/SIMULATED.*VERIFIED/);const finalState=(await get(workUrl,'/api/state')).state;assert.deepEqual(finalState.orders,state.orders);assert.deepEqual(finalState.logs,state.logs);await snapshot('ecm-restarted.png');pass('ECM 实际重启后工作台重新读取历史，离线期间工单与日志保持');
  assert.deepEqual(errors,[]);assert.deepEqual(consoleErrors,[]);assert.ok(requests.filter(r=>r.path.startsWith('/api/ecm/')).every(r=>r.method==='GET'));pass('浏览器无脚本/控制台错误，工作台 ECM 接口仅 GET');
  const result={status:'PASS',created_at:new Date().toISOString(),checks,statistics:{PASS:checks.length,FAIL:0,BLOCKED:0,NOT_TESTED:0},errors,consoleErrors,requests,ecm_port:ecmPort,workbench_port:workPort,ecm_database:db,workbench_database:workDb,artifacts:artifact,current_ports_accessed:[],industrial_traffic_sent:false};
  writeFileSync(join(artifact,'result.json'),JSON.stringify(result,null,2));writeFileSync(join(root,'docs','multivendor-workbench-browser.json'),JSON.stringify(result,null,2));console.log(JSON.stringify({status:'PASS',checks:checks.length,errors:0,artifacts:artifact}));
}catch(error){await page?.screenshot({path:join(artifact,'failure.png'),fullPage:true}).catch(()=>{});writeFileSync(join(artifact,'failure.json'),JSON.stringify({error:error.message,stack:error.stack,checks,errors,consoleErrors,requests,process_logs:processes.map(p=>p.logs)},null,2));throw error;}
finally{await browser?.close();for(const process of processes)if(process.exitCode===null)process.kill();}
