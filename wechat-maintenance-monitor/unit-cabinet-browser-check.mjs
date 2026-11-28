import assert from 'node:assert/strict';
import {join} from 'node:path';

export async function checkCabinetPage({browser, expect, url, output}) {
  const page = await browser.newPage({viewport:{width:1512, height:982}, deviceScaleFactor:1});
  const errors = [], writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST' && path.startsWith('/api/unit-map/')) writes.push(path);
  });
  const host = page.locator('#cabinetDrawing');
  const controller = page.locator('#cabinetController');
  const layout = page.locator('#cabinetLayout');
  const save = page.locator('#saveCabinet');
  const device = page.locator('#mapDevice');
  const mode = page.locator('#mapMode');
  const details = host.locator('[data-cabinet-detail]');
  const part = name => host.locator('[data-cabinet-part="' + name + '"]').first();
  async function openCabinetTab() {
    await page.locator('#showCabinet').click();
    await expect(host).toBeVisible();
  }
  async function view(type, arrangement) {
    await expect(controller).toHaveValue(type);
    await expect(layout).toHaveValue(arrangement);
    const drawing = host.locator('.cabinet-view');
    await expect(drawing).toHaveAttribute('data-cabinet-controller', type);
    await expect(drawing).toHaveAttribute('data-cabinet-layout', arrangement);
    const units = host.locator('[data-cabinet-unit]');
    if (arrangement === 'unknown') {
      await expect(units).toHaveCount(0);
      await expect(host.locator('[data-cabinet-unplaced]')).toBeVisible();
    } else {
      const cabinetTypes = arrangement === 'combined' ? ['combined'] : ['power', 'control'];
      await expect(units).toHaveCount(cabinetTypes.length);
      for (const kind of cabinetTypes) await expect(host.locator('[data-cabinet-unit="' + kind + '"]')).toBeVisible();
    }
    if (type !== 'unknown') await expect(part(type)).toBeVisible();
  }
  async function saveLocal(type, arrangement) {
    const response = page.waitForResponse(r => r.request().method() === 'POST' && r.url().includes('/api/unit-map/'));
    await save.click();
    assert.ok((await response).ok(), '保存临时设备柜配置失败');
    await expect(save).toBeDisabled();
    await view(type, arrangement);
  }
  async function savedMap(code) {
    const result = await page.request.get(url + '/api/unit-map?deviceId=' + encodeURIComponent('local:' + code));
    assert.equal(result.status(), 200);
    return result.json();
  }
  async function chooseDevice(value) {
    await device.selectOption(value);
    await expect(device).toHaveValue(value);
    await openCabinetTab();
  }

  try {
    const entry = url + '/unit-map.html?view=cabinet';
    await page.goto(entry);
    await expect(host).toBeVisible();
    await view('unknown', 'unknown');
    await page.locator('#showUnit').click();
    await page.locator('#drawingCard [data-point="water-valve-actuator"]').first().click();
    const pointForm = page.locator('#pointForm');
    await pointForm.locator('label:has(input[name="status"][value="fault"])').click();
    await pointForm.locator('[name="note"]').fill('柜配置回归样例：执行器检查记录');
    await pointForm.getByRole('button', {name:'保存标注', exact:true}).click();
    await expect(page.locator('#pointDialog')).not.toBeVisible();
    await openCabinetTab();
    const storage = () => page.evaluate(() => localStorage.getItem('maintenance-unit-map-demo-v2'));
    const beforePreview = await storage();
    await page.locator('#previewDdc').click();
    await view('ddc', 'separate');
    await expect(save).toBeEnabled();
    await host.screenshot({path:join(output, 'cabinet-ddc-separate.png')});
    const powerCabinet = host.locator('[data-cabinet-unit="power"]');
    const controlCabinet = host.locator('[data-cabinet-unit="control"]');
    await powerCabinet.locator('[data-cabinet-show="door"]').click();
    await expect(controlCabinet.locator('[data-cabinet-face="inside"]')).toBeVisible();
    await controlCabinet.locator('[data-cabinet-show="door"]').click();
    await host.screenshot({path:join(output, 'cabinet-ddc-doors.png')});
    await powerCabinet.locator('[data-cabinet-open]').click();
    await expect(powerCabinet.locator('[data-cabinet-face="inside"]')).toBeVisible();
    await expect(controlCabinet.locator('[data-cabinet-face="door"]')).toBeVisible();
    await page.locator('#previewPlc').click();
    await view('plc', 'combined');
    await host.screenshot({path:join(output, 'cabinet-plc-combined.png')});
    for (const [shortcut, configured] of [['ddc','separate'], ['plc','combined']]) {
      await page.goto(entry + '&sampleLayout=' + shortcut);
      await view(shortcut, configured);
    }
    assert.equal(await storage(), beforePreview, '快捷预览写入了通用示例');
    assert.equal(writes.length, 0, '快捷预览触发了现场写入');
    await page.goto(entry);
    await view('unknown', 'unknown');

    await controller.selectOption('ddc');
    await view('ddc', 'unknown');
    await layout.selectOption('combined');
    await view('ddc', 'combined');
    await host.locator('[data-cabinet-show="door"]').first().click();
    const door = host.locator('[data-cabinet-open]').first();
    await expect(door).toBeVisible();
    await door.focus();
    await page.keyboard.press('Enter');
    await expect(part('ddc')).toBeVisible();
    await part('ddc').focus();
    await page.keyboard.press('Space');
    await expect(details).toContainText(/DDC/i);
    await expect(details.locator('[data-circuit]')).toHaveCount(0);
    await expect(host).not.toContainText(/TB-DEMO|Q0\.[45]/);
    await save.click();
    await expect(save).toBeDisabled();
    await page.reload();
    await openCabinetTab();
    await view('ddc', 'combined');
    const savedDemo = JSON.parse(await storage());
    const baselineDemo = JSON.parse(beforePreview);
    for (const key of ['type', 'air', 'shared', 'water', 'dx', 'legacyPoints']) {
      assert.deepEqual(savedDemo[key], baselineDemo[key], '保存机柜配置意外修改了 ' + key);
    }

    await chooseDevice('jk35');
    await view('plc', 'unknown');
    await expect(controller).toBeDisabled();
    await expect(page.locator('#previewPlc')).not.toBeVisible();
    await part('plc').click();
    await expect(details.locator('[data-circuit="open"]')).toBeVisible();
    await host.screenshot({path:join(output, 'cabinet-jk35-unconfirmed.png')});
    await layout.selectOption('separate');
    await view('plc', 'separate');
    await part('ex3').click();
    await expect(details.locator('[data-circuit="close"]')).toBeVisible();
    const [circuit] = await Promise.all([
      page.waitForEvent('popup'), details.locator('[data-circuit="close"]').click()
    ]);
    try {
      await expect(circuit).toHaveURL(url + '/jk35-circuit.html?circuit=close');
      await expect(circuit.locator('[data-circuit-id="close"]')).toHaveAttribute('data-highlighted', 'true');
    } finally { await circuit.close(); }
    await save.click();
    await expect(save).toBeDisabled();
    await chooseDevice('demo');
    await view('ddc', 'combined');
    await chooseDevice('jk35');
    await view('plc', 'separate');
    await page.locator('#showUnit').click();
    await expect(page.locator('#drawingCard')).toBeVisible();
    await expect(host).not.toBeVisible();

    await mode.selectOption('real');
    await chooseDevice('local:MAP-A');
    await view('unknown', 'unknown');
    await expect(page.locator('#previewDdc')).not.toBeVisible();
    const beforeA = await savedMap('MAP-A');
    const previousWrites = writes.length;
    await layout.selectOption('separate');
    await view('unknown', 'separate');
    await controller.selectOption('plc');
    await view('plc', 'separate');
    await part('plc').click();
    await expect(details.locator('[data-circuit]')).toHaveCount(0);
    assert.deepEqual(await savedMap('MAP-A'), beforeA);
    assert.equal(writes.length, previousWrites);
    await saveLocal('plc', 'separate');
    const afterA = await savedMap('MAP-A');
    for (const key of ['air', 'type', 'points', 'legacyPoints']) assert.deepEqual(afterA[key], beforeA[key]);
    await chooseDevice('local:MAP-B');
    await view('unknown', 'unknown');
    await controller.selectOption('ddc');
    await layout.selectOption('combined');
    await saveLocal('ddc', 'combined');
    await layout.selectOption('separate');
    await view('ddc', 'separate');
    await page.reload();
    await openCabinetTab();
    await view('ddc', 'combined');
    await chooseDevice('local:MAP-A');
    await view('plc', 'separate');
    await page.setViewportSize({width:390, height:844});
    await part('plc').click();
    await expect(details).toContainText('PLC');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      '窄屏柜体示意不应撑宽整个页面');
    await host.screenshot({path:join(output, 'cabinet-mobile.png')});
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
}
