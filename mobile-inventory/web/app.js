import { initStore, listDevices, saveDevice, savePoint, saveCustomPoint, pointsForDevice, exportInventory } from './store.js';
import { renderUnitDrawing } from './unit-drawing.js';
import { renderCabinetView } from './cabinet-view.js';
import { valveCircuits, valveCommon } from './jk35-valve.js';
import { EditorDraft } from './editor-draft.js';

const $ = selector => document.querySelector(selector);
const statusNames = { uninspected: '未核查', normal: '正常', fault: '故障' };
const typeNames = { water: '水机组', dx: '氟冷机组' };
const connectionNames = {outdoor:'仅接新风管',return:'仅接回风管',mixed:'新风管＋回风管'};
const valveParts = new Set(['water-valve-body', 'water-valve-actuator']);
const zones = {'air-in':'进风口','air-out':'出风口',body:'机组本体','water-supply':'冷冻水供水','water-return':'冷冻水回水','liquid-line':'制冷剂液管','gas-line':'制冷剂气管'};
const pipeZones = {water:['water-supply','water-return'], dx:['liquid-line','gas-line']};
const kindNames = {component:'设备部件',pressure:'压力表',temperature:'温度表',other:'其他仪表'};
const listScreen = $('[data-screen="list"]');
const deviceScreen = $('[data-screen="device"]');
const deviceDialog = $('#deviceDialog');
const pointDialog = $('#pointDialog');
const referenceViewer = $('#referenceViewer');
const customDialog = $('#customPointDialog');
const customForm = $('#customPointForm');
const deviceForm = $('#deviceForm');
const pointForm = $('#pointForm');
const draft = new EditorDraft();
const draftDialog = $('#draftDialog');
let conflictDraft = null;
const xml = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;',
})[c]);

let ready = false;
let records = [];
let device = null;
let editingDeviceId = null;
let pointId = null;
let selectedId = null;
let filter = 'all';
let tab = 'drawing';
let zoom = 100;
let exporting = false;
let lastPointOrigin = 'drawing';
let exportFocus = null;
let referenceOrigin = null;
let customId = null;
let zoneFilter = null;

$('#referenceCircuits').innerHTML = valveCircuits.map(circuit =>
  `<a href="./jk35-circuit.html?circuit=${encodeURIComponent(circuit.id)}&amp;client=app">
    <strong>查看${xml(circuit.label)}回路</strong>
    <span>${xml(circuit.plc)} · 线号 ${xml(circuit.wire)} · ${xml(circuit.strip)} 端子 ${xml(circuit.terminal)}</span></a>`
).join('');

function terminalPath(wire) {
  return [wire.plc, wire.wire, wire.strip + ':' + wire.terminal, '执行器端子 ' + wire.actuatorTerminal]
    .filter(Boolean).join(' → ');
}
$('#actuatorCircuits').innerHTML = valveCircuits.map(wire =>
  `<button type="button" data-preview-circuit="${xml(wire.id)}"><strong>查看${xml(wire.label)}回路</strong>
    <span>${xml(terminalPath(wire))}</span></button>`
).join('');
$('#actuatorCommon').textContent = '公共端：' + terminalPath(valveCommon);

$('#actuatorCircuits').addEventListener('click', event => {
  const button = event.target.closest('[data-preview-circuit]');
  if (!button || !pointDialog.open || pointId !== 'water-valve-actuator') return;
  const circuit = valveCircuits.find(wire => wire.id === button.dataset.previewCircuit);
  if (!circuit) return;
  referenceOrigin = button;
  $('#referenceTitle').textContent = '教学示例 接线图';
  $('#returnToPoint').textContent = '‹ 返回点位标注';
  const frame = document.createElement('iframe');
  frame.title = '教学示例 ' + circuit.label + '接线参考';
  frame.src = './jk35-circuit.html?circuit=' + encodeURIComponent(circuit.id) + '&client=app';
  frame.addEventListener('load', () => {
    const doc = frame.contentDocument;
    if (!doc || !doc.querySelector('#circuitDiagram')) return;
    const mast = doc.querySelector('.mast');
    if (mast) mast.style.display = 'none';
  });
  $('#referenceFrame').replaceChildren(frame);
  referenceViewer.showModal();
});
$('#returnToPoint').addEventListener('click', () => referenceViewer.close());
referenceViewer.addEventListener('close', () => {
  $('#referenceFrame').replaceChildren();
  referenceOrigin?.focus({preventScroll:true});
  referenceOrigin = null;
});

function notice(message = '', kind = 'ok') {
  const node = $('#notice');
  node.hidden = !message;
  node.dataset.kind = kind;
  node.textContent = message;
}

function pointCounts(points) {
  const counts = {total: points.length, normal:0, fault:0, uninspected:0};
  for (const point of points) {
    if (point.status === 'normal' || point.status === 'fault') counts[point.status]++;
    else counts.uninspected++;
  }
  return counts;
}

function formatMeta(row) {
  return [row.code && '编号 ' + row.code, row.location && '位置 ' + row.location].filter(Boolean).join(' · ');
}

function filterPasses(counts) {
  if (filter === 'fault') return counts.fault > 0;
  if (filter === 'uninspected') return counts.uninspected > 0;
  if (filter === 'empty') return counts.total === 0;
  return true;
}

function deviceRow(row, counts) {
  const meta = [formatMeta(row), row.status].filter(Boolean).join(' · ');
  return `<button type="button" class="device-row" data-device="${xml(row.id)}">
    <span class="row-title"><strong>${xml(row.name)}</strong><i aria-hidden="true">›</i></span>
    ${meta ? `<span class="row-meta">${xml(meta)}</span>` : ''}
    <span class="row-points">${counts.total ? `点位 ${counts.total}　<span class="${counts.fault ? 'fault-count' : ''}">故障 ${counts.fault}</span>　未核查 ${counts.uninspected}` : '尚无巡检点位'}</span></button>`;
}

function renderList() {
  const devices = listDevices();
  records = devices.map(row => ({row, counts:pointCounts(pointsForDevice(row))}));
  const totals = {devices:records.length, withFault:0, total:0, normal:0, fault:0, uninspected:0};
  for (const {counts} of records) {
    if (counts.fault) totals.withFault++;
    for (const key of ['total','normal','fault','uninspected']) totals[key] += counts[key];
  }
  document.querySelectorAll('[data-stat]').forEach(node => { node.textContent = totals[node.dataset.stat]; });
  renderMatches();
}

function renderMatches() {
  $('#filters').querySelectorAll('[data-filter]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.filter === filter)));
  const terms = $('#search').value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const matches = records.filter(({row,counts}) => {
    const keywords = [row.name, row.code, row.location].join(' ').toLocaleLowerCase();
    return filterPasses(counts) && terms.every(term => keywords.includes(term));
  });
  $('#listCount').textContent = filter === 'all' && !terms.length ? `${records.length} 台` : `${matches.length} / ${records.length} 台`;
  if (matches.length) {
    $('#list').innerHTML = matches.map(({row,counts}) => deviceRow(row, counts)).join('');
  } else {
    $('#list').innerHTML = records.length
      ? '<div class="empty">没有符合条件的设备。<button type="button" class="secondary" data-clear>清除筛选</button></div>'
      : '<div class="empty">台账还是空的。登记第一台设备后，就可以点图记录检查结果。<button type="button" class="secondary" data-add>登记第一台设备</button></div>';
  }
}

function showList() {
  const previous = device?.id;
  device = null;
  pointId = selectedId = null;
  listScreen.hidden = false;
  deviceScreen.hidden = true;
  renderList();
  window.scrollTo(0,0);
  if (previous) {
    const button = [...$('#list').querySelectorAll('[data-device]')].find(node => node.dataset.device === previous);
    button?.focus({preventScroll:true});
  }
}

function showDevice(row, clearNotice = true) {
  device = row;
  pointId = selectedId = null;
  zoneFilter = null;
  zoom = 100;
  tab = 'drawing';
  if (clearNotice) notice();
  listScreen.hidden = true;
  deviceScreen.hidden = false;
  renderDevice();
  window.scrollTo(0,0);
}

function setZoom(next) {
  zoom = Math.min(250, Math.max(100, next));
  $('#unitDiagram').style.width = zoom + '%';
  $('#zoomReset').textContent = zoom + '%';
  $('#zoomOut').disabled = zoom === 100;
  $('#zoomIn').disabled = zoom === 250;
  if (zoom === 100) $('#drawingViewport').scrollLeft = 0;
}

function emptyConfig() {
  return '<div class="empty">确认机组类型或进风接管后，这里会显示对应的巡检点位。<button type="button" class="secondary" data-edit-config>编辑设备</button></div>';
}

function pointRow(point) {
  const status = Object.hasOwn(statusNames, point.status) ? point.status : 'uninspected';
  return `<button type="button" class="point-row" data-edit-point="${xml(point.id)}">
    <span class="point-heading"><strong>${xml(point.name)}</strong><span><i class="dot ${status}"></i>${statusNames[status]}</span></span>
    ${point.id.startsWith('extra-') ? `<span class="point-note">${xml(zones[point.zone])} · ${xml(kindNames[point.kind])}</span>` : ''}
    ${point.note ? `<span class="point-note">${xml(point.note)}</span>` : ''}</button>`;
}

function renderPointList(points) {
  const visible = zoneFilter ? points.filter(point => point.zone === zoneFilter) : points;
  $('#zoneSelection').hidden = !zoneFilter;
  $('#zoneGroupLabel').textContent = zoneFilter ? `${zones[zoneFilter]} · ${visible.length} 个点位` : '';
  $('#addCustomPoint').disabled = !pipeZones[device.type];
  $('#addPointHint').hidden = Boolean(pipeZones[device.type]);
  $('#pointList').innerHTML = visible.length ? visible.map(pointRow).join('') :
    zoneFilter ? '<p class="empty">此位置尚无点位。</p>' : emptyConfig();
}

function renderDevice() {
  const points = pointsForDevice(device);
  const counts = pointCounts(points);
  $('#deviceName').textContent = device.name;
  $('#deviceMeta').textContent = [formatMeta(device), device.status, typeNames[device.type], device.air?.label, connectionNames[device.air?.connection]].filter(Boolean).join(' · ');
  $('#deviceTally').textContent = `共 ${counts.total} 个点位　正常 ${counts.normal}　故障 ${counts.fault}　未核查 ${counts.uninspected}`;
  $('#unitDiagram').innerHTML = points.length
    ? renderUnitDrawing(points, selectedId, device.type || null, device.air?.connection || 'unknown') : emptyConfig();
  $('#drawingView .zoom-tools').hidden = !points.length;
  $('#drawingView .caption').hidden = !points.length;
  const touch = $('#waterTouchPoints');
  touch.hidden = device.type !== 'water';
  touch.innerHTML = device.type === 'water' ? ['water-supply','water-return'].map(zone => {
    const parts = points.filter(p => p.zone === zone && (valveParts.has(p.id) || p.kind === 'pressure' || p.kind === 'temperature'));
    return `<section><h3>${zones[zone]}</h3>${parts.map(p =>
      `<button type="button" data-touch-point="${xml(p.id)}"><strong>${xml(p.name)}</strong><span><i class="dot ${xml(p.status)}"></i>${statusNames[p.status]}</span></button>`).join('')}</section>`;
  }).join('') : '';
  setZoom(zoom);
  renderPointList(points);
  showTab(tab);
}

function showTab(next) {
  tab = next;
  document.querySelectorAll('[data-tab]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.tab === tab)));
  document.querySelectorAll('[data-panel]').forEach(panel => { panel.hidden = panel.dataset.panel !== tab; });
  if (tab === 'cabinet') renderCabinetView($('#mobileCabinet'), {
    controller: device.cabinet?.controller || 'unknown', layout: device.cabinet?.layout || 'unknown', jk35:false,
  });
}

function editDevice(row = null) {
  editingDeviceId = row?.id || null;
  deviceForm.reset();
  $('#deviceError').textContent = '';
  $('#deviceFormTitle').textContent = row ? '编辑设备' : '登记设备';
  const values = {name:row?.name, code:row?.code, location:row?.location, status:row?.status || '在用', type:row?.type,
    connection:row?.air?.connection || 'unknown', airLabel:row?.air?.label,
    controller:row?.cabinet?.controller || 'unknown', layout:row?.cabinet?.layout || 'unknown'};
  for (const [key,value] of Object.entries(values)) deviceForm.elements.namedItem(key).value = value ?? '';
  draft.begin(deviceForm,{kind:'device',deviceId:row?.id || null,revision:row?.revision || null});
  deviceDialog.showModal();
}

function beginPoint(id, origin) {
  const point = pointsForDevice(device).find(item => item.id === id);
  if (!point) return;
  if (id.startsWith('extra-')) { editCustomPoint(point, origin); return; }
  pointId = selectedId = point.id;
  lastPointOrigin = origin;
  pointForm.reset();
  $('#pointError').textContent = '';
  $('#pointOwner').textContent = device.name;
  $('#pointFormTitle').textContent = point.name;
  pointForm.elements.status.value = point.status || 'uninspected';
  pointForm.elements.note.value = point.note || '';
  $('#valveSide').hidden = !valveParts.has(id);
  $('#actuatorReference').open = false;
  $('#actuatorReference').hidden = id !== 'water-valve-actuator';
  pointForm.elements.zone.value = point.zone === 'water-supply' ? 'water-supply' : 'water-return';
  if (origin === 'drawing') renderDevice();
  draft.begin(pointForm,{kind:'point',deviceId:device.id,revision:device.revision,pointId:id,origin});
  pointDialog.showModal();
}

function editCustomPoint(point = null, origin = 'points') {
  if (!device || !pipeZones[device.type]) return;
  customId = point?.id || null;
  selectedId = customId;
  lastPointOrigin = origin;
  customForm.reset();
  $('#customPointError').textContent = '';
  $('#customPointTitle').textContent = point ? '编辑自定义点位' : '添加点位';
  $('#customOwner').textContent = device.name + ' · ' + typeNames[device.type];
  const fields = customForm.elements;
  const allowed = [...pipeZones[device.type],'air-in','air-out','body'];
  fields.zone.replaceChildren(...allowed.map(id => new Option(zones[id], id)));
  fields.zone.value = point?.zone || zoneFilter || allowed[0];
  fields.namedItem('name').value = point?.name || '';
  fields.kind.value = point?.kind || 'pressure';
  fields.status.value = point?.status || 'uninspected';
  fields.note.value = point?.note || '';
  if (origin === 'drawing' && point) renderDevice();
  draft.begin(customForm,{kind:'custom',deviceId:device.id,revision:device.revision,pointId:customId,origin});
  customDialog.showModal();
}

function showZone(zone) {
  if (!Object.hasOwn(zones, zone)) return;
  zoneFilter = zone;
  showTab('points');
  renderPointList(pointsForDevice(device));
  $('#zoneGroupLabel').focus({preventScroll:true});
}

function restorePointFocus() {
  if (!device || !selectedId) return;
  if (lastPointOrigin === 'touch') {
    [...$('#waterTouchPoints').querySelectorAll('[data-touch-point]')].find(node => node.dataset.touchPoint === selectedId)?.focus();
    return;
  }
  const attr = lastPointOrigin === 'drawing' ? 'data-point' : 'data-edit-point';
  const area = lastPointOrigin === 'drawing' ? $('#unitDiagram') : $('#pointList');
  [...area.querySelectorAll(`[${attr}]`)].find(node => node.getAttribute(attr) === selectedId)?.focus({preventScroll:true});
}

function runSafe(action) {
  try { action(); } catch (error) { notice(error.message || '未能读取设备数据。', 'error'); }
}

const draftLabels = {name:'名称',code:'编号',location:'位置',status:'状态',type:'机型',connection:'进风接管',
  airLabel:'现场叫法',controller:'控制器',layout:'柜体布置',kind:'类别',zone:'位置',note:'备注'};
const draftOptions = {...statusNames,...typeNames,...connectionNames,...kindNames,...zones,unknown:'待核对',
  ddc:'DDC',plc:'PLC',separate:'动力柜与控制柜分开',combined:'动力与控制合柜'};

function showDraftConflict(saved) {
  conflictDraft = saved;
  $('#draftTitle').textContent = '核对上次编辑';
  $('#draftPrompt').textContent = saved.invalid ? '上次的草稿无法读取，可放弃后返回台账。' :
    saved.committing ? '上次编辑在保存时中断。请核对台账中的记录，以下是当时的表单内容。' :
    '设备记录已更新或点位已移除。请核对以下草稿内容，再打开最新记录。';
  const preview = $('#draftPreview');
  preview.innerHTML = Object.entries(saved.values).filter(([key,value]) => draftLabels[key] && value)
    .map(([key,value]) => `<dt>${draftLabels[key]}</dt><dd>${xml((['name','code','location','airLabel','note'].includes(key) ? value : draftOptions[value]) || value)}</dd>`).join('');
  preview.hidden = !preview.children.length;
  $('#keepEditing').hidden = true;
  $('#discardDraft').textContent = '放弃草稿并查看台账';
  draftDialog.showModal();
}

function leaveEditor(dialog) {
  if (!draft.dirty) { draft.finish(); dialog.close(); return; }
  draft.capture();
  $('#draftTitle').textContent = '放弃这次编辑？';
  $('#draftPrompt').textContent = '这次修改尚未写入台账。可继续编辑，或放弃本次修改。';
  $('#draftPreview').hidden = true;
  $('#keepEditing').hidden = false;
  $('#discardDraft').textContent = '放弃草稿';
  draftDialog.showModal();
}

function prepareSave() {
  const context = draft.context;
  if (!context) return false;
  const current = context.deviceId && listDevices().find(row => row.id === context.deviceId);
  if (context.deviceId && (!current || current.revision !== context.revision)) {
    draft.capture();
    showDraftConflict(draft.read() || {...context,values:{}});
    return false;
  }
  draft.capture(true);
  return true;
}

function restoreDraft() {
  const saved = draft.read();
  if (!saved) return;
  const row = saved.deviceId && listDevices().find(item => item.id === saved.deviceId);
  if (saved.invalid || saved.committing || (saved.deviceId && (!row || row.revision !== saved.revision))) {
    showDraftConflict(saved); return;
  }
  if (saved.kind !== 'device' && (!row || (saved.pointId && !pointsForDevice(row).some(p => p.id === saved.pointId)))) {
    showDraftConflict(saved); return;
  }
  if (row) showDevice(row);
  if (saved.kind === 'device') editDevice(row || null);
  else {
    const origin = ['drawing','points','touch'].includes(saved.origin) ? saved.origin : 'points';
    if (origin === 'points') showTab('points');
    if (saved.pointId) beginPoint(saved.pointId, origin);
    else editCustomPoint(null, origin);
  }
  draft.apply(saved.values);
}

for (const form of [deviceForm, pointForm, customForm]) {
  for (const event of ['input','change']) form.addEventListener(event, () => draft.capture());
  const dialog = form.closest('dialog');
  dialog.addEventListener('cancel', event => { event.preventDefault(); leaveEditor(dialog); });
}
window.addEventListener('pagehide', () => { if (!conflictDraft) draft.capture(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden && !conflictDraft) draft.capture();
});
draftDialog.addEventListener('cancel', event => { if (conflictDraft) event.preventDefault(); });
$('#keepEditing').addEventListener('click', () => draftDialog.close());
$('#discardDraft').addEventListener('click', () => {
  const conflicted = conflictDraft;
  const editor = draft.form?.closest('dialog');
  draft.finish();
  conflictDraft = null;
  draftDialog.close();
  if (editor?.open) editor.close();
  if (conflicted) {
    const latest = listDevices().find(row => row.id === conflicted.deviceId);
    if (latest) showDevice(latest);
    else showList();
  }
});

$('#addDevice').addEventListener('click', () => editDevice());
$('#editDevice').addEventListener('click', () => editDevice(device));
$('#backDevices').addEventListener('click', () => runSafe(showList));
$('#search').addEventListener('input', renderMatches);
$('#filters').addEventListener('click', event => {
  const button = event.target.closest('[data-filter]');
  if (button) { filter = button.dataset.filter; renderMatches(); }
});
$('#list').addEventListener('click', event => {
  const target = event.target.closest('button');
  if (!target) return;
  if (target.hasAttribute('data-clear')) { $('#search').value = ''; filter = 'all'; renderMatches(); return; }
  if (target.hasAttribute('data-add')) { editDevice(); return; }
  const item = records.find(({row}) => row.id === target.dataset.device);
  if (item) runSafe(() => showDevice(item.row));
});
$('.tabs').addEventListener('click', event => { const button=event.target.closest('[data-tab]'); if (button) showTab(button.dataset.tab); });
$('#zoomIn').addEventListener('click', () => setZoom(zoom + 25));
$('#zoomOut').addEventListener('click', () => setZoom(zoom - 25));
$('#zoomReset').addEventListener('click', () => setZoom(100));
$('#addCustomPoint').addEventListener('click', () => editCustomPoint());
$('#clearZoneFilter').addEventListener('click', () => {
  zoneFilter = null;
  renderPointList(pointsForDevice(device));
  $('#pointsTab').focus({preventScroll:true});
});
deviceScreen.addEventListener('click', event => {
  if (event.target.closest('[data-edit-config]')) { editDevice(device); return; }
  const zone = event.target.closest('#unitDiagram [data-zone]');
  if (zone) { showZone(zone.dataset.zone); return; }
  const touch = event.target.closest('[data-touch-point]');
  if (touch) { runSafe(() => beginPoint(touch.dataset.touchPoint, 'touch')); return; }
  const point = event.target.closest('[data-point],[data-edit-point]');
  if (point) runSafe(() => beginPoint(point.dataset.point || point.dataset.editPoint, point.hasAttribute('data-point') ? 'drawing' : 'points'));
});
$('#unitDiagram').addEventListener('keydown', event => {
  if (!['Enter',' '].includes(event.key) || event.repeat) return;
  const target = event.target.closest('[data-point],[data-zone]');
  if (!target) return;
  event.preventDefault();
  runSafe(() => target.hasAttribute('data-zone') ? showZone(target.dataset.zone) : beginPoint(target.dataset.point, 'drawing'));
});
document.querySelectorAll('[data-close-dialog]').forEach(button => button.addEventListener('click', () => leaveEditor(button.closest('dialog'))));
pointDialog.addEventListener('close', restorePointFocus);
customDialog.addEventListener('close', () => {
  if (!device) return;
  if (!selectedId) { $('#addCustomPoint').focus({preventScroll:true}); return; }
  const zone = pointsForDevice(device).find(p => p.id === selectedId)?.zone;
  const group = [...$('#unitDiagram').querySelectorAll('[data-zone]')].find(node => node.dataset.zone === zone);
  if (lastPointOrigin === 'drawing' && group) group.focus({preventScroll:true});
  else restorePointFocus();
});
customForm.addEventListener('submit', event => {
  event.preventDefault();
  if (!device || !pipeZones[device.type]) return;
  try {
    if (!prepareSave()) return;
    const fields = customForm.elements;
    const oldIds = new Set(device.points.map(p => p.id));
    const updated = saveCustomPoint(device.id, { ...(customId ? {id:customId} : {}),
      name:fields.namedItem('name').value.trim(),kind:fields.kind.value,zone:fields.zone.value,
      status:fields.status.value,note:fields.note.value.trim()});
    draft.finish();
    selectedId = customId || updated.points.find(p => !oldIds.has(p.id))?.id || null;
    device = updated;
    if (zoneFilter) zoneFilter = fields.zone.value;
    renderDevice();
    customDialog.close();
    notice(customId ? '已保存自定义点位。' : '已添加巡检点位。');
  } catch (error) { draft.capture(); $('#customPointError').textContent = error.message || '点位保存失败。'; }
});
deviceForm.addEventListener('submit', event => {
  event.preventDefault();
  const value = name => deviceForm.elements.namedItem(name).value.trim();
  try {
    if (!prepareSave()) return;
    const updated = saveDevice({...(editingDeviceId ? {id:editingDeviceId} : {}), name:value('name'), code:value('code'),
      location:value('location'), status:value('status'), type:value('type') || null, air:{label:value('airLabel'),connection:value('connection')},
      cabinet:{controller:value('controller'), layout:value('layout')}});
    draft.finish();
    deviceDialog.close();
    showDevice(updated, false);
    notice(editingDeviceId ? '已保存设备资料。' : '已登记设备。');
  } catch (error) { draft.capture(); $('#deviceError').textContent = error.message || '保存失败，请重试。'; }
});
pointForm.addEventListener('submit', event => {
  event.preventDefault();
  if (!pointId) return;
  try {
    if (!prepareSave()) return;
    const change = {id:pointId, status:pointForm.elements.status.value, note:pointForm.elements.note.value.trim()};
    if (valveParts.has(pointId)) change.zone = pointForm.elements.zone.value;
    device = savePoint(device.id, change);
    draft.finish();
    renderDevice();
    pointDialog.close();
    notice('已保存点位标注。');
  } catch (error) { draft.capture(); $('#pointError').textContent = error.message || '标注保存失败。'; }
});

function exportFileName() {
  const d = new Date();
  const pad = value => String(value).padStart(2, '0');
  return `设备盘点_${d.getFullYear()}${pad(d.getMonth()+1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.json`;
}
window.onInventoryExport = (result, detail) => {
  exporting = false;
  $('#exportData').disabled = !ready;
  const status = typeof result === 'object' && result ? result.status : result;
  const message = typeof result === 'object' && result ? result.message : detail;
  if (['saved','success','ok',true].includes(status)) notice('盘点文件已保存。');
  else if (['cancel','cancelled','canceled'].includes(status)) notice('已取消导出。');
  else notice(typeof message === 'string' && message ? '导出失败：' + message : '文件未保存，请重试。', 'error');
  exportFocus?.focus({preventScroll:true});
  exportFocus = null;
};
$('#exportData').addEventListener('click', () => {
  if (!ready || exporting) return;
  try {
    if (typeof window.InventoryAndroid?.exportFile !== 'function') throw new Error('当前环境无法打开安卓文件保存窗口。');
    const content = exportInventory();
    exporting = true;
    exportFocus = $('#exportData');
    $('#exportData').disabled = true;
    window.InventoryAndroid.exportFile(exportFileName(), content);
  } catch (error) { window.onInventoryExport('error', error.message); }
});
window.onInventoryBack = () => {
  if (draftDialog.open) { if (!conflictDraft) draftDialog.close(); return true; }
  if (referenceViewer.open) {referenceViewer.close(); return true;}
  for (const dialog of [customDialog,pointDialog,deviceDialog]) {
    if (dialog.open) { leaveEditor(dialog); return true; }
  }
  if (device) {runSafe(showList); return true;}
  return false;
};

async function start() {
  try {
    await initStore();
    renderList();
    ready = true;
    $('#exportData').disabled = false;
    $('#boot').hidden = true;
    listScreen.hidden = false;
    restoreDraft();
  } catch (error) {
    const boot = $('#boot');
    boot.hidden = false;
    boot.dataset.kind = 'error';
    boot.textContent = '本机台账读取失败。' + (error.message || '请重试。');
    const retry = document.createElement('button');
    retry.className = 'secondary';
    retry.type = 'button';
    retry.textContent = '重新读取';
    retry.onclick = () => { retry.disabled = true; start(); };
    boot.append(' ',retry);
  }
}
start();
