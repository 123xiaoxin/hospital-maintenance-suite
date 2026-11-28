'use strict';
const hwEng={projects:[],project:'',tree:null,points:[],display:'',detail:null,content:'',filename:'',preview:null,filter:''};
const heBase='/honeywell-engineering';
async function loadHwEngineering(){
  hwEng.projects=(await api(heBase+'/projects')).items;
  if(!hwEng.project)hwEng.project=hwEng.projects.find(p=>p.statistics.definitions>0)?.id||hwEng.projects[0]?.id||'';
  if(hwEng.project){hwEng.tree=await api(`${heBase}/projects/${hwEng.project}/tree`);await loadHwPoints();}
}
async function loadHwPoints(){hwEng.points=(await api(`${heBase}/projects/${hwEng.project}/points`+(hwEng.display?'?display_id='+encodeURIComponent(hwEng.display):''))).items;}
function hwEngineeringRows(){
  const q=hwEng.filter.toLowerCase(), rows=hwEng.points.filter(p=>p.logical_name.toLowerCase().includes(q));
  return `<p>${rows.length} 个匹配逻辑点；每次显示前 200 项，可输入点名筛选。</p>`+table(['逻辑点名','原始工程类型','证据层次','当前值','操作'],rows.slice(0,200).map(p=>`<tr data-he-point="${esc(p.point_id)}"><td>${esc(p.logical_name)}</td><td>${esc(p.raw_type)}</td><td>${esc(p.evidence_level)}</td><td>暂无数据</td><td>${btn('来源与关联','he-point',p.point_id)}</td></tr>`));
}
function heControllerTree(t){
  const channels=t.nodes.filter(n=>n.engineering_kind==='channel'),controllers=t.nodes.filter(n=>n.engineering_kind==='controller');
  return channels.map(c=>`<details open><summary>${esc(c.name)} · 工程配置</summary><div class="toolbar">${controllers.filter(n=>t.relationships.some(r=>r.source_id===c.id&&r.target_id===n.id)).map(n=>btn(esc(n.name)+' · '+t.relationships.filter(r=>r.source_id===n.id&&r.relation_type==='has_point').length+' 点','he-display',n.id,n.id===hwEng.display?'primary':'')).join('')}</div></details>`).join('')||'<p>此画面副本没有可确认归属的控制器配置。</p>';
}
function renderHwEngineering(){
  const t=hwEng.tree,p=hwEng.preview,d=hwEng.detail;
  const head=pageHead('Honeywell 工程资产','真实备份 · 离线配置与静态引用',btn('刷新','he-refresh'));
  const banner='<section class="card opc-test-banner"><h2>OFFLINE_ENGINEERING · 无现场采样</h2><p>画面文字、逻辑点定义、控制器配置与物理设备身份分别保留。实际单位、解码、物理角色和通信地址 UNVERIFIED。原始脚本仅作证据，不执行。</p></section>';
  const uploader=`<section class="card"><h2>预览并导入工程候选</h2><p>选择本机分析工具生成的目录 JSON。提交仅开放于隔离 H2 实验库。</p><label for="heFile">工程候选文件</label><input id="heFile" type="file" accept=".json"><p>${esc(hwEng.filename)}</p>${btn('预览离线工程','he-preview')}${p?`<div id="hePreview"><p>来源 ${esc(p.source_key)} · 摘要 ${esc(p.canonical_sha256)}</p><pre class="profile-json">${esc(JSON.stringify(p.statistics,null,2))}</pre><details><summary>预览来源证据样本</summary><pre class="profile-json">${esc(JSON.stringify(p.evidence_examples,null,2))}</pre></details><label><input type="checkbox" id="heConfirm">核对来源后，确认只向实验库提交离线资产</label>${btn('确认导入','he-commit','','primary')}</div>`:''}</section>`;
  if(!t)return head+banner+uploader+'<section class="card"><h2>尚无已导入工程</h2><p>运行 H2 独立入口后导入目录候选。</p></section>';
  const displays=t.nodes.filter(n=>n.engineering_kind==='display'),controllers=t.nodes.filter(n=>n.engineering_kind==='controller');
  const selected=displays.find(n=>n.id===hwEng.display),raw=selected?t.displays.find(v=>v.file===selected.external_id.slice('display:'.length)):null;
  return head+banner+uploader+`<section class="card"><h2>来源版本</h2><div class="toolbar">${hwEng.projects.map(v=>btn(esc(v.source_key),'he-project',v.id,v.id===hwEng.project?'primary':'')).join('')}</div><p>${esc(t.project.source_version)}</p><pre class="profile-json">${esc(JSON.stringify(t.project.statistics,null,2))}</pre></section>
  <section class="card" id="heTree"><h2>离线工程树</h2><p>数据源 → C-Bus 配置 → 控制器配置 → 工程逻辑点；画面候选通过静态引用关联点位。</p>${heControllerTree(t)}<details><summary>控制器原始配置 ${controllers.length} 项（物理型号未验证）</summary><pre class="profile-json">${esc(JSON.stringify(t.controllers,null,2))}</pre></details><details open><summary>画面与设备候选 ${displays.length} 项</summary><div class="toolbar">${btn('全部逻辑点','he-display','')}${displays.map(n=>btn(esc(n.name),'he-display',n.id,n.id===hwEng.display?'primary':'')).join('')}</div></details></section>
  ${raw?`<section class="card" id="heDisplay"><h2>${esc(selected.name)}</h2><p>文件 SHA256：${esc(raw.sha256)}</p><p>格式：${esc(raw.format)}；对象激活条件 UNVERIFIED。</p><details><summary>画面文字、组件引用和静态脚本证据</summary><pre class="profile-json">${esc(JSON.stringify({labels:raw.labels,references:raw.references,scripts:raw.scripts,unknowns:raw.unknowns},null,2))}</pre></details></section>`:''}
  <section class="card"><h2>关联逻辑点 ${hwEng.points.length} 项</h2><label for="heFilter">按原始逻辑点名筛选</label><input id="heFilter" value="${esc(hwEng.filter)}"><div id="heRows">${hwEngineeringRows()}</div></section>
  ${d?`<section class="card" id="heDetail"><h2>${esc(d.point.name)} · 原始来源</h2><p>当前值：暂无数据 · 单位与物理角色 UNVERIFIED</p><p>映射 ID：${esc(d.point.mapping.mapping_id)}</p><pre class="profile-json">${esc(JSON.stringify(d.point.mapping,null,2))}</pre><h3>画面关联与人工审核</h3>${d.bindings.map(b=>`<details><summary>${esc(b.raw_binding.object_hint)} · ${esc(b.raw_binding.property)} · ${esc(b.review_status)}</summary><pre class="profile-json">${esc(JSON.stringify(b,null,2))}</pre>${btn('审核静态引用','he-review',b.id)}</details>`).join('')}</section>`:''}`;
}
discoveryPages['honeywell-engineering']=renderHwEngineering;
Object.assign(actions,{
  async 'he-refresh'(){await loadHwEngineering();render();},
  async 'he-project'(id){hwEng.project=id;hwEng.display='';hwEng.detail=null;hwEng.filter='';await loadHwEngineering();render();},
  async 'he-display'(id){hwEng.display=id;hwEng.detail=null;hwEng.filter='';await loadHwPoints();render();},
  async 'he-point'(id){hwEng.detail=await api(`${heBase}/projects/${hwEng.project}/points/${id}`);render();$('#heDetail').scrollIntoView();},
  async 'he-preview'(){if(!hwEng.content)throw new Error('请选择工程候选 JSON');hwEng.preview=await api(heBase+'/import/preview',{content:hwEng.content});render();notice('预览完成，未修改数据库');},
  async 'he-commit'(){if(!hwEng.preview||!$('#heConfirm')?.checked)throw new Error('请核对预览并勾选确认');const p=hwEng.preview,r=await api(heBase+'/import/commit',{preview_id:p.preview_id,expected_sha256:p.canonical_sha256,confirm:true});hwEng.project=r.project_id;hwEng.preview=null;hwEng.display='';hwEng.detail=null;await loadHwEngineering();await reload();render();notice(r.already_committed?'相同工程已存在，未新增重复资产':'离线工程已建档，未生成任何采样');},
  'he-review'(id){edit('人工审核静态引用',select('status','审核结果',[['REVIEWED','静态引用已核对'],['REJECTED','引用不适用']],'REVIEWED',true)+input('reviewer','审核人','',true)+area('evidence','依据（文件、位置及核对结果）','',true),async f=>{await api(`${heBase}/projects/${hwEng.project}/links`,{binding_id:id,...Object.fromEntries(f),evidence:evidenceInput(f.get('evidence'))});hwEng.detail=await api(`${heBase}/projects/${hwEng.project}/points/${hwEng.detail.point.id}`);});},
});
document.addEventListener('click',async e=>{if(e.target.closest('[data-tab="honeywell-engineering"]')){try{await loadHwEngineering();render();}catch(error){notice(error.message,true);}}});
document.addEventListener('change',async e=>{if(e.target.id==='heFile'){hwEng.preview=null;try{const f=e.target.files[0];if(!f)return;if(f.size>18_000_000)throw new Error('工程候选超过 18 MB');hwEng.content=new TextDecoder('utf-8',{fatal:true}).decode(await f.arrayBuffer());hwEng.filename=f.name;render();}catch(error){hwEng.content='';notice(error.message,true);}}});
document.addEventListener('input',e=>{if(e.target.id==='heFilter'){hwEng.filter=e.target.value;$('#heRows').innerHTML=hwEngineeringRows();}});
if(location.hash==='#honeywell-engineering'){app.tab='honeywell-engineering';loadHwEngineering().then(render).catch(error=>notice(error.message,true));}
