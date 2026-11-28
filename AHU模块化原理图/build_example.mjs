import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { DIR, Sheet, drawings, record, wires } from './schematic_engine.mjs';

const title = '图册操作示例';
const sheet = new Sheet('DEMO', title, '点击蓝色线号，可在查询页查看两个虚构端点之间的关系。');
sheet.panel(220, 280, 1160, 380, '虚构端点');
sheet.box(300, 420, 280, 110, '端点 A');
sheet.box(1020, 420, 280, 110, '端点 B');
sheet.wire(580, 475, 1020, 475, 'DEMO-01', '示例连线');
sheet.finish();
record('DEMO', 'DEMO-01', '端点 A', '端点 B', '演示点击导线与线号查询', '示例', '虚构示例');

for (const [filename, data] of [['drawings.json', drawings], ['wires.json', wires]]) {
  fs.writeFileSync(path.join(DIR, filename), JSON.stringify(data, null, 2), 'utf8');
}
const viewer = fileURLToPath(new URL('./build_viewer.mjs', import.meta.url));
execFileSync(process.execPath, [viewer, DIR], { stdio: 'inherit' });
