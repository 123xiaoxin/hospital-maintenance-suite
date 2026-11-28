import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtempSync,readFileSync} from 'node:fs';
import {createServer} from 'node:http';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {dirname,extname,join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const mobile = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const {chromium,expect} = createRequire(resolve(mobile,'../maintenance-app/package.json'))('@playwright/test');
const work = mkdtempSync(join(tmpdir(),'inventory-editor-'));
if (!process.argv[2]) throw Error('请提供要核验的 APK');
execFileSync('python',['-c',"import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); z.extractall(sys.argv[2], [n for n in z.namelist() if n.startswith('assets/')])",process.argv[2],work]);
const types = {'.js':'application/javascript','.html':'text/html','.css':'text/css','.json':'application/json','.jpg':'image/jpeg','.png':'image/png'};
const server = createServer((req,res) => {
  const file = new URL(req.url,'http://localhost').pathname.slice(1) || 'index.html';
  if (!/^[a-z0-9.-]+$/.test(file)) {res.writeHead(404).end();return;}
  try {res.setHeader('Content-Type',types[extname(file)]);res.end(readFileSync(join(work,'assets',file)));}
  catch {res.writeHead(404).end();}
});
await new Promise(done => server.listen(0,'127.0.0.1',done));
const browser = await chromium.launch({channel:'msedge'});
try {
  const page = await browser.newPage({viewport:{width:360,height:740},hasTouch:true});
  const errors = [];
  page.on('pageerror',e => errors.push(e.message));
  const loc = s => page.locator(s);
  const back = () => page.evaluate(() => window.onInventoryBack());
  const draftKey = 'cn.maintenance.inventory.draft.v1';
  const device = loc('#deviceForm'), editor = loc('#pointForm'), custom = loc('#customPointForm');
  await page.goto('http://127.0.0.1:' + server.address().port);
  await loc('#addDevice').click();
  await device.locator('[name=name]').fill('手机专项核验');
  await device.locator('[name=type]').selectOption('water');
  await device.locator('[name=connection]').selectOption('mixed');
  await back();
  await expect(loc('#draftDialog')).toBeVisible();
  await loc('#keepEditing').click();
  await page.reload();
  await expect(device.locator('[name=name]')).toHaveValue('手机专项核验');
  await loc('#saveDevice').click();
  await expect(loc('#deviceName')).toHaveText('手机专项核验');

  for (const side of ['water-supply','water-return']) {
    await loc('#unitDiagram .ud-valve-body-symbol').tap();
    await expect(loc('#pointFormTitle')).toHaveText('调节阀阀体');
    await editor.locator('[name=zone]').selectOption(side);
    await loc('#savePoint').click();
    await loc('#unitDiagram .ud-valve-actuator-symbol').tap();
    await expect(loc('#pointFormTitle')).toHaveText('电动执行器');
    await expect(editor.locator('[name=zone]')).toHaveValue(side);
    await back();
    for (const id of ['supply-pressure','supply-temperature','return-pressure','return-temperature']) {
      const gauge=loc('#unitDiagram [data-point="'+id+'"]');
      const name=(await gauge.getAttribute('aria-label')).split('，')[0];
      await gauge.locator('.ud-gauge-symbol').tap();
      await expect(loc('#pointFormTitle')).toHaveText(name);
      await back();
    }
  }
  for(const id of ['supply-pressure','return-temperature','water-valve-body','water-valve-actuator']) {
    const target=loc('[data-touch-point="'+id+'"]');
    const box=await target.boundingBox(); assert.ok(box.width>=44 && box.height>=44);
    await target.tap();
    await expect(loc('#pointDialog')).toBeVisible();
    if(id!=='water-valve-actuator'){await back(); continue;}
    await editor.locator('[name=note]').fill('待核对执行器');
    await editor.locator('[value=fault]').check();
  }
  await loc('#actuatorReference summary').click();
  await loc('[data-preview-circuit=close]').click();
  await expect(page.frameLocator('#referenceFrame iframe').locator('[data-highlighted=true]')).toHaveAttribute('data-circuit-id','close');
  assert.ok((await loc('#referenceFrame iframe').boundingBox()).height>400);
  await back();
  await expect(editor.locator('[name=note]')).toHaveValue('待核对执行器');
  await page.reload();
  await expect(editor.locator('[name=note]')).toHaveValue('待核对执行器');
  await expect(editor.locator('[value=fault]')).toBeChecked();
  await loc('#savePoint').click();
  await loc('#pointsTab').click();
  for(const name of ['附加压力甲','附加压力乙']){
    await loc('#addCustomPoint').click();
    await custom.locator('[name=name]').fill(name);
    await custom.locator('[name=zone]').selectOption('water-supply');
    await custom.locator('[value=normal]').check();
    await page.reload();
    await expect(custom.locator('[name=name]')).toHaveValue(name);
    await loc('#saveCustomPoint').click();
  }
  await loc('#diagramTab').click();
  const group=loc('[data-zone=water-supply]');
  await expect(group).toHaveAttribute('aria-label',/共 4 个点位/);
  await group.press('Enter');
  await expect(loc('#zoneGroupLabel')).toHaveText(/4 个点位/);
  await expect(loc('#pointList button')).toHaveCount(4);
  await loc('#pointList button').getByText('附加压力甲').click();
  await custom.locator('[name=note]').fill('未保存自定义备注');
  await page.reload();
  await expect(custom.locator('[name=note]')).toHaveValue('未保存自定义备注');
  await custom.locator('[data-close-dialog]').first().click();
  await loc('#discardDraft').click();
  await expect(loc('#customPointDialog')).toBeHidden();
  await loc('#cabinetTab').click();
  await expect(loc('#cabinetView')).toBeVisible();
  await loc('#editDevice').click();
  await device.locator('[name=name]').fill('过期草稿');
  await page.evaluate(async()=>{const s=await import('./store.js');await s.initStore();const row=s.listDevices()[0];s.saveDevice({...row,name:'较新台账'});});
  await loc('#saveDevice').click();
  await expect(loc('#draftDialog')).toBeVisible();
  await expect(loc('#draftPreview')).toContainText('过期草稿');
  await page.reload();
  await expect(loc('#draftDialog')).toBeVisible();
  await loc('#discardDraft').click();
  await expect(loc('#deviceName')).toHaveText('较新台账');
  assert.equal(await page.evaluate(key=>localStorage.getItem(key),draftKey),null);
  await loc('#backDevices').click();
  await expect(loc('[data-stat=devices]')).toHaveText('1');
  await expect(loc('[data-stat=fault]')).toHaveText('1');
  assert.deepEqual(errors,[]);
  console.log('手机专项核验通过：三类草稿恢复、丢弃及版本保护，仪表/阀独立点选，分区计数、离线回路、台账统计。');
}finally{await browser.close();await new Promise(done=>server.close(done));}
