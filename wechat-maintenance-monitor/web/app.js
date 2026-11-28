'use strict';
const $ = s => document.querySelector(s);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const today = () => { const d=new Date(); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; };
const dated = (days=0) => { const d=new Date(today()+'T12:00:00');d.setDate(d.getDate()+days);return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; };
const chip = (value, style='') => `<span class="chip ${style}">${esc(value)}</span>`;
const button = (label, action, extra='', style='btn-ghost') => `<button class="btn btn-sm ${style}" data-action="${action}" ${extra}>${esc(label)}</button>`;
const empty = text => `<div class="empty">${esc(text)}</div>`;
let data, revision=0, token='', collector={}, view='today', tab='orders';
if(location.hash==='#ledger' && new URLSearchParams(location.search).get('collection')==='devices') tab='devices';
let inbox={rows:[],pending:0,total:0,page:1}, inboxStatus='pending', inboxQuery='', selected=new Set();
let external={rows:[],orders:[],source:{}}, logsTab='daily', ledgerQuery='';
let modalSave=null, modalRevision=0, saving=false, returnFocus=null, reportText='';
let loadSequence=0;

function toast(text) { $('#toast').textContent=text;$('#toast').classList.add('show');clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('#toast').classList.remove('show'),5000); }
async function api(path, body) {
  const response=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Workbench-Token':token},body:JSON.stringify(body)});
  const result=await response.json();
  if(!response.ok) throw new Error(result.error||'请求失败');
  return result;
}
function accept(result) { if(result.state){data=result.state;revision=result.revision;} }
async function load() { const r=await api('/api/state');accept(r);token=r.token;collector=r.collector;$('#connection').textContent='已连接本地工作台'; }
async function loadInbox() { inbox=await api(`/api/inbox?status=${inboxStatus}&q=${encodeURIComponent(inboxQuery)}&page=${inbox.page}`);$('#inboxBadge').textContent=inbox.pending; }
async function navigate(next) {
  if(next==='unit-map'){location.assign('/unit-map.html');return;}
  const current=++loadSequence;
  view=['today','inbox','monitor','field','capture','ledger','logs','report'].includes(next)?next:'today';
  history.replaceState(null,'','#'+view);
  await load();
  await loadInbox();
  if(view==='logs')external=await api('/api/logs');
  await loadUnified(view);
  if(current===loadSequence)render();
}
function deviceName(id) { return data.devices.find(d=>d.id===id)?.name||'未关联设备'; }
function header(title, description, actions='') { return `<div class="page-header"><div><h2>${title}</h2><div class="sub">${description}</div></div><div class="header-actions">${actions}</div></div>`; }
function render() {
  document.querySelectorAll('[data-view]').forEach(b=>b.classList.toggle('active',b.dataset.view===view));
  const views={today:renderToday,inbox:renderInbox,monitor:renderMonitor,field:renderField,capture:renderCapture,ledger:renderLedger,logs:renderLogs,report:renderReport};
  $('#main').innerHTML=views[view]();
}

function todayMonitorContent() {
  const m=monitorState, active=m.running||m.capturing;
  return `<div class="journal-monitor-title">${journalIcon('activity')}<strong>${m.running?'监控中':m.capturing?'正在读取':'已停止'}</strong></div><p>${esc(m.error||m.message||'尚未启动监控。校准后将检查指定群消息。')}</p><div class="td-sub">最近检查：${esc(m.lastCheck||'尚无')} · 新增 ${m.lastSaved||0} 条</div>`;
}
function paintTodayMonitor(){const el=document.querySelector('#todayMonitor');if(el)el.innerHTML=todayMonitorContent();}
function renderToday() {
  const open=data.orders.filter(o=>o.status!=='已完成');
  const done=data.orders.filter(o=>o.status==='已完成'&&o.date===today());
  const todos=data.todos.filter(t=>!t.done).sort((a,b)=>(a.due||'9999').localeCompare(b.due||'9999'));
  const logs=[...data.logs].sort((a,b)=>b.date.localeCompare(a.date)).slice(0,3);
  const due=data.replacements.map(r=>{const d=new Date(r.lastReplaced+'T12:00:00');d.setDate(d.getDate()+r.cycleDays);return {...r,left:Math.round((d-new Date(today()+'T12:00:00'))/86400000)};}).sort((a,b)=>a.left-b.left);
  const dateLabel=new Date(today()+'T12:00:00').toLocaleDateString('zh-CN',{year:'numeric',month:'long',day:'numeric',weekday:'long'});
  return `<section class="journal-hero"><div><h2 aria-label="今日">今日，逐项做好。</h2><p>${esc(dateLabel)}</p></div><div class="journal-summary"><span>待确认 <b>${inbox.pending}</b></span><span>跟进中 <b>${open.length}</b></span><span title="事项日期为今天且已完成">今日已完成 <b>${done.length}</b></span></div><button class="btn btn-primary journal-write" data-action="go" data-target="capture">${journalIcon('edit-3')}记一笔</button></section>
  <div class="journal-layout"><div class="journal-main"><section class="journal-section"><div class="journal-section-head"><h3>今日待办 <span>${todos.length}</span></h3>${button('添加待办','new','data-collection="todos"','text-button')}</div>
  ${inbox.pending?`<button class="inbox-prompt" data-action="go" data-target="inbox">${journalIcon('message-circle')}<span><strong>${inbox.pending} 条微信消息待确认</strong><small>查看原文，核对后整理为维修记录</small></span>${journalIcon('chevron-right')}</button>`:''}
  ${todos.slice(0,8).map(t=>`<article class="journal-task"><button class="task-check" data-action="todo-done" data-id="${esc(t.id)}" aria-label="完成待办：${esc(t.title)}">${journalIcon('check-square')}</button><div class="grow"><button class="task-title" data-action="edit" data-collection="todos" data-id="${esc(t.id)}">${esc(t.title)}</button><div class="task-meta">${esc(t.due||'未设置截止日期')}${t.due&&t.due<today()?' · 已逾期':''} · ${esc(t.priority||'中')}优先级</div>${t.source?`<p>${esc(t.source)}</p>`:''}</div>${chip('待处理','warn')}</article>`).join('')||`<div class="journal-empty"><h4>今天的安排，从这里开始</h4><p>把需要记住的现场事项记下来，逐项处理。</p>${button('添加第一条待办','new','data-collection="todos"','text-button')}</div>`}</section>
  <section class="journal-section"><div class="journal-section-head"><h3>需要跟进 <span>${open.length}</span></h3>${button('查看台账','go','data-target="ledger"','text-button')}</div>${open.slice(0,8).map(o=>`<button class="journal-task order-task" data-action="edit" data-collection="orders" data-id="${esc(o.id)}"><div class="grow"><div class="task-heading"><strong>${esc(o.fault)}</strong>${chip(o.status,o.status==='处理中'?'info':'warn')}</div><div class="task-meta">${journalIcon('map-pin')}${esc(o.location||deviceName(o.deviceId))}<span>${journalIcon('file-text')} ${o.sources?.length?'微信关联记录':'手动记录'}</span></div><p>${esc(o.process||'打开工单，补充现场处理进展。')}</p></div>${journalIcon('chevron-right')}</button>`).join('')||`<div class="journal-empty"><h4>暂无需要跟进的工单</h4><p>从微信消息确认创建，或记下新的维修事项。</p>${button('查看微信收件箱','go','data-target="inbox"','text-button')}</div>`}</section>
  ${due.length?`<section class="journal-section"><div class="journal-section-head"><h3>配件更换提醒</h3></div>${due.slice(0,5).map(r=>`<div class="journal-task"><div class="grow"><strong>${esc(r.name)}</strong><div class="task-meta">${esc(deviceName(r.deviceId))} · ${r.left<0?'已逾期 '+(-r.left)+' 天':'还有 '+r.left+' 天'}</div></div>${button('记录更换','replace',`data-id="${esc(r.id)}"`)}</div>`).join('')}</section>`:''}</div>
  <aside class="journal-aside"><section class="journal-section"><div class="journal-section-head"><h3>最近工作记录</h3>${button('查看工作日志','go','data-target="logs"','text-button')}</div>${logs.map(l=>`<button class="journal-log" data-action="edit" data-collection="logs" data-id="${esc(l.id)}"><time>${esc(l.date)}</time><div><strong>${esc(l.title||'工作记录')}</strong><p>${esc(l.content)}</p></div></button>`).join('')||`<div class="journal-empty"><h4>留下一份现场记录</h4><p>记录处理过程、验证结果和后续安排。历史 OpenClaw 记录可在工作日志中查看。</p>${button('写工作日志','new','data-collection="logs"','text-button')}</div>`}</section><section class="journal-section"><div class="journal-section-head"><h3>微信监控</h3>${button('查看监控','go','data-target="monitor"','text-button')}</div><div id="todayMonitor">${todayMonitorContent()}</div></section></aside></div>`;
}

function renderInbox() {
  const actionNames={orders:'已转工单',todos:'已转待办',append:'已关联反馈',ignore:'已忽略'};
  return header('微信收件箱','原文保留在本机；采集时间不代表消息发送时间。',button('微信监控','collector')+button('刷新消息','inbox-refresh'))+
  `<div class="hint-soft">监控群：${collector.groups.map(esc).join('、')}<br>保留规则：可见文字中明确包含 ${(collector.mentionNames||[]).map(n=>esc('@'+n)).join(' 或 ')}，命中任意一人即可。<br>最近保留：${esc(collector.lastCaptured||'尚无符合规则的记录')}。托盘监控需要在“微信监控”中校准并启动；只采集可见内容，可能漏读。</div>
  <div class="toolbar space-top"><label class="sr-only" for="inboxSearch">搜索消息</label><input id="inboxSearch" class="filter-select grow" placeholder="搜索原文或群名" value="${esc(inboxQuery)}"><select id="inboxStatus" class="filter-select" aria-label="处理状态">${[['pending','待确认'],['processed','已处理'],['all','全部']].map(([v,n])=>`<option value="${v}" ${inboxStatus===v?'selected':''}>${n}</option>`).join('')}</select>${button('查询','inbox-search')}</div>
  <div class="selection-bar">${button('生成工单草稿','draft-order','','btn-primary')}${button('转为待办','draft-todo')}${button('关联现有工单','draft-append')}${button('忽略所选','ignore')}<span>已选 <b id="selectedCount">${selected.size}</b> 条</span></div>
  <div class="message-list">${inbox.rows.map(m=>`<article class="card message-card ${m.action?'processed':''}"><div class="message-heading">${!m.action?`<input type="checkbox" data-message="${m.id}" aria-label="选择消息 ${m.id}" ${selected.has(m.id)?'checked':''}>`:''}<span class="td-title">${esc(m.group_name)}</span>${chip(m.action?actionNames[m.action]:'待确认',m.action?'':'warn')}<span class="td-sub">#${m.id} · 采集于 ${esc(m.observed_at)}</span></div><pre class="message-raw">${esc(m.raw)}</pre><div class="message-meta">${esc(m.alignment)}${m.kind==='mmui::ChatItemView'?' · 可能是系统/时间标签':''}</div>${m.target_id?button('查看关联记录','linked',`data-id="${esc(m.target_id)}" data-kind="${m.action}"`):''}</article>`).join('')||empty('没有符合条件的消息。采集器保存的新消息会出现在这里。')}</div>
  <div class="pagination">${button('上一页','previous',inbox.page===1?'disabled':'')}<span>第 ${inbox.page} 页 · 共 ${inbox.total} 条</span>${button('下一页','next',inbox.page*50>=inbox.total?'disabled':'')}</div>`;
}

function renderCapture() {
  return header('记一笔','随手记录或粘贴消息，核对后保存。')+
  `<textarea id="captureText" class="big-input" aria-label="记录内容" placeholder="例如：手术区某房间漏水，已联系师傅现场查看，处理结果待确认。"></textarea><div class="toolbar space-top">${button('整理成工单草稿','capture-draft','','btn-primary')}${button('手动填工单','new','data-collection="orders"')}${button('添加待办','new','data-collection="todos"')}${button('写工作日志','new','data-collection="logs"')}</div><div class="hint-soft">当前按关键词给出草稿建议。未知设备保持未关联；日期、处理状态和完工结果由你核对，不会直接自动入账。</div>`;
}

const collectionNames={devices:'设备',orders:'工单',plans:'保养计划',replacements:'配件周期',todos:'待办',logs:'工作日志'};
function renderLedger() {
  const rows=data[tab].filter(r=>JSON.stringify(r).toLowerCase().includes(ledgerQuery.toLowerCase()));
  const headings={devices:['设备 / 编号','科室','状态','下次保养'],orders:['日期 / 地点','设备','事项','状态'],plans:['设备','周期','下次到期','要点'],replacements:['配件 / 设备','周期','上次更换','备注'],todos:['事项','截止','优先级','状态']}[tab];
  const values=r=>({devices:[`${r.name} / ${r.code||'未编号'}`,r.dept,r.status,r.nextMaintain],orders:[`${r.date} / ${r.location||'未填地点'}`,deviceName(r.deviceId),r.fault,r.status],plans:[deviceName(r.deviceId),r.cycle,r.nextDue,r.notes],replacements:[`${r.name} / ${deviceName(r.deviceId)}`,`${r.cycleDays} 天`,r.lastReplaced,r.notes],todos:[r.title,r.due,r.priority,r.done?'已完成':'未完成']}[tab]);
  return header('台账','已确认的设备、维修事项和跟进计划。',button('新增'+collectionNames[tab],'new',`data-collection="${tab}"`,'btn-primary'))+
    `<div class="tabs">${Object.keys(collectionNames).filter(c=>c!=='logs').map(c=>`<button class="tab ${tab===c?'active':''}" data-action="tab" data-tab="${c}">${collectionNames[c]}</button>`).join('')}</div><div class="toolbar"><input id="ledgerSearch" class="filter-select grow" aria-label="搜索台账" placeholder="搜索事项、设备、地点…" value="${esc(ledgerQuery)}">${button('查询','ledger-search')}</div>
    <div class="card flush table-wrap"><table><thead><tr>${headings.map(h=>`<th>${h}</th>`).join('')}<th>操作</th></tr></thead><tbody>${rows.map(r=>`<tr>${values(r).map(v=>`<td>${esc(v||'—')}</td>`).join('')}<td class="row-actions">${button('打开','edit',`data-collection="${tab}" data-id="${esc(r.id)}"`)}${tab==='plans'?button('完成保养','plan-finish',`data-id="${esc(r.id)}"`):''}${tab==='replacements'?button('记录更换','replace',`data-id="${esc(r.id)}"`):''}${tab==='todos'?button(r.done?'重新打开':'完成','todo-done',`data-id="${esc(r.id)}"`):''}${button('删除','delete',`data-collection="${tab}" data-id="${esc(r.id)}"`)}</td></tr>`).join('')||`<tr><td colspan="5">${empty('暂无记录，可新增或从旧工作台导入备份。')}</td></tr>`}</tbody></table></div>`;
}

function renderLogs() {
  const daily=external.rows.filter(r=>r.log_date);
  const local=data.logs;
  let body='';
  if(logsTab==='daily')body=`<div class="log-grid">${daily.map(r=>`<article class="card"><div class="message-heading"><h3>${esc(r.log_date)}</h3>${chip('OpenClaw · 只读')}</div><div class="td-title">${esc(r.title)}</div><details class="space-top"><summary>展开原始日志</summary><pre class="message-raw">${esc(r.content)}</pre><div class="td-sub">来源：${esc(r.source_path)}<br>同步于：${esc(r.imported_at)}</div></details></article>`).join('')||empty('尚未同步正式日志，点击“同步 OpenClaw 日志”。')}</div>`;
  else if(logsTab==='orders')body=externalOrderTable();
  else body=`<div class="log-grid">${[...local].sort((a,b)=>b.date.localeCompare(a.date)).map(r=>`<article class="card"><div class="message-heading"><h3>${esc(r.date)} · ${esc(r.title||'工作日志')}</h3>${chip('本地确认')}</div><pre class="message-raw">${esc(r.content)}</pre><div class="td-sub">关联工单：${(r.orderIds||[]).map(id=>esc(data.orders.find(o=>o.id===id)?.fault||id)).join('；')||'无'}</div>${button('编辑','edit',`data-collection="logs" data-id="${esc(r.id)}"`)}${button('删除','delete',`data-collection="logs" data-id="${esc(r.id)}"`)}</article>`).join('')||empty('可以写一篇工作日志，并关联已确认的工单。')}</div>`;
  return header('工作日志','OpenClaw 的历史记录与本地工作日志，一处查看。',button('同步 OpenClaw 日志','sync-logs')+button('写工作日志','new','data-collection="logs"','btn-primary'))+
  `<div class="hint-soft">来源：${esc(external.source.path||'未配置')}<br>${esc(external.source.mode||'只读接入')}。${external.source.available?'目录可访问。':'原目录不可访问，展示已保存快照。'}</div><div class="tabs space-top">${[['daily',`OpenClaw 日志 (${daily.length})`],['orders',`OpenClaw 工单 (${external.orders.length})`],['local',`本地日志 (${local.length})`]].map(([id,label])=>`<button class="tab ${logsTab===id?'active':''}" data-action="logs-tab" data-tab="${id}">${label}</button>`).join('')}</div>${body}`;
}

function externalOrderTable() {
  return `<div class="hint-soft">保留 OpenClaw 的 W 编号和原始状态，按台账行展示。需继续跟进的事项可经确认建立本地工单，再关联新的微信反馈；原文件不被修改。</div><div class="card flush table-wrap space-top"><table><thead><tr><th>编号 / 日期</th><th>位置</th><th>报修内容</th><th>原始状态</th><th>备注 / 操作</th></tr></thead><tbody>${external.orders.map((r,index)=>{
    const linked=data.orders.find(o=>o.externalSource?.key===`${r.sourceKey}:${r.date}:${r.externalId}`);
    return `<tr><td>${esc(r.externalId)}<div class="td-sub">${esc(r.date)}</div></td><td>${esc(r.location)}</td><td>${esc(r.fault)}</td><td>${esc(r.status)}</td><td>${esc(r.note)}<div class="space-top">${linked?button('打开本地跟进','edit',`data-collection="orders" data-id="${esc(linked.id)}"`):button('建立本地跟进','adopt-external',`data-index="${index}"`)}</div></td></tr>`;
  }).join('')||`<tr><td colspan="5">${empty('暂无已同步的旧工单')}</td></tr>`}</tbody></table></div>`;
}

function renderReport() {
  return header('汇报与备份','按已确认工单和本地日志生成草稿；OpenClaw 原日志可选作附录。')+
  `<div class="card"><div class="toolbar">${button('近 7 天','report','data-days="7"','btn-primary')}${button('近 30 天','report','data-days="30"')}<label class="inline-check"><input type="checkbox" id="includeExternal"> 附上同期 OpenClaw 日志原文</label></div><textarea id="reportText" class="report-box report-editor" aria-label="汇报草稿" placeholder="选择近 7 天或近 30 天生成，可继续编辑。">${esc(reportText)}</textarea><div class="toolbar space-top">${button('复制草稿','copy-report')}${button('下载 Markdown','download-report')}</div></div>
  <div class="card space-top"><h3>数据备份与旧数据迁移</h3><p>原 HTML 的浏览器数据不会自动迁移。请在原网页“汇报 → 数据备份”中导出 JSON，再在这里导入。</p><div class="toolbar">${button('导入旧工作台 JSON','import')}<a class="btn btn-ghost" href="/api/export.json" download>导出台账 JSON</a><a class="btn btn-ghost" href="/api/export.csv" download>导出工单 CSV</a><a class="btn btn-primary" href="/api/backup" download>下载完整数据库备份</a></div><div class="hint-soft">完整数据库备份包含微信原文、核对关联、本地台账与 OpenClaw 日志快照。JSON 导出用于查看台账；旧版导入只追加业务字段，不恢复消息关联。相同编号会拒绝重复导入。</div><div class="space-top">${button("停止本地网页服务","shutdown")}</div></div>`;
}

const fields={
  devices:[['name','设备名称','text',true],['code','设备编号'],['dept','科室'],['location','所在位置'],['model','设备 / 控制器型号'],['type','设备类型'],['status','状态',['在用','停用','维修中']],['nextMaintain','下次保养','date'],['vendor','厂家'],['contact','联系人'],['notes','备注','textarea']],
  orders:[['deviceId','关联设备','device'],['location','地点 / 房间'],['assignee','负责人'],['date','事项日期','date',true],['type','类型',['报修','保养','巡检','安装']],['status','状态',['待处理','处理中','已完成']],['fault','故障 / 事项','textarea',true],['process','处理过程','textarea'],['parts','使用配件'],['result','处理结果（已完成时必填）','textarea'],['duration','耗时（分钟）','number'],['nextRemind','下次提醒','date']],
  todos:[['title','待办事项','textarea',true],['due','截止日期','date'],['priority','优先级',['高','中','低']],['source','来源'],['done','状态','done']],
  plans:[['deviceId','设备','device',true],['cycle','周期',['周','月','季','半年','年']],['lastDone','上次完成','date'],['nextDue','下次到期','date',true],['notes','保养要点','textarea']],
  replacements:[['name','配件名称','text',true],['deviceId','关联设备','device'],['cycleDays','更换周期（天）','number',true],['lastReplaced','上次更换日期','date',true],['notes','备注','textarea']],
  logs:[['date','日志日期','date',true],['title','标题'],['content','工作内容 / 处理结果 / 后续事项','textarea',true],['orderIds','关联工单','orders']]
};
function formFields(collection,record={}) {
  return `<div class="form-grid">${fields[collection].map(([key,label,type='text',required=false])=>field(key,label,type,record[key]??'',required)).join('')}</div>`;
}
function field(key,label,type,value,required=false) {
  const id='field-'+key, attr=`id="${id}" name="${key}" ${required?'required':''}`;
  let control='';
  if(Array.isArray(type))control=`<select ${attr}>${type.map(v=>`<option ${value===v?'selected':''}>${esc(v)}</option>`).join('')}</select>`;
  else if(type==='device')control=`<select ${attr}><option value="">未关联 / 待确认</option>${data.devices.map(d=>`<option value="${esc(d.id)}" ${value===d.id?'selected':''}>${esc(d.name)}${d.code?' · '+esc(d.code):''}</option>`).join('')}</select>`;
  else if(type==='orders')control=`<select ${attr} multiple size="4">${data.orders.map(o=>`<option value="${esc(o.id)}" ${Array.isArray(value)&&value.includes(o.id)?'selected':''}>${esc(o.date+' · '+o.fault)}</option>`).join('')}</select><span class="td-sub">可按 Ctrl 多选</span>`;
  else if(type==='done')control=`<select ${attr}><option value="false" ${!value?'selected':''}>未完成</option><option value="true" ${value?'selected':''}>已完成</option></select>`;
  else if(type==='textarea')control=`<textarea ${attr}>${esc(value)}</textarea>`;
  else control=`<input ${attr} type="${type}" value="${esc(value)}" ${type==='number'?'min="0" max="100000"':''}>`;
  return `<div class="field ${type==='textarea'||type==='orders'?'full':''}"><label for="${id}">${label}${required?' *':''}</label>${control}</div>`;
}
function getRecord(collection) {
  const form=new FormData($('#recordForm')), record={};
  for(const [key,,type]of fields[collection])record[key]=type==='number'?Number(form.get(key)||0):type==='done'?form.get(key)==='true':type==='orders'?form.getAll(key):form.get(key)||'';
  return record;
}
function sourceEvidence(record) {
  if(record.externalSource)return `<details class="evidence"><summary>OpenClaw 原工单 ${esc(record.externalSource.externalId)}</summary><p>${esc(record.externalSource.path)}</p><pre class="message-raw">${esc(record.externalSource.raw)}</pre></details>`+sourceEvidence({...record,externalSource:null});
  const sources=record.sources||[];
  return (record.updates||[]).length?`<details class="evidence"><summary>处理反馈 (${record.updates.length})</summary>${record.updates.map(u=>`<p>${esc(u.date)} · ${esc(u.text)}</p>`).join('')}</details>`+sourceEvidence({sources}):sources.length?`<details class="evidence"><summary>查看关联微信原文 (${sources.length})</summary>${sources.map(s=>`<p class="td-sub">#${s.messageId} · ${esc(s.group)} · 采集于 ${esc(s.observedAt)}</p><pre class="message-raw">${esc(s.raw)}</pre>`).join('')}</details>`:'';
}
function openModal(title,html,save,label='确认保存') {
  returnFocus=document.activeElement;modalRevision=revision;modalSave=save;$('#modalTitle').textContent=title;$('#modalBody').innerHTML=html;$('#saveButton').textContent=label;$('#formError').textContent='';$('#modalBackdrop').classList.add('open');$('#modalBody').querySelector('input,textarea,select')?.focus();
}
function closeModal() { if(saving)return;$('#modalBackdrop').classList.remove('open');modalSave=null;returnFocus?.focus(); }
function editRecord(collection,id=null,preset=null) {
  const existing=id?data[collection].find(r=>r.id===id):null;
  if(id&&!existing)throw new Error('原记录已不存在，请刷新。');
  const defaults={devices:{status:'在用'},orders:{date:today(),status:'待处理',type:'报修',duration:0},todos:{priority:'中',done:false,source:'手动'},plans:{cycle:'月'},replacements:{cycleDays:30,lastReplaced:today()},logs:{date:today()}}[collection];
  const record=existing||{...defaults,...preset};
  openModal((id?'编辑':'新增')+collectionNames[collection],formFields(collection,record)+sourceEvidence(record),async()=>{
    const r=getRecord(collection);
    if(collection==='devices')r.installDate=record.installDate||'';
    if(collection==='replacements')r.device=r.deviceId?deviceName(r.deviceId):'';
    accept(await api('/api/records',{revision:modalRevision,collection,id,record:r}));
  });
}
function chosen() {
  const rows=inbox.rows.filter(r=>selected.has(r.id)&&!r.action);
  if(!rows.length)throw new Error('请先勾选待确认消息。');
  return rows;
}
function previewSources(rows) {return `<details class="evidence" open><summary>选中的原消息 (${rows.length})</summary>${rows.map(r=>`<pre class="message-raw">${esc(r.raw)}</pre>`).join('')}</details>`;}
async function draft(kind) {
  const rows=chosen(), ids=rows.map(r=>r.id), raw=rows.map(r=>r.raw).join('\n');
  if(kind==='append') {
    if(!data.orders.length)throw new Error('目前没有本地工单，请先建立工单。OpenClaw 旧台账可在工作日志页核对。');
    openModal('关联现有工单并记录反馈',`<div class="field"><label for="targetOrder">关联工单 *</label><select id="targetOrder" required><option value="">请选择，避免把反馈关联到错误事项</option>${data.orders.map(o=>`<option value="${esc(o.id)}">${esc(o.date+' · '+o.fault+' · '+o.status)}</option>`).join('')}</select></div>${field('date','反馈发生日期','date','',true)}${field('feedback','处理反馈','textarea',raw,true)}${field('status','更新后的状态',['待处理','处理中','已完成'],'处理中')}${field('result','处理结果（已完成时必填）','textarea','')}${previewSources(rows)}`,async()=>{
      accept(await api('/api/inbox/confirm',{revision:modalRevision,messageIds:ids,action:'append',targetId:$('#targetOrder').value,date:$('#field-date').value,feedback:$('#field-feedback').value,status:$('#field-status').value,result:$('#field-result').value}));selected.clear();
    },'确认关联');
    $('#targetOrder').addEventListener('change',()=>{const order=data.orders.find(o=>o.id===$('#targetOrder').value);if(order){$('#field-status').value=order.status;$('#field-result').value=order.result||'';}});
    return;
  }
  const suggestion=await api('/api/suggest',{text:raw});
  const record=kind==='orders'?{...suggestion,fault:raw}:{title:raw,due:'',priority:'中',source:'微信收件箱',done:false};
  openModal('确认转为'+collectionNames[kind],`<div class="hint-soft">${esc(suggestion.note)}消息的采集时间不会用作事项日期。</div>${formFields(kind,record)}${previewSources(rows)}`,async()=>{
    accept(await api('/api/inbox/confirm',{revision:modalRevision,messageIds:ids,action:kind,record:getRecord(kind)}));selected.clear();
  },'确认入账');
}

async function makeReport(days) {
  const from=dated(1-days), end=today();
  const inRange=d=>d>=from&&d<=end;
  const orders=data.orders.filter(o=>inRange(o.date));
  const completed=orders.filter(o=>o.status==='已完成');
  const open=data.orders.filter(o=>o.status!=='已完成');
  const logs=data.logs.filter(l=>inRange(l.date));
  const lines=[`# 维保工作汇报（${from} 至 ${end}）`,'',`期间登记工单 ${orders.length} 条，其中当前已完成 ${completed.length} 条。`,`全部未完结工单 ${open.length} 条（含此前遗留）。`,'','## 期间工单'];
  for(const o of orders) {
    lines.push(`- ${o.date}｜${o.location||deviceName(o.deviceId)}｜${o.fault}（${o.status}）`, `  处理：${o.process||'未填写'}；结果：${o.result||'待确认'}`);
    for(const u of o.updates||[])lines.push(`  反馈 ${u.date}：${u.text}`);
  }
  if(!orders.length)lines.push('暂无期间工单。');
  const updates=data.orders.flatMap(o=>(o.updates||[]).filter(u=>inRange(u.date)).map(u=>({order:o,...u})));
  if(updates.length){
    lines.push('','## 期间跟进反馈（含历史工单）');
    for(const u of updates)lines.push(`- ${u.date}｜${u.order.fault}：${u.text}`);
  }
  lines.push('','## 未完结与待办');
  for(const o of open)lines.push(`- [ ] ${o.fault}（${o.location||deviceName(o.deviceId)}，${o.status}）`);
  for(const t of data.todos.filter(t=>!t.done))lines.push(`- [ ] ${t.title}（截止：${t.due||'未定'}）`);
  lines.push('','## 本地工作日志');
  for(const l of logs)lines.push(`### ${l.date} ${l.title||''}`,l.content,'');
  if($('#includeExternal').checked) {
    external=await api('/api/logs');
    lines.push('','## 附录：OpenClaw 原始日志','以下仅为原文附录，可能与本地工单描述同一事项，不重复计入上方统计。');
    for(const l of external.rows.filter(l=>l.log_date&&inRange(l.log_date)))lines.push('',`### 来源：${l.log_date}`,l.content);
  }
  reportText=lines.join('\n');$('#reportText').value=reportText;toast('汇报草稿已生成，可编辑后复制或下载。');
}

const actions={
  async refresh(){await navigate(view);toast('数据已刷新');},
  async go(b){await navigate(b.dataset.target);},
  'close-modal':closeModal,
  async collector(){await navigate('monitor');},
  async 'inbox-refresh'(){selected.clear();await load();await loadInbox();render();},
  async 'inbox-search'(){inboxQuery=$('#inboxSearch').value;inboxStatus=$('#inboxStatus').value;inbox.page=1;selected.clear();await loadInbox();render();},
  async previous(){inbox.page=Math.max(1,inbox.page-1);selected.clear();await loadInbox();render();},
  async next(){inbox.page++;selected.clear();await loadInbox();render();},
  'draft-order':()=>draft('orders'), 'draft-todo':()=>draft('todos'), 'draft-append':()=>draft('append'),
  async ignore(){const rows=chosen();if(!confirm(`将选中的 ${rows.length} 条标为已忽略？原文仍会保留。`))return;accept(await api('/api/inbox/confirm',{revision,messageIds:rows.map(r=>r.id),action:'ignore'}));selected.clear();await loadInbox();render();},
  linked(b){editRecord(b.dataset.kind==='todos'?'todos':'orders',b.dataset.id);},
  new(b){editRecord(b.dataset.collection);},
  edit(b){editRecord(b.dataset.collection,b.dataset.id);},
  async delete(b){if(!confirm('确认删除这条台账记录？关联微信原文仍会保留。'))return;accept(await api('/api/delete',{revision,collection:b.dataset.collection,id:b.dataset.id}));render();toast('已删除');},
  tab(b){tab=b.dataset.tab;ledgerQuery='';render();},
  'ledger-search'(){ledgerQuery=$('#ledgerSearch').value;render();},
  async 'todo-done'(b){const t=data.todos.find(t=>t.id===b.dataset.id);accept(await api('/api/records',{revision,collection:'todos',id:t.id,record:{...t,done:!t.done}}));render();},
  replace(b){const r=data.replacements.find(r=>r.id===b.dataset.id);openModal('记录配件更换',field('lastReplaced','实际更换日期','date',today(),true),async()=>{accept(await api('/api/records',{revision:modalRevision,collection:'replacements',id:r.id,record:{...r,lastReplaced:$('#field-lastReplaced').value}}));});},
  'plan-finish'(b){openModal('完成保养并生成工单',field('date','实际完成日期','date',today(),true)+field('result','保养结果','textarea','',true),async()=>{accept(await api('/api/plans/finish',{revision:modalRevision,id:b.dataset.id,date:$('#field-date').value,result:$('#field-result').value}));});},
  async 'capture-draft'(){const raw=$('#captureText').value.trim();if(!raw)throw new Error('请先填写记录内容。');const r=await api('/api/suggest',{text:raw});editRecord('orders',null,{...r,fault:raw});},
  async 'sync-logs'(){const r=await api('/api/logs/sync',{});external=await api('/api/logs');render();toast(`日志同步完成：新增 ${r.imported}，更新 ${r.updated}，未变化 ${r.unchanged}。${r.missingSources.length?'部分源文件已不在目录中，保留历史快照。':''}`);},
  'logs-tab'(b){logsTab=b.dataset.tab;render();},
  'adopt-external'(b){
    const row=external.orders[Number(b.dataset.index)];
    const done=row.status.includes('已修复');
    const record={deviceId:'',date:row.date,location:row.location,assignee:'',type:'报修',status:done?'已完成':'处理中',fault:row.fault,process:row.note,result:done?'原台账标记已修复；'+row.note:'',duration:0,nextRemind:''};
    openModal('确认建立本地跟进 · '+row.externalId,`<div class="hint-soft">原状态：${esc(row.status)}。请核对当前实际进度；原日期沿用台账的分组日期。</div>${formFields('orders',record)}<pre class="message-raw">${esc(row.raw)}</pre>`,async()=>{
      accept(await api('/api/logs/adopt',{revision:modalRevision,sourceKey:row.sourceKey,sourceDate:row.date,externalId:row.externalId,record:getRecord('orders')}));
    });
  },
  report:b=>makeReport(Number(b.dataset.days)),
  async 'copy-report'(){reportText=$('#reportText').value;if(!reportText.trim())throw new Error('请先生成草稿。');await navigator.clipboard.writeText(reportText);toast('已复制');},
  'download-report'(){reportText=$('#reportText').value;if(!reportText.trim())throw new Error('请先生成草稿。');const url=URL.createObjectURL(new Blob([reportText],{type:'text/markdown;charset=utf-8'}));const link=document.createElement('a');link.href=url;link.download=`维保汇报-${today()}.md`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);},
  import(){$('#importFile').click();},
  async shutdown(){if(!confirm('停止工作台与微信监控？已保存的数据会保留。'))return;await api('/api/shutdown',{});$('#main').innerHTML=empty('工作台与微信监控已停止。再次双击“启动整合工作台”即可打开。');$('#connection').textContent='已停止';}
};

document.addEventListener('click',async event=>{
  const navigation=event.target.closest('[data-view]');
  const button=event.target.closest('[data-action]');
  try {if(navigation)await navigate(navigation.dataset.view);else if(button&&!button.disabled)await actions[button.dataset.action]?.(button);}
  catch(error){toast(error.message);}
});
document.addEventListener('change',event=>{
  if(event.target.matches('[data-message]')) {const id=Number(event.target.dataset.message);event.target.checked?selected.add(id):selected.delete(id);$('#selectedCount').textContent=selected.size;}
});
$('#recordForm').addEventListener('submit',async event=>{
  event.preventDefault();if(saving||!modalSave)return;saving=true;$('#saveButton').disabled=true;$('#formError').textContent='';
  try {await modalSave();saving=false;closeModal();await loadInbox();await loadUnified(view);render();toast('已确认保存');}
  catch(error){$('#formError').textContent=error.message;}
  finally {saving=false;$('#saveButton').disabled=false;}
});
$('#importFile').addEventListener('change',async event=>{
  const file=event.target.files[0];if(!file)return;
  try {if(file.size>3900000)throw new Error('文件超过 3.9 MB。');const contents=JSON.parse((await file.text()).replace(/^\uFEFF/,''));if(!confirm('导入会追加原工作台的业务记录，重复编号会整批拒绝。继续导入？'))return;const r=await api('/api/import',{revision,data:contents});accept(r);render();toast(`已导入 ${r.imported} 条记录`);}
  catch(error){toast(error.message);}finally{event.target.value='';}
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape')closeModal();
  if(event.key==='Tab'&&$('#modalBackdrop').classList.contains('open')) {
    const nodes=[...$('#modalBackdrop').querySelectorAll('button:not([disabled]),input,textarea,select')];
    if(event.shiftKey&&document.activeElement===nodes[0]){event.preventDefault();nodes.at(-1).focus();}
    else if(!event.shiftKey&&document.activeElement===nodes.at(-1)){event.preventDefault();nodes[0].focus();}
  }
});
window.addEventListener('hashchange',()=>navigate(location.hash.slice(1)).catch(e=>toast(e.message)));
// 轮询仅提示新消息，不刷新编辑中的表单或改变当前台账版本。
setInterval(async()=>{try{const r=await api('/api/inbox?status=pending&page=1');$('#inboxBadge').textContent=r.pending;if(view==='inbox'&&r.pending!==inbox.pending)$('#connection').textContent='收件箱有变化，点击刷新消息';}catch{$('#connection').textContent='连接中断，请确认本地服务仍运行';}},15000);
registerUnified();
navigate(location.hash.slice(1)||'today').catch(error=>{$('#main').innerHTML=empty(error.message);$('#connection').textContent='连接失败';});
