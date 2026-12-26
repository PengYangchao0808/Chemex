const $ = id => document.getElementById(id);
const el = (parent, type, text, click) => {
  const out = document.createElement(type);
  out.textContent = text;
  if (click) out.onclick = click;
  parent.append(out);
  return out;
};
const showError = err => {
  $('error').textContent = String(err);
  $('error').hidden = false;
};
$('error').onclick = () => $('error').hidden = true;
async function api(action, body) {
  const res = await fetch('/api/snapshot/' + action, body && {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
  });
  const data = await res.json();
  if (!res.ok) throw Error(data.error);
  return data;
}
let queue, filtered, item, index, requested, sketch = '', ready = false, drafts = [];
const draw = smiles => {
  sketch = smiles || '';
  if (ready) $('editor').contentWindow.postMessage({type:'set-smiles', smiles:sketch},location.origin);
};
window.addEventListener('message', e => {
  if (e.origin !== location.origin || e.source !== $('editor').contentWindow) return;
  if (e.data.type === 'ketcher-ready') {ready=true; draw(sketch);}
  if (e.data.type === 'ketcher-error' || e.data.type === 'error') $('message').textContent = e.data.message;
  if (e.data.type === 'smiles') {
    const d = drafts.find(it=>it.id===e.data.id);
    if (d && e.data.smiles && !e.data.smiles.includes('>')) d.input.value=e.data.smiles;
  }
});
function filter() {
  const term = $('search').value.trim().toLowerCase();
  const origin = $('origin').value;
  filtered = queue.items.filter(r => {
    const p=queue.papers[r.paper];
    return (!$('paper').value || r.paper === $('paper').value)
      && (!origin || (origin === 'draft' ? r.draft : r.origin===origin))
      && (!$('flag').value || r.flags.includes($('flag').value))
      && [p.doi,p.title,r.id].join(' ').toLowerCase().includes(term);
  });
  $('count').textContent=filtered.length+' 条 · '+new Set(filtered.map(r=>r.paper)).size+' 篇';
  $('queue').replaceChildren();
  more();
}
function more() {
  const start=$('queue').children.length;
  for(const r of filtered.slice(start,start+50)){
    const title = [r.id,r.draft?'草稿':'',r.draft_yield || r.yield_raw,r.verdict].filter(Boolean).join(' · ');
    const b=el($('queue'),'button',title,()=>select(r).catch(showError));
    b.dataset.id=r.id;
    b.classList.toggle('on', r.id===item?.id);
  }
  $('more').hidden=$('queue').children.length>=filtered.length;
}
function view(n, full=false){
  index=n;
  const v=item.views[n];
  for(const [i,b] of [...$('refs').children].entries()) b.classList.toggle('on',i===n);
  for(const id of ['crop','full','zoom','pdf']) $(id).hidden=!v;
  $('quote').textContent=v ? v.quote || v.headings.join(' / ') : '缺原图定位，须先补证据。';
  $('save').disabled=!v;
  if(!v)return;
  $('pdf').href='/documents/'+encodeURIComponent(v.doc_id)+'#page='+v.page;
  $('crop').src='/api/snapshot/crop?'+new URLSearchParams({id:item.id,index:n,full:full?1:0});
  $('full').onclick=()=>view(n,!full);
}
$('zoom').onclick=()=>$('preview').classList.toggle('zoom');
$('crop').onerror=()=>showError('未能读取原文。请检查 PDF 目录和文件哈希。');
function compare(box,label,s){
  if (s) el(box,'button',label+'　'+s,()=>draw(s));
  else el(box,'p',label+'　无结构');
}
function slot(participant,role,idx,box,r){
  const x=participant;
  const id=crypto.randomUUID();
  const label=x.label || (role+(idx+1));
  const group=el(box,'details','');
  el(group,'summary',(role==='reactants'?'底物 ':'产物 ')+label);
  group.open=true;
  const source=item.source[role]?.[idx];
  if(source) {
    compare(group,'快照',source.smiles);
    for(const v of item.versions[source.cid] || []) {
      if(v.version!==source.version) compare(group,'候选 '+v.version.slice(0,7),v.smiles);
    }
  }
  if(r.draft) compare(group,'宿主',x.smiles);
  const input=el(group,'input','');
  input.value=x.smiles||'';
  input.placeholder='待核 SMILES';
  input.setAttribute('aria-label',label+' 待核 SMILES');
  el(group,'button','从 Ketcher 读取此槽位',()=>$('editor').contentWindow.postMessage({type:'get-smiles',id},location.origin));
  const cid=item.draft?.record?.[role==='products'?'product_cids':'reactant_cids']?.[idx] ||
    'c'+(drafts.length+1);
  drafts.push({role,id,input,cid,label,scope:x.scope||x.stereo_scope||null});
}
async function select(r){
  requested=r.id;
  $('review').disabled=$('save').disabled=true;
  const detail=await api('detail?id='+encodeURIComponent(r.id));
  if(requested!==r.id)return;
  item=detail; drafts=[];
  for(const b of $('queue').children)b.classList.toggle('on',b.dataset.id===r.id);
  $('error').hidden=true;
  const s=item.source, u=item.draft;
  $('key').textContent=r.id;
  $('title').textContent=queue.papers[r.paper].title;
  $('gate').textContent=(item.m4_frozen?'M4 冻结或尚无草稿，仅预览':'人工复核已开放')+
    ' · '+(item.verdict || '待核')+' · r'+item.revision;
  $('review').disabled=item.m4_frozen;
  $('smiles').value=item.reviewed?.structure?.reaction_smiles ||
    (u ? u.reactant_smiles.join('.')+'>>'+u.product_smiles_list.join('.') : '');
  $('reason').value='';
  $('conditions').value=(u||s).conditions?.conditions_raw||'';
  $('notes').value=u?.record?.notes||s.inference||'';
  $('yield').value=(u||s).yield_raw||'';
  $('refs').replaceChildren();
  item.views.forEach((v,i)=>{
    const doc=item.documents.find(d=>d.doc===v.doc_id);
    el($('refs'),'button',(v.kind==='evidence'?'证据':'导航')+' · '+doc.role+' p.'+v.page,()=>view(i));
  });
  view(0);
  const box=$('details');box.replaceChildren();
  el(box,'p',[s.outcome,s.yield_raw,s.exact||s.all_centers_exact?'中心匹配':'',s.mass && 'HRMS '+s.mass].filter(Boolean).join(' · '));
  el(box,'p',r.flags.join(' / '));
  if(s.inference)el(box,'p',s.inference);
  if(u) el(box,'p','宿主草稿 · '+[u.reaction_outcome,u.yield_raw,u.stereo_scope,u.hrms_status,...(u.pass2_triggers||[])].filter(Boolean).join(' · '));
  for(const role of ['reactants','products']){
    const side=u?.participants?.[role==='reactants'?'from':'to'] || s[role] || [];
    side.forEach((x,i)=>slot(x,role,i,box,r));
    if(!side.length)el(box,'button','补充缺失'+(role==='products'?'产物':'底物'),()=>slot({},role,0,box,r));
  }
  for (const h of item.history){
    const group=el(box,'details','');
    el(group,'summary','历史 '+h.source+' · '+h.old_id+' · '+h.reason);
    for(const role of ['reactants','products','mapping'])
      (h.original?.[role]||[]).forEach((s,i)=>compare(group,role+' '+(h.original_labels?.[role]?.[i]||i+1),s));
  }
  draw(drafts.find(x=>x.role==='products')?.input.value||drafts[0]?.input.value);
  for(const id of ['title','key']) $(id).parentElement.scrollTop=0;
  history.replaceState(null,'','/snapshot?id='+encodeURIComponent(item.id));
}
$('save').onclick=()=>{
  const v=item.views[index], r=queue.items.find(x=>x.id===item.id);
  if(!v || (!v.bbox&&!v.quote))return showError('请先选择有坐标或引文的原文证据');
  if(!confirm('确认已查看当前原图、条件、脚注和各槽位。导出后仍须逐项核对证据。'))return;
  const evidence=[{doc_id:v.doc_id,page:v.page,...(v.bbox?{bbox:v.bbox}:{quote:v.quote})}];
  const itemData={id:r.local_id,conditions:{conditions_raw:$('conditions').value},yield_raw:$('yield').value,
    notes:$('notes').value,evidence,outcome:item.draft?.reaction_outcome||item.source.outcome,
    stereo_scope:item.draft?.stereo_scope||item.source.stereo_scope||null,
    reactant_cids:[],product_cids:[]};
  const patch={paper_id:r.paper,revision:item.paper_revision,compounds:[],items:[itemData]};
  for(const d of drafts){
    const smiles=d.input.value.trim();
    if(!smiles||smiles.includes('>'))return showError('请补齐单个化合物的结构');
    const prev=patch.compounds.find(x=>x.cid===d.cid);
    if(prev && prev.smiles!==smiles)return showError('同一编号有结构冲突，须调和版本');
    if(!prev)patch.compounds.push({cid:d.cid,label:d.label,smiles,stereo_scope:d.scope,evidence});
    itemData[d.role==='products'?'product_cids':'reactant_cids'].push(d.cid);
  }
  const link=document.createElement('a');
  link.href=URL.createObjectURL(new Blob([JSON.stringify(patch,null,2)],{type:'application/json'}));
  link.download=r.paper+'-'+r.local_id+'.json';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
};
async function verdict(action){
  if(item.m4_frozen || !confirm('为 '+item.id+' 追加人工审核事件？'))return;
  const rid=item.id;
  $('review').disabled=true;
  try{
    const body={id:rid,snapshot:item.snapshot,unit_hash:item.unit_hash,expected_revision:item.revision,
      verdict:action,reviewer:$('reviewer').value,reason:$('reason').value,reaction_smiles:$('smiles').value};
    const result=await api('verdict',body);
    const r=queue.items.find(r=>r.id===rid); r.verdict=result.verdict;
    if(requested===rid)await select(r);
    filter();
  }catch(e){if(requested===rid)$('review').disabled=false;showError(e);}
}
$('accept').onclick=()=>verdict('CONFIRMED');
$('reject').onclick=()=>verdict('REJECTED');
$('more').onclick=more;
for(const id of ['origin','flag','paper','search'])$(id).oninput=filter;
async function init(){
  queue=await api('queue');
  $('batch').textContent='快照 '+queue.snapshot.slice(0,12)+' · '+Object.keys(queue.papers).length+' 篇 · '+queue.items.length+' 条';
  for(const p of Object.values(queue.papers))$('paper').add(new Option(p.paper+' '+p.title,p.paper));
  const flags=queue.items.flatMap(r=>r.flags);
  for(const flag of [...new Set(flags)].sort())$('flag').add(new Option(flag+' · '+flags.filter(x=>x===flag).length,flag));
  const q=new URLSearchParams(location.search);
  for(const id of ['flag','paper','origin'])if(q.has(id))$(id).value=q.get(id);
  filter();
  const first=filtered.find(r=>r.id===q.get('id'))||filtered[0];
  if(first)await select(first);
}
init().catch(showError);

