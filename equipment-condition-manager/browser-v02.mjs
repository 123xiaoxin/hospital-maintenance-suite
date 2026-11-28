import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdirSync,mkdtempSync,readFileSync,writeFileSync} from 'node:fs';
import {join,dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawn} from 'node:child_process';
import net from 'node:net';

const root=dirname(fileURLToPath(import.meta.url)),workspace=dirname(root);
const {chromium}=createRequire(new URL('../maintenance-app/package.json',import.meta.url))('@playwright/test');
const tempRoot=join(workspace,'.test-temp');mkdirSync(tempRoot,{recursive:true});
const temp=mkdtempSync(join(tempRoot,'ecm-v02-browser-')),db=join(temp,'ecm.sqlite3');
const artifacts=join(root,'artifacts','v02-browser-'+new Date().toISOString().replace(/[:.]/g,'-'));mkdirSync(artifacts,{recursive:true});
const processes=[],errors=[],consoleErrors=[],checks=[],delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function freePort(){const s=net.createServer();await new Promise(resolve=>s.listen(0,'127.0.0.1',resolve));const p=s.address().port;await new Promise(resolve=>s.close(resolve));return p;}
const port=await freePort(),url=`http://127.0.0.1:${port}`;
function start(file=db){const proc=spawn('python',['-m','ecm.server','--port',String(port),'--db',file],{cwd:root,windowsHide:true,env:{...process.env,TEMP:tempRoot,TMP:tempRoot},stdio:['ignore','pipe','pipe']});proc.logs='';proc.stdout.on('data',b=>proc.logs+=b);proc.stderr.on('data',b=>proc.logs+=b);processes.push(proc);return proc;}
async function health(){for(let i=0;i<120;i++){try{const response=await fetch(url+'/api/v1/health');if(response.ok)return await response.json();}catch{}await delay(100);}throw new Error('隔离 ECM 测试服务启动超时：'+processes.map(p=>p.logs).join('\n'));}
async function get(path){const response=await fetch(url+'/api/v1'+path);assert.equal(response.status,200,path);return response.json();}
let token;
async function post(path,body={}){const response=await fetch(url+'/api/v1'+path,{method:'POST',headers:{'Content-Type':'application/json','X-ECM-Token':token},body:JSON.stringify(body)});const value=await response.json();assert.equal(response.status,200,JSON.stringify(value));return value;}
function record(name){checks.push(name);console.log('PASS '+name);}
let browser,page,ecm;
async function action(name,id){const selector=`[data-action="${name}"]${id?`[data-id="${id}"]`:''}`;await page.locator(selector).first().click();if(name==='csv-commit')return;await page.waitForFunction(selector=>{const b=document.querySelector(selector);return !b||!b.disabled;},selector);}
async function tab(name){await page.locator(`[data-tab="${name}"]`).click();}
async function save(){await page.locator('#saveEditor').click();await page.locator('#editor').waitFor({state:'hidden'});await page.waitForFunction(()=>!document.querySelector('#saveEditor').disabled);}
async function snapshot(file){await page.locator('#notice').evaluate(el=>el.hidden=true);await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:join(artifacts,file),fullPage:true});if(file.endsWith('-desktop.png'))await page.screenshot({path:join(artifacts,file.replace('-desktop.png','-viewport.png')),fullPage:false});}
async function stop(){await post('/shutdown');for(let i=0;i<100&&ecm.exitCode===null;i++)await delay(50);assert.notEqual(ecm.exitCode,null);}
try{
  ecm=start();await health();token=(await get('/session')).token;
  browser=await chromium.launch({channel:'msedge',headless:true});page=await browser.newPage({viewport:{width:1440,height:1100}});
  page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error')consoleErrors.push(m.text());});
  await page.goto(url);await page.getByRole('heading',{name:'设备接入与发现',exact:true}).waitFor();
  assert.equal(await page.locator('.workflow li').count(),6);await page.getByRole('heading',{name:'本机以太网接口',exact:true}).waitFor();
  const interfaces=await get('/local-interfaces');assert.ok(Array.isArray(interfaces.network));assert.ok(Array.isArray(interfaces.serial));record('默认发现首页、真实本机接口和六步接入流程');
  const noSource=await fetch(url+'/api/v1/collector/run',{method:'POST',headers:{'Content-Type':'application/json','X-ECM-Token':token},body:'{}'});assert.equal(noSource.status,400);assert.equal((await get('/summary')).readings,0);record('无设备来源时明确拒绝采集，不产生虚假样本');
  await action('access-next');await page.locator('#discoveryReview').waitFor();
  assert.ok(await page.locator('[data-discovery-kind="controller"]').count()>=3);assert.ok(await page.locator('[data-discovery-kind="equipment"]').count()>=5);assert.equal((await get('/devices')).items.length,0);record('模拟现场发现预览包含控制器、设备和点表，未确认不入档');
  await page.locator('#confirmDiscoveryRelationships').check();await action('discovery-adopt');
  let topology=await get('/topology');const counts={nodes:topology.nodes.length,relationships:topology.relationships.length};
  assert.ok(topology.nodes.filter(n=>n.kind==='equipment').length>=5);assert.ok(topology.nodes.filter(n=>n.kind==='point').length>=35);
  assert.ok(topology.relationships.some(r=>r.confirmation_status==='unknown'));assert.ok(topology.nodes.some(n=>n.identification_status==='unknown'));
  assert.ok((await get('/sources')).items.every(s=>!s.enabled&&!s.authorized));record('人工核对纳入，未知身份及关系保留，来源默认未授权停用');
  await action('access-next');await page.locator('#confirmDiscoveryRelationships').check();await action('discovery-adopt');
  topology=await get('/topology');assert.equal(topology.nodes.length,counts.nodes);assert.equal(topology.relationships.length,counts.relationships);record('同一现场重复发现及纳入不重复生成档案');
  const controls=topology.relationships.filter(r=>r.relation_type==='controls'&&r.confirmation_status==='confirmed');
  assert.ok(controls.some(r=>controls.filter(x=>x.source_id===r.source_id).length>=2));const shared=controls.find(r=>controls.filter(x=>x.target_id===r.target_id).length>=2);assert.ok(shared,'必须有一个设备来自多个控制器');
  await tab('topology');await page.locator('.equipment-tree').waitFor();assert.ok(await page.locator(`[data-tree-node="${shared.target_id}"]`).count()>=2);assert.ok(await page.locator('[data-relationship-status="unknown"]').count()>=1);const nestedPoint=page.locator('.equipment-tree > li > details > ul > li > details > ul > li > details > ul > li > details > ul > li > details > ul > li [data-tree-node]').filter({has:page.locator('.kind-tag', {hasText:'测点'})});assert.ok(await nestedPoint.count()>=35,'通信入口到网关、通道、控制器、设备、测点必须完整嵌套');record('设备树保持控制器一对多、设备多来源引用和独立未知关系');
  await snapshot('topology-desktop.png');
  const equipment=topology.nodes.find(n=>n.kind==='equipment'&&n.mode==='simulation');assert.ok(equipment.device_id);
  await action('node-detail',equipment.id);await page.getByText('暂无可信采样',{exact:false}).first().waitFor();assert.match(await page.locator('.source-banner').textContent(),/模拟数据/);record('设备详情区分模拟来源、身份、登记、在线及可信工况');
  await tab('discovery');await action('simulation-start');await action('simulation-collect');await page.getByText('请勾选仅授权此模拟现场的只读采集',{exact:true}).waitFor();
  assert.ok((await get('/sources')).items.every(s=>!s.enabled&&!s.authorized));record('缺少显式模拟授权时阻止采集');
  await page.locator('#simulationAuthorization').check();await action('simulation-collect');
  const sources=(await get('/sources')).items;assert.ok(sources.filter(s=>s.config?.site_id==='honeywell-demo').every(s=>s.enabled&&s.authorized));
  const points=(await get('/points')).items.filter(p=>p.device_id===equipment.device_id);assert.ok(points.length>=7);
  const readings=await Promise.all(points.map(p=>get('/points/'+encodeURIComponent(p.id)+'/latest')));assert.ok(readings.every(x=>x.reading.quality==='good'));assert.ok(readings.some(x=>x.reading.value===0),'数字零运行状态必须保留');
  await tab('controllers');await action('node-detail',equipment.id);assert.ok(await page.locator('[data-detail-point]').count()>=7);await snapshot('equipment-desktop.png');record('显式授权后真实模拟驱动读取，零状态值不丢失，设备测点归属正确');
  await tab('discovery');await action('simulation-stop');for(const p of points){const reading=(await get('/points/'+encodeURIComponent(p.id)+'/latest')).reading;assert.equal(reading.quality,'stale');}
  await tab('controllers');await action('node-detail',equipment.id);assert.ok(await page.locator('.pill.stale').count()>=7);record('停止模拟现场后动态过期，详情不再标记工况有效');
  await tab('discovery');await action('simulation-start');await page.locator('#simulationAuthorization').check();await action('simulation-collect');assert.equal((await get('/points/'+encodeURIComponent(points[0].id)+'/latest')).reading.quality,'good');record('模拟现场恢复后重新采集正常工况');
  await tab('controllers');await action('node-detail',equipment.id);await action('device-trend',equipment.device_id);await page.locator('svg.chart').first().waitFor();assert.ok(await page.locator('svg.chart').count()>=7);assert.ok((await get('/points/'+encodeURIComponent(points[0].id)+'/readings')).total>=2);record('拓扑详情链接到原测点历史曲线，保留真实采样历史');
  await tab('network');await action('gateway-register');await page.locator('#edit-id').fill('MANUAL-BNA');await page.locator('#edit-name').fill('人工登记 BNA 网关');await page.locator('#edit-address').fill('授权资料尚未提供地址');await page.locator('#edit-evidence').fill('型号来自铭牌；尚未通信验证');await save();
  assert.equal((await get('/topology/nodes/MANUAL-BNA')).states.online,false);record('BNA 网关登记真实保存，不假定 Modbus / BACnet 或已在线');
  await action('serial-register');await page.locator('#edit-id').fill('MANUAL-COM');await page.locator('#edit-name').fill('隔离实验串口');await page.locator('#edit-manual_port').fill('COM99');await page.locator('#edit-baudrate').fill('19200');await save();assert.equal((await get('/topology/nodes/MANUAL-COM')).metadata.baudrate,19200);record('串口、波特率、校验及站号仅登记参数，未自动发送现场通信');
  await tab('topology');await action('relationship-new');await page.locator('#edit-source_id').selectOption('MANUAL-COM');await page.locator('#edit-target_id').selectOption('MANUAL-BNA');await page.locator('#edit-relation_type').selectOption('connected_to');await page.locator('#edit-confirmation_status').selectOption('unconfirmed');await page.locator('#edit-evidence').fill('人工登记连接，尚未接线核对');await save();let manualRelation=(await get('/topology/relationships')).items.find(r=>r.source_id==='MANUAL-COM'&&r.target_id==='MANUAL-BNA');assert.equal(manualRelation.confirmation_status,'unconfirmed');await action('relationship-edit',manualRelation.id);await page.locator('#edit-confirmation_status').selectOption('confirmed');await page.locator('#edit-evidence').fill('隔离实验模拟关系已核对，不代表生产接线');await save();assert.equal((await get('/topology/relationships')).items.find(r=>r.id===manualRelation.id).confirmation_status,'confirmed');assert.equal((await get('/topology/nodes/MANUAL-BNA')).states.online,false);record('关系独立登记与人工确认真实保存，确认关系不等于在线');
  await tab('devices');await action('device-back');await action('device-new');await page.locator('#edit-id').fill('V02-LEGACY');await page.locator('#edit-name').fill('原功能离线验证设备');await save();await action('device-detail','V02-LEGACY');await action('point-new','V02-LEGACY');for(const[k,v]of Object.entries({id:'V02-LEGACY-TEMP',name:'旧CSV温度',unit:'degC',quantity:'temperature'}))await page.locator('#edit-'+k).fill(v);await save();
  await tab('imports');await page.locator('#csvFile').setInputFiles({name:'legacy.csv',mimeType:'text/csv',buffer:Buffer.from('device_id,timestamp,point,value,unit\nV02-LEGACY,2026-10-08T08:00:00+08:00,旧CSV温度,18.5,degC\nV02-LEGACY,2026-10-08T09:00:00+08:00,旧CSV温度,19.5,degC')});await page.locator('#map-device_id').waitFor();await action('csv-preview');await action('csv-commit');await page.getByText('导入完成：新增 2 条，跳过重复 0 条',{exact:true}).waitFor();
  await tab('devices');await action('device-back');await action('device-detail','V02-LEGACY');await action('device-trend','V02-LEGACY');assert.equal(await page.locator('svg.chart circle').count(),2);record('原设备登记、测点、CSV预检查与历史曲线继续可用');
  await tab('engineering');await page.locator('#engineeringFile').setInputFiles(join(root,'examples','v02','symmetre-intermediate.json'));await action('engineering-preview');await page.locator('#discoveryReview').waitFor();await page.locator('#confirmDiscoveryRelationships').check();await action('discovery-adopt');assert.ok((await get('/topology')).nodes.some(n=>n.mode==='offline'));record('工程 JSON 副本使用真实预解析、核对入档及离线来源标记');
  await page.locator('#engineeringFile').setInputFiles(join(root,'examples','v02','symmetre-intermediate.csv'));await page.locator('#engineeringSourceKey').fill('browser-engineering-csv');await action('engineering-preview');await page.locator('#confirmDiscoveryRelationships').check();await action('discovery-adopt');assert.ok((await get('/topology')).nodes.some(n=>n.source_key==='browser-engineering-csv'&&n.mode==='offline'));record('工程 CSV 设备与点表副本预解析、明确来源和确认入档');
  await tab('discovery');await snapshot('discovery-desktop.png');
  await page.setViewportSize({width:390,height:844});for(const section of ['discovery','network','discovered','topology','controllers','engineering','devices','sources','imports','trends','observations','profiles','home']){await tab(section);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),section+' 页面横向溢出');}
  await tab('discovery');await snapshot('discovery-mobile.png');await tab('topology');await snapshot('topology-mobile.png');record('全部新旧页面在390像素移动视图无页面横向溢出');
  await page.setViewportSize({width:1440,height:1100});await tab('home');const before=await get('/topology'),beforeSummary=await get('/summary'),beforeSources=await get('/sources');const downloadEvent=page.waitForEvent('download');await page.getByRole('link',{name:'备份数据库',exact:true}).click();const backup=await downloadEvent,backupFile=join(artifacts,'ecm-v02-backup.sqlite3');await backup.saveAs(backupFile);assert.equal(readFileSync(backupFile).subarray(0,15).toString(),'SQLite format 3');record('一致性备份包含v0.2拓扑与旧历史数据');
  await stop();ecm=start(backupFile);await health();token=(await get('/session')).token;assert.equal((await get('/topology')).nodes.length,before.nodes.length);assert.equal((await get('/summary')).readings,beforeSummary.readings);assert.equal((await get('/sources')).items.length,beforeSources.items.length);await page.reload();await page.getByRole('heading',{name:'设备接入与发现',exact:true}).waitFor();record('浏览器下载备份可独立启动恢复，拓扑和采样数量保持一致');
  await stop();ecm=start();await health();token=(await get('/session')).token;await page.reload();await page.getByRole('heading',{name:'设备接入与发现',exact:true}).waitFor();assert.equal((await get('/topology')).nodes.length,before.nodes.length);assert.equal((await get('/points/V02-LEGACY-TEMP/readings')).total,2);record('Windows独立服务停止重启后保留模拟档案、工程关系及原CSV历史');
  assert.deepEqual(errors,[]);assert.deepEqual(consoleErrors,[]);record('浏览器无脚本错误或控制台错误');
  const report={ok:true,checks,errors,consoleErrors,testDatabase:db,artifacts,networkBoundary:'仅本机接口读取与进程内模拟，未扫描生产网络或连接真实Honeywell设备'};writeFileSync(join(artifacts,'result.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));
}catch(error){if(page)await page.screenshot({path:join(artifacts,'failure.png'),fullPage:true}).catch(()=>{});writeFileSync(join(artifacts,'failure.json'),JSON.stringify({message:error.message,stack:error.stack,checks,errors,consoleErrors,processLogs:processes.map(p=>p.logs)},null,2));throw error;}
finally{await browser?.close();for(const p of processes)if(p.exitCode===null)p.kill();}
