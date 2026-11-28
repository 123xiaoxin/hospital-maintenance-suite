import { valveCircuits, valveCommon } from './jk35-valve.js';

const diagram = document.querySelector('#circuitDiagram');
const picker = document.querySelector('#circuitPicker');
const summary = document.querySelector('#circuitSummary');
const compact = window.matchMedia('(max-width: 650px)');
if (new URLSearchParams(location.search).get('client') === 'app') {
  const back = document.querySelector('.back-link');
  back.href = './index.html';
  back.textContent = '← 返回设备盘点';
  document.querySelector('.brand').href = './index.html';
}
const xml = value => String(value).replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;',
})[c]);

function selectedCircuit() {
  const id = new URL(location.href).searchParams.get('circuit');
  return valveCircuits.find(circuit => circuit.id === id) || valveCircuits[0];
}

function moduleBox(x, width, bottom, title, narrow) {
  const height = bottom - 21;
  return `<g><rect class="module-box" x="${x}" y="21" width="${width}" height="${height}" rx="5"/>
    <path class="module-top" d="M${x + 5} 22h${width - 10}q4 0 4 4v25h-${width - 2}V26q0-4 4-4z"/>
    <text class="module-title" x="${x + width / 2}" y="41" text-anchor="middle" font-size="${narrow ? 14 : 17}">${xml(title)}</text></g>`;
}

function renderDiagram(selected) {
  const narrow = compact.matches;
  const width = narrow ? 405 : 940;
  const plcX = narrow ? 70 : 180;
  const stripX = narrow ? 178 : 437;
  const stripWidth = narrow ? 53 : 90;
  const fieldX = narrow ? 295 : 734;
  const radius = narrow ? 8 : 10;
  const font = narrow ? 14 : 19;
  const rows = [...valveCircuits, valveCommon];
  const paths = rows.map((circuit, index) => {
    const common = !circuit.id;
    const y = 82 + index * 57;
    const start = common ? (narrow ? 99 : 272) : plcX;
    const wireLabelX = common ? start + 10 : (start + stripX) / 2;
    const rowName = common ? '共用线' : circuit.label;
    return `<g class="c-row" data-circuit-id="${xml(circuit.id || 'common')}" data-highlighted="${circuit.id === selected.id}">
      <title>${xml([rowName, circuit.plc, circuit.wire, circuit.strip, circuit.terminal, '执行器端子 ' + circuit.actuatorTerminal].filter(Boolean).join('，'))}</title>
      ${common ? '' : `<text class="c-number" data-field="plc" x="${plcX - radius - 7}" y="${y + 5}" text-anchor="end" font-size="${font}">${xml(circuit.plc)}</text>`}
      <path class="c-wire" d="M${start} ${y}H${stripX}m${stripWidth} 0H${fieldX}"/>
      ${common ? `<path class="c-wire" d="M${start - 6} ${y}h6" stroke-dasharray="2 2"/>` : `<circle class="c-node" cx="${start}" cy="${y}" r="${radius - 2}"/>
        <path class="symbol-screw" d="m${start - 3} ${y + 3} 6-6"/>`}
      <text class="c-number wire-number" data-field="wire" x="${wireLabelX}" y="${y - 9}" text-anchor="middle" font-size="${font}">${xml(circuit.wire)}</text>
      <rect class="c-node" x="${stripX}" y="${y - 13}" rx="3" width="${stripWidth}" height="26"/>
      <text class="c-number" x="${stripX + stripWidth / 2}" y="${y + 5}" text-anchor="middle" font-size="${narrow ? 13 : 16}"><tspan data-field="strip">${xml(circuit.strip)}</tspan>·<tspan data-field="terminal">${xml(circuit.terminal)}</tspan></text>
      <circle class="c-node" cx="${fieldX}" cy="${y}" r="${radius + 3}"/>
      <text class="c-number" data-field="actuatorTerminal" x="${fieldX}" y="${y + 5}" text-anchor="middle" font-size="${font}">${xml(circuit.actuatorTerminal)}</text>
      <text data-field="label" x="${fieldX + radius + (narrow ? 9 : 18)}" y="${y + 5}" font-size="${narrow ? 14 : 17}">${xml(rowName)}</text>
    </g>`;
  }).join('');
  diagram.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} 234" role="img" aria-label="冷热水阀执行器接线。当前突出显示${xml(selected.label)}回路。">
    ${moduleBox(narrow ? 5 : 28, narrow ? 80 : 172, 162, 'PLC 输出', narrow)}
    ${moduleBox(stripX - (narrow ? 9 : 25), stripWidth + (narrow ? 18 : 50), 219, '端子排', narrow)}
    ${moduleBox(fieldX - (narrow ? 17 : 27), width - fieldX + (narrow ? 12 : -1), 219, '执行器', narrow)}
    ${paths}</svg>`;
}

function update() {
  const selected = selectedCircuit();
  for (const button of picker.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.circuit === selected.id));
  }
  renderDiagram(selected);
  summary.textContent = `${selected.label}回路　${selected.plc} → 线号 ${selected.wire} → ${selected.strip} 端子 ${selected.terminal} → 执行器端子 ${selected.actuatorTerminal}`;
}

for (const circuit of valveCircuits) {
  const button = document.createElement('button');
  button.type = 'button';
  button.dataset.circuit = circuit.id;
  button.textContent = circuit.label + '回路';
  button.setAttribute('aria-label', '查看' + circuit.label + '回路');
  button.addEventListener('click', () => {
    if (selectedCircuit().id === circuit.id) return;
    const url = new URL(location.href);
    url.searchParams.set('circuit', circuit.id);
    history.pushState(null, '', url);
    update();
  });
  picker.append(button);
}
window.addEventListener('popstate', update);
update();
const redrawForWidth = () => renderDiagram(selectedCircuit());
if (typeof compact.addEventListener === 'function') compact.addEventListener('change', redrawForWidth);
else if (typeof compact.addListener === 'function') compact.addListener(redrawForWidth);
