"use strict";
const $ = selector => document.querySelector(selector);
const page = $("article"), notice = $("#notice");
let session, selected, current, timer, view="desk", epoch=0, writing=false, books=[], stats={}, requestMs=0;
let pendingSave, dirtyDoc=false, activeFile="", closedJob, lastJob;
const cache=new Map(), documents=new Map(), reads=new Map();
const title={desk:"书桌",proposal:"开书建议",documents:"设定与大纲",writing:"创作与审阅",metrics:"运行性能",new:"新建作品"};
const label = {
  recheck:"重新核验", planning:"规划", drafting:"正文", revision:"改稿", proposal:"开书提案", revise:"修订提案",
  queued:"待启动", waiting:"等待名额", checking:"审批中", running:"生成中", saving:"正在保存",
  awaiting_gate:"核验中", awaiting_author:"等待补充", awaiting_review:"待审阅", approved:"已通过",
  changes_requested:"待修改", blocked:"需要补充", cancelled:"已取消", cancelling:"正在停止",
  interrupted:"已中断", check_failed:"核验未通过", failed:"未完成", rejected:"审批拒绝", done:"已完成",
  resolved:"作者已核对中断任务", unknown:"结果待作者核对", draft:"待确认", confirmed:"已确认", superseded:"已替代"
};
function el(parent, tag, text="", cls="") {
  const node=document.createElement(tag);
  node.textContent=text;
  node.className=cls;
  parent.append(node);
  return node;
}
function row(parent){return el(parent,"div","","action-row");}
function field(parent,title,value="",tag="textarea"){
  const node=el(el(parent,"label",title),tag);
  node.value=value;
  return node;
}

function action(parent,text,fn,cls=""){
  const btn=el(parent,"button",text,cls==="primary"?"primary-button":cls||"secondary-button");
  btn.type="button";
  btn.onclick=()=>perform(fn,btn);
  return btn;
}
function explain(e){
  notice.replaceChildren();
  el(notice,"span",e.message||"操作未完成，请刷新核对。");
  if(e.login){
    const a=el(notice,"a"," 在新窗口登录 ");
    a.href="/";a.target="_blank";a.rel="noopener";
  }
  if(e.login||e.refreshSession){
    action(notice,"恢复会话",async()=>{
      await authenticate();
      if(!page.childElementCount)await go(selected);
      else el(notice,"span","会话已更新，请核对内容后再操作。");
    });
  }
  notice.scrollIntoView({block:"nearest"});
}
async function perform(fn,btn){
  if(btn)btn.disabled=true;
  notice.replaceChildren();
  try{await fn();}
  catch(e){explain(e);}
  finally{if(btn)btn.disabled=false;}
}
async function request(path,body,zip){
  const opts={cache:"no-store",redirect:"manual"};
  if(body!==undefined){
    opts.method="POST";
    opts.headers={"Content-Type":"application/json","X-Pipeline-Session":session,"Idempotency-Key":crypto.randomUUID()};
    opts.body=JSON.stringify(body);
    if(path.endsWith("/opening")&&new Blob([opts.body]).size<60000)opts.keepalive=true;
  }
  let res;
  const start=performance.now();
  try{res=await fetch("/api/pipeline/"+path,opts);}
  catch{throw Error("连接中断，请刷新核对任务，避免重复提交。");}
  requestMs=Math.round(performance.now()-start);
  const type=res.headers.get("content-type")||"";
  if(res.type==="opaqueredirect"||res.status===401||(res.ok&&type.includes("text/html"))){
    cache.clear();documents.clear();
    throw Object.assign(Error("请重新登录。输入仍保留在本页。"),{login:true});
  }
  if(zip&&res.ok&&type.includes("application/zip"))return res.blob();
  if(!type.includes("application/json"))throw Error("服务暂不可用。");
  const data=await res.json();
  if(res.status===403&&data.refresh_session)
    throw Object.assign(Error("会话已更新。请先恢复会话。"),{refreshSession:true});
  if(!res.ok||zip)throw Error(data.error||"无法取得所选版本。");
  return data;
}
function api(path,body,zip=false){
  if(body!==undefined||zip)return request(path,body,zip);
  if(!reads.has(path)){
    const task=request(path).finally(()=>{if(reads.get(path)===task)reads.delete(path);});
    reads.set(path,task);
  }
  return reads.get(path);
}
function remember(map,key,value,limit){
  map.delete(key);
  if(map.size>=limit)map.delete(map.keys().next().value);
  map.set(key,value);
}
function updateStats(data){
  stats=data;
  $("#stats").textContent="运行 "+stats.running+" / 2　排队 "+stats.waiting;
  $("#stats").disabled=false;
}
async function authenticate(){
  const info=await api("bootstrap");
  if(info.role!=="guest"||!info.session)throw Error("无法确认身份。");
  if(session!==info.session){cache.clear();documents.clear();}
  session=info.session;
  books=info.books;
  updateStats(info.metrics);
  $("#online-label").textContent=info.shared?"共享书桌 · 已连接":"朋友书桌 · 已连接";
  $("#online-dot").classList.add("online");
  $("#new").disabled=false;
  shelf();
}
function shelf(){
  const picker=$("#top-book-picker"),list=$("#book-list");
  picker.replaceChildren();list.replaceChildren();
  picker.hidden=!books.length;
  for(const b of books){
    el(picker,"option",b.title).value=b.id;
    const btn=action(list,b.title,()=>go(b.id),"shelf-book");
    btn.classList.toggle("chosen",b.id===selected);
  }
  if(selected)picker.value=selected;
}
function header(){
  $("#page-title").textContent=title[view];
  $("#context").textContent=(view==="desk"||view==="new"||view==="metrics")?"PENZHEN / 共享书桌":
    (books.find(b=>b.id===selected)?.title||"书桌");
  for(const btn of document.querySelectorAll("nav button"))btn.classList.toggle("active",btn.dataset.view===view);
}
async function flush(){
  if(pendingSave)await pendingSave.flush();
}
function unsavedBook(){
  return view==="new"&&Array.from(page.querySelectorAll(".create-form input, .create-form textarea"))
    .some(node=>node.value.trim());
}
async function go(id,section,force=false,afterWrite=false){
  if(writing&&!afterWrite){shelf();return;}
  if(!afterWrite&&unsavedBook()&&!confirm("作品还没有创建，放弃已填写的书名和想法？")){shelf();return;}
  if(current?.busy&&!afterWrite)cache.delete(current.book.id);
  if(dirtyDoc&&!afterWrite&&!confirm("当前文档有未保存的修改，放弃修改并离开？")){shelf();return;}
  if(!afterWrite)await flush();
  if(view!==section&&!afterWrite)activeFile="";
  dirtyDoc=false;pendingSave=null;
  clearTimeout(timer);
  const seq=++epoch;
  if(force){
    cache.clear();documents.clear();reads.clear();
    await authenticate();
    if(seq!==epoch)return;
  }
  if(!books.some(b=>b.id===id))id=books[0]?.id;
  if(id!==selected)activeFile="";
  selected=id;
  shelf();
  view=section||"desk";
  current=null;
  $("#task-console").hidden=true;$("#show-console").hidden=true;
  header();
  $("main").scrollTop=0;
  page.replaceChildren();
  if(section==="metrics"){
    renderMetrics();
    const fresh=await api("metrics");
    if(seq===epoch){updateStats(fresh);renderMetrics();}
    return;
  }
  if(section==="new"||!id||section==="desk"){
    if(section==="new"||!books.length){view="new";header();create();}
    else renderDesk();
    return;
  }
  const entry=cache.get(id);
  let d=entry?.data;
  if(!d||entry.until<Date.now()){
    el(page,"p","正在打开作品…","muted");
    d=await api("books/"+id);
    if(seq!==epoch)return;
    if(!d.busy)remember(cache,id,{data:d,until:Date.now()+15000},10);
  }
  current=d;
  view=section||(d.writing_runs.length?"writing":"proposal");
  header();
  renderBook(d);
  drawConsole(d);
  if(d.busy&&d.job.state!=="unknown")watch(seq,id,0);
}
async function desk(id=selected){
  cache.delete(id);reads.clear();
  await go(id,view==="new"?undefined:view,false,true);
}
async function mutate(fn){
  if(writing)return;
  writing=true;
  try{
    await flush();
    await fn();
  }finally{writing=false;}
}
async function send(path,body={}){
  return mutate(async()=>{
    const item=await api(path,body);
    if(item.status==="queued")await api("writing-runs/"+item.id+"/execute",{});
    if(path.includes("writing-runs")){view="writing";activeFile="";}
    if(path.includes("/documents/"))dirtyDoc=false;
    await desk();
  });
}
function create(){
  const box=el(page,"section","","panel create-form");
  el(box,"h3","登记作品");
  const input=field(box,"书名","","input");
  input.maxLength=100;
  input.placeholder="给故事起一个名字";
  const idea=field(box,"创作想法（选填）");
  idea.maxLength=20000;
  idea.placeholder="写下主角、困境，或一句让你想继续读下去的话。";
  el(box,"p","创建后立即保存书名与想法。所有成员均可查看、修改和下载。","hint");
  action(box,"创建并保存",()=>mutate(async()=>{
    if(!input.value.trim())throw Error("请先填写书名。");
    const book=await api("books",{title:input.value,idea:idea.value});
    books.push(book);
    await go(book.id,"proposal",false,true);
  }),"primary");
  input.focus();
}
function renderDesk(){
  const head=el(page,"div","","section-head");
  el(head,"h3","共享作品 · "+books.length+" 本");
  action(head,"＋ 新建作品",()=>go(selected,"new"),"primary");
  const grid=el(page,"div","","shelf-grid");
  for(const b of books){
    const card=action(grid,"",()=>go(b.id),"book-card");
    el(card,"h4",b.title);
    el(card,"span","打开作品 →","book-card-open");
  }
  el(page,"p","所有成员均可编辑和下载全部书稿。提交 GitHub Issue 时请勿附带未公开的书稿或密钥。","hint");
}
function duration(ms){
  if(ms==null)return "—";
  return ms<1000?Math.round(ms)+" ms":(ms/1000).toFixed(1)+" 秒";
}
function renderMetrics(){
  page.replaceChildren();
  const box=el(page,"section","","panel");
  el(box,"h3","共享实例 · 性能与用量");
  const grid=el(box,"dl","","metrics");
  for(const [k,v] of [["运行中",stats.running+" / 2"],["等待名额",stats.waiting],["累计任务",stats.tasks],
    ["待核对任务",stats.unresolved],["审批次数",stats.checks],["审批 tokens",stats.approval_tokens],
    ["平均任务耗时",duration(stats.elapsed_ms)],["平均首事件",duration(stats.first_event_ms)],
    ["CLI tokens",stats.tokens],["最近请求耗时",duration(requestMs)]]){
    const cell=el(grid,"div");el(cell,"dt",k);el(cell,"dd",v);
  }
  el(box,"p","耗时从入队开始。任务耗时、首事件和 CLI 用量按启用记录后的 "+stats.samples+" 个已结束任务统计。","hint");
  el(box,"h3","审批结果");
  const labels={pass:"通过",reject:"拒绝",timeout:"超时",expired:"失效",invalid:"回复无效",too_long:"输入过长",unavailable:"网关异常"};
  for(const [key,value] of Object.entries(stats.decisions))
    el(box,"p",(labels[key]||"其他")+"　"+value.count+" 次　平均 "+duration(value.avg_ms));
}

function cancelJob(job){
  const type=job.id.startsWith("job-")?"proposal-jobs/":"writing-runs/";
  return send(type+job.id+"/cancel");
}
function drawConsole(d,open=false){
  const box=$("#task-console"),job=d.job,p=d.console;
  $("#show-console").hidden=!job;
  if(!job){box.hidden=true;lastJob=null;return;}
  if(open||lastJob!==job.id){
    closedJob=null;
    $("#task-console-toggle").textContent=!open&&!d.busy?"展开":"收起";
    box.classList.toggle("collapsed",!open&&!d.busy);
  }
  lastJob=job.id;
  box.hidden=closedJob===job.id;
  $("#task-console-title").textContent="CLI · "+(label[job.operation]||job.operation);
  $("#task-console-status").textContent=label[job.state]||job.state;
  $("#task-console-progress").hidden=!d.busy||job.state==="unknown";
  const stop=$("#task-console-stop");
  stop.hidden=!["waiting","checking","running"].includes(job.state);
  stop.onclick=()=>perform(()=>cancelJob(job),stop);
  const approval={pass:"通过",reject:"拒绝",invalid:"响应无效",timeout:"超时",expired:"已失效",unavailable:"不可用",too_long:"输入过长"};
  const lines=[job.created.slice(0,19).replace("T"," ")+"  "+(label[job.operation]||"任务")];
  if(p)lines.push(...p.lines);
  if(job.approval)lines.push("审批"+(approval[job.approval]||"已完成")+" · "+duration(job.latency_ms)+" · "+(job.usage??"—")+" tokens");
  lines.push("任务状态 · "+(label[job.state]||job.state));
  const output=$("#task-console-output");
  const follow=output.scrollHeight-output.scrollTop-output.clientHeight<28||open;
  output.textContent=lines.join("\n");
  if(follow)output.scrollTop=output.scrollHeight;
  $("#task-console-command").textContent=p?
    "耗时 "+duration(p.elapsed_ms)+"　首事件 "+duration(p.first_event_ms)+"　CLI "+(p.tokens??"—")+" tokens":
    "审批耗时 "+duration(job.latency_ms);
}
function watch(seq,id,n){
  clearTimeout(timer);
  if(n>=900){el(notice,"span","自动更新已暂停，请刷新查看。");return;}
  timer=setTimeout(async()=>{
    if(seq!==epoch)return;
    if(writing||document.hidden){watch(seq,id,n+1);return;}
    try{
      const next=await api("books/"+id+"/progress");
      if(seq!==epoch)return;
      if(writing){watch(seq,id,n+1);return;}
      updateStats(next.metrics);
      if(!next.busy||next.job.id!==current.job.id||next.job.state==="unknown"){
        cache.delete(id);
        await go(id,view);
        return;
      }
      Object.assign(current,next);
      drawConsole(current);
      const note=$("#running");
      if(note)note.textContent=label[next.job.operation]+" · "+label[next.job.state];
      watch(seq,id,n+1);
    }catch(e){
      if(seq!==epoch)return;
      explain(e);
      if(!e.login)watch(seq,id,n+1);
    }
  },2500);
}
function renderBook(d){
  page.replaceChildren();
  const base="books/"+d.book.id,p=d.latest_proposal,job=d.job;
  const runs=d.writing_runs.filter(r=>r.proposal_id===p?.id);
  const head=el(page,"div","","proposal-head");
  el(head,"h3",d.book.title);
  const actions=row(head);
  if(d.files){
    el(actions,"small",d.files+" 份书稿 · "+d.version.slice(0,8),"muted");
    action(actions,"下载书稿 ZIP",async()=>{
      const blob=await api(base+"/export?version="+d.version,undefined,true);
      const a=document.createElement("a");
      a.href=URL.createObjectURL(blob);a.download=d.book.title+".zip";a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    });
  }
  if(d.busy){
    const box=el(page,"section","","panel");
    el(box,"h3",label[job.operation]+" · "+label[job.state]).id="running";
    el(box,"p",job.state==="unknown"?"上次任务状态待作者核对。":"可在下方查看实时进度，也可以切换到其他作品。","muted");
    if(["waiting","checking","running"].includes(job.state))action(box,"取消任务",()=>cancelJob(job));
    return;
  }
  if(job&&job.state!=="done"){
    const hint={reject:"请调整创作要求后重新提交。",timeout:"审批超时。",invalid:"审批回复无效。",
      unavailable:"审批网关暂不可用。",expired:"版本或授权已变化。",too_long:"请缩短输入。"};
    el(page,"p",label[job.operation]+" · "+label[job.state]+"　"+(hint[job.approval]||"请核对任务记录。"),"notice");
  }
  if(view==="proposal")return renderProposal(base,p,runs.length,d.opening);
  const grid=el(page,"div","","documents-layout");
  const list=el(grid,"section","","panel documents-list-panel");
  const panel=el(grid,"section","","panel documents-editor-panel");
  const task=()=>{
    if(runs.length)renderRun(runs[0],base,runs,d.version,panel);
    else if(p?.status==="confirmed")action(panel,"开始规划",()=>send(base+"/writing-runs",{proposal_id:p.id}),"primary");
    else action(panel,"前往开书建议",()=>go(selected,"proposal"),"primary");
    if(d.writing_runs.length){
      const history=el(panel,"details");
      el(history,"summary","写作记录 · "+d.writing_runs.length);
      for(const r of d.writing_runs)el(history,"p",[r.created_at.slice(0,16).replace("T"," "),label[r.mode],r.target_chapters.join("、"),label[r.status]].join("　"));
    }
  };
  let fileSeq=0;
  async function choose(doc,btn){
    if(dirtyDoc&&!confirm("当前文档有未保存的修改，放弃修改？"))return;
    dirtyDoc=false;
    const order=++fileSeq;
    if(panel.getBoundingClientRect().top<$("main").getBoundingClientRect().top)
      panel.scrollIntoView({block:"start"});
    activeFile=doc?.path||"";
    list.querySelectorAll(".doc-file").forEach(b=>b.classList.toggle("on",b===btn));
    panel.replaceChildren();
    if(!doc){task();return;}
    const key=base+"/"+doc.path+"/"+doc.sha256+"/"+doc.version;
    const route=base+"/documents/",query="?path="+encodeURIComponent(doc.path);
    let data=documents.get(key);
    if(!data){
      el(panel,"p","正在打开文档…","muted");
      data=await Promise.all([api(route+"content"+query),api(route+"history"+query)]);
      if(data[0].sha256===doc.sha256)remember(documents,key,data,20);
    }
    if(order!==fileSeq||!panel.isConnected)return;
    edit(panel,base,doc.path,data);
  }
  const active=action(list,"当前创作任务",()=>choose(null,active),"doc-file");
  const groups=new Map();
  let initial;
  for(const doc of d.documents){
    const parts=doc.path.split("/"),name=parts.pop().replace(/\.md$/,""),groupName=parts.join(" / ");
    if(!groups.has(groupName)){
      const group=el(list,"details","","doc-group");
      group.open=true;
      el(group,"summary",groupName);
      groups.set(groupName,group);
    }
    const btn=action(groups.get(groupName),name,()=>choose(doc,btn),"doc-file");
    btn.title=doc.path;
    if(!initial||doc.path===activeFile)initial=btn;
  }
  if(!initial)el(list,"p","规划完成后在这里查看设定与大纲。","hint");
  if((view==="documents"||activeFile)&&initial)initial.click();
  else {active.classList.add("on");task();}
}

function autosave(base,box,status,collect){
  let timeout,dirty=false,saving;
  function mark(){
    dirty=true;
    status.textContent="待保存";
    clearTimeout(timeout);
    timeout=setTimeout(()=>flushHere().catch(explain),600);
  }
  async function flushHere(){
    clearTimeout(timeout);
    if(saving)await saving;
    if(!dirty)return;
    dirty=false;
    status.textContent="保存中…";
    const body=collect();
    saving=api(base+"/opening",body).then(result=>{
      cache.delete(base.slice(6));
      status.textContent=dirty?"待保存":"已保存 "+result.updated.slice(11,19);
    }).catch(e=>{
      dirty=true;
      status.textContent="保存失败，请重试";
      throw e;
    }).finally(()=>{saving=null;});
    await saving;
    if(dirty)await flushHere();
  }
  box.addEventListener("input",mark);
  pendingSave={flush:flushHere,dirty:()=>dirty||!!saving};
  return mark;
}
function renderProposal(base,p,hasRuns,opening){
  const box=el(page,"section","","panel proposal-draft");
  const top=el(box,"div","","section-head");
  el(top,"h3",p?"开书建议 · 第 "+p.version+" 版 · "+label[p.status]:"故事从哪里开始？");
  const save=el(top,"small",opening.updated?"已保存 "+opening.updated.slice(11,19):"已落盘","muted");
  if(!p){
    const idea=field(box,"创作想法",opening.idea);
    idea.maxLength=20000;idea.rows=8;
    idea.placeholder="写下主角、困境，或一句让你想继续读下去的话。";
    autosave(base,box,save,()=>({proposal_id:"",idea:idea.value,answers:[],instruction:""}));
    const bar=row(box);
    action(bar,"生成开书建议",()=>{
      if(!idea.value.trim())throw Error("请先写下创作想法。");
      return send(base+"/proposals",{idea:idea.value});
    },"primary");
    action(bar,"保存想法",flush);
    return;
  }
  const d=p.draft,answers=[];
  const topActions=row(box);
  const revision=field(box,"整体或定向修改要求",opening.instruction);
  revision.maxLength=4000;
  revision.rows=3;
  revision.placeholder="填写要求，或在下方划选一句话后引用到这里。";
  const values=()=>answers.map(fn=>fn()).filter(a=>a.answer.trim());
  const mark=autosave(base,box,save,()=>({proposal_id:p.id,idea:p.idea,answers:p.status==="confirmed"?p.answers:values(),instruction:revision.value}));
  const answerPath="proposals/"+p.id+"/answers";
  async function withAnswers(){
    const entries=values();
    if(p.status==="draft"&&entries.length&&entries.some(a=>p.answers.find(b=>b.question_id===a.question_id)?.answer!==a.answer))
      return (await api(answerPath,{answers:entries})).id;
    return p.id;
  }
  const revBar=row(box);
  action(revBar,"按要求修订提案",()=>mutate(async()=>{
    if(!revision.value.trim())throw Error("请填写修改要求。");
    const id=await withAnswers();
    await api(base+"/proposals/revise",{proposal_id:id,instruction:revision.value});
    await desk();
  }));
  el(revBar,"small","修订会调用模型。直接修改原文无需调用模型，保存后需重新确认。","muted");
  const original=el(box,"details");
  el(original,"summary","最初的创作想法");
  el(original,"p",p.idea);
  const content=el(box,"div","","opening-content");
  const dialog=$("#change"),input=$("#change-text");
  function change(fieldName,heading,text,from=0,to=text.length){
    $("#change-title").textContent="修改 · "+heading;
    $("#change-error").textContent="";
    input.value=text;
    dialog.showModal();input.focus();input.setSelectionRange(from,to);
    $("#quote-change").onclick=()=>{
      const quote="【"+heading+"】「"+text.slice(from,to)+"」\n修改要求：";
      if(revision.value.length+quote.length+2>4000){$("#change-error").textContent="引用后超过 4000 字，请缩短选段。";return;}
      revision.value+=(revision.value?"\n\n":"")+quote;
      dialog.close();mark();revision.focus();revision.scrollIntoView({block:"center"});
      revision.setSelectionRange(revision.value.length,revision.value.length);
    };
    const submit=$("#save-change");
    submit.onclick=async()=>{
      if(!input.value.trim()){ $("#change-error").textContent="请保留有效内容。";return; }
      if(input.value===text){dialog.close();return;}
      submit.disabled=true;
      try{
        await mutate(async()=>{
          await api("proposals/"+p.id+"/edit",{field:fieldName,value:input.value});
          dialog.close();
          await desk();
        });
      }catch(e){
        if(e.login||e.refreshSession||!dialog.open){dialog.close();explain(e);}
        else $("#change-error").textContent=e.message;
      }finally{submit.disabled=false;}
    };
  }
  function paragraph(name,heading,value){
    const group=el(content,"div","","passage");
    const b=action(group,"修改",()=>change(name,heading,value),"ghost-button");
    b.setAttribute("aria-label","修改"+heading);
    const text=el(group,"p",value);
    function selection(){
      const sel=getSelection();
      if(!sel||sel.isCollapsed||!text.contains(sel.anchorNode)||!text.contains(sel.focusNode))return;
      const range=sel.getRangeAt(0);
      if(range.startContainer!==text.firstChild||range.endContainer!==text.firstChild)return;
      const start=range.startOffset,end=range.endOffset;
      b.textContent="修改选文";
      b.onclick=()=>change(name,heading,value,start,end);
    }
    text.addEventListener("mouseup",selection);
    text.addEventListener("keyup",selection);
    text.addEventListener("touchend",()=>setTimeout(selection,120));
    text.addEventListener("pointerdown",()=>{
      b.textContent="修改";b.onclick=()=>change(name,heading,value);
    });
    text.tabIndex=0;
  }
  const section=t=>el(content,"h3",t);
  section("故事概述");paragraph("idea_summary","故事概述",d.idea_summary);
  d.directions.forEach((item,i)=>{
    section("方向 "+(i+1));
    for(const [key,t] of Object.entries({name:"名称",audience:"受众",genre:"题材",hook:"看点",why_it_fits:"适配理由",risks:"风险"})){
      el(content,"small",t,"muted");
      paragraph("directions."+i+"."+key,"方向 "+(i+1)+" · "+t,item[key]);
    }
  });
  for(const [key,t] of Object.entries({title_candidates:"候选书名",protagonist:"主角",core_conflict:"核心冲突",
    world_rules:"世界规则",opening_hook:"开篇",style:"风格",content_boundaries:"内容边界",assumptions:"创作假设"})){
    section(t);
    if(typeof d[key]==="string")paragraph(key,t,d[key]);
    else for(const [i,v] of Object.entries(d[key])){
      const sub={tone:"基调",pov:"视角",pacing:"节奏",chapter_hooks:"章末钩子",prose_notes:"文风"}[i];
      if(sub)el(content,"small",sub,"muted");
      paragraph(key+"."+i,sub||t,v);
    }
  }
  const questions=el(box,"div","","questions");
  el(questions,"h3","开书问答");
  for(const q of d.questions){
    const answer=opening.answers.find(a=>a.question_id===q.id)?.answer||"";
    if(p.status==="confirmed"){el(questions,"p",q.text+"\n"+answer);continue;}
    const fieldInput=field(questions,q.text,answer);
    fieldInput.maxLength=600;fieldInput.rows=2;
    answers.push(()=>({question_id:q.id,answer:fieldInput.value}));
    const opts=row(questions);
    for(const opt of q.options)action(opts,(opt===q.recommended?"推荐 · ":"")+opt,()=>{fieldInput.value=opt;mark();});
  }
  if(p.status==="draft"){
    action(topActions,"前往问答",()=>questions.scrollIntoView({block:"start"}));
    const controls=row(questions);
    action(controls,"保存回答",async()=>{
      if(!values().length)throw Error("请至少回答一个问题。");
      await send(answerPath,{answers:values()});
    });
    action(controls,"确认提案，未答项采纳推荐",()=>mutate(async()=>{
      const id=await withAnswers();
      await api("proposals/"+id+"/confirm",{accept_recommended:true});
      await desk();
    }),"primary");
  }else if(!hasRuns){
    action(topActions,"开始规划",()=>send(base+"/writing-runs",{proposal_id:p.id}),"primary");
  }else action(topActions,"查看创作任务",()=>go(selected,"writing"),"primary");
  action(topActions,"保存草稿",flush);
}
function renderRun(run,base,runs,version,parent){
  const box=el(parent,"section"),path="writing-runs/"+run.id;
  el(box,"h2",label[run.mode]+(run.target_chapters.length?" · 第 "+run.target_chapters.join("、")+" 章":""));
  el(box,"p",label[run.status]);
  if(run.stale){
    el(box,"p","书稿已经变化。重新核验会保留旧记录，不调用模型。核验后请重新审阅。");
    action(box,"核验当前版本",()=>send(path+"/review",{decision:"recheck",version,reason:"材料更新"}),"primary");
    return;
  }
  if(run.status==="queued"){
    action(box,"开始执行",()=>send(path+"/execute"),"primary");
    action(box,"取消",()=>send(path+"/cancel"));return;
  }
  if(run.status==="awaiting_review"||run.status==="approved"){
    const panel=el(box,"div");
    action(box,"阅读本批文件",async()=>{
      const bundle=await api(path+"/review-bundle");
      panel.replaceChildren();
      for(const f of bundle.files){
        el(panel,"h3",f.path);
        if(/\.md$/i.test(f.path))manuscript(panel,f.content);
        else el(panel,"pre",f.content);
      }
      if(run.status!=="awaiting_review")return;
      const reason=field(panel,"改稿意见（退回时必填）");
      const review=decision=>mutate(async()=>{
        if(decision==="changes_requested"&&!reason.value.trim())throw Error("请填写改稿意见。");
        await api(path+"/review",{decision,reason:reason.value,version:bundle.version});
        if(decision==="changes_requested"&&run.resumable){
          const follow=await api(path+"/followup",{reply:reason.value});
          if(follow.status==="queued")await api("writing-runs/"+follow.id+"/execute",{});
        }
        await desk();
      });
      const bar=row(panel);
      action(bar,"审阅通过",()=>review("approved"),"primary");
      action(bar,"退回并改稿",()=>review("changes_requested"));
    },"primary");
    if(run.status==="approved"){
      const bar=row(box),count=el(bar,"select");
      count.setAttribute("aria-label","本批章数");
      for(const n of [3,2,1])el(count,"option",n+" 章").value=n;
      const first=run.mode==="planning";
      action(bar,first?"开始正文":"继续下一批",()=>send(path+(first?"/start-drafting":"/continue-next"),{count:Number(count.value)}),"primary");
      if(!first){
        const input=field(box,"修改已通过的本批正文");
        action(box,"生成改稿",()=>send(path+"/revise",{instructions:input.value}));
      }
    }
    return;
  }
  for(const q of run.questions)el(box,"p",q.text+"\n"+(q.options||[]).join(" / "));
  if(run.resumable&&["awaiting_author","blocked","changes_requested","cancelled","interrupted","check_failed"].includes(run.status)){
    const input=field(box,"补充回答或改稿要求");
    action(box,"继续这次写作",()=>send(path+"/followup",{reply:input.value}),"primary");
  }
  if(!run.resumable||["failed","cancelled","interrupted","check_failed","blocked"].includes(run.status)){
    const prior=runs.find(r=>r.status==="approved");
    if(prior)renderRun(prior,base,[],version,parent);
    else action(box,"重新规划",()=>send(base+"/writing-runs",{proposal_id:run.proposal_id}));
  }
}
// 书稿只作为文本读入。仅创建固定排版元素，不解析 HTML 或请求外部资源。
function renderMarkdown(container,source){
  const root=document.createDocumentFragment();
  const lines=source.replace(/\r\n?/g,"\n").split("\n");
  function inline(parent,text){
    const tokens=/`([^`\n]+)`|\*\*([^*\n]+)\*\*|~~([^~\n]+)~~|\*([^*\n]+)\*/g;
    let start=0;
    for(const match of text.matchAll(tokens)){
      parent.append(text.slice(start,match.index));
      const [,code,strong,del,em]=match;
      el(parent,code?"code":strong?"strong":del?"del":"em",code||strong||del||em);
      start=match.index+match[0].length;
    }
    parent.append(text.slice(start));
  }
  function cells(line){
    line=line.replace(/`[^`]*`|<!--.*?-->/g,part=>part.startsWith("`")?part:"");
    return line.trim().replace(/^\||(?<!\\)\|$/g,"").split(/(?<!\\)\|/).map(s=>s.trim().replace(/\\\|/g,"|"));
  }
  function tableAt(i,line){
    const divider=lines[i+1];
    if(!/^[\s|:-]+$/.test(divider))return false;
    const borders=cells(divider),headers=cells(line);
    if(headers.length!==borders.length||!borders.every(s=>/^:?-+:?$/.test(s)))return false;
    const table=el(el(root,"div","","md-table"),"table");
    const row=el(el(table,"thead"),"tr");
    for(const name of headers){
      const th=el(row,"th");
      th.scope="col";
      inline(th,name);
    }
    const body=el(table,"tbody");
    let end=i+1;
    while(lines[end+1]?.includes("|")){
      const values=cells(lines[end+1]);
      if(values.length!==headers.length)break;
      end++;
      const tr=el(body,"tr");
      for(const value of values)inline(el(tr,"td"),value);
    }
    return end;
  }
  let paragraph=[],list=null,fence="",code=[],comment=false;
  function flush(){
    if(paragraph.length)inline(el(root,"p"),paragraph.join("\n"));
    paragraph=[];
  }
  function finishCode(){
    el(el(root,"pre"),"code",code.join("\n"));
    fence="";code=[];
  }
  for(let i=0;i<lines.length;i++){
    let line=lines[i];
    if(fence){
      if(line.trim().startsWith(fence)&&/^(?:`+|~+)$/.test(line.trim()))finishCode();
      else code.push(line);
      continue;
    }
    const opening=!comment&&line.match(/^\s*(`{3,}|~{3,})/);
    if(opening){flush();list=null;fence=opening[1];continue;}
    if(comment){
      const end=line.indexOf("-->");
      if(end<0)continue;
      line=line.slice(end+3);comment=false;
    }
    // 隐藏卷纲定位注释，保留围栏和行内代码中的示例。
    if(line.includes("<!--")){
      line=line.replace(/`[^`]*`|<!--.*?(?:-->|$)/g,part=>{
        if(part.startsWith("`"))return part;
        comment=!part.endsWith("-->");
        return "";
      });
    }
    line=line.trim();
    if(!line){flush();list=null;continue;}
    const item=line.match(/^([-*+]|\d+[.)])\s+(.+)$/);
    if(item){
      flush();
      const ordered=/^\d/.test(item[1]),tag=ordered?"ol":"ul";
      if(list?.localName!==tag){
        list=el(root,tag);
        if(ordered)list.start=parseInt(item[1],10);
      }
      inline(el(list,"li"),item[2]);
      continue;
    }
    list=null;
    const heading=line.match(/^(#{1,6})\s+(.+)$/);
    if(heading){flush();inline(el(root,"h"+heading[1].length),heading[2]);continue;}
    if(/^(?:-{3,}|\*{3,}|_{3,})$/.test(line)){flush();el(root,"hr");continue;}
    if(line.startsWith(">")){flush();inline(el(root,"blockquote"),line.slice(1).trim());continue;}
    if(line.includes("|")&&lines[i+1]?.includes("|")){
      flush();
      const end=tableAt(i,line);
      if(end!==false){i=end;continue;}
    }
    paragraph.push(line);
  }
  flush();
  if(fence)finishCode();
  container.replaceChildren(root);
}

function manuscript(parent,source){
  const view=el(parent,"div","","md-view manuscript");
  renderMarkdown(view,source);
  return view;
}

function edit(panel,base,path,data){
  const route=base+"/documents/",query="?path="+encodeURIComponent(path);
  const [doc,history]=data;
  panel.replaceChildren();
  const bar=row(panel);
  bar.classList.add("manuscript-tools");
  const caption=el(bar,"strong",path+" · 版本 "+doc.version);
  caption.title=path;
  const status=el(bar,"small","","muted");
  status.setAttribute("aria-live","polite");
  const preview=manuscript(panel,doc.content);
  const input=el(panel,"textarea","","doc-editor-textarea");
  input.setAttribute("aria-label",path+" Markdown 源码");
  input.value=doc.content;
  input.hidden=true;
  const original=input.value;
  let needsRender=false;
  const toggle=action(bar,"编辑源码",()=>{
    const editing=input.hidden;
    if(!editing&&needsRender){
      renderMarkdown(preview,input.value);
      needsRender=false;
    }
    input.hidden=!editing;
    preview.hidden=editing;
    toggle.textContent=editing?"预览":"编辑源码";
    save.hidden=!editing&&!dirtyDoc;
    if(bar.getBoundingClientRect().top>panel.getBoundingClientRect().top+60)
      panel.scrollIntoView({block:"start"});
    if(editing)input.focus({preventScroll:true});
  });
  const save=action(bar,"保存新版本",()=>send(route+"save",{path,content:input.value,expected_sha256:doc.sha256}),"primary");
  save.hidden=true;
  input.oninput=()=>{
    needsRender=true;
    dirtyDoc=input.value!==original;
    status.textContent=dirtyDoc?"未保存":"";
  };
  const output=el(panel,"div");
  action(bar,"检查影响",async()=>{
    const result=await api(route+"impact",{path,content:input.value});
    output.replaceChildren();
    el(output,"p",result.note);
    for(const item of result.affected)el(output,"p",item.path+"　"+item.reason);
  });
  for(const item of history){
    const line=row(panel);
    el(line,"small","版本 "+item.version+"　"+item.created_at.slice(0,16).replace("T"," "));
    if(item.version===doc.version)continue;
    action(line,"对比",async()=>{
      const rows=await api(route+"diff"+query+"&from="+item.version+"&to="+doc.version);
      output.replaceChildren();
      el(output,"pre",rows.filter(r=>r.kind!=="same").map(r=>[r.left!=null?"− "+r.left:"",r.right!=null?"+ "+r.right:""].join("\n")).join("\n")||"没有差异");
    });
    action(line,"恢复此版",async()=>{
      if(confirm("恢复将生成新版本，未保存的输入会丢失。继续吗？"))
        await send(route+"restore",{path,version_id:item.id,expected_sha256:doc.sha256});
    });
  }
}

$("#task-console-toggle").onclick=()=>{
  const collapsed=$("#task-console").classList.toggle("collapsed");
  $("#task-console-toggle").textContent=collapsed?"展开":"收起";
};
$("#task-console-close").onclick=()=>{
  closedJob=lastJob;
  $("#task-console").hidden=true;
};
$("#show-console").onclick=()=>{if(current)drawConsole(current,true);};
$("#stats").onclick=()=>perform(()=>go(selected,"metrics"));
$("#new").onclick=()=>perform(()=>go(selected,"new"));
$("#refresh").onclick=()=>perform(()=>go(selected,view==="new"?"desk":view,true));
$("#top-book-picker").onchange=e=>perform(()=>go(e.target.value));
for(const button of document.querySelectorAll("nav button"))
  button.onclick=()=>perform(()=>go(selected,button.dataset.view));
window.addEventListener("beforeunload",e=>{
  if(unsavedBook()||dirtyDoc||pendingSave?.dirty()||writing){
    e.preventDefault();e.returnValue="";
  }
});
document.addEventListener("visibilitychange",()=>{
  if(document.hidden&&pendingSave?.dirty())flush().catch(explain);
});
perform(async()=>{
  await authenticate();
  await go(books[0]?.id);
});
