import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdtempSync,mkdirSync,readFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join,dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawn,spawnSync} from 'node:child_process';
import net from 'node:net';
const root=join(dirname(fileURLToPath(import.meta.url)),'../../wechat-maintenance-monitor');
const {chromium}=createRequire(join(root,'../maintenance-app/package.json'))('@playwright/test');
const temp=mkdtempSync(join(tmpdir(),'wechat-workbench-browser-'));
const db=join(temp,'records.sqlite3');
const seed=spawnSync('python',['-c',`
import sys
from workbench import Workbench
from core import now
s=Workbench(sys.argv[1])
s.ingest('测试工作群',[
 {'kind':'text','raw':'其他机组漏水，维修未完成，不正常'},
 {'kind':'text','raw':'<img src=x onerror="window.testXss=true">普通聊天'},
 {'kind':'text','raw':'更换密封后已修复，试机正常'}])
with s.db:
 s.db.execute('INSERT INTO external_logs VALUES(?,?,?,?,?,?,?)',('openclaw:2026-10-07.md','test/2026-10-07.md','h','2026-10-07','测试工作日志','# 测试日志\\n- 已检查测试机组',now()))
 s.db.execute('INSERT INTO external_logs VALUES(?,?,?,?,?,?,?)',('openclaw:台账-手术室维修工单.md','test/台账.md','h','','原工单台账','## 📅 2026-09-29 工单\\n| W08 | 测试房间 | 漏水 | 机组漏水 | 某师傅 | 处理中 | 待复查 |',now()))
s.close()
`,db],{cwd:root,encoding:'utf-8'});
assert.equal(seed.status,0,seed.stderr);
const listener=net.createServer();await new Promise(r=>listener.listen(0,'127.0.0.1',r));
const port=listener.address().port;await new Promise(r=>listener.close(r));
const proc=spawn('python',[join(root,'server.py'),'--port',String(port),'--db',db],{cwd:root,stdio:['ignore','pipe','pipe'],windowsHide:true});
let serverErrors='';proc.stderr.on('data',c=>serverErrors+=c);
const url=`http://127.0.0.1:${port}`;
let browser;
try {
 for(let i=0;i<50;i++){try{const r=await fetch(url+'/api/health');if(r.ok)break;}catch{}await new Promise(r=>setTimeout(r,100));}
 browser=await chromium.launch({channel:'msedge',headless:true});
 const page=await browser.newPage({viewport:{width:1440,height:1000}});
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto(url);
 await page.getByRole('heading',{name:'今日',exact:true}).waitFor();
 await page.locator('[data-view="ledger"]').click();
 await page.locator('[data-action="tab"][data-tab="devices"]').click();
 await page.getByRole('button',{name:'新增设备',exact:true}).click();
 await page.getByLabel('设备名称 *').fill('已登记测试机组');
 await page.getByLabel('设备编号',{exact:true}).fill('AHU-TEST');
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 await page.locator('[data-view="inbox"]').click();
 await page.locator('[data-message="1"]').check();
 await page.getByRole('button',{name:'生成工单草稿',exact:true}).click();
 await page.locator('#field-deviceId').waitFor();
 assert.equal(await page.locator('#field-deviceId').inputValue(),'');
 assert.equal(await page.locator('#field-date').inputValue(),'');
 assert.equal(await page.locator('#field-status').inputValue(),'待处理');
 await page.locator('#field-date').fill('2026-10-07');
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 let state=await (await fetch(url+'/api/state')).json();
 assert.equal(state.state.orders.length,1);
 assert.equal(state.state.orders[0].sources[0].messageId,1);
 await page.locator('[data-message="3"]').check();
 await page.getByRole('button',{name:'关联现有工单',exact:true}).click();
 await page.locator('#targetOrder').selectOption(state.state.orders[0].id);
 await page.locator('#field-date').fill('2026-10-07');
 await page.locator('#field-status').selectOption('已完成');
 await page.locator('#field-result').fill('更换密封后试机正常');
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 state=await (await fetch(url+'/api/state')).json();
 assert.equal(state.state.orders[0].status,'已完成');
 assert.equal(state.state.orders[0].sources.length,2);
 assert.equal(await page.evaluate(()=>Boolean(window.testXss)),false);
 const artifacts=join(root,'../equipment-condition-manager/artifacts/workbench-regression');mkdirSync(artifacts,{recursive:true});
 await page.screenshot({path:join(artifacts,'inbox-desktop.png'),fullPage:true});
 await page.locator('[data-view="logs"]').click();
 await page.getByText('测试工作日志',{exact:true}).waitFor();
 await page.locator('[data-action="logs-tab"][data-tab="orders"]').click();
 await page.getByRole('button',{name:'建立本地跟进',exact:true}).click();
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 await page.getByRole('button',{name:'打开本地跟进',exact:true}).waitFor();
 await page.getByRole('button',{name:'写工作日志',exact:true}).click();
 await page.locator('#field-title').fill('测试工作小结');
 await page.locator('#field-content').fill('已完成密封处理，后续观察运行状态。');
 await page.locator('#field-orderIds').selectOption(state.state.orders[0].id);
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 await page.locator('[data-view="report"]').click();
 await page.getByRole('button',{name:'近 7 天',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('#reportText').value.includes('维保工作汇报'));
 assert.match(await page.locator('#reportText').inputValue(),/更换密封后试机正常/);
 assert.match(await page.locator('#reportText').inputValue(),/测试工作小结/);
 const backupPromise=page.waitForEvent('download');await page.getByRole('link',{name:'下载完整数据库备份'}).click();
 const backup=await backupPromise;await backup.saveAs(join(temp,'backup.sqlite3'));
 assert.equal(readFileSync(join(temp,'backup.sqlite3')).subarray(0,15).toString(),'SQLite format 3');
 await page.reload();await page.getByRole('heading',{name:'汇报与备份',exact:true}).waitFor();
 state=await (await fetch(url+'/api/state')).json();
 assert.equal(state.state.logs.length,1);
 assert.equal(state.state.orders.length,2);
 await page.locator('[data-view="monitor"]').click();
 await page.locator('#monitorGroups').waitFor();
 assert.equal(await page.locator('#monitorStart').isDisabled(),true);
 await page.screenshot({path:join(artifacts,'monitor-desktop.png'),fullPage:true});
 await page.locator('[data-view="field"]').click();
 await page.locator('[data-action="field-tab"][data-tab="connection"]').click();
 await page.locator('#fieldCsv').setInputFiles({name:'test.csv',mimeType:'text/csv',buffer:Buffer.from('device_id,timestamp,point,value,unit\nAHU-TEST,2026-10-07T08:00:00+08:00,送风温度,19.5,C\nAHU-TEST,2026-10-07T09:00:00+08:00,送风温度,20.5,C')});
 await page.locator('[data-action="field-import"]').click();
 await page.getByText('已导入 2 条，跳过 0 条重复记录',{exact:true}).waitFor();
 await page.locator('[data-action="field-tab"][data-tab="trend"]').click();
 await page.locator('svg.field-chart').waitFor();
 assert.equal(await page.locator('svg.field-chart circle').count(),2);
 await page.screenshot({path:join(artifacts,'field-desktop.png'),fullPage:true});
 await page.locator('[data-action="field-tab"][data-tab="notes"]').click();
 await page.locator('[data-action="field-note"]').click();
 await page.locator('#field-deviceId').selectOption(state.state.devices[0].id);
 await page.locator('#field-phenomenon').fill('温度偏低，待现场验证');
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 await page.locator('[data-action="field-resolve"]').click();
 await page.locator('#field-conclusion').fill('现场复测正常');
 await page.locator('#saveButton').click();
 await page.locator('#modalBackdrop').waitFor({state:'hidden'});
 await page.getByText('现场复测正常',{exact:true}).waitFor();
 await page.locator('#fieldMode').selectOption('demo');
 await page.locator('.demo-notice').waitFor();
 await page.locator('#fieldMode').selectOption('real');
 await page.getByText('现场复测正常',{exact:true}).waitFor();
 await page.setViewportSize({width:390,height:844});
 await page.locator('[data-action="field-tab"][data-tab="trend"]').click();
 await page.screenshot({path:join(artifacts,'field-mobile.png'),fullPage:true});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 await page.setViewportSize({width:1440,height:1000});
 await page.locator('[data-view="today"]').click();
 await page.getByRole('heading',{name:'今日',exact:true}).waitFor();
 await page.screenshot({path:join(artifacts,'today-desktop.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:join(artifacts,'today-mobile.png'),fullPage:true});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 assert.deepEqual(errors,[]);
 assert.equal(serverErrors,'');
 console.log(JSON.stringify({ok:true,checks:['web-monitor-controls','field-csv-chart','field-note-resolution','demo-isolation','create-device','unknown-device-stays-empty','negation-not-completed','confirm-message','link-feedback','source-evidence','xss-escaped','openclaw-ledger-adoption','local-work-log','report','sqlite-backup','reload-persistence','mobile-width'],testDatabase:db}));
} finally {await browser?.close();proc.kill();}


