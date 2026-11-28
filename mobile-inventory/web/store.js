// The phone keeps its own offline register. Only explicitly inspected points travel in the export.
const dataKey = 'cn.maintenance.inventory.v1';
const format = 'cn.maintenance.inventory';
const valveParts = new Set(['water-valve-body', 'water-valve-actuator']);
const statuses = ['uninspected', 'normal', 'fault'];
const extraZones = {water:['water-supply','water-return'], dx:['liquid-line','gas-line']};
let definitions;

function records() {
  const raw = localStorage.getItem(dataKey);
  if (raw === null) return [];
  const data = JSON.parse(raw);
  if (data.format !== format || data.version !== 1 || !Array.isArray(data.devices)) {
    throw new Error('无法识别已保存的设备数据。');
  }
  return data.devices;
}

export async function initStore() {
  const response = await fetch('./unit-points.json');
  if (!response.ok) throw new Error('无法载入随 App 安装的巡检点表。');
  definitions = await response.json();
  records();
}

export function listDevices() { return records(); }

function clean(value, title, maximum, required = false) {
  if (typeof value !== 'string') throw new Error(title + '格式无效');
  const result = value.trim();
  if (required && !result) throw new Error('请填写' + title);
  if (Array.from(result).length > maximum) throw new Error(title + '超过 ' + maximum + ' 个字');
  return result;
}
function choice(value, options, label) {
  if (!options.includes(value)) throw new Error('请选择有效的' + label);
  return value;
}
function commit(devices, row) {
  const index = devices.findIndex(device => device.id === row.id);
  row.revision = index < 0 ? 1 : devices[index].revision + 1;
  if (index < 0) devices.push(row);
  else devices[index] = row;
  // setItem is atomic; a quota error must reach the form before it reports success.
  localStorage.setItem(dataKey, JSON.stringify({format, version:1, devices}));
  return row;
}

function newId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20)].join('-');
}
export function saveDevice(input) {
  const devices = records();
  const old = devices.find(row => row.id === input.id);
  if (input.id && !old) throw new Error('设备记录已变化，请重新打开。');
  const row = {
    id:old?.id || newId(),
    name:clean(input.name ?? old?.name ?? '', '设备名称', 160, true),
    code:clean(input.code ?? old?.code ?? '', '设备编号', 120),
    location:clean(input.location ?? old?.location ?? '', '安装位置', 250),
    status:choice(input.status ?? old?.status ?? '在用', ['在用','停用','维修中'], '设备状态'),
    type:choice(input.type === undefined ? old?.type ?? null : input.type, [null, 'water', 'dx'], '冷却方式'),
    air:{
      label:clean(input.air?.label ?? old?.air.label ?? '', '现场叫法', 80),
      connection:choice(input.air?.connection ?? old?.air.connection ?? 'unknown', ['unknown','outdoor','return','mixed'], '实际接管')
    },
    cabinet:{
      controller:choice(input.cabinet?.controller ?? old?.cabinet.controller ?? 'unknown', ['unknown','ddc','plc'], '控制器'),
      layout:choice(input.cabinet?.layout ?? old?.cabinet.layout ?? 'unknown', ['unknown','separate','combined'], '柜体布置')
    },
    points:old?.points || []
  };
  if (row.code && devices.some(other => other.id !== row.id && other.code === row.code)) {
    throw new Error('这个设备编号已登记，可在设备列表中打开原记录。');
  }
  return commit(devices, row);
}
export function pointsForDevice(device) {
  const connection = device.air.connection;
  const dampers = Object.entries(definitions.dampers)
    .filter(([branch]) => connection === branch || connection === 'mixed').map(([, point]) => point);
  if (!device.type && !dampers.length) return [];
  const active = [...definitions.shared, ...dampers, ...(definitions[device.type] || [])];
  const saved = new Map(device.points.map(point => [point.id, point]));
  const zone = device.points.find(point => valveParts.has(point.id))?.zone || 'water-return';
  const standard = active.map(point => {
    const result = {...point, status:'uninspected', note:'', ...saved.get(point.id)};
    if (valveParts.has(point.id)) result.zone = zone;
    return result;
  });
  return standard.concat(device.points.filter(point => point.id.startsWith('extra-') && point.owner === device.type));
}
export function saveCustomPoint(deviceId, input) {
  const devices = records();
  const device = devices.find(row => row.id === deviceId);
  if (!device || !extraZones[device.type]) throw new Error('请先确认机组类型，再添加仪表。');
  const old = input.id ? device.points.find(point => point.id === input.id) : null;
  if (input.id && (!old || !old.id.startsWith('extra-') || old.owner !== device.type)) {
    throw new Error('点位或机组类型已变化，请重新打开。');
  }
  const point = {
    id:old?.id || 'extra-' + newId(), owner:device.type,
    name:clean(input.name, '点位名称', 80, true),
    kind:choice(input.kind, ['component','pressure','temperature','other'], '点位类别'),
    zone:choice(input.zone, ['air-in','body','air-out', ...extraZones[device.type]], '安装位置'),
    status:choice(input.status, statuses, '检查状态'), note:clean(input.note ?? '', '现场备注', 1000)
  };
  const points = old ? device.points.map(p => p.id === point.id ? point : p) : [...device.points, point];
  return commit(devices, {...device, points});
}
export function savePoint(deviceId, input) {
  const devices = records();
  const old = devices.find(row => row.id === deviceId);
  if (!old) throw new Error('找不到这台设备。');
  const point = pointsForDevice(old).find(row => row.id === input.id);
  if (!point) throw new Error('当前机组配置中没有这个点位。');
  point.status = choice(input.status, statuses, '检查状态');
  point.note = clean(input.note ?? '', '现场备注', 1000);
  const requestedZone = input.zone ?? point.zone;
  let points = old.points;
  if (valveParts.has(point.id)) {
    point.zone = choice(requestedZone, ['water-supply','water-return'], '水阀位置');
    points = points.map(p => valveParts.has(p.id) ? {...p, zone:point.zone} : p);
  } else if (requestedZone !== point.zone) {
    throw new Error('当前点位的安装位置固定。');
  }
  return commit(devices, {...old, points:[...points.filter(p => p.id !== point.id), point]});
}
export function exportInventory() {
  return JSON.stringify({format, version:1, exportedAt:new Date().toISOString(), devices:records()}, null, 2);
}
