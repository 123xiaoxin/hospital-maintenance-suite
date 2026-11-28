import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdirSync,mkdtempSync,readFileSync,writeFileSync} from 'node:fs';
import {join,dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawn,spawnSync} from 'node:child_process';
import net from 'node:net';

const root=dirname(fileURLToPath(import.meta.url)),workspace=dirname(root),workbench=join(workspace,'wechat-maintenance-monitor');
const {chromium}=createRequire(new URL('../maintenance-app/package.json',import.meta.url))('@playwright/test');
const tempRoot=join(workspace,'.test-temp');mkdirSync(tempRoot,{recursive:true});
const temp=mkdtempSync(join(tempRoot,'ecm-browser-')),db=join(temp,'ecm.sqlite3'),wbDB=join(temp,'workbench.sqlite3');
const artifacts=join(root,'artifacts','browser-'+new Date().toISOString().replace(/[:.]/g,'-'));mkdirSync(artifacts,{recursive:true});
const processes=[],errors=[],consoleErrors=[],checks=[];
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function freePort(){const server=net.createServer();await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const port=server.address().port;await new Promise(resolve=>server.close(resolve));return port;}
const port=await freePort(),wbPort=await freePort(),simPort=await freePort(),url=`http://127.0.0.1:${port}`,wbURL=`http://127.0.0.1:${wbPort}`;
function child(args,cwd=root,extraEnv={}){const proc=spawn('python',args,{cwd,env:{...process.env,TEMP:tempRoot,TMP:tempRoot,...extraEnv},stdio:['ignore','pipe','pipe'],windowsHide:true});proc.logs='';proc.stdout.on('data',b=>proc.logs+=b);proc.stderr.on('data',b=>proc.logs+=b);processes.push(proc);return proc;}
async function health(base,route){for(let i=0;i<120;i++){try{const response=await fetch(base+route);if(response.ok)return await response.json();}catch{}await delay(100);}throw new Error('本机测试服务启动超时：'+base);}
async function get(path,base=url){const response=await fetch(base+path);assert.equal(response.status,200,path);return response.json();}
let token;
async function post(path,body={},base=url,sessionToken=token){const response=await fetch(base+path,{method:'POST',headers:{'Content-Type':'application/json','X-ECM-Token':sessionToken},body:JSON.stringify(body)});const data=await response.json();assert.equal(response.status,200,JSON.stringify(data));return data;}
const seed=spawnSync('python',['-c',`import json,sys\nfrom workbench import Workbench\ns=Workbench(sys.argv[1])\nr=s.upsert({'revision':0,'collection':'devices','record':{'name':'浏览器验收资产','code':'WEB-AHU','status':'在用'}})\nprint(json.dumps({'id':r['id']}))\ns.close()`,wbDB],{cwd:workbench,encoding:'utf8',windowsHide:true,env:{...process.env,TEMP:tempRoot,TMP:tempRoot}});
assert.equal(seed.status,0,seed.stderr);const assetId=JSON.parse(seed.stdout).id;
let browser,page,ecm;
async function save(){await page.locator('#saveEditor').click();await page.locator('#editor').waitFor({state:'hidden'});await page.waitForFunction(()=>!document.querySelector('#saveEditor').disabled);}
async function tab(name){await page.locator(`[data-tab="${name}"]`).click();}
async function action(name,id){await page.locator(`[data-action="${name}"]${id?`[data-id="${id}"]`:''}`).first().click();if(name!=='csv-commit')await page.waitForFunction(({name,id})=>{const b=document.querySelector(`[data-action="${name}"]${id?`[data-id="${id}"]`:''}`);return !b||!b.disabled;},{name,id});}
function record(name){checks.push(name);console.log('PASS '+name);}
try{
  const simCode=`import asyncio,sys\nfrom ecm.drivers.simulation import ModbusSimulator\nasync def main():\n async with ModbusSimulator(port=int(sys.argv[1])):\n  print('SIMULATOR_READY',flush=True)\n  await asyncio.Event().wait()\nasyncio.run(main())`;
  const sim=child(['-c',simCode,String(simPort)]);for(let i=0;i<80&&!sim.logs.includes('SIMULATOR_READY');i++)await delay(100);assert.ok(sim.logs.includes('SIMULATOR_READY'),sim.logs);
  ecm=child(['-m','ecm.server','--port',String(port),'--db',db]);await health(url,'/api/v1/health');token=(await get('/api/v1/session')).token;
  browser=await chromium.launch({channel:'msedge',headless:true});page=await browser.newPage({viewport:{width:1440,height:1000}});
  page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))consoleErrors.push(m.text());});
  await page.goto(url);await page.getByRole('heading',{name:'设备接入与发现',exact:true}).waitFor();
  await page.locator('[data-tab="home"]').click();
  record('独立 ECM 页面在未启动维保工作台时可用');
  await action('device-new');await page.locator('#edit-id').fill('WEB-AHU');await page.locator('#edit-name').fill('浏览器验收机组');await page.locator('#edit-code').fill('WEB-AHU');await page.locator('#edit-location').fill('隔离实验环境');await save();
  await tab('devices');await action('device-edit','WEB-AHU');await page.locator('#edit-firmware').fill('SIM-0.1');await save();
  assert.equal((await get('/api/v1/devices/WEB-AHU')).firmware,'SIM-0.1');record('登记、编辑设备与持久化');
  await action('device-detail','WEB-AHU');
  for(const point of [{id:'WEB-TEMP',name:'现场温度',unit:'degC',quantity:'temperature'},{id:'WEB-HUM',name:'相对湿度',unit:'%',quantity:'humidity'}]){
    await action('point-new','WEB-AHU');for(const [key,value]of Object.entries(point))await page.locator('#edit-'+key).fill(value);await save();
  }
  await action('point-edit','WEB-TEMP');await page.locator('#edit-mapping_version').fill('2');await page.locator('#edit-mapping').fill('{"note":"offline field measurement"}');await save();
  assert.equal((await get('/api/v1/devices/WEB-AHU/points')).items.find(p=>p.id==='WEB-TEMP').mapping_version,2);record('新增测点与版本化映射编辑');
  await action('asset-link','WEB-AHU');await page.locator('#edit-external_asset_id').fill(assetId);await save();assert.equal((await get('/api/v1/asset-links')).items[0].external_asset_id,assetId);record('通过稳定资产 ID 显式关联');
  await page.screenshot({path:join(artifacts,'device-desktop.png'),fullPage:true});
  const csv='编号,时间,点,值,单位\nWEB-AHU,2026-10-08T08:00:00+08:00,现场温度,18.6,degC\nWEB-AHU,2026-10-08T09:00:00+08:00,现场温度,19.6,degC\nWEB-AHU,2026-10-08T08:00:00+08:00,相对湿度,55,%\nWEB-AHU,2026-10-08T09:00:00+08:00,相对湿度,56,%';
  async function upload(raw){await page.locator('#csvFile').setInputFiles({name:'acceptance.csv',mimeType:'text/csv',buffer:Buffer.from(raw)});await page.locator('#map-device_id').waitFor();for(const [k,v]of Object.entries({device_id:'编号',timestamp:'时间',point:'点',value:'值',unit:'单位'}))await page.locator('#map-'+k).selectOption(v);await action('csv-preview');await page.getByRole('heading',{name:'预检查结果',exact:true}).waitFor();}
  await tab('imports');await upload(csv);assert.equal(await page.locator('[data-action="csv-commit"]').isDisabled(),false);await action('csv-commit');await page.getByText('导入完成：新增 4 条，跳过重复 0 条',{exact:true}).waitFor();assert.equal((await get('/api/v1/summary')).readings,4);record('CSV 自定义列映射、预检查、事务提交');
  await upload(csv);await page.getByText('总行数 4 · 可导入 4 · 重复 4',{exact:true}).waitFor();await action('csv-commit');await page.getByText('导入完成：新增 0 条，跳过重复 4 条',{exact:true}).waitFor();assert.equal((await get('/api/v1/summary')).readings,4);record('重复 CSV 预警与幂等导入');
  await upload(csv.replace('18.6,degC','18.6,degF'));assert.equal(await page.locator('[data-action="csv-commit"]').isDisabled(),true);assert.match(await page.locator('main .error').textContent(),/单位/);record('无效单位阻止整批提交');
  await tab('trends');await page.locator('[data-trend-point="WEB-TEMP"]').check();await page.locator('[data-trend-point="WEB-HUM"]').check();await action('trends-load');await page.locator('svg.chart').first().waitFor();assert.equal(await page.locator('svg.chart').count(),2);assert.equal(await page.locator('svg.chart circle').count(),4);await page.locator('#trendStart').fill('2026-10-08T07:00');await page.locator('#trendEnd').fill('2026-10-08T10:00');await page.locator('#trendQuality').selectOption('good');await action('trends-load');
  const downloadPromise=page.waitForEvent('download');await page.getByRole('link',{name:'导出历史 CSV',exact:true}).first().click();const download=await downloadPromise;await download.saveAs(join(artifacts,'historical-export.csv'));assert.match(readFileSync(join(artifacts,'historical-export.csv'),'utf8'),/observed_at/);record('多测点曲线、时间 / 质量过滤与真实 CSV 导出');
  await page.locator('#notice').evaluate(el=>el.hidden=true);await page.screenshot({path:join(artifacts,'trend-desktop.png'),fullPage:true});await page.setViewportSize({width:390,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);await page.screenshot({path:join(artifacts,'trend-mobile.png'),fullPage:true});await page.setViewportSize({width:1440,height:1000});record('390 像素移动视图无横向页面溢出');
  await tab('observations');await action('observation-new');await page.locator('#edit-phenomenon').fill('测试温度偏高，需现场复测');await page.locator('#edit-hypothesis').fill('待核对测点映射');await page.locator('#edit-evidence').fill('TEST-EVIDENCE-001');await save();await page.getByText('测试温度偏高，需现场复测',{exact:false}).waitFor();await action('observation-resolve');await page.locator('#edit-conclusion').fill('隔离模拟器与手工复测一致');await page.locator('#edit-evidence').fill('复测仪表 TEST-001，记录温度 19.6 degC');await save();assert.equal((await get('/api/v1/observations')).items[0].status,'resolved');record('异常观察与验证证据保存');
  await tab('profiles');await action('profile-new');await page.locator('#edit-profile').fill(readFileSync(join(root,'profiles','examples','simulated_ahu_modbus.json'),'utf8'));await save();await page.getByText('ECM laboratory simulator Simulated AHU',{exact:false}).waitFor();record('JSON 配置包导入与版本 / 验证状态展示');
  await tab('sources');await action('source-new');await page.locator('#edit-id').fill('WEB-SRC');await page.locator('#edit-driver_id').selectOption('modbus_tcp');await page.locator('#edit-config').fill(JSON.stringify({host:'127.0.0.1',port:simPort,unit_id:1,simulation:true}));await page.locator('input[name="authorized"]').check();await page.locator('input[name="enabled"]').check();await save();await action('source-profile','WEB-SRC');await save();assert.equal((await get('/api/v1/devices/WEB-AHU/points')).items.length,5);await action('source-run','WEB-SRC');await page.getByText('采集一轮完成，请查看采样质量与运行记录',{exact:true}).waitFor();assert.equal((await get('/api/v1/points/WEB-AHU%3Asupply_air_temp/latest')).reading.value,18.6);record('授权来源、原子配置包应用与回环 Modbus TCP 实际采样');
  await action('driver-toggle','modbus_tcp');assert.equal((await get('/api/v1/drivers')).items.find(d=>d.driver_id==='modbus_tcp').enabled,false);await action('driver-toggle','modbus_tcp');record('单驱动停用与恢复');
  await action('source-toggle','WEB-SRC');assert.equal((await get('/api/v1/sources')).items.find(s=>s.id==='WEB-SRC').enabled,false);await action('source-toggle','WEB-SRC');record('来源启用与停用');
  await tab('home');await action('collector-start');await page.getByText('采集器已启动，仅读取已授权并启用的数据源',{exact:true}).waitFor();assert.equal((await get('/api/v1/collector/status')).running,true);await action('collector-stop');await page.getByText('采集器已停止',{exact:true}).first().waitFor();assert.equal((await get('/api/v1/collector/status')).running,false);record('采集器界面启动与安全停止');
  await tab('devices');await action('device-back');await action('device-toggle','WEB-AHU');assert.equal((await get('/api/v1/devices/WEB-AHU')).enabled,false);await action('device-toggle','WEB-AHU');record('设备停用与重新启用');
  const backupPromise=page.waitForEvent('download');await page.getByRole('link',{name:'备份数据库',exact:true}).click();const backup=await backupPromise;await backup.saveAs(join(artifacts,'ecm-backup.sqlite3'));assert.equal(readFileSync(join(artifacts,'ecm-backup.sqlite3')).subarray(0,15).toString(),'SQLite format 3');record('浏览器一致性 SQLite 备份下载');
  child(['server.py','--port',String(wbPort),'--db',wbDB],workbench,{ECM_ENABLED:'true',ECM_API_URL:url});await health(wbURL,'/api/health');
  const wbPage=await browser.newPage({viewport:{width:1440,height:1000}});wbPage.on('pageerror',e=>errors.push(e.message));await wbPage.goto(wbURL);await wbPage.getByRole('heading',{name:'今日',exact:true}).waitFor();await wbPage.locator('[data-view="field"]').click();await wbPage.locator('.ecm-plugin-quality').waitFor();assert.equal(await wbPage.locator('svg.field-chart circle').count(),2);assert.equal(await wbPage.getByRole('link',{name:'打开 ECM 管理界面',exact:true}).first().getAttribute('href'),url);record('工作台已切换至独立 ECM HTTP 查询与趋势');
  await wbPage.locator('[data-action="field-tab"][data-tab="notes"]').click();await wbPage.locator('[data-action="field-order"]').click();assert.equal(await wbPage.locator('#field-deviceId').inputValue(),assetId);await wbPage.locator('#field-date').fill('2026-10-08');await wbPage.locator('#saveButton').click();await wbPage.locator('#modalBackdrop').waitFor({state:'hidden'});assert.equal((await get('/api/state',wbURL)).state.orders.length,1);record('ECM 观察通过稳定资产关联创建原工单');
  await post('/api/v1/shutdown');for(let i=0;i<100&&ecm.exitCode===null;i++)await delay(50);assert.notEqual(ecm.exitCode,null);
  await wbPage.locator('[data-view="field"]').click();await wbPage.getByRole('heading',{name:'设备工况服务暂不可用',exact:true}).waitFor();assert.equal(await wbPage.locator('svg.field-chart').count(),0);await wbPage.screenshot({path:join(artifacts,'workbench-ecm-offline.png'),fullPage:true});
  await wbPage.locator('[data-view="ledger"]').click();await wbPage.locator('[data-action="tab"][data-tab="orders"]').click();await wbPage.locator('[data-action="new"][data-collection="orders"]').click();await wbPage.locator('#field-date').fill('2026-10-08');await wbPage.locator('#field-fault').fill('ECM 离线时仍能登记维修事项');await wbPage.locator('#saveButton').click();await wbPage.locator('#modalBackdrop').waitFor({state:'hidden'});assert.equal((await get('/api/state',wbURL)).state.orders.length,2);record('ECM 离线明确降级且原工单继续可写');
  ecm=child(['-m','ecm.server','--port',String(port),'--db',db]);await health(url,'/api/v1/health');token=(await get('/api/v1/session')).token;assert.equal((await get('/api/v1/devices/WEB-AHU')).firmware,'SIM-0.1');assert.ok((await get('/api/v1/summary')).readings>=7);await wbPage.locator('[data-view="field"]').click();await wbPage.locator('[data-action="field-tab"][data-tab="trend"]').click();await wbPage.locator('.ecm-plugin-quality').waitFor();record('ECM 停止 / 重启保留数据并恢复插件查询');
  assert.deepEqual(errors,[]);assert.deepEqual(consoleErrors,[]);
  const report={ok:true,checks,errors,consoleErrors,testDatabase:db,workbenchDatabase:wbDB,artifacts,protocol:'真实回环 TCP 模拟器；未连接生产控制器'};writeFileSync(join(artifacts,'result.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));
}catch(error){if(page)await page.screenshot({path:join(artifacts,'failure.png'),fullPage:true}).catch(()=>{});writeFileSync(join(artifacts,'failure.json'),JSON.stringify({message:error.message,stack:error.stack,checks,errors,processLogs:processes.map(p=>p.logs)},null,2));throw error;}
finally{await browser?.close();for(const proc of processes)if(proc.exitCode===null)proc.kill();}
