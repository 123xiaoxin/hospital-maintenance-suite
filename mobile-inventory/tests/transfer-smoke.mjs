import assert from 'node:assert/strict';
import {spawn, execFileSync} from 'node:child_process';
import {createServer} from 'node:http';
import {mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {dirname, extname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {setTimeout as delay} from 'node:timers/promises';

const mobile = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const desktop = resolve(mobile, '../wechat-maintenance-monitor');
const {chromium, expect} = createRequire(resolve(mobile, '../maintenance-app/package.json'))('@playwright/test');
const temp = mkdtempSync(join(tmpdir(), 'offline-inventory-'));
const apk = process.argv[2];
if (!apk) throw Error('请传入要验证的 APK 路径');
function extractAssets(file, folder) {
  execFileSync('python', ['-c', 'import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); z.extractall(sys.argv[2], [x for x in z.namelist() if x.startswith("assets/")])', file, folder]);
  return join(folder,'assets');
}
const latestAssets = extractAssets(apk,temp);
let servedAssets = latestAssets;
const upgrade = process.argv.indexOf('--upgrade-from');
if (upgrade >= 0) servedAssets = extractAssets(process.argv[upgrade+1], join(temp,'previous'));
const types = {'.js':'application/javascript','.css':'text/css','.html':'text/html','.json':'application/json','.jpg':'image/jpeg','.png':'image/png'};
const phoneServer = createServer((req,res) => {
  const name = new URL(req.url,'http://localhost').pathname.slice(1) || 'index.html';
  if (!/^[a-z0-9.-]+$/.test(name)) {res.writeHead(404).end(); return;}
  try {
    res.setHeader('Cache-Control','no-store');
    res.setHeader('Content-Type',types[extname(name)] || 'application/octet-stream');
    res.end(readFileSync(join(servedAssets,name)));
  }
  catch {res.writeHead(404).end();}
});
await new Promise(resolve => phoneServer.listen(0,'127.0.0.1',resolve));
const portProbe = createServer();
await new Promise(resolve => portProbe.listen(0,'127.0.0.1',resolve));
const port = portProbe.address().port;
await new Promise(resolve => portProbe.close(resolve));
const deskUrl = 'http://127.0.0.1:' + port;
const service = spawn('python',['server.py','--port',String(port),'--db',join(temp,'records.sqlite3')],{cwd:desktop,windowsHide:true,env:{...process.env,ECM_ENABLED:'false'}});
let browser;
try {
  for(let attempt=0;attempt<60;attempt++){
    if((await fetch(deskUrl+'/api/health').catch(()=>null))?.ok) break;
    assert.ok(service.exitCode===null && attempt<59,'临时工作台启动失败'); await delay(120);
  }
  browser = await chromium.launch({channel:'msedge'});
  const phone = await browser.newPage({viewport:{width:390,height:844},hasTouch:true,isMobile:true});
  const exported = join(temp,'phone.json');
  await phone.exposeFunction('storeExport', (name, json) => {assert.ok(name.endsWith('.json'));writeFileSync(exported,json);});
  if (process.argv.includes('--compat')) await phone.addInitScript(()=>{ delete Object.hasOwn; });
  await phone.addInitScript(()=>{
    window.InventoryAndroid={exportFile:async(name, json)=>{await window.storeExport(name,json);window.onInventoryExport('saved');}};
  });
  await phone.goto('http://127.0.0.1:'+phoneServer.address().port+'/index.html');
  await phone.locator('#addDevice').click();
  const form=phone.locator('#deviceForm');
  for(const [key,value] of Object.entries({name:'离线核验机组',code:'QA-OFFLINE',location:'设备层'})) await form.locator('[name="'+key+'"]').fill(value);
  for(const [key,value] of Object.entries({status:'维修中',type:'water',connection:'mixed',controller:'ddc',layout:'separate'})) await form.locator('[name="'+key+'"]').selectOption(value);
  await phone.locator('#saveDevice').click();
  await phone.locator('#unitDiagram .ud-valve-actuator-symbol').click();
  await phone.locator('#pointForm [value="fault"]').check();
  await phone.locator('#pointForm [name="note"]').fill('只发现执行器故障');
  await phone.locator('#actuatorReference summary').click();
  await phone.locator('[data-preview-circuit="close"]').click();
  await expect(phone.frameLocator('#referenceFrame iframe').locator('[data-circuit-id="close"]')).toHaveAttribute('data-highlighted','true');
  await phone.locator('#returnToPoint').click();
  await expect(phone.locator('#pointForm [name="note"]')).toHaveValue('只发现执行器故障');
  await phone.locator('#savePoint').click();
  await phone.locator('#pointsTab').click();
  await phone.locator('#addCustomPoint').click();
  const extra = phone.locator('#customPointForm');
  await extra.locator('[name="name"]').fill('回水压力表 2');
  await extra.locator('[name="zone"]').selectOption('water-return');
  await extra.locator('[name="kind"]').selectOption('pressure');
  await extra.locator('[value="normal"]').check();
  await phone.locator('#saveCustomPoint').click();
  await expect(phone.locator('#customPointDialog')).toBeHidden();
  await phone.locator('#backDevices').click();
  // An Android update keeps the same origin and WebView data directory.
  servedAssets = latestAssets;
  await phone.reload();
  await expect(phone.locator('[data-stat="fault"]')).toHaveText('1');
  assert.equal(await phone.locator('[data-stat="withFault"]').textContent(),'1');
  await phone.locator('#exportData').click();
  await expect.poll(()=>{try{return JSON.parse(readFileSync(exported)).devices.length;}catch{return 0;}}).toBe(1);
  const data=JSON.parse(readFileSync(exported)); assert.equal(data.devices[0].status,'维修中');
  const gauge=data.devices[0].points.find(point=>point.name==='回水压力表 2');
  assert.equal(gauge.owner,'water');
  const desk=await browser.newPage();await desk.goto(deskUrl+'/inventory.html');
  const importFile=async(page=desk)=>{
    await page.locator('#openImport').click();await page.locator('#inventoryFile').setInputFiles(exported);
    await page.locator('#confirmImport').click();await expect(page.locator('#importDialog')).toBeHidden();
  };
  await importFile();await expect(desk.locator('#importResult')).toContainText('新增 1 台');
  await expect(desk.locator('[data-total="fault"]')).toHaveText('1');
  await expect(desk.locator('[data-total="normal"]')).toHaveText('1');
  await expect(desk.locator('#inventoryDevices')).toContainText('维修中');
  await importFile();await expect(desk.locator('#importResult')).toContainText('未变更 1 台');
  await desk.locator('#inventoryDevices a').click();
  await expect(desk.locator('#drawing [data-point="water-valve-actuator"]')).toHaveAttribute('aria-label',/故障/);
  await expect(desk.locator('#drawing [data-point="water-valve-body"]')).toHaveAttribute('aria-label',/未核查/);
  await expect(desk.locator('#drawing [data-point="'+gauge.id+'"]').first()).toHaveAttribute('aria-label',/回水压力表 2.*正常/);
  await desk.locator('#showCabinet').click();
  await expect(desk.locator('#cabinetController')).toHaveValue('ddc');
  await expect(desk.locator('#cabinetLayout')).toHaveValue('separate');
  const intake = await browser.newPage();
  await intake.goto(deskUrl+'/inventory.html');
  await desk.locator('#showUnit').click();
  await desk.locator('#drawing [data-point="fan"]').first().click();
  const pcPoint = desk.locator('#pointForm');
  await pcPoint.locator('[name="note"]').fill('电脑交班备注');
  await phone.locator('#list [data-device]').first().click();
  await phone.locator('#pointsTab').click();
  await phone.locator('[data-edit-point="fan"]').click();
  await phone.locator('#pointForm [value="fault"]').check();
  await phone.locator('#pointForm [name="note"]').fill('手机发现轴承异响');
  await phone.locator('#savePoint').click();
  await phone.locator('#backDevices').click();
  await phone.locator('#exportData').click();
  await expect.poll(()=>JSON.parse(readFileSync(exported)).devices[0].revision).toBeGreaterThan(data.devices[0].revision);
  await importFile(intake);
  await desk.locator('#savePoint').click();
  await expect(desk.locator('#formError')).toContainText('手机发现轴承异响');
  await expect(pcPoint.locator('[value="fault"]')).toBeChecked();
  await desk.locator('#savePoint').click();
  await expect(desk.locator('#pointDialog')).toBeHidden();
  await expect(desk.locator('#drawing [data-point="fan"]').first()).toHaveAttribute('aria-label',/故障/);
  await expect(intake.locator('[data-total="fault"]')).toHaveText('2');

  // A new phone entered this physical gauge independently. Staff must explicitly identify it.
  const second = structuredClone(data);
  const row = second.devices[0];
  row.id = crypto.randomUUID(); row.revision = 1;
  row.points = [{...gauge,id:'extra-'+crypto.randomUUID()}];
  writeFileSync(exported,JSON.stringify(second));
  await importFile(intake);
  await expect(intake.locator('#reviewPanel')).toBeVisible();
  await intake.reload();
  const review = intake.locator('.review-row').filter({hasText:'回水压力表 2'});
  await expect(review).toHaveCount(1);
  const select = review.locator('select');
  const samePoint = await select.locator('option[value^="same:"]').getAttribute('value');
  await select.selectOption(samePoint);
  await review.getByRole('button',{name:'确认处理'}).click();
  await expect(intake.locator('#reviewPanel')).toBeHidden();
  await importFile(intake);
  await expect(intake.locator('[data-total="normal"]')).toHaveText('1');
  await expect(intake.locator('[data-total="devices"]')).toHaveText('1');
  await phone.screenshot({path:join(temp,'手机盘点.png')});
  console.log('通过 APK 离线巡检、导出合并、电脑旧表单并发保护和同只仪表核对。');
  if (upgrade >= 0) console.log('在旧版创建的设备、故障和自定义点位经同源升级保留。');
  console.log(temp);
} finally {
  await browser?.close();
  service.kill();
  await new Promise(resolve => phoneServer.close(resolve));
}
