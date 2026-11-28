import { valveCircuits } from './jk35-valve.js';

const parts = {
  breaker: { name: '断路器', use: '为动力回路提供过电流保护。其保护范围和额定值按本柜图纸核对。' },
  contactor: { name: '接触器', use: '根据控制回路信号接通或断开相应负载的动力回路。' },
  drive: { name: '变频器', use: '调节输出频率，用于控制电机转速。所带电机和控制信号按本柜图纸核对。' },
  ddc: { name: 'DDC 控制器', use: '采集现场输入，执行空调控制逻辑，并向风阀、水阀等设备输出信号。' },
  plc: { name: 'PLC 控制器', use: '读取现场输入并执行程序，通过输出点连接相应的现场设备。' },
  controller: { name: '控制器', use: '采集输入并输出控制信号。控制器类型待现场核对。' },
  io: { name: 'I/O 模块', use: '提供输入或输出通道，连接控制器与现场信号。模块配置按本柜图纸核对。' },
  terminals: { name: '接线端子排', use: '提供柜内配线与外部电缆的接线界面。端子号和去向按本柜图纸核对。' },
  ex3: { name: 'TB-DEMO 端子排', use: '示例中，柜内线由 TB-DEMO 端子排接往冷热水阀执行器。' },
};

const powerParts = ['breaker', 'contactor', 'drive'];
const names = { power: '动力柜', control: '控制柜', combined: '动力与控制合柜' };
const xml = value => String(value).replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;',
})[char]);

function screws(xs, y, r = 2) {
  return xs.map(x => `<circle cx="${x}" cy="${y}" r="${r}" fill="#e0e4dd" stroke="#647771" stroke-width=".8"/>
    <path d="m${x - r / 2} ${y + r / 2} ${r}-${r}" stroke="#77867c" stroke-width=".7"/>`).join('');
}

function partPicture(id) {
  let symbol;
  if (id === 'breaker') {
    symbol = `<path d="m21 9 5-4h41v49l-5 5H21z" fill="#a4b2ad" stroke="#596b65"/>
      <rect x="19" y="9" width="44" height="49" rx="2" fill="#ecebe0" stroke="#6d7d74"/>
      <path d="M34 10v46m14-46v46M20 21h42M20 47h42" stroke="#b4b8a9"/>
      ${screws([27,41,55],15)}${screws([27,41,55],52)}
      <rect x="23" y="26" width="35" height="17" rx="2" fill="#6b7772"/>
      <path d="m26 38 2-10h26l1 10z" fill="#324744" stroke="#223532"/>
      <path d="M28 30h24" stroke="#97a7a0"/>`;
  } else if (id === 'contactor') {
    symbol = `<path d="m21 13 6-5h36v43l-5 6H21z" fill="#9caeaa" stroke="#596d65"/>
      <rect x="18" y="14" width="41" height="42" rx="2" fill="#dcded5" stroke="#64786f"/>
      <path d="M16 18h45v9H16zM16 43h45v10H16z" fill="#bcc9c2" stroke="#7c8c80"/>
      ${screws([24,38,52],22,2.3)}${screws([24,38,52],48,2.3)}
      <rect x="24" y="29" width="28" height="12" rx="1" fill="#526a66"/>
      <path d="M34 31h8v8h-8z" fill="#83aba9"/><path d="M20 56h40" stroke="#61716a" stroke-width="2"/>`;
  } else if (id === 'drive') {
    symbol = `<path d="m23 6 5-3h37v48l-6 7H23z" fill="#687b78" stroke="#425955"/>
      <rect x="18" y="7" width="41" height="51" rx="3" fill="#526864" stroke="#334d48"/>
      <rect x="23" y="12" width="31" height="19" rx="2" fill="#cad6c7" stroke="#354e47"/>
      <path d="M27 16h21v5H27z" fill="#859d88"/><circle cx="30" cy="26" r="2" fill="#546d61"/>
      <path d="M37 26h10" stroke="#798c7e" stroke-width="2"/>
      <path d="M24 37h28m-28 4h28m-28 4h28m-28 4h28m-28 4h28" stroke="#2f4542" stroke-width="1.5"/>
      <path d="m61 16 2-2m-2 7 2-2m-2 7 2-2m-2 7 2-2" stroke="#afbbb3"/>`;
  } else if (id === 'ex3' || id === 'terminals') {
    symbol = `<path d="M7 27h68v13H7z" fill="#b2c1ba" stroke="#7c9187"/>
      ${[0,1,2,3,4,5].map(i => `<g transform="translate(${13 + i*9} 0)">
        <path d="m0 19 3-3h7v29l-3 4H0z" fill="${i % 2 ? '#a5b9ac' : '#c5d1c3'}" stroke="#657b70"/>
        <rect x="0" y="19" width="7" height="30" fill="#d6dfd2" stroke="#8da295" stroke-width=".7"/>
        ${screws([3.5],24,1.8)}${screws([3.5],43,1.8)}
        <path d="M1 32h5" stroke="#739486" stroke-width="2"/></g>`).join('')}`;
  } else if (id === 'io') {
    symbol = `<path d="M12 30h57v11H12z" fill="#9dafaa" stroke="#748981"/>
      ${[0,1,2,3].map(i => `<g transform="translate(${15 + i*12} 0)">
        <path d="m0 16 3-4h10v35l-3 5H0z" fill="#97aaa3" stroke="#61776d"/>
        <rect x="0" y="16" width="10" height="36" fill="#cfdbce" stroke="#84998b" stroke-width=".8"/>
        <path d="M1 18h8v6H1z" fill="#778e80"/><circle cx="5" cy="30" r="1.3" fill="#6c8c78"/>
        <path d="M2 36h6m-6 3h6m-6 8h6" stroke="#99aea0"/></g>`).join('')}`;
  } else {
    const plc = id === 'plc';
    symbol = `<path d="m12 17 5-5h55v34l-6 6H12z" fill="#9caea5" stroke="#63786d"/>
      <rect x="9" y="17" width="58" height="36" rx="2" fill="${plc ? '#b8c8c6' : '#dedfd3'}" stroke="#688075"/>
      <path d="M11 18h54v7H11zM11 45h54v6H11z" fill="${plc ? '#47625e' : '#779180'}"/>
      ${[15,22,29,36,43,50,57,64].map(x=>`<path d="M${x} 19v5m0 22v4" stroke="#acb8a9" stroke-width=".9"/>`).join('')}
      ${plc ? '<path d="M37 25v19m16-19v19" stroke="#8d9f95"/><path d="M15 28h16v10H15z" fill="#6c8984"/><path d="M42 29h7m-7 4h7m-7 4h7m7-8h6m-6 4h6m-6 4h6" stroke="#779486"/>' :
        id === 'ddc' ? '<rect x="16" y="27" width="27" height="14" rx="1" fill="#8ea998" stroke="#657d68"/><path d="M20 32h15m-15 4h11" stroke="#698170"/><circle cx="51" cy="34" r="2.2" fill="#a5b4a3"/><circle cx="58" cy="34" r="2.2" fill="#849988"/>' :
        '<rect x="18" y="28" width="36" height="12" rx="1" fill="#bccbbd"/><path d="M22 32h21m-21 4h13" stroke="#899e8d"/>'}`;
  }
  return `<svg viewBox="0 0 80 64" aria-hidden="true" focusable="false" stroke-linejoin="round" stroke-linecap="round">${symbol}</svg>`;
}

function partButton(id, documented) {
  const original = documented && (id === 'plc' || id === 'ex3');
  const name = parts[id].name;
  return `<button type="button" class="cv-part" data-cabinet-part="${id}" aria-pressed="false"
    aria-label="${name}，${original ? '查看 教学示例 示例回路' : '查看元件示例用途'}">
    ${partPicture(id)}<span>${name}</span></button>`;
}

function insideView(unit, controls, documented) {
  const zone = (title, ids) => `<div class="cv-section">
    ${unit === 'combined' ? `<h4>${title}</h4>` : ''}
    <div class="cv-rail cv-rail-top">${partButton(ids[0], documented)}</div>
    <div class="cv-rail">${ids.slice(1).map(id=>partButton(id, documented)).join('')}</div></div>`;
  return `<div class="cv-enclosure ${unit === 'combined' ? 'cv-double' : ''}" data-cabinet-face="inside">
    ${unit !== 'control' ? zone('动力区', powerParts) : ''}
    ${unit !== 'power' ? zone('控制区', controls) : ''}
  </div>`;
}

function doorView(unit) {
  return `<button type="button" class="cv-door" data-cabinet-face="door" data-cabinet-open="${unit}" aria-label="查看${names[unit]}的柜内示意">
    <span class="cv-hinges" aria-hidden="true"></span><span class="cv-door-handle" aria-hidden="true"></span>
    <span class="cv-door-plate">${names[unit]}</span><span class="cv-vent" aria-hidden="true"></span>
    <span class="cv-door-hint">查看柜内 <span aria-hidden="true">↗</span></span></button>`;
}

function unitPanel(unit, controls, documented) {
  return `<section class="cv-unit" data-cabinet-unit="${unit}" aria-label="${names[unit]}布置示例">
    <header><h3>${names[unit]}</h3><div class="cv-switch" role="group" aria-label="${names[unit]}视图">
      <button type="button" data-cabinet-show="door" aria-pressed="false">柜门</button>
      <button type="button" data-cabinet-show="inside" aria-pressed="true">柜内</button>
    </div></header><div class="cv-face-slot">${insideView(unit, controls, documented)}</div></section>`;
}

function unplacedView(controls, documented) {
  const group = (title, ids) => `<div class="cv-unplaced-group"><h4>${title}</h4>
    <div class="cv-loose-parts">${ids.map(id=>partButton(id, documented)).join('')}</div></div>`;
  const examples = [...powerParts, ...controls].filter(id => !(documented && (id === 'plc' || id === 'ex3')));
  return `<section class="cv-unplaced" data-cabinet-unplaced>
    <h3>柜体归属待核对</h3>
    ${documented ? group('教学示例 回路参考', ['plc', 'ex3']) : ''}
    ${group('元件示例', examples)}</section>`;
}

function detailMarkup(id, documented) {
  if (!id) return '<p class="cv-instruction">点选元件，查看用途或已有电路图。</p>';
  const part = parts[id];
  if (documented && (id === 'plc' || id === 'ex3')) {
    const intro = id === 'plc' ? '示例中，PLC 的两路输出分别对应冷热水阀执行器的开大和关小。' : part.use;
    return `<h3>${part.name}<span class="cv-origin">教学示例</span></h3><p>${intro} 接线待现场核对。</p>
      <div class="cv-circuits">${valveCircuits.map(circuit =>
      `<a data-circuit="${xml(circuit.id)}" href="./jk35-circuit.html?circuit=${encodeURIComponent(circuit.id)}" target="_blank" rel="noopener" aria-label="查看${xml(circuit.label)}回路电路图（新窗口）">
        <strong>${xml(circuit.label)}回路 <span aria-hidden="true">↗</span></strong>
        <span>${xml(circuit.plc)} → ${xml(circuit.wire)} → ${xml(circuit.strip)}:${xml(circuit.terminal)} → 执行器端子 ${xml(circuit.actuatorTerminal)}</span></a>`).join('')}</div>`;
  }
  return `<h3>${part.name}<span class="cv-origin">用途示例</span></h3><p>${part.use}</p>`;
}

/** Mount an illustrative cabinet view. No cabinet layout or equipment state is written here. */
export function renderCabinetView(container, options = {}) {
  const controller = ['plc', 'ddc'].includes(options.controller) ? options.controller : 'unknown';
  const layout = ['separate', 'combined'].includes(options.layout) ? options.layout : 'unknown';
  const documented = options.jk35 === true && controller !== 'ddc';
  const controlId = documented ? 'plc' : controller === 'unknown' ? 'controller' : controller;
  const controls = [controlId, 'io', documented ? 'ex3' : 'terminals'];
  const root = document.createElement('div');
  root.className = 'cabinet-view';
  root.dataset.cabinetController = controller;
  root.dataset.cabinetLayout = layout;
  const notice = layout === 'unknown' ? '核对柜体布局后，可查看分柜或合柜示意。' :
    '柜门和柜内布置为示例，器件配置及安装位置以现场为准。';
  root.innerHTML = `<p class="cv-note">${notice}</p>
    ${layout === 'unknown' ? unplacedView(controls, documented) : `<div class="cv-cabinets">
      ${(layout === 'combined' ? ['combined'] : ['power','control']).map(unit => unitPanel(unit, controls, documented)).join('')}</div>`}
    <section class="cv-detail" data-cabinet-detail aria-live="polite" aria-label="元件详情">${detailMarkup(null, documented)}</section>`;
  container.replaceChildren(root);
  const detail = root.querySelector('[data-cabinet-detail]');
  let selection = '';
  function select(id) {
    selection = id;
    root.querySelectorAll('[data-cabinet-part]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.cabinetPart === id)));
    detail.innerHTML = detailMarkup(id, documented);
  }
  root.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || !root.contains(button)) return;
    if (button.dataset.cabinetPart) {
      select(button.dataset.cabinetPart);
      return;
    }
    const face = button.dataset.cabinetOpen ? 'inside' : button.dataset.cabinetShow;
    if (!face) return;
    const panel = button.closest('[data-cabinet-unit]');
    if (panel.querySelector('[data-cabinet-face]').dataset.cabinetFace === face) return;
    const unit = panel.dataset.cabinetUnit;
    if (face === 'door' && [...panel.querySelectorAll('[data-cabinet-part]')].some(part => part.dataset.cabinetPart === selection)) select('');
    panel.querySelector('.cv-face-slot').innerHTML = face === 'inside' ? insideView(unit, controls, documented) : doorView(unit);
    panel.querySelectorAll('[data-cabinet-show]').forEach(option => option.setAttribute('aria-pressed', String(option.dataset.cabinetShow === face)));
    if (button.dataset.cabinetOpen) panel.querySelector('[data-cabinet-show="inside"]').focus();
  });
}
