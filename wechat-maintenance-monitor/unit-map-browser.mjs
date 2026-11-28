import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {mkdtempSync} from 'node:fs';
import {createRequire} from 'node:module';
import {createServer} from 'node:net';
import {tmpdir} from 'node:os';
import {dirname, join} from 'node:path';
import {setTimeout as sleep} from 'node:timers/promises';
import {fileURLToPath} from 'node:url';
import {checkCabinetPage} from './unit-cabinet-browser-check.mjs';

const root = dirname(fileURLToPath(import.meta.url));
const {chromium, expect} = createRequire(new URL('../maintenance-app/package.json', import.meta.url))('@playwright/test');
const output = mkdtempSync(join(tmpdir(), 'unit-map-browser-'));
const db = join(output, 'records.sqlite3');
const seed = spawnSync('python', ['-c', `
import sqlite3, sys, json
db = sqlite3.connect(sys.argv[1])
db.executescript("""
    CREATE TABLE workbench_state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE unit_map_points (device_id TEXT NOT NULL, point_id TEXT NOT NULL, name TEXT NOT NULL,
      zone TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL, PRIMARY KEY(device_id,point_id));
""")
state = {key: [] for key in ('devices', 'orders', 'plans', 'replacements', 'todos', 'logs')}
for code in ('MAP-A', 'MAP-B'):
    state['devices'].append({'id':code, 'code':code, 'name':code, 'status':'在用'})
db.execute('INSERT INTO workbench_state VALUES(1,1,?)', (json.dumps(state),))
db.executemany('INSERT INTO unit_map_points VALUES(?,?,?,?,?,?,?)', [
  ('local:MAP-A', 'in-pressure', '旧冷凝器进水压力表', 'water-in', 'pressure', 'fault', '旧冷凝器表针卡滞'),
  ('local:MAP-A', 'fan', '送风机', 'body', 'component', 'normal', '旧风机核查完成'),
])
db.commit()
db.close()
`, db], {cwd:root, encoding:'utf8', windowsHide:true});
assert.equal(seed.status, 0, seed.stderr);

const listener = createServer();
await new Promise(resolve => listener.listen(0, '127.0.0.1', resolve));
const port = listener.address().port;
await new Promise(resolve => listener.close(resolve));
const url = 'http://127.0.0.1:' + port;
const server = spawn('python', [join(root, 'server.py'), '--port', String(port), '--db', db], {
  cwd:root, windowsHide:true, env:{...process.env, ECM_ENABLED:'false'},
  stdio:['ignore', 'ignore', 'pipe']
});
let serverErrors = '';
server.stderr.on('data', value => { serverErrors += value; });
let browser;
try {
  for (let attempt = 0; attempt < 60; attempt++) {
    const response = await fetch(url + '/api/health').catch(() => null);
    if (response?.ok) break;
    assert.equal(server.exitCode, null, serverErrors);
    assert.ok(attempt < 59, '本地测试工作台启动超时');
    await sleep(100);
  }
  browser = await chromium.launch({channel:'msedge', headless:true});
  const page = await browser.newPage({viewport:{width:1512, height:982}, deviceScaleFactor:1});
  const errors = [];
  const mapWrites = [];
  page.on('pageerror', error => { errors.push(error.message); });
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST' && path.startsWith('/api/unit-map/')) mapWrites.push(path);
  });
  await page.goto(url);
  await page.getByText('机组巡检图', {exact:true}).click();
  await expect(page).toHaveURL(/\/unit-map\.html(?:[?#].*)?$/);
  const drawing = page.locator('#drawingCard');
  const list = page.locator('#pointList');
  const dialog = page.locator('#pointDialog');
  const form = page.locator('#pointForm');
  const electricalLinks = dialog.locator('#electricalLinks');
  const note = form.locator('[name="note"]');
  const typePicker = page.locator('#mapType');
  const airForm = page.locator('#airForm');
  const label = airForm.locator('#airLabel');
  const connection = airForm.locator('#airConnection');
  const outdoorDamper = drawing.locator('svg [data-point]').filter({hasText:/新风阀/}).first();
  const returnDamper = drawing.locator('svg [data-point]').filter({hasText:/回风阀/}).first();
  const legacy = page.locator('#legacyRecords');
  const common = ['intake', 'filter', 'fan', 'outlet'];
  const valveBody = 'water-valve-body', actuator = 'water-valve-actuator';
  const valveParts = [valveBody, actuator];
  const symbols = {[valveBody]:'.ud-valve-body-symbol', [actuator]:'.ud-valve-actuator-symbol'};
  const water = ['water-coil', ...valveParts, 'supply-pressure', 'supply-temperature', 'return-pressure', 'return-temperature'];
  const waterBase = common.length + water.length;
  const dx = ['dx-coil', 'liquid-line', 'gas-line'];
  const point = id => drawing.locator('svg [data-point="' + id + '"]').first();
  async function openPoint(id) {
    const target = typeof id === 'string' ? point(id) : id;
    await target.click();
    await expect(dialog).toBeVisible();
  }
  async function changeStatus(id, status, remark) {
    await openPoint(id);
    await savePointStatus(status, remark);
  }
  async function savePointStatus(status, remark) {
    await form.locator('label:has(input[name="status"][value="' + status + '"])').click();
    await note.fill(remark);
    await form.getByRole('button', {name:'保存标注'}).click();
    await expect(dialog).not.toBeVisible();
  }
  async function openValveSymbol(id) {
    const symbol = point(id).locator(symbols[id]);
    await symbol.scrollIntoViewIfNeeded();
    const center = await symbol.evaluate(node => {
      const box = node.getBoundingClientRect();
      const x = box.left + box.width / 2, y = box.top + box.height / 2;
      const hit = document.elementFromPoint(x, y);
      return {x, y, id:hit?.closest('[data-point]')?.dataset.point,
        onLabel:!!hit?.closest('.ud-label')};
    });
    assert.equal(center.id, id, '点击实体图标中心应命中该部件的独立点位');
    assert.equal(center.onLabel, false, '需要点在阀体或执行器上');
    await page.mouse.click(center.x, center.y);
    await expect(dialog).toBeVisible();
    await expect(form.locator('[name="name"]')).toHaveValue(id === valveBody ? /阀体$/ : /执行器$/);
  }
  async function expectValveOn(zone) {
    const coil = await point('water-coil').boundingBox();
    const midpoint = coil.x + coil.width / 2;
    const group = list.locator('.point-group').filter({has:page.getByRole('heading',
      {name:zone === 'water-supply' ? '冷冻水供水' : '冷冻水回水', exact:true})});
    for (const id of valveParts) {
      const part = await point(id).locator(symbols[id]).boundingBox();
      assert.ok(zone === 'water-supply' ? part.x + part.width < midpoint : part.x > midpoint,
        id + ' 应位于表冷器的' + (zone === 'water-supply' ? '供水侧（左）' : '回水侧（右）'));
      await expect(group.locator('[data-point="' + id + '"]')).toBeVisible();
    }
  }
  async function expectState(id, status, remark) {
    await openPoint(id);
    await expect(form.locator('input[name="status"]:checked')).toHaveValue(status);
    await expect(note).toHaveValue(remark);
    await page.keyboard.press('Escape');
    await expect(dialog).not.toBeVisible();
  }
  async function chooseDevice(code) {
    const options = page.locator('#mapDevice option').filter({hasText:code});
    await expect(options).toHaveCount(1);
    const value = await options.getAttribute('value');
    const loaded = page.waitForResponse(response =>
      response.request().method() === 'GET' && new URL(response.url()).pathname === '/api/unit-map' &&
      new URL(response.url()).searchParams.get('deviceId') === value && response.ok());
    await page.locator('#mapDevice').selectOption(value);
    await loaded;
    await expect(typePicker).toBeEnabled();
  }
  async function expectAirLayout(layout) {
    await expect(connection).toHaveValue(layout);
    const branches = [[outdoorDamper, '新风口', 'outdoor'], [returnDamper, '回风口', 'return']];
    for (const [damper, inletName, branch] of branches) {
      const port = drawing.locator('svg text').filter({hasText:inletName});
      if (layout === branch || layout === 'mixed') {
        await expect(damper).toBeVisible();
        await expect(port).toBeVisible();
      } else {
        await expect(damper).toHaveCount(0);
        await expect(port).toHaveCount(0);
      }
    }
  }
  async function readSavedMap(code) {
    const response = await page.request.get(url + '/api/unit-map?deviceId=' + encodeURIComponent('local:' + code));
    assert.equal(response.status(), 200);
    return response.json();
  }
  async function previewAir(layout, total, faults, normal) {
    const writes = mapWrites.length;
    await connection.selectOption(layout);
    await expectAirLayout(layout);
    const listed = list.locator('[data-point]');
    await expect(listed).toHaveCount(total);
    for (const [id, layouts] of [['outdoor-damper', ['outdoor','mixed']], ['return-damper', ['return','mixed']]]) {
      await expect(list.locator('[data-point="' + id + '"]')).toHaveCount(layouts.includes(layout) ? 1 : 0);
    }
    await expect(page.locator('#totalCount')).toHaveText(String(total));
    await expect(page.locator('#faultCount')).toHaveText(String(faults));
    await expect(page.locator('#normalCount')).toHaveText(String(normal));
    assert.equal(mapWrites.length, writes, '预览风路时产生了写请求');
  }
  async function saveAir(name, layout) {
    const previous = await connection.inputValue();
    await label.fill(name);
    await expect(connection).toHaveValue(previous);
    if (layout !== previous) await connection.selectOption(layout);
    const saved = await page.locator('#mapMode').inputValue() === 'real'
      ? page.waitForResponse(r => r.request().method() === 'POST' && r.url().includes('/api/unit-map/') && r.ok())
      : Promise.resolve();
    await airForm.locator('#saveAir').click();
    await saved;
    await expect(label).toHaveValue(name);
    await expectAirLayout(layout);
  }
  async function selectType(type) {
    await typePicker.selectOption(type);
    await expect(typePicker).toHaveValue(type);
    const active = type === 'water' ? water : dx;
    const hidden = type === 'water' ? dx : water;
    for (const id of [...common, ...active]) await expect(point(id)).toBeVisible();
    for (const id of [...hidden, 'condenser', 'in-pressure']) await expect(point(id)).toHaveCount(0);
    for (const id of valveParts) await expect(list.locator('[data-point="' + id + '"]')).toHaveCount(type === 'water' ? 1 : 0);
    await expect(list.locator('[data-point="water-control-valve"]')).toHaveCount(0);
    await expect(list).not.toContainText('冷凝器');
  }
  async function newGauge(type, name) {
    await page.locator('#addPoint').click();
    const zones = form.locator('[name="zone"]');
    const zone = zones.locator('option').filter({hasText:type === 'water' ? /回水/ : /液管/});
    await expect(zone).toHaveCount(1);
    const wrongZones = zones.locator('option').filter({hasText:type === 'water' ? /液管|气管/ : /供水|回水/});
    await expect(wrongZones).toHaveCount(0);
    await zones.selectOption(await zone.getAttribute('value'));
    await form.locator('[name="kind"]').selectOption('pressure');
    await form.locator('[name="name"]').fill(name);
    await form.getByRole('button', {name:'添加点位'}).click();
    await expect(dialog).not.toBeVisible();
    await expect(list).toContainText(name);
  }
  async function expectNoCircuit(id) {
    await openPoint(id);
    await expect(electricalLinks).not.toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).not.toBeVisible();
  }
  async function checkJk35CircuitLinks() {
    const circuits = {
      open: {plc:'DO-A', wire:'101', strip:'TB-DEMO', terminal:'1', actuatorTerminal:'3', label:/开/},
      close: {plc:'DO-B', wire:'102', strip:'TB-DEMO', terminal:'2', actuatorTerminal:'2', label:/关/}
    };
    await openPoint(actuator);
    await expect(electricalLinks).toBeVisible();
    await expect(electricalLinks.getByRole('link')).toHaveCount(2);
    await expect(electricalLinks.locator('#valveCommon')).toContainText(/COM.*TB-DEMO\s*[:：]\s*3.*端子\s*1/);
    await dialog.evaluate(node => node.ownerDocument.activeElement.blur());
    await page.mouse.move(0, 0);
    await dialog.screenshot({path:join(output, 'jk35-actuator.png')});
    for (const [circuit, expected] of Object.entries(circuits)) {
      const route = '/jk35-circuit.html?circuit=' + circuit;
      const link = electricalLinks.locator('a[href$="' + route.slice(1) + '"]');
      await expect(link).toHaveAttribute('target', '_blank');
      await expect(link).toContainText(expected.plc);
      await expect(link).toContainText(expected.wire);
      const [popup] = await Promise.all([page.waitForEvent('popup'), link.click()]);
      try {
        await expect(popup).toHaveURL(url + route);
        const diagram = popup.locator('#circuitDiagram');
        const active = diagram.locator('[data-circuit-id="' + circuit + '"]');
        await expect(active).toHaveAttribute('data-highlighted', 'true');
        await expect(diagram.locator('[data-highlighted="true"][data-circuit-id]')).toHaveCount(1);
        const other = circuit === 'open' ? 'close' : 'open';
        const lineStyle = node => {
          const style = getComputedStyle(node);
          return {color:style.stroke, width:parseFloat(style.strokeWidth)};
        };
        const chosen = await active.locator('.c-wire').first().evaluate(lineStyle);
        const inactive = await diagram.locator('[data-circuit-id="' + other + '"] .c-wire').first().evaluate(lineStyle);
        assert.notEqual(chosen.color, inactive.color);
        assert.ok(chosen.width > inactive.width, '选中回路应有可见的加粗线条');
        for (const [field, value] of Object.entries(expected)) {
          const observed = active.locator('[data-field="' + field + '"]');
          if (['wire', 'terminal', 'actuatorTerminal'].includes(field)) {
            await expect(observed).toContainText(new RegExp('(?:^|\\D)' + value + '(?:\\D|$)'));
          } else {
            await expect(observed).toContainText(value);
          }
        }
        await expect(popup.locator('#circuitPicker [data-circuit="' + circuit + '"]')).toHaveAttribute('aria-pressed', 'true');
        await popup.screenshot({path:join(output, 'jk35-' + circuit + '.png'), fullPage:true});
        await popup.locator('#circuitPicker [data-circuit="' + other + '"]').click();
        await expect(diagram.locator('[data-circuit-id="' + other + '"]')).toHaveAttribute('data-highlighted', 'true');
        await expect(active).not.toHaveAttribute('data-highlighted', 'true');
        await popup.setViewportSize({width:390, height:844});
        assert.ok(await popup.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
          '窄屏接线图页面不应横向溢出');
      } finally { await popup.close(); }
      await expect(dialog).toBeVisible();
    }
    await page.keyboard.press('Escape');
    await expect(dialog).not.toBeVisible();
  }

  await selectType('water');
  await expect(drawing).toContainText('表冷器');
  await expect(label).toHaveValue('循环机组');
  await expect(label).toHaveAttribute('list', /\S+/);
  await expectAirLayout('mixed');
  await previewAir('return', waterBase + 1, 0, 0);
  await page.reload();
  await expectAirLayout('mixed');
  for (const id of valveParts) {
    await point(id).focus();
    await page.keyboard.press(id === actuator ? 'Space' : 'Enter');
    await expect(dialog).toBeVisible();
    await expect(form.locator('[name="name"]')).toHaveValue(id === valveBody ? /阀体$/ : /执行器$/);
    await page.keyboard.press('Escape');
    await expect(dialog).not.toBeVisible();
  }
  await openValveSymbol(actuator);
  await savePointStatus('fault', '示例：调节阀执行器卡滞');
  await page.reload();
  await expect(list.locator('[data-point="' + actuator + '"]')).toContainText('故障');
  await expect(list.locator('[data-point="' + valveBody + '"]')).toContainText('未核查');
  await expect(page.locator('#faultCount')).toHaveText('1');
  await typePicker.focus();
  await page.mouse.move(0, 0);
  await expect(page.locator('#toast')).not.toBeVisible({timeout:7000});
  await page.screenshot({path:join(output, 'desktop.png'), fullPage:true});
  await drawing.screenshot({path:join(output, 'water.png')});
  const examplePicker = page.locator('#mapDevice');
  await expect(examplePicker).toHaveValue('demo');
  await expectNoCircuit(actuator);
  await expect(examplePicker.locator('option[value="jk35"]')).toHaveText(/教学示例.*水阀接线示例/);
  await examplePicker.selectOption('jk35');
  await expect(page).toHaveURL(/[?&]example=jk35(?:&|$)/);
  await expect(typePicker).toHaveValue('water');
  await expectState(actuator, 'uninspected', '');
  await checkJk35CircuitLinks();
  await changeStatus(actuator, 'normal', '教学示例已核对');
  await page.goto(url + '/unit-map.html?example=jk35');
  await expect(examplePicker).toHaveValue('jk35');
  await expectState(actuator, 'normal', '教学示例已核对');
  for (const id of [...common, ...water.filter(id => id !== actuator)]) await expectNoCircuit(id);
  await examplePicker.selectOption('demo');
  await expectState(actuator, 'fault', '示例：调节阀执行器卡滞');
  await expectNoCircuit(actuator);
  await changeStatus(outdoorDamper, 'fault', '示例：新风阀执行器卡滞');
  await changeStatus(returnDamper, 'normal', '示例：回风阀开合正常');
  await selectType('dx');
  await expectAirLayout('mixed');
  await expectState(outdoorDamper, 'fault', '示例：新风阀执行器卡滞');
  await expectState(returnDamper, 'normal', '示例：回风阀开合正常');
  await page.reload();
  await expect(point('dx-coil')).toBeVisible();
  await typePicker.focus();
  await page.mouse.move(0, 0);
  await expect(page.locator('#toast')).not.toBeVisible({timeout:7000});
  await drawing.screenshot({path:join(output, 'dx.png')});
  await selectType('water');
  await expectState(actuator, 'fault', '示例：调节阀执行器卡滞');
  await changeStatus(actuator, 'uninspected', '');
  await saveAir('全新风机组', 'mixed');
  await page.reload();
  await expect(label).toHaveValue('全新风机组');
  await expectAirLayout('mixed');
  await saveAir('全新风机组', 'outdoor');
  await expectState(outdoorDamper, 'fault', '示例：新风阀执行器卡滞');
  await saveAir('全新风机组', 'return');
  await expectState(returnDamper, 'normal', '示例：回风阀开合正常');
  await saveAir('回风机组', 'unknown');
  await saveAir('循环机组', 'mixed');
  await expectState(outdoorDamper, 'fault', '示例：新风阀执行器卡滞');
  await changeStatus(outdoorDamper, 'normal', '示例：新风阀执行器已恢复');
  await page.locator('#zoomIn').click();
  await expect(page.locator('#zoomReset')).not.toHaveText('100%');
  await page.locator('#zoomReset').click();
  await expect(page.locator('#zoomReset')).toHaveText('100%');
  await point('fan').focus();
  await page.keyboard.press('Enter');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).not.toBeVisible();
  await changeStatus('supply-pressure', 'fault', '示例：指针卡住');
  await changeStatus('return-temperature', 'fault', '示例：表盘破损');
  await expect(page.locator('#faultCount')).toHaveText('2');
  await page.locator('#faultFilter').click();
  await expect(list).toContainText(/压力表/);
  await expect(list).toContainText(/温度表/);
  await expect(list).not.toContainText(/过滤/);
  await page.reload();
  await expectState('supply-pressure', 'fault', '示例：指针卡住');
  await expectState('return-temperature', 'fault', '示例：表盘破损');

  await openPoint('supply-pressure');
  await note.fill('放弃的改动');
  await dialog.getByRole('button', {name:'取消'}).click();
  await expectState('supply-pressure', 'fault', '示例：指针卡住');
  await changeStatus('return-temperature', 'normal', '已更换并复核');
  await expect(page.locator('#faultCount')).toHaveText('1');
  await expectState('return-temperature', 'normal', '已更换并复核');
  const defaultCount = Number(await page.locator('#totalCount').innerText());
  await newGauge('water', '补装回水压力表');
  await expect(page.locator('#totalCount')).toHaveText(String(defaultCount + 1));
  await changeStatus('filter', 'normal', '过滤器已核查');
  await selectType('dx');
  await expect(drawing).toContainText('液管');
  await expect(drawing).toContainText('气管');
  await expect(list).not.toContainText('补装回水压力表');
  await expectState('filter', 'normal', '过滤器已核查');
  await changeStatus('gas-line', 'fault', '气管保温破损');
  await newGauge('dx', '补装液管压力表');
  await selectType('water');
  await expect(list).toContainText('补装回水压力表');
  await expect(list).not.toContainText('补装液管压力表');
  await expectState('supply-pressure', 'fault', '示例：指针卡住');
  await selectType('dx');
  await expectState('gas-line', 'fault', '气管保温破损');
  await expect(list).toContainText('补装液管压力表');

  await page.locator('#mapMode').selectOption('real');
  await chooseDevice('MAP-A');
  await expect(typePicker).toHaveValue('');
  await expectAirLayout('unknown');
  await saveAir('洁净区一号循环箱', 'mixed');
  await expect(typePicker).toHaveValue('');
  await changeStatus(outdoorDamper, 'fault', '甲机组新风阀连杆松动');
  await changeStatus(returnDamper, 'normal', '甲机组回风阀复核正常');
  await expect(point('supply-pressure')).toHaveCount(0);
  await expect(point('gas-line')).toHaveCount(0);
  await expect(legacy).toBeVisible();
  await legacy.locator('summary').click();
  await expect(legacy.getByText('旧冷凝器表针卡滞', {exact:false}).last()).toBeVisible();
  await expect(legacy).toContainText('旧冷凝器进水压力表');
  await selectType('water');
  await expectAirLayout('mixed');
  await expectState(outdoorDamper, 'fault', '甲机组新风阀连杆松动');
  const localMap = await readSavedMap('MAP-A');
  assert.equal(localMap.type, 'water');
  assert.ok(localMap.legacyPoints.some(p => p.id === 'in-pressure' && p.note === '旧冷凝器表针卡滞'));
  assert.ok(localMap.points.every(p => p.id !== 'in-pressure'));
  await expect(legacy).toContainText('旧冷凝器表针卡滞');
  await expect(list).not.toContainText('旧冷凝器进水压力表');
  await expectState('supply-pressure', 'uninspected', '');
  await expectState('fan', 'normal', '旧风机核查完成');
  await expect(list).not.toContainText('补装回水压力表');
  await previewAir('return', waterBase + 1, 0, 2);
  await previewAir('outdoor', waterBase + 1, 1, 1);
  await previewAir('unknown', waterBase, 0, 1);
  await previewAir('mixed', waterBase + 2, 1, 2);
  await expectState(outdoorDamper, 'fault', '甲机组新风阀连杆松动');
  assert.deepEqual(await readSavedMap('MAP-A'), localMap);
  await previewAir('return', waterBase + 1, 0, 2);
  const beforePointSave = mapWrites.length;
  await changeStatus('supply-temperature', 'normal', '供水温度表复核正常');
  assert.deepEqual(mapWrites.slice(beforePointSave), ['/api/unit-map/point']);
  assert.equal((await readSavedMap('MAP-A')).air.connection, 'mixed');
  await page.reload();
  await expectAirLayout('mixed');
  await expectState('supply-temperature', 'normal', '供水温度表复核正常');
  await expectValveOn('water-return');
  await openValveSymbol(valveBody);
  const valveZone = form.locator('[name="zone"]');
  await expect(valveZone).toHaveValue('water-return');
  assert.deepEqual(await valveZone.locator('option').evaluateAll(items => items.map(o => o.value).sort()),
    ['water-return', 'water-supply']);
  await valveZone.selectOption('water-supply');
  await savePointStatus('normal', '甲机组阀体已复核');
  await expectValveOn('water-supply');
  await openValveSymbol(actuator);
  await expect(valveZone).toHaveValue('water-supply');
  await savePointStatus('fault', '甲机组冷冻水阀执行器无响应');
  await page.reload();
  await expect(point(actuator)).toBeVisible();
  await expectValveOn('water-supply');
  await drawing.screenshot({path:join(output, 'water-supply-valve.png')});
  await expectState(valveBody, 'normal', '甲机组阀体已复核');
  await page.locator('#faultFilter').click();
  await expect(list.locator('[data-point="' + actuator + '"]')).toHaveCount(1);
  await expect(list.locator('[data-point="' + valveBody + '"]')).toHaveCount(0);
  await page.locator('#allFilter').click();
  await openValveSymbol(actuator);
  await expect(valveZone).toHaveValue('water-supply');
  await expect(form.locator('input[name="status"]:checked')).toHaveValue('fault');
  await expect(note).toHaveValue('甲机组冷冻水阀执行器无响应');
  await valveZone.selectOption('water-return');
  await form.getByRole('button', {name:'保存标注', exact:true}).click();
  await expect(dialog).not.toBeVisible();
  await expectValveOn('water-return');
  await changeStatus(valveBody, 'fault', '甲机组阀体疑似内漏');
  await changeStatus(actuator, 'normal', '电动执行器更换后复核');
  await page.locator('#faultFilter').click();
  await expect(list.locator('[data-point="' + valveBody + '"]')).toHaveCount(1);
  await expect(list.locator('[data-point="' + actuator + '"]')).toHaveCount(0);
  await page.locator('#allFilter').click();
  await expectState(valveBody, 'fault', '甲机组阀体疑似内漏');
  await changeStatus(valveBody, 'uninspected', '阀体待复检');
  await expectState(actuator, 'normal', '电动执行器更换后复核');
  for (const id of ['supply-pressure', 'supply-temperature', 'return-pressure', 'return-temperature']) {
    await openPoint(id);
    await expect(form.locator('[name="zone"]')).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(dialog).not.toBeVisible();
  }
  await expectState('water-coil', 'uninspected', '');
  await changeStatus('supply-pressure', 'fault', '甲机组供水表故障');
  await newGauge('water', '甲回水压力表');
  await saveAir('洁净区一号循环箱', 'return');
  await expectState(valveBody, 'uninspected', '阀体待复检');
  await expectState(actuator, 'normal', '电动执行器更换后复核');
  await selectType('dx');
  await expectAirLayout('return');
  await expectState(returnDamper, 'normal', '甲机组回风阀复核正常');
  await expectState('gas-line', 'uninspected', '');
  await expect(list).not.toContainText('甲回水压力表');
  await changeStatus('liquid-line', 'fault', '甲机组液管保温破损');
  await chooseDevice('MAP-B');
  await expect(typePicker).toHaveValue('');
  await expectAirLayout('unknown');
  await expect(label).toHaveValue('');
  const unknownMap = await readSavedMap('MAP-B');
  const beforeDamper = mapWrites.length;
  await label.fill('洁净区一号循环箱');
  await previewAir('outdoor', 5, 0, 0);
  await openPoint(outdoorDamper);
  await expect(form.getByRole('button', {name:'保存风路和标注', exact:true})).toBeVisible();
  await note.fill('取消的乙机组标注');
  await dialog.getByRole('button', {name:'取消', exact:true}).click();
  assert.equal(mapWrites.length, beforeDamper);
  assert.deepEqual(await readSavedMap('MAP-B'), unknownMap);
  await expectState(outdoorDamper, 'uninspected', '');
  await openPoint(outdoorDamper);
  await form.locator('label:has(input[name="status"][value="fault"])').click();
  await note.fill('乙机组新风阀待检修');
  await form.getByRole('button', {name:'保存风路和标注', exact:true}).click();
  await expect(dialog).not.toBeVisible();
  assert.deepEqual(mapWrites.slice(beforeDamper), ['/api/unit-map/point'], '接管与标注应在同一笔请求中提交');
  await page.reload();
  await expectAirLayout('outdoor');
  await expect(label).toHaveValue('洁净区一号循环箱');
  await expectState(outdoorDamper, 'fault', '乙机组新风阀待检修');
  await selectType('water');
  await expectState('supply-pressure', 'uninspected', '');
  await expectState('fan', 'uninspected', '');
  for (const id of valveParts) await expectState(id, 'uninspected', '');
  await expectNoCircuit(actuator);
  await expect(legacy).not.toContainText('旧冷凝器进水压力表');
  const savedB = await readSavedMap('MAP-B');
  await previewAir('mixed', waterBase + 2, 1, 0);
  await chooseDevice('MAP-A');
  assert.deepEqual(await readSavedMap('MAP-B'), savedB);
  await expect(typePicker).toHaveValue('dx');
  await page.reload();
  await expect(typePicker).toHaveValue('dx');
  await expect(label).toHaveValue('洁净区一号循环箱');
  await expectAirLayout('return');
  const savedReturn = await readSavedMap('MAP-A');
  await previewAir('mixed', 9, 2, 2);
  await expectState(outdoorDamper, 'fault', '甲机组新风阀连杆松动');
  assert.deepEqual(await readSavedMap('MAP-A'), savedReturn);
  await page.reload();
  await expectAirLayout('return');
  await saveAir('洁净区一号循环箱', 'unknown');
  await saveAir('洁净区一号循环箱', 'mixed');
  await expectState(outdoorDamper, 'fault', '甲机组新风阀连杆松动');
  await expectState(returnDamper, 'normal', '甲机组回风阀复核正常');
  await expectState('liquid-line', 'fault', '甲机组液管保温破损');
  await selectType('water');
  await expectState(valveBody, 'uninspected', '阀体待复检');
  await expectState(actuator, 'normal', '电动执行器更换后复核');
  await expectState('supply-pressure', 'fault', '甲机组供水表故障');
  await expect(list).toContainText('甲回水压力表');
  await expect(legacy).toContainText('旧冷凝器进水压力表');
  await page.setViewportSize({width:390, height:844});
  await expect(point('supply-pressure')).toBeVisible();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    '窄屏页面整体出现横向溢出');
  await page.screenshot({path:join(output, 'mobile.png'), fullPage:true});
  await expectState('supply-pressure', 'fault', '甲机组供水表故障');
  await selectType('dx');
  await expectState('liquid-line', 'fault', '甲机组液管保温破损');
  await expectState(outdoorDamper, 'fault', '甲机组新风阀连杆松动');
  const oldDemo = await browser.newPage();
  await oldDemo.addInitScript(() => {
    if (sessionStorage.getItem('seeded-old-valve')) return;
    sessionStorage.setItem('seeded-old-valve', '1');
    localStorage.setItem('maintenance-unit-map-demo-v2', JSON.stringify({
      type:'water', shared:[], dx:[], legacyPoints:[], water:[{
        id:'supply-pressure', name:'旧演示供水压力表', kind:'pressure', zone:'water-supply',
        status:'fault', note:'旧版演示压力表记录'
      }, {
        id:'water-control-valve', name:'旧整阀标注', kind:'component', zone:'water-supply',
        status:'fault', note:'报修时未区分阀体和电动执行器'
      }]
    }));
  });
  await oldDemo.goto(url + '/unit-map.html');
  async function checkOldValve() {
    await expect(oldDemo.locator('#airConnection')).toHaveValue('unknown');
    await expect(oldDemo.locator('#pointList')).toContainText('旧演示供水压力表');
    await expect(oldDemo.locator('#pointList [data-point="water-control-valve"]')).toHaveCount(0);
    await expect(oldDemo.locator('#faultCount')).toHaveText('1');
    const history = oldDemo.locator('#legacyRecords');
    await expect(history).toBeVisible();
    if (!await history.evaluate(node => node.open)) await history.locator('summary').click();
    const original = history.locator('li').filter({hasText:'报修时未区分阀体和电动执行器'});
    await expect(original).toContainText('旧整阀标注');
    await expect(original).toContainText('故障');
    const supplyGroup = oldDemo.locator('.point-group').filter({has:oldDemo.getByRole('heading', {name:'冷冻水供水', exact:true})});
    for (const id of valveParts) {
      const row = supplyGroup.locator('[data-point="' + id + '"]');
      await expect(row).toContainText('未核查');
      await row.click();
      await expect(oldDemo.locator('#pointForm [name="note"]')).toHaveValue('');
      await expect(oldDemo.locator('#pointForm [name="zone"]')).toHaveValue('water-supply');
      await oldDemo.keyboard.press('Escape');
    }
  }
  await checkOldValve();
  await oldDemo.reload();
  await checkOldValve();
  await oldDemo.close();
  await checkCabinetPage({browser, expect, url, output});
  assert.deepEqual(errors, []);
  console.log('通过配电与自控柜预览、独立保存、教学示例 接线，以及设备和风路回归。截图：' + output);
} finally {
  await browser?.close();
  server.kill();
}
