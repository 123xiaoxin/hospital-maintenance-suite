const drawingStatuses = {
  uninspected: { label: '未核查', ink: '#657c83', line: '#aac0c4', wash: '#ffffff' },
  normal: { label: '正常', ink: '#167958', line: '#55a68c', wash: '#e9f6ee' },
  fault: { label: '故障', ink: '#ae3437', line: '#d85450', wash: '#fff0eb' },
};

const standardIds = new Set([
  'intake', 'filter', 'fan', 'outlet', 'water-coil', 'dx-coil',
  'outdoor-damper', 'return-damper',
  'supply-pressure', 'supply-temperature', 'return-pressure', 'return-temperature', 'water-control-valve',
  'water-valve-body', 'water-valve-actuator',
  'liquid-line', 'gas-line',
]);
let drawingSequence = 0;

function escapeXml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;',
  })[char]);
}

function truncateName(name, length) {
  const characters = Array.from(name);
  return characters.length <= length ? name : characters.slice(0, length - 1).join('') + '…';
}

function statusOf(point) {
  return Object.hasOwn(drawingStatuses, point?.status) ? point.status : 'uninspected';
}

function statusMark(x, y, status) {
  const { ink } = drawingStatuses[status];
  const symbol = {
    uninspected: '<path d="M-2.5 0h5"/>',
    fault: '<path d="M0 -3v3.5 M0 2.5v.3"/>',
    normal: '<path d="m-3 -.2 2 2.1 4-4.5"/>',
  }[status];
  return `<g transform="translate(${x} ${y})"><circle r="5.5" fill="${ink}"/>
    <g stroke="white" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" fill="none">${symbol}</g></g>`;
}

function instrumentIcon(x, y, kind, color) {
  const shapes = {
    pressure: '<path d="M-6 3a6.5 6.5 0 1 1 12 0"/><path d="m0 1 3.1-3.1"/><circle cy="1" r=".9"/>',
    temperature: '<path d="M-2 1v-6a2 2 0 0 1 4 0v6a3.7 3.7 0 1 1-4 0Z"/><path d="M0-2v6m4-8h2m-2 3h1"/>',
    other: '<circle r="5.7"/><path d="M-3 1h1.7L0-2.5 1.6 2 3 0h1"/>',
    component: '<rect x="-5.8" y="-4.9" width="11.6" height="9.8" rx="1.3"/><path d="M-3-1h6m-6 3h4"/>',
  };
  const shape = Object.hasOwn(shapes, kind) ? shapes[kind] : shapes.other;
  return `<g transform="translate(${x} ${y})" fill="none" stroke="${color}" stroke-width="1.4" stroke-linejoin="round" stroke-linecap="round">${shape}</g>`;
}

function labelPlate(x, y, name, point, selected, maxWidth = 148, instrumentKind = '') {
  const status = statusOf(point);
  const colors = drawingStatuses[status];
  const textOffset = instrumentKind ? 43 : 25;
  const padding = textOffset + 7;
  const maxChars = Math.max(3, Math.floor((maxWidth - padding) / 14));
  const label = truncateName(name, maxChars);
  const width = Math.min(maxWidth, Math.max(74, Array.from(label).length * 14 + padding));
  const left = x - width / 2;
  const line = selected ? '#007c80' : colors.line;
  return `<g class="ud-label"><rect x="${left}" y="${y - 13}" width="${width}" height="26" rx="5"
      fill="${selected && status !== 'fault' ? '#e2f4f1' : colors.wash}" stroke="${line}" stroke-width="${selected ? 2 : 1.1}"/>
    ${statusMark(left + 13, y, status)}
    ${instrumentKind ? instrumentIcon(left + 31, y, instrumentKind, status === 'fault' ? colors.ink : '#397783') : ''}
    <text x="${left + textOffset}" y="${y + 4.8}" font-size="13.5" font-weight="600" fill="${status === 'uninspected' ? '#334c56' : colors.ink}">${escapeXml(label)}</text></g>`;
}

function wrapPoint(point, selectedId, contents) {
  if (!point) return `<g>${contents}</g>`;
  const state = drawingStatuses[statusOf(point)].label;
  const name = escapeXml(`${point.name}，${state}`);
  return `<g class="ud-pick" data-point="${escapeXml(point.id)}" role="button" tabindex="0"
    aria-label="${name}" aria-pressed="${point.id === selectedId}"><title>${name}</title>${contents}</g>`;
}

function reachColor(point, selectedId) {
  if (statusOf(point) === 'fault') return '#d85450';
  return point && point.id === selectedId ? '#078784' : '';
}

function gradientDefinitions(id) {
  return `<defs>
    <linearGradient id="${id}-roof" x2=".25" y2="1" gradientUnits="objectBoundingBox">
      <stop stop-color="#e1eeed"/><stop offset=".58" stop-color="#cbdedc"/><stop offset="1" stop-color="#a8c4c2"/>
    </linearGradient>
    <linearGradient id="${id}-chamber" x2="0" y2="1">
      <stop stop-color="#c2d4d5"/><stop offset=".19" stop-color="#e0ebeb"/><stop offset=".8" stop-color="#edf3f1"/><stop offset="1" stop-color="#c7d6d6"/>
    </linearGradient>
    <linearGradient id="${id}-metal" x2="0" y2="1">
      <stop stop-color="#57747a"/><stop offset=".12" stop-color="#9eb6b9"/><stop offset=".32" stop-color="#e6efeb"/>
      <stop offset=".53" stop-color="#b8cdce"/><stop offset=".76" stop-color="#93aeb0"/><stop offset="1" stop-color="#546e75"/>
    </linearGradient>
    <linearGradient id="${id}-lightmetal" x2=".18" y2="1">
      <stop stop-color="#c9dddd"/><stop offset=".42" stop-color="#f1f6ef"/><stop offset="1" stop-color="#8da8ac"/>
    </linearGradient>
    <linearGradient id="${id}-blade" x2=".85" y2="1">
      <stop stop-color="#bdd9d9"/><stop offset=".46" stop-color="#74999d"/><stop offset="1" stop-color="#385c64"/>
    </linearGradient>
    <radialGradient id="${id}-hub"><stop stop-color="#e6f1e9"/><stop offset=".65" stop-color="#b1cbcc"/>
      <stop offset="1" stop-color="#60848b"/></radialGradient>
    <radialGradient id="${id}-well"><stop stop-color="#54828a"/><stop offset="1" stop-color="#293f4b"/></radialGradient>
    <pattern id="${id}-fins" width="7" height="9" patternUnits="userSpaceOnUse">
      <rect width="7" height="9" fill="#90aeb1"/><path d="M0 .4h7 M0 4.8h7" stroke="#c9dcda" stroke-width=".85"/>
      <path d="m1.5 1 3 3-3 5" stroke="#718d93" stroke-width=".6" fill="none"/>
    </pattern>
  </defs>`;
}

function airHousing(id, connected) {
  const topSeams = [199, 285, 390, 494, 600, 694].map(x =>
    `<path d="m${x} 79 34-23" stroke="#8da9ab"/><path d="m${x + 2} 79 34-23" stroke="#eff5ee"/>`).join('');
  const rivets = [121, 212, 316, 422, 532, 638, 696].map(x =>
    `<circle cx="${x}" cy="86" r="1.4"/><circle cx="${x}" cy="211" r="1.5"/>`).join('');
  const feet = [147, 677].map(x =>
    `<path d="M${x} 216h38l-3 10h-38z" fill="#829b9f" stroke="#536e75"/><path d="M${x - 4} 226h43" stroke="#465f69" stroke-width="3"/>`).join('');
  return `<g stroke-linejoin="round" pointer-events="none">
    <path d="m85 231 62 4 613-4 47-21-651-6z" fill="#92abb1" opacity=".17"/>
    ${feet}
    <path d="m105 81 37-26h603l-36 26z" fill="url(#${id}-roof)" stroke="#718f93" stroke-width="1.5"/>
    <path d="m111 79 32-22h595" stroke="#f7faf5" stroke-width="1.5" fill="none"/>
    ${topSeams}
    <path d="m709 81 36-26v136l-36 26z" fill="#8ba8ab" stroke="#647f84" stroke-width="1.5"/>
    <path d="m716 86 24-17v116l-24 18z" fill="#a1babc" stroke="#66848b"/>
    <rect x="105" y="81" width="604" height="136" rx="2.5" fill="#91abae" stroke="#58757d" stroke-width="1.6"/>
    <rect x="113" y="91" width="588" height="114" rx="1.5" fill="url(#${id}-chamber)" stroke="#708b90"/>
    <path d="m114 92 19 10h551l15-10" fill="#a4bcbc" opacity=".5"/>
    <path d="m114 204 19-10h551l15 10" fill="#a7bebe" opacity=".6"/>
    <path d="M108 84h598 M109 208h595" stroke="#dce9e6" stroke-width="2.2"/>
    <g fill="#536e76">${rivets}</g>
    <path d="M104 111h-18l-19 13v52l19 7h18" fill="#abc1c3" stroke="#66848b" stroke-width="1.5"/>
    <path d="m68 124 20 5h16v47H85l-17-4z" fill="#dae7e5" stroke="#7c989d"/>
    <path d="m744 110 40 0 20-13v52l-20 14h-40" fill="#a3b9bd" stroke="#607e85" stroke-width="1.5"/>
    <path d="m745 110 20-13h39l-20 13z" fill="#d3e2df" stroke="#718f94"/>
    <path d="M783 111v52 M789 109v48 M795 105v48" stroke="#829e9f"/>
    <g stroke="#39918f" stroke-width="3.3" stroke-linecap="round" stroke-linejoin="round" fill="none">
      ${connected ? '' : '<path d="M29 150h51m-8-7 8 7-8 7"/>'}
      <path d="M800 134h66m-8-7 8 7-8 7"/>
    </g>
  </g>`;
}

function damper(point, selectedId, x, y, vertical, name) {
  const accent = reachColor(point, selectedId);
  const color = accent || '#59777c';
  const labelX = vertical ? -12 : x;
  const labelY = vertical ? y : y + 48;
  const link = vertical ? `M24 ${y}H${x - 16}` : `M${x} ${y + 15}v20`;
  return wrapPoint(point, selectedId, `
    <rect x="${vertical ? -64 : x - 40}" y="${y - 23}" width="${vertical ? 143 : 82}" height="${vertical ? 46 : 84}" fill="transparent"/>
    <path d="${link}" fill="none" stroke="${color}" stroke-dasharray="3 2"/>
    <g transform="translate(${x} ${y}) rotate(${vertical ? 90 : 0})" stroke-linejoin="round">
      <rect x="-15" y="-13" width="30" height="26" rx="2" fill="#f8fbf5" stroke="${color}" stroke-width="${accent ? 2.8 : 1.5}"/>
      <path d="M-10-12v24m20-24v24" stroke="#a7babb" stroke-width="1"/>
      <path d="m-10 8 20-16" stroke="${color}" stroke-width="3.3" stroke-linecap="round"/>
      <circle r="3.4" fill="#d3e3de" stroke="${color}" stroke-width="1.5"/>
      <path d="M0-13v-5h8" fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round"/>
    </g>
    ${labelPlate(labelX, labelY, point?.name || name, point, Boolean(point && selectedId === point.id), 101)}`);
}

function inletBranches(byId, selectedId, connection) {
  if (connection === 'unknown') return '';
  const mixed = connection === 'mixed';
  const outdoor = mixed || connection === 'outdoor';
  const returning = mixed || connection === 'return';
  const paths = [];
  if (outdoor) paths.push('M-83 150H80');
  if (returning) paths.push(mixed ? 'M60 43v107' : 'M60 43v94q0 13 13 13h7');
  return `<g pointer-events="none" fill="none" stroke-linejoin="round">
    ${paths.map(d => `<path d="${d}" stroke="#7b969a" stroke-width="17"/>`).join('')}
    ${paths.map(d => `<path d="${d}" stroke="#dbe7e4" stroke-width="13"/>`).join('')}
    ${outdoor ? '<path d="M-84 140v20m3-20v20" stroke="#6b888d" stroke-width="1.5"/><path d="M-70 150h24m-5-4.5 5 4.5-5 4.5" stroke="#367e91" stroke-width="2.7" stroke-linecap="round"/>' : ''}
    ${returning ? '<path d="M50 43h20m-20 3h20" stroke="#6b888d" stroke-width="1.5"/><path d="M60 53v19m-4.5-5 4.5 5 4.5-5" stroke="#8a694c" stroke-width="2.7" stroke-linecap="round"/>' : ''}
    <path d="M69 150h25m-5-4.5 5 4.5-5 4.5" stroke="#318e89" stroke-width="2.8" stroke-linecap="round"/>
  </g>
  <g font-size="15" font-weight="600">
    ${outdoor ? '<text x="-84" y="129" fill="#367e91">新风口</text>' : ''}
    ${returning ? '<text x="60" y="31" text-anchor="middle" fill="#8a694c">回风口</text>' : ''}</g>
  ${outdoor ? damper(byId.get('outdoor-damper'), selectedId, -14, 150, false, '新风阀') : ''}
  ${returning ? damper(byId.get('return-damper'), selectedId, 60, 93, true, '回风阀') : ''}`;
}

function louver(id, x, exhaust) {
  const ribs = Array.from({ length: 8 }, (_, n) => {
    const y = 105 + n * 11.6;
    return `<path d="M${x + 7} ${y}h65l-6 5.7h-62z" fill="url(#${id}-lightmetal)" stroke="#64818a" stroke-width=".95"/>`;
  }).join('');
  return `<g stroke-linejoin="round"><rect x="${x}" y="97" width="77" height="103" rx="2" fill="#b6cdcb" stroke="#6b878d" stroke-width="1.7"/>
    <rect x="${x + 4}" y="101" width="69" height="95" fill="${exhaust ? '#6c8e92' : '#526e75'}" stroke="#628086"/>
    ${ribs}<path d="M${x + 2} 98v100" stroke="#e1eeea" stroke-width="2"/></g>`;
}

function filterBank(id) {
  const folds = [0, 1, 2].map(n => {
    const x = 291 + n * 26;
    return `<path d="m${x} 102 13 5v84l-13 6z" fill="url(#${id}-fins)" stroke="#5e7e85"/>
      <path d="m${x + 13} 107 13-5v95l-13-6z" fill="#76979b" stroke="#506f77"/>
      <path d="m${x + 15} 107 10-4m-10 13 10-4m-10 13 10-4m-10 13 10-4m-10 13 10-4m-10 13 10-4m-10 13 10-4m-10 13 10-4m-10 13 10-4" stroke="#a2b9b8" stroke-width="1"/>`;
  }).join('');
  return `<path d="m277 103 12-9h90v98l-12 8h-90z" fill="#a5bebf" stroke="#6d898e" stroke-width="1.4"/>
    <rect x="283" y="98" width="88" height="103" rx="1.5" fill="#b9cece" stroke="#577780" stroke-width="1.4"/>
    ${folds}<path d="M285 99h84v4h-84z M285 194h84v5h-84z" fill="#c7d8d5" stroke="#789497" stroke-width=".8"/>`;
}

function fanAssembly(id) {
  const blades = Array.from({ length: 7 }, (_, n) => `<g transform="rotate(${n * 360 / 7})">
    <path d="M-5-8C-14-19-15-29-9-38C-1-41 7-40 13-36C4-30 3-20 6-10Z"
      fill="url(#${id}-blade)" stroke="#547b81" stroke-width=".8"/>
    <path d="M-3-11Q-9-25-7-34" fill="none" stroke="#b2cfcc" stroke-width=".8"/>
  </g>`).join('');
  return `<g transform="translate(500 149)">
    <path d="m-51 51 7-12h86l9 12z" fill="#96afb1" stroke="#617d86"/>
    <path d="M-43-48h84l7 6v84l-7 6h-84l-6-6v-84z" fill="url(#${id}-lightmetal)" stroke="#66858c" stroke-width="1.4"/>
    <circle r="44.5" fill="#92aeb0" stroke="#65838a" stroke-width="2"/><circle r="41.4" fill="url(#${id}-well)" stroke="#dbe8e4" stroke-width="1.3"/>
    ${blades}<circle r="10.5" fill="url(#${id}-hub)" stroke="#4e727a" stroke-width="1.5"/>
    <circle r="3.5" fill="#486973"/><path d="m-1.5 .8 3-1.6" stroke="#d5e6e0"/>
    <g fill="#4e6c75"><circle cx="-43" cy="-41" r="1.6"/><circle cx="41" cy="-41" r="1.6"/>
      <circle cx="-43" cy="42" r="1.6"/><circle cx="41" cy="42" r="1.6"/></g>
  </g>`;
}

function airPart(point, selectedId, name, center, left, width, graphic) {
  const accent = reachColor(point, selectedId);
  const selected = Boolean(point && point.id === selectedId);
  return `
    <rect x="${left}" y="94" width="${width}" height="110" rx="4" fill="transparent"/>
    ${graphic}
    ${accent ? `<rect x="${left}" y="94" width="${width}" height="110" rx="4" fill="none" stroke="${accent}" stroke-width="2.8"/>` : ''}
    <path d="M${center} 214v21" fill="none" stroke="${accent || '#98aaad'}" stroke-dasharray="2.5 2.5"/>
    ${labelPlate(center, 248, point?.name || name, point, selected, 120)}
  `;
}

function airPoint(point, selectedId, name, center, left, width, graphic) {
  return wrapPoint(point, selectedId, airPart(point, selectedId, name, center, left, width, graphic));
}

function finnedCoil(id, dx) {
  const finLines = Array.from({ length: 23 }, (_, i) => {
    const x = 15 + i * 3.6;
    return `<path d="M${x} 7v68" stroke="#839ea0" stroke-width=".8"/>`;
  }).join('');
  const copper = dx ? '#a56c4c' : '#598e98';
  const circuits = dx
    ? [23, 44, 65].map(y => `M13 ${y}h75q3.5 0 3.5-3.5T88 ${y - 7}H22q-3.5 0-3.5-3.5T22 ${y - 14}H99`).join(' ')
    : [14, 25, 36, 47, 58, 69].map(y => `M11 ${y}h88`).join(' ');
  const feed = dx
    ? `<path d="M-1 63 5 60l5 1-1 6-7 1z" fill="#bc8a60" stroke="#815b45"/>
       <path d="M7 62C8 52 3 25 13 23M8 63C7 55 6 45 13 44M8 65q2 2 5 0"
        fill="none" stroke="${copper}" stroke-width="1.6"/>`
    : `<path d="M11 11v58" stroke="#496f7a" stroke-width="6.5" stroke-linecap="round"/>
       <path d="M10.3 11v56" stroke="#9cc3c6" stroke-width="2.3"/><path d="M-1 65h12" stroke="#3a8197" stroke-width="6"/>`;
  return `<g stroke-linejoin="round">
    <path d="m11 4 9-4h84v73l-7 6H11z" fill="#a4bcbd" stroke="#617e84" stroke-width="1.3"/>
    <path d="M12 7h86v67H12z" fill="url(#${id}-lightmetal)" stroke="#66878a"/>
    <path d="${circuits}"
      fill="none" stroke="${copper}" stroke-width="3"/>
    ${finLines}
    <path d="M13 7h85 M13 75h85" stroke="#617e85" stroke-width="3"/>
    ${feed}<path d="M99 13v56" stroke="#5f7a80" stroke-width="${dx ? 7 : 6}" stroke-linecap="round"/>
    <path d="M98 13v54" stroke="#bfd0cc" stroke-width="2"/>
    <path d="M99 13h8" stroke="${dx ? '#658894' : '#b58d68'}" stroke-width="6"/>
  </g>`;
}

function pipe(id, incoming, dx, point, selectedId) {
  const route = incoming ? 'M58 377H343q9 0 9 9v7q0 8 8 8h23' : 'M502 344h20q8 0 8 8v17q0 8 8 8h304';
  const waterColors = incoming ? ['#367c9c', '#7dbaca', '#d3e9e9'] : ['#9d6947', '#d4a176', '#f6e1c7'];
  const dxColors = incoming ? ['#906143', '#d49c71', '#f5d5b5'] : ['#4b758b', '#8ab7c6', '#d6e9e9'];
  const [dark, band, light] = dx ? dxColors : waterColors;
  const thickness = dx && incoming ? 7 : 10;
  const arrowX = incoming ? 108 : 764;
  const collarX = incoming ? 319 : 553;
  const accent = reachColor(point, selectedId);
  const label = point?.name || (incoming ? '液管' : '气管');
  return wrapPoint(point, selectedId, `<g stroke-linecap="round" stroke-linejoin="round">
    <path d="${route}" fill="none" stroke="transparent" stroke-width="28"/>
    <path d="${route}" fill="none" stroke="${accent || dark}" stroke-width="${thickness + (accent ? 3 : 0)}"/>
    <path d="${route}" fill="none" stroke="${band}" stroke-width="${thickness - 2.8}"/>
    <path d="${route}" fill="none" stroke="${light}" stroke-width="1.5" transform="translate(0 -1.3)"/>
    <path d="M${collarX} 371v12m4-12v12" stroke="${dark}" stroke-width="2.5"/>
    <path d="m${arrowX} 371 9 6-9 6m9-12 9 6-9 6" fill="none" stroke="${dark}" stroke-width="2.8"/>
    ${dx && incoming ? `<g stroke="#8c684f" stroke-width="1.7" fill="url(#${id}-lightmetal)">
       <path d="M275 371l14 12v-12l-14 12z"/><path d="M282 375v-11h8" fill="none"/>
       <circle cx="293" cy="363" r="3" fill="#f2e6d5"/></g>
       <text x="284" y="348" text-anchor="middle" font-size="13" fill="#7a6655">节流示意</text>` : ''}
    ${dx ? labelPlate(incoming ? 195 : 684, 410, label, point, Boolean(point && point.id === selectedId)) : ''}
  </g>`);
}

function gauge(point, selectedId, x, temperature) {
  if (!point) return '';
  const selected = point.id === selectedId;
  const accent = reachColor(point, selectedId);
  const border = accent || '#6d858c';
  const ink = statusOf(point) === 'fault' ? '#b6413e' : '#406471';
  const face = temperature
    ? `<path d="M-2.5 1v-11a2.5 2.5 0 0 1 5 0V1a5.2 5.2 0 1 1-5 0Z" fill="none" stroke="${ink}" stroke-width="1.65"/>
       <path d="M0-4v10" stroke="${ink}" stroke-width="2"/><circle cy="6" r="2.7" fill="${ink}"/>
       <path d="M6-10h4m-4 4h2.5m-2.5 4h4" stroke="${ink}" stroke-width="1.2"/>`
    : `<path d="M-10 3a10.5 10.5 0 1 1 20 0" fill="none" stroke="${ink}" stroke-width="1.5"/>
       <path d="m-9-4 2 .8m2-5 1.1 1.8M0-9.5v2m7-1.3L6-7" stroke="${ink}" stroke-width="1"/>
       <path d="m-1 2 7-7" fill="none" stroke="${ink}" stroke-width="1.9" stroke-linecap="round"/>
       <circle cy="2" r="2.4" fill="${ink}"/><path d="M-3.5 9h7" stroke="${ink}" stroke-width="1.3"/>`;
  const shortName = String(point.name).replace(/^(?:冷冻水)?(?:供水|回水)(?:口|侧|管)?[ ·、／/-]*/, '') || point.name;
  return wrapPoint(point, selectedId, `<rect x="${x - 36}" y="306" width="72" height="116" rx="6" fill="transparent"/>
    <path d="M${x} 353v23" stroke="#63818a" stroke-width="5"/><path d="M${x - .8} 353v20" stroke="#bbd0d1" stroke-width="1.3"/>
    <path d="M${x - 4} 358h8m-8 3h8" stroke="#738b90" stroke-width="1.7"/>
    <g class="ud-gauge-symbol" transform="translate(${x} 336) scale(1.29)"><circle r="19.5" fill="#d6e2e0" stroke="${border}" stroke-width="${accent ? 2.7 : 1.4}"/>
    <circle r="16.7" fill="#fbfdf8" stroke="#b4c7c6" stroke-width=".85"/>${face}</g>
    ${labelPlate(x, 407, shortName, point, selected, 117)}`);
}

function waterValve(body, actuator, selectedId) {
  if (!body && !actuator) return '';
  const x = (body || actuator).zone === 'water-supply' ? 220 : 656;
  const finishes = {
    uninspected: { outline: '#526970', metal: '#e0c397', motor: '#577880' },
    normal: { outline: '#236c53', metal: '#add6c1', motor: '#2a775b' },
    fault: { outline: '#b3403a', metal: '#f3baab', motor: '#b74a44' },
  };
  const valve = finishes[statusOf(body)];
  const drive = finishes[statusOf(actuator)];
  // Keep the drive above the valve stem. Their two hit regions meet at the shaft.
  const bodyDrawing = body ? wrapPoint(body, selectedId, `
    <rect x="${x - 32}" y="360" width="64" height="36" fill="transparent"/>
    <rect x="${x - 12}" y="395" width="24" height="30" fill="transparent"/>
    <path d="M${x} 391v33" stroke="${valve.outline}" stroke-dasharray="3 2" fill="none"/>
    <g class="ud-valve-body-symbol" transform="translate(${x} 377) scale(1.24)" stroke="${valve.outline}" stroke-linejoin="round">
      <rect class="ud-symbol-frame" x="-25" y="-14" width="50" height="27" rx="4" fill="none" stroke="${body.id === selectedId ? '#007c80' : 'none'}" stroke-width="2"/>
      <path d="M0-14v11" stroke-width="3.2"/><path d="M-6-9h12l-2 5h-8z" fill="${valve.metal}" stroke-width="1.4"/>
      <path d="M-20-7v14m40-14v14" stroke-width="3" stroke-linecap="round"/>
      <path d="M-17-8 0-1 17-8v16L0 1-17 8z" fill="${valve.metal}" stroke-width="1.9"/>
    </g>
    ${labelPlate(x, 438, body.name || '调节阀阀体', body, body.id === selectedId, 144)}`) : '';
  const driveDrawing = actuator ? wrapPoint(actuator, selectedId, `
    <rect x="${x - 31}" y="308" width="62" height="52" fill="transparent"/>
    <path d="M${x} 312v17" stroke="${drive.outline}" stroke-dasharray="3 2"/>
    <g class="ud-valve-actuator-symbol" transform="translate(${x} 336) scale(1.3)" stroke="${drive.outline}" stroke-linejoin="round">
      <rect class="ud-symbol-frame" x="-23" y="-18" width="46" height="35" rx="5" fill="none" stroke="${actuator.id === selectedId ? '#007c80' : 'none'}" stroke-width="2"/>
      <path d="M0 12v6" stroke-width="3.2"/>
      <rect x="-16" y="-14" width="32" height="26" rx="3" fill="${drive.motor}" stroke-width="1.8"/>
      <path d="M-12-10h24" stroke="#d9e5df" stroke-width="1"/>
      <text x="0" y="7" font-family="Arial,sans-serif" font-size="13" font-weight="700" text-anchor="middle" stroke="none" fill="white">M</text>
    </g>
    ${labelPlate(x, 299, actuator.name || '电动执行器', actuator, actuator.id === selectedId, 144)}`) : '';
  return driveDrawing + bodyDrawing;
}

function extraZone(points, selectedId, zone, x, y) {
  const extras = points.filter(point => !standardIds.has(point.id) && point.zone === zone);
  if (!extras.length) return '';
  // These leaders land outside the fixed callouts, even when their names wrap the full badge.
  const anchors = {
    'air-in':   { path: `M${x} ${y + 13}H136L91 65v46`, x: 91, y: 111 },
    'air-out':  { path: `M${x} ${y + 13}H749l27 23v36`, x: 776, y: 97 },
    body:       { path: `M${x} ${y + 13}V55`, x, y: 55 },
  };
  const incoming = zone === 'water-supply' || zone === 'liquid-line';
  const anchor = anchors[zone] || (incoming
    ? { path: `M${x} ${y - 13}H126l-34-22V378`, x: 92, y: 378 }
    : { path: `M${x} ${y - 13}H773l34-22V378`, x: 807, y: 378 });
  const leader = `<g pointer-events="none"><path d="${anchor.path}" stroke="#64868a" stroke-width="1.4" stroke-dasharray="4 2" fill="none"/>
    <circle cx="${anchor.x}" cy="${anchor.y}" r="3" fill="#fbfdfb" stroke="#52787d" stroke-width="1.7"/></g>`;
  if (extras.length === 1) {
    const point = extras[0];
    return leader + wrapPoint(point, selectedId, labelPlate(x, y, point.name, point, point.id === selectedId, 164, point.kind || 'other'));
  }
  const zones = {
    'air-in': '进风口', 'air-out': '出风口', body: '机身', 'water-supply': '冷冻水供水',
    'water-return': '冷冻水回水', 'liquid-line': '液管', 'gas-line': '气管',
  };
  const group = points.filter(point => point.zone === zone);
  const faulty = group.filter(point => statusOf(point) === 'fault').length;
  const label = `${zones[zone]} · ${group.length} 项`;
  const selection = group.some(point => point.id === selectedId);
  const status = faulty ? 'fault' : group.every(point => statusOf(point) === 'normal') ? 'normal' : 'uninspected';
  const fullLabel = escapeXml(`${zones[zone]}共 ${group.length} 个点位，含 ${extras.length} 个补录点位${faulty ? `，${faulty} 个故障` : ''}，查看本区点位`);
  return `${leader}<g class="ud-pick" data-zone="${zone}" role="button" tabindex="0" aria-label="${fullLabel}"><title>${fullLabel}</title>
    ${labelPlate(x, y, label, { status }, Boolean(selection), 176)}</g>`;
}

/** Render a schematic whose point and zone targets are handled by the workbench. */
export function renderUnitDrawing(points, selectedId, type = 'water', connection = 'unknown') {
  const id = `unit-drawing-${++drawingSequence}`;
  const byId = new Map(points.map(point => [point.id, point]));
  const inlet = ['outdoor', 'return', 'mixed'].includes(connection) ? connection : 'unknown';
  const connected = inlet !== 'unknown';
  const hasCoil = type === 'water' || type === 'dx';
  const dx = type === 'dx';
  const coil = byId.get(dx ? 'dx-coil' : 'water-coil');
  const coilName = dx ? '直接蒸发盘管' : '表冷器';
  const circuit = dx ? '制冷剂管路 · 制冷工况示例' : '冷冻水供回水';
  const coilColor = reachColor(coil, selectedId);
  const upperCoil = airPart(coil, selectedId, coilName, 405, 354, 102,
    `<g transform="translate(359 99) scale(.86 1.23)">${finnedCoil(id, dx)}</g>`);
  // Both drawings belong to one focusable point; selection marks both views.
  const coilDrawing = wrapPoint(coil, selectedId, `${upperCoil}
    <rect x="363" y="261" width="93" height="70" fill="transparent"/>
    <path d="M405 262v27l29 19v22" fill="none" stroke="${coilColor || '#83a1a5'}" stroke-width="1.6" stroke-dasharray="4 3"/>
    <text x="443" y="310" font-size="12.5" fill="#58757e">盘管接管放大</text>
    <rect x="378" y="326" width="129" height="94" rx="5" fill="transparent" stroke="${coilColor || 'none'}" stroke-width="2.6"/>
    <g transform="translate(384 330) scale(1.1)">${finnedCoil(id, dx)}</g>`);
  const inletDescription = { outdoor: '新风进风', return: '回风进风', mixed: '新风与回风汇合', unknown: '机组进风' }[inlet];
  const title = hasCoil ? `${inletDescription}与${circuit}` : `${inletDescription}至送风口`;
  const headingX = connected ? -84 : 30;
  const filterShift = hasCoil ? 0 : 58;
  const fanShift = hasCoil ? 0 : -37;
  return `<svg xmlns="http://www.w3.org/2000/svg" class="unit-tech-drawing" role="group" aria-label="${title}可点击示意图"
    viewBox="${connected ? '-102 0 1002' : '0 0 900'} ${hasCoil ? 499 : 281}" width="100%" style="display:block;height:auto" font-family="'Microsoft YaHei','PingFang SC',sans-serif">
    <title>${title}</title>
    <style>
      .unit-tech-drawing .ud-pick{cursor:pointer;outline:none}
      .unit-tech-drawing .ud-pick:focus .ud-label rect{stroke:#087d80;stroke-width:2.2}
      .unit-tech-drawing .ud-pick:hover .ud-label rect,.unit-tech-drawing .ud-pick:focus-visible .ud-label rect{stroke:#087d80;stroke-width:2.2}
      .unit-tech-drawing .ud-pick:focus-visible .ud-label rect{stroke-dasharray:4 1.6}
      .unit-tech-drawing .ud-pick:focus-visible .ud-symbol-frame{stroke:#007c80;stroke-width:2;stroke-dasharray:4 2}
    </style>
    ${gradientDefinitions(id)}${airHousing(id, connected)}${inletBranches(byId, selectedId, inlet)}
    <g fill="none" stroke="#76a4a6" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
      ${(hasCoil ? [197, 316, 463, 598] : [219, 386, 561]).map(x =>
        `<path d="M${x} 149h${hasCoil ? 22 : 40}m-5-4.5 5 4.5-5 4.5"/>`).join('')}
    </g>
    ${airPoint(byId.get('intake'), selectedId, '进风口', 154, 116, 77, `<g transform="scale(.85 1)">${louver(id, 141, false)}</g>`)}
    ${airPoint(byId.get('filter'), selectedId, '过滤段', 268 + filterShift, 227 + filterShift, 83, `<g transform="translate(${28 + filterShift}) scale(.73 1)">${filterBank(id)}</g>`)}
    ${airPoint(byId.get('fan'), selectedId, '风机', 541 + fanShift, 488 + fanShift, 107, `<g transform="translate(${41 + fanShift})">${fanAssembly(id)}</g>`)}
    ${airPoint(byId.get('outlet'), selectedId, '出风口', 663, 627, 73, `<g transform="scale(.84 1)">${louver(id, 751, true)}</g>`)}
    <text x="${headingX}" y="31" fill="#526d75" font-size="15" font-weight="650">箱体风路</text>
    ${extraZone(points, selectedId, 'air-in', 194, 25)}
    ${extraZone(points, selectedId, 'body', 425, 25)}
    ${extraZone(points, selectedId, 'air-out', 651, 25)}
    ${hasCoil ? `<path d="M${headingX} 283H394m22 0h452" stroke="#adc0c2" stroke-width=".9" stroke-dasharray="3 6"/>
    <text x="${headingX}" y="310" fill="#526d75" font-size="15" font-weight="650">${circuit}</text>
    ${pipe(id, true, dx, dx ? byId.get('liquid-line') : undefined, selectedId)}
    ${pipe(id, false, dx, dx ? byId.get('gas-line') : undefined, selectedId)}
    ${coilDrawing}
    ${dx ? '' : `${gauge(byId.get('supply-pressure'), selectedId, 149, false)}
      ${gauge(byId.get('supply-temperature'), selectedId, 291, true)}
      ${gauge(byId.get('return-pressure'), selectedId, 585, false)}
      ${gauge(byId.get('return-temperature'), selectedId, 727, true)}
      ${waterValve(byId.get('water-valve-body'), byId.get('water-valve-actuator'), selectedId)}
      <g font-size="14.5" font-weight="600"><text x="58" y="357" fill="#39738b">冷冻水供水</text>
        <text x="842" y="357" text-anchor="end" fill="#985f3d">冷冻水回水</text></g>`}
    ${extraZone(points, selectedId, dx ? 'liquid-line' : 'water-supply', 213, 473)}
    ${extraZone(points, selectedId, dx ? 'gas-line' : 'water-return', 659, 473)}` : ''}
  </svg>`;
}
