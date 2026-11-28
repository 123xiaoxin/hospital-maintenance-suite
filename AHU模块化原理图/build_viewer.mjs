import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const directory = process.argv[2] ? path.resolve(process.argv[2]) : path.dirname(fileURLToPath(import.meta.url));
const configPath = path.join(directory, 'viewer_config.json');
const config = fs.existsSync(configPath) ? JSON.parse(fs.readFileSync(configPath, 'utf8')) : {};
const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
const bookTitle = escapeHtml(config.title || '模块化电气原理图');
const bookNotice = config.notice ? '<p style="margin-top:8px;color:#996011">' + escapeHtml(config.notice) + '</p>' : '';
const supplementLink = config.supplement ? '<p style="margin-top:8px"><a style="color:#076cba;font-weight:700" href="' + escapeHtml(config.supplement.href) + '">' + escapeHtml(config.supplement.label) + '</a></p>' : '';
const drawings = JSON.parse(fs.readFileSync(path.join(directory, 'drawings.json'), 'utf8'));
const wires = JSON.parse(fs.readFileSync(path.join(directory, 'wires.json'), 'utf8'));
if (!Array.isArray(drawings) || !drawings.length) throw new Error('drawings.json 必须包含图纸数组。');
if (!Array.isArray(wires)) throw new Error('wires.json 必须包含线号数组。');
for (const drawing of drawings) {
  if (!drawing.id || !drawing.title || !drawing.svg?.includes('<svg')) throw new Error('图纸缺少 id、title 或 SVG：' + JSON.stringify(drawing));
}
const payload = JSON.stringify({ drawings, wires }).replace(/</g, '\\u003c').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');

const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>${bookTitle}</title>
<style>
:root{--blue:#124e79;--blue2:#076cba;--ink:#183344;--muted:#627887;--line:#d7e2e9;--pale:#f0f6fa;--warn:#996011}
*{box-sizing:border-box}html,body{margin:0;height:100%;font-family:"Microsoft YaHei","Noto Sans CJK SC",Arial,sans-serif;color:var(--ink);background:#f4f7fa}
button,input{font:inherit}button{cursor:pointer}button:focus-visible,input:focus-visible,a:focus-visible{outline:3px solid #7cbaea;outline-offset:3px}
button{border:1px solid var(--line);border-radius:6px;background:white;color:var(--ink);padding:8px 12px;font-size:13px;font-weight:600;transition:background .15s}button:hover{background:#eaf3f9}
.app{display:grid;grid-template-columns:250px minmax(0,1fr);height:100vh;overflow:hidden}
aside{background:white;border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
.brand{padding:25px 22px 20px;border-bottom:1px solid var(--line)}.eyebrow{font-size:11px;letter-spacing:1.8px;color:var(--blue2);font-weight:700}.brand h1{font-size:21px;line-height:1.45;margin:9px 0 6px}.brand p{font-size:12px;color:var(--muted);line-height:1.7;margin:0}
.nav-label{font-size:11px;letter-spacing:1px;color:var(--muted);padding:20px 22px 9px}.nav{padding:0 11px 10px;overflow-y:auto;flex:1}.nav button{display:flex;gap:10px;width:100%;text-align:left;border:0;padding:11px 10px;line-height:1.5;margin-bottom:3px;font-weight:400}.nav button.active{color:var(--blue);background:#e9f2f9;font-weight:700;box-shadow:inset 3px 0 var(--blue2)}.nav-id{font:600 11px/22px Consolas,monospace;color:var(--muted);min-width:31px}.nav-name{font-size:13px}.nav button.active .nav-id{color:var(--blue2)}
.side-footer{padding:17px 21px;border-top:1px solid var(--line);font-size:11px;line-height:1.9;color:var(--muted)}.side-footer strong{display:block;color:var(--blue)}
main{display:flex;flex-direction:column;overflow:hidden;min-width:0}.heading{background:white;padding:21px 26px 16px;display:flex;align-items:center;justify-content:space-between;gap:18px;border-bottom:1px solid var(--line)}.heading h2{font-size:21px;margin:0 0 5px;font-weight:700}.heading p{color:var(--muted);font-size:12px;line-height:1.5;margin:0}.head-actions{display:flex;gap:8px;flex-shrink:0}.primary{background:var(--blue);border-color:var(--blue);color:white}.primary:hover{background:#073d62}.quiet{font-size:12px;color:var(--muted)}
.toolbar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 24px;background:white;border-bottom:1px solid var(--line);min-height:55px}.toolbar-group{display:flex;align-items:center;gap:7px}.tabs{display:flex;background:#eef3f6;border-radius:7px;padding:3px}.tabs button{border:0;background:transparent;font-weight:500;padding:6px 13px}.tabs button.active{background:white;color:var(--blue);box-shadow:0 1px 3px #19354a18}.zoom-controls{display:flex;align-items:center;gap:7px}.square{width:31px;padding:5px 0;font-size:17px}.zoom-value{display:inline-block;font:12px Consolas,monospace;width:43px;text-align:center}input[type=range]{width:108px;accent-color:var(--blue2)}
.diagram-view{display:flex;flex:1;min-height:0;flex-direction:column}.viewport{flex:1;min-height:0;overflow:auto;padding:22px;background:#eaf0f5;scrollbar-gutter:stable}.sheet{background:white;box-shadow:0 2px 13px #18344918;margin:0 auto;line-height:0;transform-origin:top left}.sheet svg{display:block;width:100%;height:auto}.statusbar{font-size:11px;line-height:1.6;display:flex;justify-content:space-between;gap:15px;padding:8px 24px;border-top:1px solid var(--line);background:white;color:var(--muted)}
.search-view{flex:1;min-height:0;display:flex;flex-direction:column;padding:20px 24px 0;background:#f7f9fb}.search-controls{display:flex;align-items:center;gap:12px;margin-bottom:12px;flex-wrap:wrap}.search-box{position:relative;flex:1;min-width:230px}.search-box input{width:100%;height:41px;border:1px solid #b9ccda;border-radius:6px;padding:9px 12px;font-size:13px;background:white;color:var(--ink)}.search-controls label{font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px}.search-controls input[type=checkbox]{accent-color:var(--blue2)}.search-info{font-size:12px;color:var(--muted);padding-bottom:13px}.table-wrap{overflow:auto;flex:1;min-height:0;border:1px solid var(--line);border-bottom:0;background:white;border-radius:7px 7px 0 0}table{width:100%;border-collapse:collapse;font-size:12px;line-height:1.7;min-width:900px}th{position:sticky;top:0;z-index:1;text-align:left;background:#edf4f9;color:var(--blue);padding:11px 12px;border-bottom:1px solid #cddce7;white-space:nowrap}td{padding:10px 12px;border-bottom:1px solid #e4ebf0;vertical-align:top}tbody tr:hover{background:#f7fbfe}td:nth-child(2){font-family:Consolas,"Microsoft YaHei",monospace;font-weight:700;color:#074f84;font-size:13px}.row-module{border:0;background:transparent;color:var(--blue2);padding:0;text-align:left;font-size:12px;line-height:1.6;text-decoration:underline;text-decoration-color:#a3c5df;text-underline-offset:3px}.tag{font-size:11px;color:var(--warn)}.empty{padding:35px;text-align:center;color:var(--muted)}[hidden]{display:none!important}.print-area{display:none}
@media(max-width:1000px){.app{grid-template-columns:200px minmax(0,1fr)}.brand{padding:20px 16px}.brand h1{font-size:18px}.heading{padding:18px}.heading h2{font-size:18px}.toolbar{padding:10px 18px}.toolbar .quiet{display:none}.heading p{max-width:420px}.head-actions{flex-direction:column}.nav{padding-left:6px;padding-right:6px}.zoom-controls input{width:80px}}
@media(max-width:720px){.app{display:flex;flex-direction:column}aside{border-right:0;border-bottom:1px solid var(--line);flex-shrink:0}.brand{padding:12px 16px}.brand h1{font-size:17px;margin:3px 0 0}.brand p,.brand .eyebrow,.nav-label,.side-footer{display:none}.nav{display:flex;flex:0;overflow-x:auto;padding:4px 10px 7px}.nav button{width:auto;flex-shrink:0;white-space:nowrap;padding:7px 9px;margin:0}.nav-id{display:none}.nav-name{font-size:12px}main{flex:1;min-height:0}.heading{padding:13px 15px;gap:10px}.heading h2{font-size:17px}.heading p{font-size:11px}.head-actions button{font-size:11px;padding:6px 8px}.toolbar{padding:8px 13px;flex-wrap:wrap}.zoom-controls input{display:none}.toolbar-group{gap:5px}.toolbar button{font-size:12px}.statusbar{padding:7px 13px}.statusbar span:last-child{display:none}.viewport{padding:12px}.search-view{padding:13px 13px 0}.search-controls{gap:7px}}
@page{size:A3 landscape;margin:8mm}
@media print{html,body{height:auto;margin:0;padding:0;background:white;-webkit-print-color-adjust:exact;print-color-adjust:exact}.app{display:none}.print-area{display:block}.print-page{display:block;width:404mm;height:277mm;margin:0;padding:0;break-inside:avoid;break-after:page;page-break-after:always;overflow:visible}.print-page:last-child{break-after:auto;page-break-after:auto}.print-page svg{display:block;width:100%;height:100%;max-width:100%;max-height:100%;overflow:visible}}
</style>
</head>
<body>
<div class="app">
<aside>
  <div class="brand"><div class="eyebrow">AHU · ELECTRICAL</div><h1>${bookTitle}</h1><p>矢量图纸 · 线号用途 · 接口索引</p>${bookNotice}${supplementLink}</div>
  <div class="nav-label">图纸目录 <span id="drawing-count"></span></div><nav class="nav" id="nav" aria-label="图纸目录"></nav>
  <div class="side-footer"><strong>SVG 矢量源图</strong>文字与导线可无损放大<br>保留原线号及核对标记<br>打印：A3 横向，每张图一页</div>
</aside>
<main>
  <header class="heading"><div><h2 id="drawing-title"></h2><p id="drawing-subtitle"></p></div><div class="head-actions"><button id="download-svg">下载当前 SVG</button><button class="primary" id="print-all">打印全部图纸</button></div></header>
  <div class="toolbar"><div class="toolbar-group"><div class="tabs" role="tablist" aria-label="显示内容"><button id="diagram-tab" role="tab" aria-selected="true" class="active">原理图</button><button id="search-tab" role="tab" aria-selected="false">查线号 / 用途</button></div></div><div class="zoom-controls" id="zoom-controls"><button id="zoom-out" class="square" title="缩小" aria-label="缩小">−</button><input id="zoom-range" type="range" min="25" max="300" step="5" value="100" aria-label="图纸缩放百分比"><span id="zoom-value" class="zoom-value">100%</span><button id="zoom-in" class="square" title="放大" aria-label="放大">+</button><button id="fit">适应窗口</button></div></div>
  <section class="diagram-view" id="diagram-view" aria-label="原理图查看区"><div class="viewport" id="viewport"><div class="sheet" id="sheet"></div></div><div class="statusbar"><span id="sheet-status"></span><span>点击已编号导线查用途 · + / − 缩放 · 0 适应窗口</span></div></section>
  <section class="search-view" id="search-view" hidden aria-label="线号用途查询"><div class="search-controls"><div class="search-box"><input id="search" type="search" placeholder="输入线号、端子、设备或用途，例如 DEMO-01" aria-label="查找线号和用途"></div><label><input type="checkbox" id="exact-wire">仅精确匹配线号</label><button id="clear-search">清空</button></div><div id="search-info" class="search-info"></div><div class="table-wrap"><table><thead><tr><th>所在模块</th><th>线号</th><th>起点</th><th>终点</th><th>用途说明</th><th>电压 / 信号</th><th>核对状态</th></tr></thead><tbody id="wire-body"></tbody></table><div id="empty" class="empty" hidden>没有匹配的记录，请尝试其他线号、端子或用途。</div></div></section>
</main>
</div>
<div class="print-area" id="print-area" aria-hidden="true"></div>
<script id="drawing-data" type="application/json">${payload}</script>
<script>
(() => {
  'use strict';
  const { drawings, wires } = JSON.parse(document.getElementById('drawing-data').textContent);
  const el = id => document.getElementById(id);
  const safe = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const normalized = value => String(value ?? '').trim().toLowerCase();
  const svgMarkup = value => value.slice(value.indexOf('<svg'));
  let active = 0, zoom = 1, fitMode = true;
  el('drawing-count').textContent = ' / ' + String(drawings.length).padStart(2, '0');
  el('nav').innerHTML = drawings.map((d, index) => '<button data-index="' + index + '" title="' + safe(d.title) + '"><span class="nav-id">' + safe(d.id) + '</span><span class="nav-name">' + safe(d.title) + '</span></button>').join('');
  el('print-area').innerHTML = drawings.map(d => '<section class="print-page">' + svgMarkup(d.svg) + '</section>').join('');

  function setZoom(value, keepFit = false) {
    zoom = Math.max(.25, Math.min(3, value));
    if (!keepFit) fitMode = false;
    const svg = el('sheet').querySelector('svg');
    const viewBox = svg?.viewBox?.baseVal;
    const width = viewBox?.width || 1600;
    el('sheet').style.width = (width * zoom) + 'px';
    el('zoom-value').textContent = Math.round(zoom * 100) + '%';
    el('zoom-range').value = String(Math.round(zoom * 100));
  }
  function fit() {
    fitMode = true;
    const width = el('sheet').querySelector('svg')?.viewBox?.baseVal?.width || 1600;
    const viewport = el('viewport');
    const css = getComputedStyle(viewport);
    const innerWidth = viewport.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
    setZoom(innerWidth / width, true);
  }
  function setView(search) {
    el('diagram-view').hidden = search;
    el('search-view').hidden = !search;
    el('zoom-controls').hidden = search;
    el('diagram-tab').classList.toggle('active', !search);
    el('search-tab').classList.toggle('active', search);
    el('diagram-tab').setAttribute('aria-selected', String(!search));
    el('search-tab').setAttribute('aria-selected', String(search));
    if (search) { renderWires(); el('search').focus(); }
    else if (fitMode) requestAnimationFrame(fit);
  }
  function showDrawing(index) {
    active = index;
    const d = drawings[index];
    el('drawing-title').textContent = d.id + ' · ' + d.title;
    el('drawing-subtitle').textContent = d.subtitle || '模块化原理图 · 线号及用途详见图内标注';
    el('sheet').innerHTML = svgMarkup(d.svg);
    const svg = el('sheet').querySelector('svg');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', d.title);
    svg.removeAttribute('width'); svg.removeAttribute('height');
    el('sheet-status').textContent = '第 ' + (index + 1) + ' / ' + drawings.length + ' 张 · ' + (d.file || (d.id + '.svg'));
    for (const button of el('nav').querySelectorAll('button')) {
      const selected = Number(button.dataset.index) === index;
      button.classList.toggle('active', selected);
      selected ? button.setAttribute('aria-current', 'page') : button.removeAttribute('aria-current');
    }
    setView(false);
    el('viewport').scrollTop = 0; el('viewport').scrollLeft = 0;
    if (fitMode) requestAnimationFrame(fit); else setZoom(zoom);
  }
  function moduleIndex(value) {
    const needle = normalized(value);
    let index = drawings.findIndex(d => normalized(d.id) === needle || normalized(d.title) === needle);
    if (index >= 0) return index;
    index = drawings.findIndex(d => needle.startsWith(normalized(d.id) + ' ') || needle.startsWith(normalized(d.id) + '·') || needle.startsWith(normalized(d.id) + '｜') || needle.startsWith(normalized(d.id) + ' /'));
    if (index >= 0) return index;
    return drawings.findIndex(d => normalized(d.title).includes(needle) || needle.includes(normalized(d.title)));
  }
  function renderWires() {
    const query = normalized(el('search').value);
    const exact = el('exact-wire').checked;
    const result = wires.filter(w => !query || (exact ? normalized(w.wire) === query : Object.values(w).some(v => normalized(v).includes(query))));
    el('search-info').textContent = '共 ' + wires.length + ' 条记录 · 当前显示 ' + result.length + ' 条。点击模块名称可打开对应图纸；01、1、001 按原图分别保留。';
    el('wire-body').innerHTML = result.map(w => {
      const index = moduleIndex(w.module);
      const module = index >= 0 ? '<button class="row-module" data-module-index="' + index + '" title="打开对应图纸">' + safe(w.module) + '</button>' : safe(w.module);
      return '<tr><td>' + module + '</td><td>' + safe(w.wire) + '</td><td>' + safe(w.from || '—') + '</td><td>' + safe(w.to || '—') + '</td><td>' + safe(w.purpose || '—') + '</td><td>' + safe(w.voltage || '—') + '</td><td><span class="tag">' + safe(w.status || '—') + '</span></td></tr>';
    }).join('');
    el('empty').hidden = result.length !== 0;
  }
  el('nav').addEventListener('click', event => { const button = event.target.closest('[data-index]'); if (button) showDrawing(Number(button.dataset.index)); });
  el('sheet').addEventListener('click', event => {
    const group = event.target.closest('.wire[data-wire]');
    if (!group) return;
    const number = group.dataset.wire;
    if (!number || number.includes('未标') || !wires.some(w => normalized(w.wire) === normalized(number))) return;
    el('search').value = number;
    el('exact-wire').checked = true;
    setView(true);
  });
  el('wire-body').addEventListener('click', event => { const button = event.target.closest('[data-module-index]'); if (button) showDrawing(Number(button.dataset.moduleIndex)); });
  el('diagram-tab').addEventListener('click', () => setView(false));
  el('search-tab').addEventListener('click', () => setView(true));
  el('search').addEventListener('input', renderWires);
  el('exact-wire').addEventListener('change', renderWires);
  el('clear-search').addEventListener('click', () => { el('search').value = ''; el('exact-wire').checked = false; renderWires(); el('search').focus(); });
  el('zoom-in').addEventListener('click', () => setZoom(zoom + .1));
  el('zoom-out').addEventListener('click', () => setZoom(zoom - .1));
  el('zoom-range').addEventListener('input', event => setZoom(Number(event.target.value) / 100));
  el('fit').addEventListener('click', fit);
  el('print-all').addEventListener('click', () => window.print());
  el('download-svg').addEventListener('click', () => {
    const d = drawings[active];
    const blob = new Blob([d.svg], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url; anchor.download = String(d.file || (d.id + '_' + d.title + '.svg')).split(/[\\\\/]/).pop();
    document.body.appendChild(anchor); anchor.click(); anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  window.addEventListener('resize', () => { if (fitMode && !el('diagram-view').hidden) fit(); });
  document.addEventListener('keydown', event => {
    if (event.ctrlKey || event.metaKey || event.altKey || /INPUT|TEXTAREA|SELECT/.test(event.target.tagName) || el('diagram-view').hidden) return;
    if (event.key === '+' || event.key === '=') { event.preventDefault(); setZoom(zoom + .1); }
    else if (event.key === '-' || event.key === '_') { event.preventDefault(); setZoom(zoom - .1); }
    else if (event.key === '0') { event.preventDefault(); fit(); }
  });
  showDrawing(0);
})();
</script>
</body>
</html>`;

const output = path.join(directory, 'AHU模块化电气原理图.html');
fs.writeFileSync(output, html, 'utf8');
console.log('已生成：' + output + '；' + drawings.length + ' 张图纸 / ' + wires.length + ' 条线号记录。');
