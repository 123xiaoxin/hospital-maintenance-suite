import { defaultPoints } from './unit-points.js';
import { renderUnitDrawing } from './unit-drawing.js';
import { valveCircuits, valveCommon } from './jk35-valve.js';
import { renderCabinetView } from './cabinet-view.js';

const $ = selector => document.querySelector(selector);
const typeNames = { water: '水机组', dx: '氟冷机组' };
const sharedAirIds = new Set(['intake', 'filter', 'fan', 'outlet', 'outdoor-damper', 'return-damper']);
const valvePartIds = new Set(['water-valve-body', 'water-valve-actuator']);
const oldValveId = 'water-control-valve';
const connectionNames = { unknown: '接管待核对', outdoor: '仅接新风管', return: '仅接回风管', mixed: '新风管＋回风管' };
const unconfirmedAir = {label: '', connection: 'unknown'};
const airZones = { 'air-in': '进风口', 'air-out': '出风口', body: '机组本体' };
const pipeZones = {
  water: { 'water-supply': '冷冻水供水', 'water-return': '冷冻水回水' },
  dx: { 'liquid-line': '制冷剂液管', 'gas-line': '制冷剂气管' }
};
const kinds = { component: '设备部件', pressure: '压力表', temperature: '温度表', other: '其他仪表' };
const statuses = { uninspected: '未核查', normal: '正常', fault: '故障' };
const baseIds = new Set(Object.keys(typeNames).flatMap(type => defaultPoints(type, 'mixed').map(point => point.id)));
const legacyDemoKey = 'maintenance-unit-map-demo-v1';
const demoDevice = {id:'demo', name:'通用示例机组', storageKey:'maintenance-unit-map-demo-v2'};
const jk35Example = {id:'jk35', name:'教学示例（水阀接线示例）', storageKey:'maintenance-unit-map-jk35-v1'};
const initial = new URLSearchParams(location.search);
const unknownCabinet = {controller:'unknown', layout:'unknown'};
const jk35Cabinet = {controller:'plc', layout:'unknown'};
let cabinet = null;
let cabinetVisible = initial.get('view') === 'cabinet';
const form = $('#pointForm');
const dialog = $('#pointDialog');
const groupNames = { air: '箱体风路', body: '机组本体', ...pipeZones.water, ...pipeZones.dx };
const iconPaths = {
  component: '<path d="m3 6 5-3 5 3v6l-5 3-5-3z M3 6l5 3 5-3 M8 9v6"/>',
  pressure: '<path d="M2.3 11a6 6 0 1 1 11.4 0L12 13H4Z M8 9l3-3"/><circle cx="8" cy="9" r=".7"/>',
  temperature: '<path d="M6.3 9.4V3.2a1.7 1.7 0 0 1 3.4 0v6.2a3 3 0 1 1-3.4 0Z M8 5.8v5.4"/><circle cx="8" cy="12" r=".7"/>',
  other: '<circle cx="8" cy="8" r="5.1"/><path d="M5.5 8h5 M8 5.5v5"/>'
};
let devices = [demoDevice];
let device = null;
let unitType = null;
let air = unconfirmedAir;
let mode = initial.get('mode') === 'real' ? 'real' : 'demo';
let points = [], selectedId = '', filter = 'all', zoneFilter = '';
let recordedPoints = [], savedAirPoints = [];
let token = '', sequence = 0, zoom = 100, editing = null, saving = false, toastTimer;
let focusOrigin = 'drawing';
let pointEditVersion = 0;
let editingPreview = false;

function escape(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
}
function notify(message) {
  clearTimeout(toastTimer);
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  toastTimer = setTimeout(() => { $('#toast').hidden = true; }, 3200);
}
async function request(url, body) {
  if (body && pointEditVersion < 2) throw new Error('电脑端更新已就绪。请在“汇报与备份”中点“停止本地网页服务”，再双击“启动整合工作台.cmd”后保存。');
  const options = body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Workbench-Token': token }, body: JSON.stringify(body) } : {};
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error || '工作台暂时无法读取数据'), {detail:result});
  return result;
}
function isPoint(p) {
  return p && typeof p.id === 'string' && typeof p.name === 'string' && typeof p.zone === 'string'
    && Object.hasOwn(kinds, p.kind) && Object.hasOwn(statuses, p.status);
}
function readDemo(sample = device) {
  const raw = localStorage.getItem(sample.storageKey);
  if (raw) {
    const saved = JSON.parse(raw);
    if (saved && Object.hasOwn(typeNames, saved.type) &&
        ['shared', 'water', 'dx', 'legacyPoints'].every(key => Array.isArray(saved[key]) && saved[key].every(isPoint))) {
      saved.air ??= unconfirmedAir;
      saved.cabinet ??= sample === jk35Example ? jk35Cabinet : unknownCabinet;
      if (typeof saved.air.label === 'string' && Object.hasOwn(connectionNames, saved.air.connection)) return saved;
    }
    throw new Error('当前浏览器中的示例标注格式异常。');
  }
  const legacyRaw = sample === demoDevice ? localStorage.getItem(legacyDemoKey) : null;
  const air = sample === demoDevice && !legacyRaw ? {label:'循环机组', connection:'mixed'} : unconfirmedAir;
  const demo = {type:'water', air, cabinet:sample === jk35Example ? jk35Cabinet : unknownCabinet, shared:[], water:[], dx:[], legacyPoints:[]};
  const old = JSON.parse(legacyRaw || '[]');
  if (!Array.isArray(old) || !old.every(isPoint)) throw new Error('当前浏览器中的旧图标注格式异常。');
  const oldLabels = {condenser:'冷凝器','in-pressure':'进水压力表','in-temperature':'进水温度表','out-pressure':'出水压力表','out-temperature':'出水温度表'};
  for (const p of old) {
    if (sharedAirIds.has(p.id)) demo.shared.push(p);
    else if (p.status !== 'uninspected' || p.note || p.name !== oldLabels[p.id]) demo.legacyPoints.push(p);
  }
  return demo;
}
function demoValveZone(demo) {
  return demo.water.find(p => valvePartIds.has(p.id))?.zone
    || demo.water.find(p => p.id === oldValveId)?.zone || 'water-return';
}
function demoView(demo, type) {
  const result = new Map(defaultPoints(type, demo.air.connection).map(p => [p.id, p]));
  for (const p of demo.shared) {
    if (result.has(p.id)) result.set(p.id, p);
  }
  const legacyPoints = [...demo.legacyPoints];
  for (const p of demo[type]) {
    if (type === 'water' && p.id === oldValveId) legacyPoints.push(p);
    else result.set(p.id, p);
  }
  if (type === 'water') {
    const zone = demoValveZone(demo);
    for (const id of valvePartIds) result.set(id, {...result.get(id), zone});
  }
  return {type, air:demo.air, cabinet:demo.cabinet, points:[...result.values()], savedAirPoints:demo.shared, legacyPoints};
}
function putDemoPoint(point, type, newAir, openedValveZone) {
  const demo = readDemo();
  if (newAir) demo.air = newAir;
  const key = sharedAirIds.has(point.id) ? 'shared' : type;
  if (type === 'water' && valvePartIds.has(point.id)) {
    const zone = point.zone === openedValveZone ? demoValveZone(demo) : point.zone;
    demo.water = demo.water.map(p => valvePartIds.has(p.id) ? {...p, zone} : p);
    point = {...point, zone};
  }
  demo[key] = [...demo[key].filter(p => p.id !== point.id), point];
  demo.type = type;
  localStorage.setItem(device.storageKey, JSON.stringify(demo));
  return demoView(demo, type);
}
function setNotice(message, retry = false) {
  const notice = $('#mapNotice');
  notice.textContent = message;
  if (retry) {
    const button = document.createElement('button');
    button.textContent = '重试';
    button.onclick = () => changeMode(mode, $('#mapDevice').value);
    notice.append(button);
  }
  notice.hidden = !message;
}
function updateUrl() {
  const url = new URL(location.href);
  if (mode === 'real') url.searchParams.set('mode', mode); else url.searchParams.delete('mode');
  if (mode === 'real' && device) url.searchParams.set('device', device.id); else url.searchParams.delete('device');
  if (mode === 'demo' && unitType) url.searchParams.set('type', unitType); else url.searchParams.delete('type');
  if (mode === 'demo' && device === jk35Example) url.searchParams.set('example', device.id); else url.searchParams.delete('example');
  if (cabinetVisible) url.searchParams.set('view', 'cabinet'); else url.searchParams.delete('view');
  url.searchParams.delete('sampleLayout');
  history.replaceState(null, '', url);
}
function showBlank(message, ledgerLink = false) {
  $('#airConflict').hidden = $('#cabinetConflict').hidden = true;
  points = [];
  recordedPoints = [];
  savedAirPoints = [];
  device = null;
  cabinet = null;
  $('#cabinetController').value = $('#cabinetLayout').value = 'unknown';
  $('#cabinetDrawing').textContent = message;
  $('#cabinetExamples').hidden = true;
  $('#cabinetSaveStatus').textContent = '';
  unitType = null;
  air = unconfirmedAir;
  $('#airLabel').value = '';
  $('#airConnection').value = 'unknown';
  $('#mapType').value = '';
  setConfigBusy(true);
  $('#drawingTitle').textContent = '机组结构图';
  showLegacy([]);
  $('#addPoint').disabled = true;
  $('#drawing').innerHTML = '<div class="empty">' + escape(message) + (ledgerLink ? '<br><a href="/?collection=devices#ledger">打开设备台账</a>' : '') + '</div>';
  $('#pointList').innerHTML = '';
  updateCounts(false);
  $('#saveLocation').textContent = '';
  $('#allFilter').disabled = $('#faultFilter').disabled = true;
}
async function changeMode(nextMode, requestedId = '', requestedDemoType = '') {
  mode = nextMode;
  $('#mapMode').value = mode;
  $('#openLedger').hidden = mode === 'demo';
  const current = ++sequence;
  $('#mapDevice').disabled = true;
  $('#mapDevice').replaceChildren(new Option('正在载入…', ''));
  setNotice('');
  showBlank('正在载入机组…');
  try {
    let unavailable = false;
    if (mode === 'real') {
      const catalog = await request('/api/unit-map/devices');
      if (current !== sequence) return;
      devices = catalog.devices;
      token = catalog.token;
      pointEditVersion = catalog.pointEditVersion || 0;
      unavailable = catalog.ecmUnavailable;
    } else {
      devices = [demoDevice, jk35Example];
    }
    const picker = $('#mapDevice');
    picker.replaceChildren();
    const sources = {local: '工作台设备', ecm: 'ECM 设备'};
    for (const source of new Set(devices.map(d => d.source))) {
      const container = source ? document.createElement('optgroup') : picker;
      if (source) { container.label = sources[source] || source; picker.append(container); }
      for (const d of devices.filter(item => item.source === source)) {
        container.append(new Option(deviceLabel(d), d.id));
      }
    }
    if (!devices.length) {
      picker.replaceChildren(new Option('暂无已登记机组', ''));
      showBlank('台账里还没有可选设备。登记机组后即可保存现场标注。', true);
      updateUrl();
    } else {
      picker.disabled = false;
      const target = requestedId ? devices.find(d => d.id === requestedId) : devices[0];
      if (target) {
        picker.value = target.id;
        await chooseDevice(target.id, requestedDemoType);
      } else {
        const placeholder = new Option('请选择设备', '');
        placeholder.disabled = true;
        picker.prepend(placeholder);
        picker.value = '';
        showBlank('原先选择的机组暂时不在设备目录中。请从上方重新选择。');
        updateUrl();
      }
    }
    if (unavailable && !$('#mapNotice').textContent && mode === nextMode) setNotice('ECM 设备目录暂未连接，可以选择已登记的本机设备。', true);
  } catch (error) {
    if (current !== sequence) return;
    showBlank('机组目录暂未载入');
    setNotice(error.message, true);
  }
}
function deviceLabel(d) {
  const name = [...new Set([d.name, d.code, d.location].filter(Boolean))].join(' · ');
  return d.source ? [...new Set([name, d.air?.label, typeNames[d.type] || '冷却方式待确认'].filter(Boolean))].join(' · ') : name;
}
async function chooseDevice(id, requestedDemoType = '') {
  const current = ++sequence;
  const next = devices.find(d => d.id === id);
  selectedId = ''; filter = 'all'; zoneFilter = '';
  setNotice('');
  showBlank('正在载入点位…');
  try {
    let result;
    if (mode === 'demo') {
      const demo = readDemo(next);
      result = demoView(demo, Object.hasOwn(typeNames, requestedDemoType) ? requestedDemoType : demo.type);
    } else {
      result = await request('/api/unit-map?deviceId=' + encodeURIComponent(id));
      if (!result.air) throw new Error('当前工作台服务尚未载入风路登记功能，请重新打开新版工作台。');
    }
    if (current !== sequence || !next) return;
    device = next;
    displayMap(result);
  } catch (error) {
    if (current !== sequence) return;
    showBlank('点位暂未载入，请重试。');
    setNotice(error.message, true);
  }
}
function showLegacy(rows) {
  $('#legacyRecords').hidden = !rows.length;
  if (!rows.length) $('#legacyRecords').open = false;
  const faults = rows.filter(p => p.status === 'fault').length;
  $('#legacyCount').textContent = rows.length + ' 处' + (faults ? ' · ' + faults + ' 处故障' : '');
  const oldZones = {...airZones, ...pipeZones.water, 'water-in':'冷凝器进水口', 'water-out':'冷凝器出水口'};
  $('#legacyList').innerHTML = rows.map(p => '<li><strong>' + escape(p.name) + '</strong><small>' +
    escape((p.id === oldValveId ? '整阀记录 · ' : '') + (oldZones[p.zone] || p.zone)) + '</small><span class="point-status ' + escape(p.status) +
    '"><i class="dot ' + escape(p.status) + '"></i>' + escape(statuses[p.status]) + '</span>' +
    (p.note ? '<span class="legacy-note">' + escape(p.note) + '</span>' : '') + '</li>').join('');
}
function airEdited() {
  return $('#airLabel').value.trim() !== air.label || $('#airConnection').value !== air.connection;
}
function draftAir() {
  return {label: $('#airLabel').value.trim(), connection: $('#airConnection').value};
}
const configFields = {
  label:['现场叫法','#airLabel'], connection:['实际接管','#airConnection'],
  controller:['控制器类型','#cabinetController'], layout:['柜体布置','#cabinetLayout'],
};
function configValue(key, value) {
  const control = $(configFields[key][1]);
  return control.options ? [...control.options].find(option => option.value === value)?.textContent || value : value || '（空）';
}
function reviewConfig(box, detail, opened, mine, apply, point = null) {
  const latest = detail.currentConfig;
  box.replaceChildren();
  for (const key of detail.fields) {
    const line = document.createElement('p');
    line.textContent = configFields[key][0] + '：最新记录「' + configValue(key,latest[key]) + '」，我的修改「' + configValue(key,mine[key]) + '」。';
    box.append(line);
  }
  for (const [choice,label] of [['mine','保留我的冲突字段'],['latest','采用最新冲突字段']]) {
    const values = {...latest};
    for (const key of Object.keys(mine)) {
      if (mine[key] !== opened[key] && (choice === 'mine' || !detail.fields.includes(key))) values[key] = mine[key];
    }
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.resolution = choice;
    button.textContent = label;
    button.disabled = !!point && !defaultPoints(unitType, values.connection).some(p => p.id === point.id);
    button.onclick = () => {
      box.hidden = true;
      apply(values);
    };
    box.append(button);
    if (button.disabled) {
      const hint = document.createElement('p');
      hint.textContent = '这套接管中没有' + point.name + '，不能在该接管下保存此标注。已填写的状态和备注保留在表单内。';
      box.append(hint);
    }
  }
  box.hidden = false;
  box.querySelector('button:enabled')?.focus();
}
function rebaseAir(detail, values) {
  if (detail.view) displayMap(detail.view);
  air = detail.currentConfig;
  $('#airLabel').value = values.label;
  $('#airConnection').value = values.connection;
  setConfigBusy(false);
  paint();
}
function updateAirSave() {
  const dirty = !$('#airLabel').disabled && airEdited();
  $('#saveAir').disabled = !dirty || !$('#airConflict').hidden;
  const preview = $('#airConnection').value !== air.connection;
  $('#airStatus').textContent = dirty ? (preview ? '正在预览接管，尚未保存' : '现场叫法待保存') : '';
}
function cabinetEdited() {
  return !!cabinet && ($('#cabinetController').value !== cabinet.controller || $('#cabinetLayout').value !== cabinet.layout);
}
function paintCabinet() {
  if (!device) return;
  const controller = $('#cabinetController').value;
  const layout = $('#cabinetLayout').value;
  const dirty = cabinetEdited();
  $('#saveCabinet').disabled = $('#cabinetLayout').disabled || !dirty || !$('#cabinetConflict').hidden;
  $('#cabinetExamples').hidden = device !== demoDevice;
  $('#cabinetSaveStatus').textContent = dirty ? '正在预览，尚未保存' : (device === jk35Example ? '示例采用 PLC，柜体布置按现场登记。' : '');
  renderCabinetView($('#cabinetDrawing'), {controller, layout, jk35:device === jk35Example});
}
function setView(showCabinet) {
  cabinetVisible = showCabinet;
  $('#unitPanel').hidden = showCabinet;
  $('#cabinetPanel').hidden = !showCabinet;
  $('#showCabinet').setAttribute('aria-pressed', String(showCabinet));
  $('#showUnit').setAttribute('aria-pressed', String(!showCabinet));
  $('#addPoint').hidden = $('#coolingField').hidden = $('.counters').hidden = showCabinet;
  $('#viewIntro').textContent = showCabinet ? '选择柜体布置，点选柜内元件查看用途和已有图纸。' : '点选图上的部件或仪表，记录故障与现场备注。';
  if (showCabinet) paintCabinet();
  updateUrl();
}
function previewCabinet(controller) {
  if (device !== demoDevice || $('#cabinetLayout').disabled) return;
  $('#cabinetController').value = controller;
  $('#cabinetLayout').value = controller === 'ddc' ? 'separate' : 'combined';
  paintCabinet();
}
$('#showCabinet').onclick = () => setView(true);
$('#showUnit').onclick = () => setView(false);
$('#previewDdc').onclick = () => previewCabinet('ddc');
$('#previewPlc').onclick = () => previewCabinet('plc');
$('#cabinetForm').addEventListener('change', paintCabinet);
$('#cabinetForm').addEventListener('submit', async event => {
  event.preventDefault();
  if (!device || $('#saveCabinet').disabled) return;
  const current = ++sequence;
  const draft = {controller:$('#cabinetController').value, layout:$('#cabinetLayout').value};
  setConfigBusy(true);
  setNotice('');
  try {
    if (mode === 'demo') {
      const demo = readDemo();
      demo.cabinet = draft;
      localStorage.setItem(device.storageKey, JSON.stringify(demo));
      cabinet = draft;
    } else {
      const result = await request('/api/unit-map/cabinet', {deviceId:device.id, opened:cabinet, ...draft});
      if (current !== sequence) return;
      cabinet = result.cabinet;
      $('#cabinetController').value = cabinet.controller;
      $('#cabinetLayout').value = cabinet.layout;
    }
    notify(mode === 'demo' ? '示例柜体配置已保存到当前浏览器' : '已保存当前机组的柜体配置');
  } catch (error) {
    if (current !== sequence) return;
    if (error.detail?.currentConfig) {
      reviewConfig($('#cabinetConflict'), error.detail, cabinet, draft, values => {
        cabinet = error.detail.currentConfig;
        $('#cabinetController').value = values.controller;
        $('#cabinetLayout').value = values.layout;
        setConfigBusy(false);
        paintCabinet();
        setNotice(cabinetEdited() ? '已核对柜体配置，可保存当前选择。' : '已采用最新柜体配置。');
        ($('#saveCabinet').disabled ? $('#cabinetLayout') : $('#saveCabinet')).focus();
      });
    }
    setNotice(error.message);
  } finally {
    if (current === sequence) {
      setConfigBusy(false);
      paintCabinet();
    }
  }
});
function setConfigBusy(busy) {
  $('#mapType').disabled = busy;
  $('#airLabel').disabled = $('#airConnection').disabled = busy || !$('#airConflict').hidden;
  $('#addPoint').disabled = busy || !unitType;
  $('#cabinetController').disabled = busy || !$('#cabinetConflict').hidden || device === jk35Example;
  $('#cabinetLayout').disabled = busy || !$('#cabinetConflict').hidden;
  $('#previewDdc').disabled = $('#previewPlc').disabled = busy;
  $('#saveCabinet').disabled = busy || !$('#cabinetConflict').hidden || !cabinetEdited();
  updateAirSave();
}
function displayMap(result, keepAirDraft = false) {
  const keepDraft = keepAirDraft && airEdited();
  const keepCabinetDraft = cabinetEdited();
  if (!keepCabinetDraft) {
    cabinet = result.cabinet ?? (device === jk35Example ? jk35Cabinet : unknownCabinet);
    $('#cabinetController').value = cabinet.controller;
    $('#cabinetLayout').value = cabinet.layout;
  }
  unitType = result.type;
  if (!keepDraft) air = result.air;
  recordedPoints = result.points;
  savedAirPoints = result.savedAirPoints || [];
  selectedId = ''; filter = 'all'; zoneFilter = '';
  $('#mapType').value = unitType || '';
  if (!keepDraft) {
    $('#airLabel').value = air.label;
    $('#airConnection').value = air.connection;
  }
  setConfigBusy(false);
  if (mode === 'real') {
    device.type = unitType;
    device.air = air;
    $('#mapDevice').selectedOptions[0].textContent = deviceLabel(device);
  }
  showLegacy(result.legacyPoints || []);
  updateUrl();
  paint();
  if (cabinetVisible) paintCabinet();
}
async function changeType(type) {
  if (!device || !Object.hasOwn(typeNames, type) || type === unitType) return;
  const current = ++sequence;
  const typePicker = $('#mapType');
  setConfigBusy(true);
  setNotice('');
  try {
    let result;
    if (mode === 'demo') {
      const demo = readDemo();
      demo.type = type;
      localStorage.setItem(device.storageKey, JSON.stringify(demo));
      result = demoView(demo, type);
    } else {
      result = await request('/api/unit-map/type', {deviceId: device.id, type, openedType:unitType});
    }
    if (current !== sequence) return;
    displayMap(result, true);
    if (mode === 'real') notify('已保存冷却方式 · ' + typeNames[type]);
  } catch (error) {
    if (current !== sequence) return;
    typePicker.value = unitType || '';
    setConfigBusy(false);
    setNotice(error.message, true);
  }
}
$('#airForm').addEventListener('input', updateAirSave);
$('#airForm').addEventListener('change', updateAirSave);
$('#airConnection').addEventListener('change', () => { if (device) paint(); });
$('#airForm').addEventListener('submit', async event => {
  event.preventDefault();
  if (!device || $('#saveAir').disabled) return;
  const current = ++sequence;
  const updated = draftAir();
  setConfigBusy(true);
  setNotice('');
  try {
    let result;
    if (mode === 'demo') {
      const demo = readDemo();
      demo.air = updated;
      demo.type = unitType;
      localStorage.setItem(device.storageKey, JSON.stringify(demo));
      result = demoView(demo, unitType);
    } else {
      result = await request('/api/unit-map/air', {deviceId: device.id, opened:air, ...updated});
    }
    if (current !== sequence) return;
    displayMap(result);
    notify('已保存风路 · ' + connectionNames[air.connection]);
  } catch (error) {
    if (current !== sequence) return;
    if (error.detail?.currentConfig) {
      reviewConfig($('#airConflict'), error.detail, air, updated, values => {
        rebaseAir(error.detail, values);
        setNotice(airEdited() ? '已核对风路，可保存当前选择。' : '已采用最新风路。');
        ($('#saveAir').disabled ? $('#airConnection') : $('#saveAir')).focus();
      });
    }
    setConfigBusy(false);
    setNotice(error.message);
  }
});
function updateCounts(ready = true) {
  const fault = points.filter(p => p.status === 'fault').length;
  $('#totalCount').textContent = ready ? points.length : '—';
  $('#normalCount').textContent = ready ? points.filter(p => p.status === 'normal').length : '—';
  $('#faultCount').textContent = ready ? fault : '—';
  $('#allFilter span').textContent = points.length;
  $('#faultFilter span').textContent = fault;
}
function listGroup(p) {
  if (sharedAirIds.has(p.id) || ['air-in','air-out'].includes(p.zone)) return 'air';
  return p.zone;
}
function renderList() {
  $('#allFilter').setAttribute('aria-pressed', String(filter === 'all' && !zoneFilter));
  $('#faultFilter').setAttribute('aria-pressed', String(filter === 'fault'));
  const visible = points.filter(p => (filter === 'all' || p.status === 'fault') && (!zoneFilter || p.zone === zoneFilter));
  if (!visible.length) {
    $('#pointList').innerHTML = '<p class="empty">' + (filter === 'fault' ? '本机组暂无故障标注。' : '该位置暂无点位。') + '</p>';
    return;
  }
  $('#pointList').innerHTML = ['air', 'body', ...Object.keys(pipeZones[unitType] || {})].map(group => {
    const members = visible.filter(p => listGroup(p) === group);
    if (!members.length) return '';
    return '<section class="point-group"><h3>' + groupNames[group] + '</h3>' + members.map(p =>
      '<button type="button" class="point-row ' + (p.id === selectedId ? 'chosen' : '') + '" data-point="' + escape(p.id) + '">' +
      '<span class="point-icon"><svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + iconPaths[p.kind] + '</svg></span>' +
      '<span class="point-label">' + escape(p.name) + '</span><span class="point-status ' + p.status + '"><i class="dot ' + p.status + '"></i>' + statuses[p.status] + '</span></button>'
    ).join('') + '</section>';
  }).join('');
}
function pointsForConnection(connection) {
  if (connection === air.connection) return recordedPoints;
  const visible = new Map(defaultPoints(unitType, connection).map(point => [point.id, point]));
  for (const point of savedAirPoints) {
    if (visible.has(point.id)) visible.set(point.id, point);
  }
  for (const point of recordedPoints) {
    if (visible.has(point.id) || !baseIds.has(point.id)) visible.set(point.id, point);
  }
  return [...visible.values()];
}
function paint() {
  const connection = $('#airConnection').value;
  points = pointsForConnection(connection);
  if (!points.some(p => p.id === selectedId)) selectedId = '';
  const hasPoints = points.length > 0;
  $('#allFilter').disabled = $('#faultFilter').disabled = !hasPoints;
  const title = (device === jk35Example ? '教学示例 · ' : '') + (unitType ? typeNames[unitType] + '结构图' : '机组风路图');
  $('#drawingTitle').textContent = air.label ? air.label + ' · ' + title : title;
  updateCounts(hasPoints);
  if (hasPoints) {
    $('#drawing').innerHTML = renderUnitDrawing(points, selectedId, unitType, connection);
    renderList();
  } else {
    $('#drawing').innerHTML = '<div class="empty">登记实际接管即可查看风路。选择冷却方式可查看盘管和仪表。</div>';
    $('#pointList').innerHTML = '';
  }
  $('#saveLocation').textContent = mode === 'demo' ? '演示标注保存在当前浏览器。切换到「现场设备」后，可按机组保存巡检结果。' : '当前机组的人工标注保存在本机维保工作台。';
}
function populateSelect(select, items) {
  select.replaceChildren(...Object.entries(items).map(([value, label]) => new Option(label, value)));
}
populateSelect(form.elements.kind, kinds);
for (const circuit of valveCircuits) {
  const link = document.createElement('a');
  link.href = '/jk35-circuit.html?circuit=' + encodeURIComponent(circuit.id);
  link.target = '_blank';
  link.rel = 'noopener';
  link.setAttribute('aria-label', '在电路图上高亮' + circuit.label + '回路（新标签页）');
  const title = document.createElement('strong');
  title.textContent = circuit.label;
  const wireNumber = document.createElement('small');
  wireNumber.textContent = circuit.wire + ' 号线';
  title.append(wireNumber);
  const action = document.createElement('span');
  action.className = 'wiring-action';
  action.textContent = '高亮回路 ↗';
  const wiring = document.createElement('span');
  wiring.className = 'wiring-path';
  wiring.textContent = 'PLC ' + circuit.plc + ' → ' + circuit.strip + ':' + circuit.terminal + ' → 执行器端子 ' + circuit.actuatorTerminal;
  link.append(title, action, wiring);
  $('#valveCircuitLinks').append(link);
}
$('#valveCommon').textContent = '共用线 ' + valveCommon.wire + ' · ' + valveCommon.strip + ':' + valveCommon.terminal + ' → 执行器端子 ' + valveCommon.actuatorTerminal;
function previewOnly(point) {
  return !!point && !recordedPoints.some(p => p.id === point.id);
}
function openEditor(point, origin) {
  if (!device || (!point && !unitType) || $('#mapType').disabled || dialog.open) return;
  if (previewOnly(point) && !$('#airConflict').hidden) {
    $('#airConflict button:enabled')?.focus();
    return;
  }
  focusOrigin = origin;
  editing = point ? {...point} : null;
  editingPreview = previewOnly(point);
  $('#pointAirConflict').hidden = true;
  $('#savePoint').disabled = false;
  $('#useLatestPoint').hidden = true;
  if (point) {
    selectedId = point.id;
    paint();
  }
  form.reset();
  const fields = form.elements;
  const pipes = pipeZones[unitType] || {};
  const isValvePart = unitType === 'water' && valvePartIds.has(point?.id);
  const showCircuits = device === jk35Example && unitType === 'water' && point?.id === 'water-valve-actuator';
  $('#electricalLinks').hidden = !showCircuits;
  $('#zoneLabel').textContent = isValvePart ? '整阀安装位置' : '安装位置';
  populateSelect(fields.zone, isValvePart ? pipes : {...airZones, ...pipes});
  fields.name.value = point?.name ?? '';
  fields.name.placeholder = unitType === 'water' ? '例如：供水压力表 2' : '例如：气管检修压力表';
  fields.zone.value = point?.zone || zoneFilter || Object.keys(pipes)[0] || 'air-in';
  fields.kind.value = point?.kind || 'pressure';
  fields.kind.disabled = !!point && baseIds.has(point.id);
  fields.zone.disabled = fields.kind.disabled && !isValvePart;
  fields.status.value = point?.status || 'uninspected';
  fields.note.value = point?.note || '';
  $('#dialogTitle').textContent = point ? point.name : '添加点位';
  $('#dialogDevice').textContent = [...new Set([device.name, device.code, air.label, typeNames[unitType], isValvePart ? '冷冻水电动调节阀' : ''].filter(Boolean))].join(' · ');
  $('#savePoint').textContent = previewOnly(point) ? '保存风路和标注' : (point ? '保存标注' : '添加点位');
  $('#formError').textContent = '';
  dialog.showModal();
  if (showCircuits) $('#valveCircuitLinks a').focus();
  else if (point) fields.status.forEach(radio => { if (radio.checked) radio.focus(); });
  else fields.name.focus();
}
function focusSelected() {
  const id = selectedId && CSS.escape(selectedId);
  const selector = '[data-point="' + id + '"]';
  const el = id && focusOrigin && ($('#' + focusOrigin).querySelector(selector) || $('#pointList').querySelector(selector));
  (el || $('#addPoint')).focus({preventScroll:true});
}
dialog.addEventListener('close', focusSelected);
dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
$('#cancelEdit').onclick = $('#closeDialog').onclick = () => { if (!saving) dialog.close(); };
$('#addPoint').onclick = () => openEditor(null);
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (saving || !device || !$('#pointAirConflict').hidden) return;
  const fields = form.elements;
  const updated = {name: fields.name.value.trim(), zone: fields.zone.value, kind: fields.kind.value, status: fields.status.value, note: fields.note.value.trim()};
  if (!updated.name) { $('#formError').textContent = '请填写点位名称。'; fields.name.focus(); return; }
  if (editing) updated.id = editing.id;
  const newAir = editingPreview ? draftAir() : null;
  saving = true;
  $('#savePoint').disabled = true;
  try {
    let saved = updated;
    let newView;
    if (mode === 'demo') {
      if (!saved.id) saved.id = crypto.randomUUID();
      newView = putDemoPoint(saved, unitType, newAir, editing?.zone);
    } else {
      const payload = {deviceId: device.id, type: unitType, ...updated};
      if (editing) payload.openedPoint = editing;
      if (newAir) { payload.air = newAir; payload.openedAir = air; }
      if (valvePartIds.has(editing?.id)) payload.openedValveZone = editing.zone;
      const result = await request('/api/unit-map/point', payload);
      saved = result.point || result;
      newView = result.view || null;
    }
    if (newAir || (newView && mode === 'real')) {
      displayMap(newView, !newAir);
    } else if (newView) {
      recordedPoints = newView.points;
      savedAirPoints = newView.savedAirPoints;
    } else {
      recordedPoints = editing ? recordedPoints.map(p => p.id === saved.id ? saved : p) : [...recordedPoints, saved];
      if (valvePartIds.has(saved.id)) {
        recordedPoints = recordedPoints.map(p => valvePartIds.has(p.id) ? {...p, zone:saved.zone} : p);
      }
      if (sharedAirIds.has(saved.id)) savedAirPoints = [...savedAirPoints.filter(p => p.id !== saved.id), saved];
    }
    if (!editing) { filter = 'all'; zoneFilter = ''; }
    selectedId = saved.id;
    paint();
    dialog.close();
    notify(saved.name + ' · ' + statuses[saved.status] + (newAir ? '，风路和标注已保存' : '，已保存'));
  } catch (error) {
    $('#formError').textContent = error.message;
    if (newAir && error.detail?.currentConfig) {
      reviewConfig($('#pointAirConflict'), error.detail, air, newAir, values => {
        rebaseAir(error.detail, values);
        selectedId = editing.id;
        paint();
        $('#formError').textContent = '已核对风路，点位草稿已保留。';
        $('#savePoint').textContent = '保存核对后的风路和标注';
        $('#savePoint').disabled = false;
        $('#savePoint').focus();
      }, editing);
    }
    if (error.detail?.currentPoint) {
      const {currentPoint,fields:changed} = error.detail;
      const labels = {name:'名称', zone:'安装位置', kind:'类别', status:'检查状态', note:'备注'};
      for (const key of Object.keys(labels)) {
        if (updated[key] === editing[key]) fields[key].value = currentPoint[key];
      }
      const readable = (key, value) => key === 'status' ? statuses[value] : key === 'kind' ? kinds[value] :
        key === 'zone' ? ({...airZones, ...(pipeZones[unitType] || {})}[value] || value) : value || '（空）';
      $('#formError').textContent += ' 最新记录：' + changed.map(k => labels[k] + '「' + readable(k,currentPoint[k]) + '」').join('、');
      editing = currentPoint;
      recordedPoints = recordedPoints.map(p => p.id === editing.id ? editing : p);
      if (valvePartIds.has(editing.id)) {
        recordedPoints = recordedPoints.map(p => valvePartIds.has(p.id) ? {...p,zone:editing.zone} : p);
      }
      paint();
      $('#savePoint').textContent = '核对后保存我的修改';
      const takeLatest = $('#useLatestPoint');
      takeLatest.hidden = false;
      takeLatest.onclick = () => {
        for (const key of changed) fields[key].value = editing[key];
        takeLatest.hidden = true;
        $('#formError').textContent = '';
        $('#savePoint').textContent = '保存标注';
      };
    }
  } finally {
    saving = false;
    $('#savePoint').disabled = !$('#pointAirConflict').hidden;
  }
});
function selectDrawingItem(target) {
  const item = target.closest('[data-point],[data-zone]');
  if (!item) return;
  if (item.dataset.point) {
    const point = points.find(p => p.id === item.dataset.point);
    if (point) openEditor(point, item.closest('#drawing') ? 'drawing' : 'pointList');
  } else {
    filter = 'all'; zoneFilter = item.dataset.zone;
    renderList();
    $('#pointList button')?.focus();
  }
}
$('#pointList').addEventListener('click', event => selectDrawingItem(event.target));
$('#drawing').addEventListener('click', event => selectDrawingItem(event.target));
$('#drawing').addEventListener('keydown', event => {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    selectDrawingItem(event.target);
  }
});
function setFilter(value) { filter = value; zoneFilter = ''; renderList(); }
$('#allFilter').onclick = () => setFilter('all');
$('#faultFilter').onclick = () => setFilter('fault');
function setZoom(value) {
  zoom = Math.min(250, Math.max(100, value));
  $('#drawing').style.width = zoom + '%';
  $('#zoomOut').disabled = zoom === 100;
  $('#zoomIn').disabled = zoom === 250;
  $('#zoomReset').textContent = zoom + '%';
  if (zoom === 100) $('#viewport').scrollTo(0, 0);
}
$('#zoomOut').onclick = () => setZoom(zoom - 25);
$('#zoomIn').onclick = () => setZoom(zoom + 25);
$('#zoomReset').onclick = () => setZoom(100);
$('#mapDevice').onchange = event => chooseDevice(event.target.value);
$('#mapMode').onchange = event => changeMode(event.target.value);
$('#mapType').onchange = event => changeType(event.target.value);
setZoom(100);
await changeMode(mode, mode === 'real' ? initial.get('device') : initial.get('example'), initial.get('type'));
setView(cabinetVisible);
const sampleLayout = initial.get('sampleLayout');
if (cabinetVisible && ['ddc', 'plc'].includes(sampleLayout)) previewCabinet(sampleLayout);
