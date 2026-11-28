'use strict';
const hwLive={status:null,view:null,history:null,selected:'',authorized:false,scenario:'normal',loading:false,rawOpen:false};
async function loadHoneywell(){
  if(hwLive.loading)return;hwLive.loading=true;
  try{
    hwLive.status=await api('/honeywell-lab/status');
    if(hwLive.status.enabled){
      hwLive.view=await api('/honeywell-lab/points');hwLive.status=hwLive.view.status;
      if(!hwLive.selected)hwLive.selected=hwLive.view.points[0]?.id||'';
      if(hwLive.selected)hwLive.history=await api('/honeywell-lab/history?point_id='+encodeURIComponent(hwLive.selected)+'&limit=200');
    }
    if(app.tab==='honeywell-live')render();
  }finally{hwLive.loading=false;}
}
function renderHoneywell(){
  const s=hwLive.status,v=hwLive.view;
  const head=pageHead('Honeywell 模拟工况','独立多协议监控 · 复用 ECM 资产与历史记录',btn('刷新','hw-refresh'));
  const banner='<section class="card opc-test-banner"><h2>SIMULATED · 本机实验数据</h2><p>五类业务测点用于验证平台功能。现场物理点位、单位、阀门角色及地址均未验证；真实 Honeywell 通信 BLOCKED。</p></section>';
  if(!s?.enabled)return head+banner+'<section class="card"><h2>尚未启动隔离实验</h2><p>请使用 Honeywell 独立实验入口。现有工程数据保留在原服务中。</p></section>';
  const selected=v.points.find(p=>p.id===hwLive.selected);
  return head+banner+`<section class="card"><h2>${esc(opcStates[s.state]||s.state)}</h2><p id="hwState" data-state="${esc(s.state)}">${esc(s.state)} · ${esc(s.error)}</p><p>数据源 <code>${esc(s.source_id)}</code> · honeywell_sim · ${esc(s.period_seconds)} 秒 / 次</p><label class="checkbox"><input id="hwConfirm" type="checkbox" ${hwLive.authorized?'checked':''}>确认仅采集本机模拟数据</label><div class="toolbar">${btn('开始模拟采集','hw-start','','primary')}${btn('停止模拟采集','hw-stop')}</div><div class="field"><label for="hwScenario">模拟故障场景</label><select id="hwScenario">${[['normal','正常动态值 / 恢复'],['zero','零值与 False'],['point_failure','冷水阀测点失效'],['uncertain','质量待核对'],['freeze','数据停止更新'],['timeout','模拟读取超时'],['disconnect','模拟通信中断']].map(([key,label])=>`<option value="${key}" ${hwLive.scenario===key?'selected':''}>${label}</option>`).join('')}</select></div>${btn('应用模拟场景','hw-scenario')}</section>
  <section class="card"><h2>工程配置树 · 实验身份</h2><p>BNA-2CS 模拟配置 → 实验通道 → XL50A-UPC 模拟配置 → ${esc(v.device.name)}</p><p>现场型号、连接关系和物理设备身份 UNVERIFIED。</p><div class="toolbar">${v.points.map(p=>btn(p.name,'hw-select',p.id,p.id===hwLive.selected?'primary':'')).join('')}</div></section>
  <section class="card"><h2>五类业务测点</h2>${table(['测点 / 类型','当前值 / 质量','源时间 / 接收时间','来源 / 验证状态','操作'],v.points.map(p=>{const r=v.current[p.id];return `<tr data-hw-point="${esc(p.id)}"><td>${esc(p.name)}<br>${esc(p.mapping.raw_type)}</td><td><strong data-hw-value="${esc(p.id)}">${r.value===null?'暂无有效数据':esc(p.mapping.raw_type==='Boolean'?String(r.reading.raw_value):Number(r.value).toFixed(3))}</strong><br>${pill(r.quality)}<br>${esc(r.error)}</td><td>${opcTime(r.source_timestamp)}<br>${opcTime(r.ingested_at)}</td><td>SIMULATED<br>单位 / 角色 UNVERIFIED<br>原始质量码：未提供<br>服务器时间：未提供</td><td>${btn('查看测点及趋势','hw-select',p.id)}</td></tr>`;}))}</section>
  <section class="card" id="hwDetail"><h2>${esc(selected?.name)} · 测点详情</h2><p><code>${esc(selected?.id)}</code><br>映射 ${esc(selected?.mapping.mapping_id)} · v${esc(selected?.mapping_version)}</p><p>实际 Honeywell 地址：UNVERIFIED · 模拟分类不等于物理点位。</p><pre class="profile-json">${esc(JSON.stringify(selected?.mapping,null,2))}</pre></section>
  <section class="card" id="hwHistory"><h2>${esc(selected?.name)} · 模拟历史趋势</h2>${opcChart(hwLive.history,'Honeywell 模拟历史趋势')}<details id="hwRawPanel" ${hwLive.rawOpen?'open':''}><summary>采样原值、时间与转换证据</summary><pre class="profile-json">${esc(JSON.stringify((hwLive.history?.items||[]).slice(-10),null,2))}</pre></details></section>`;
}
discoveryPages['honeywell-live']=renderHoneywell;
Object.assign(actions,{
  async 'hw-refresh'(){await loadHoneywell();},
  async 'hw-start'(){if(!hwLive.authorized)throw new Error('请确认本机模拟数据');await api('/honeywell-lab/start',{confirm:true});await loadHoneywell();},
  async 'hw-stop'(){await api('/honeywell-lab/stop',{});await loadHoneywell();},
  async 'hw-scenario'(){await api('/honeywell-lab/scenario',{scenario:hwLive.scenario});await loadHoneywell();},
  async 'hw-select'(id){hwLive.selected=id;await loadHoneywell();$('#hwHistory')?.scrollIntoView();},
});
document.addEventListener('change',e=>{if(e.target.id==='hwConfirm')hwLive.authorized=e.target.checked;if(e.target.id==='hwScenario')hwLive.scenario=e.target.value;});
document.addEventListener('toggle',e=>{if(e.target.id==='hwRawPanel')hwLive.rawOpen=e.target.open;},true);
document.addEventListener('click',async e=>{if(e.target.closest('[data-tab="honeywell-live"]')){try{await loadHoneywell();}catch(error){notice(error.message,true);}}});
setInterval(()=>{if(app.tab==='honeywell-live'&&!document.hidden)loadHoneywell().catch(error=>notice(error.message,true));},1000);
if(location.hash==='#honeywell-live'){app.tab='honeywell-live';loadHoneywell().catch(error=>notice(error.message,true));}
