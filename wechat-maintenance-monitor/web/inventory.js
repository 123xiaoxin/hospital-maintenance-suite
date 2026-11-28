const $ = selector => document.querySelector(selector);
const el = (tag, value, className) => {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  if (className) node.className = className;
  return node;
};
let devices = [], token = '', filter = 'all', fileData = null, busy = false;
let fetchNumber = 0, fileNumber = 0;
const labels = {water:'水机组', dx:'氟冷机组', outdoor:'仅新风', return:'仅回风', mixed:'新风＋回风', ddc:'DDC', plc:'PLC', combined:'合柜', separate:'分柜'};
function renderDevices() {
  const term = $('#inventorySearch').value.trim().toLocaleLowerCase();
  const visible = devices.filter(d => (filter === 'all' || (filter === 'empty' ? !d.total : d[filter] > 0)) &&
    [d.name, d.code, d.location].some(value => String(value || '').toLocaleLowerCase().includes(term)));
  $('#inventoryCount').textContent = visible.length + ' 台';
  const list = $('#inventoryDevices');
  list.replaceChildren();
  if (!visible.length) list.append(el('p', devices.length ? '没有符合条件的设备。' : '暂无设备，可导入安卓 App 的盘点文件。', 'empty'));
  for (const d of visible) {
    const link = el('a', null, 'device-row');
    link.href = '/unit-map.html?mode=real&device=' + encodeURIComponent(d.id);
    const title = el('div');
    const source = d.source === 'ecm' ? (d.offline ? 'ECM 缓存' : 'ECM 设备') : '本地台账';
    title.append(el('strong', d.name), el('p', [d.code, d.location, d.status && '整机状态：' + d.status, source,
      d.offline && !d.ecmMode ? '现场／模拟待核对' : ''].filter(Boolean).join(' · '), 'row-meta'),
      el('p', [labels[d.type], d.air.label, labels[d.air.connection], labels[d.cabinet.controller], labels[d.cabinet.layout]].filter(Boolean).join(' · '), 'row-config'));
    const counts = el('dl', null, 'row-metrics');
    for (const [key, label] of [['normal','正常'],['fault','故障'],['uninspected','未核查']]) {
      const group = el('div', null, 'row-' + key);
      group.append(el('dt', label), el('dd', d[key])); counts.append(group);
    }
    link.append(title, counts); list.append(link);
  }
}
let reviewSignature = '';
function renderReviews(reviews) {
  const signature = JSON.stringify(reviews);
  if (signature === reviewSignature) return;
  reviewSignature = signature;
  const list = $('#reviewList');
  const choices = new Map([...list.querySelectorAll('form')].map(f => [f.dataset.reviewId, f.elements.choice.value]));
  list.replaceChildren();
  $('#reviewPanel').hidden = !reviews.length;
  $('#reviewCount').textContent = reviews.length + ' 项';
  for (const item of reviews) {
    const form = el('form', null, 'review-row');
    form.dataset.reviewId = item.id;
    const description = el('label', item.message);
    const select = el('select');
    select.name = 'choice'; select.required = true;
    select.add(new Option('请选择处理方式', ''));
    for (const option of item.options) select.add(new Option(option.label, option.value));
    select.value = choices.get(item.id) || '';
    description.append(select);
    const submit = el('button', '确认处理', 'secondary');
    submit.type = 'submit'; submit.disabled = !select.value;
    select.onchange = () => {submit.disabled = !select.value;};
    form.append(description, submit);
    form.onsubmit = async event => {
      event.preventDefault();
      if (!select.value || submit.disabled) return;
      select.disabled = submit.disabled = true;
      const feedback = $('#reviewNotice');
      try {
        const response = await fetch('/api/inventory/review', {method:'POST',
          headers:{'Content-Type':'application/json', 'X-Workbench-Token':token},
          body:JSON.stringify({id:item.id, choice:select.value})});
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || '未能处理此项');
        renderReviews(result.reviews);
        feedback.textContent = '已保存核对结果。';
      } catch (error) {
        feedback.textContent = error.message;
      } finally {
        feedback.hidden = false;
        await refresh();
        select.disabled = submit.disabled = false;
      }
    };
    list.append(form);
  }
}
async function refresh() {
  const seq = ++fetchNumber;
  try {
    const response = await fetch('/api/inventory');
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '设备统计读取失败');
    if (seq !== fetchNumber) return;
    devices = result.devices; token = result.token;
    const currentService = Array.isArray(result.reviews);
    renderReviews(result.reviews || []);
    document.querySelectorAll('[data-total]').forEach(node => {node.textContent = result.totals[node.dataset.total];});
    $('#openImport').disabled = !currentService;
    $('#inventoryNotice').textContent = !currentService ? '电脑端更新已就绪。请在“汇报与备份”中点“停止本地网页服务”，再双击“启动整合工作台.cmd”后导入。' :
      result.ecmUnavailable ? '外部设备目录暂时离线，以下统计包含已有的本地记录。' : '';
    $('#inventoryNotice').hidden = currentService && !result.ecmUnavailable;
    renderDevices();
  } catch (error) {
    if (seq !== fetchNumber) return;
    $('#inventoryNotice').textContent = error.message; $('#inventoryNotice').hidden = false;
  } finally {
    if (seq === fetchNumber) $('#inventoryDevices').setAttribute('aria-busy','false');
  }
}
$('#inventoryRefresh').onclick = refresh;
$('#inventorySearch').oninput = renderDevices;
$('#inventoryFilters').onclick = event => {
  const button = event.target.closest('[data-filter]');
  if (!button) return;
  filter = button.dataset.filter;
  document.querySelectorAll('[data-filter]').forEach(b => b.setAttribute('aria-pressed', String(b === button)));
  renderDevices();
};
$('#openImport').onclick = () => {
  fileNumber++; fileData = null;
  $('#importForm').reset(); $('#importError').textContent = '';
  $('#importPreview').textContent = '选择盘点文件后可核对设备数，再合并到电脑台账。';
  $('#confirmImport').disabled = true; $('#importDialog').showModal();
};
$('#cancelImport').onclick = () => $('#importDialog').close();
$('#importDialog').addEventListener('cancel', e => {if (busy) e.preventDefault();});
$('#inventoryFile').onchange = async event => {
  const seq = ++fileNumber, file = event.target.files[0];
  fileData = null; $('#confirmImport').disabled = true; $('#importError').textContent = ''; $('#importPreview').textContent = '';
  if (!file) return;
  try {
    if (file.size > 16_000_000) throw new Error('文件超过 16 MB。');
    const data = JSON.parse((await file.text()).replace(/^\uFEFF/,''));
    if (seq !== fileNumber) return;
    if (data?.format !== 'cn.maintenance.inventory' || data.version !== 1 || !Array.isArray(data.devices)) throw new Error('请选择设备盘点 App 导出的文件。');
    fileData = data; $('#importPreview').textContent = file.name + '，包含 ' + data.devices.length + ' 台设备。';
    $('#confirmImport').disabled = !data.devices.length;
  } catch (error) {if (seq === fileNumber) $('#importError').textContent = error instanceof SyntaxError ? '文件内容不是有效的 JSON。' : error.message;}
};
$('#importForm').onsubmit = async event => {
  event.preventDefault();
  if (busy || !fileData) return;
  busy = true; $('#confirmImport').disabled = $('#cancelImport').disabled = $('#inventoryFile').disabled = true;
  try {
    const response = await fetch('/api/inventory/import', {method:'POST', headers:{'Content-Type':'application/json','X-Workbench-Token':token}, body:JSON.stringify(fileData)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '合并失败');
    const box = $('#importResult');
    box.replaceChildren(el('h2', '手机盘点合并结果'), el('p', '新增 ' + result.created + ' 台，更新 ' + result.updated + ' 台，未变更 ' + result.unchanged + ' 台。'));
    if (result.stale) box.append(el('p', '其中跳过旧版本 ' + result.stale + ' 台。'));
    if (result.conflicts?.length) box.append(el('p', '本次有 ' + result.conflicts.length + ' 条提示。'));
    for (const message of result.conflicts || []) box.append(el('p',message,'import-detail'));
    box.hidden = false; $('#importDialog').close(); await refresh();
  } catch (error) {$('#importError').textContent = error.message;}
  finally {busy = false; $('#confirmImport').disabled = $('#cancelImport').disabled = $('#inventoryFile').disabled = false;}
};
window.addEventListener('pageshow', refresh);
document.addEventListener('visibilitychange', () => {if (!document.hidden) refresh();});
