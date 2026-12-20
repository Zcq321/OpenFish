"use strict";
/* Interface for observed actions, conversation and personal preferences. No HTML from a model. */
let activeReply=null, historyVersion=0, following=true, taskPoll, inboxPoll;
const paths={
  conversation:"M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-5 3V6a2 2 0 0 1 1-2Z M8 9h9M8 13h5",
  tasks:"M8 4H5a2 2 0 0 0-2 2v14h16V6a2 2 0 0 0-2-2h-3M8 3h6v4H8z M7 13l3 3 5-6",
  memory:"M12 20C9 18 6 17 2 18V5c4-1 7 0 10 2 3-2 6-3 10-2v13c-4-1-7 0-10 2ZM12 7v13",
  personality:"M5 21v-2a6 6 0 0 1 6-6h2a6 6 0 0 1 6 6v2 M12 3a4 4 0 1 0 .01 8A4 4 0 0 0 12 3Z",
  attachments:"M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z",
  reminders:"M5 10a7 7 0 0 1 14 0v3l2 4H3l2-4Z M10 20a2.5 2.5 0 0 0 4 0",
  timeline:"M3 12a9 9 0 1 1 3 6.7M3 6v6h6 M12 7v5l3 2",
  menu:"M3 6h18M3 12h18M3 18h18",close:"M6 6l12 12M18 6 6 18",
  send:"M12 20V4M5 11l7-7 7 7",more:"M8 5l7 7-7 7",down:"M5 10l7 7 7-7",
  image:"M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM3 17l5-5 4 4 4-5 5 6 M15 8h.1",
  file:"M20 10l-9 9a5.5 5.5 0 0 1-8-8l8-8a4 4 0 1 1 6 6l-8 8a2 2 0 0 1-3-3l8-8",
  mic:"M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3",
  system:"M3 4h7v7H3zM14 4h7v7h-7zM3 15h7v6H3zM14 15h7v6h-7z",
  models:"M12 2l9 5v10l-9 5-9-5V7ZM3 7l9 5 9-5M12 12v10",
  maintenance:"M4 4h16v6H4zM4 14h16v6H4zM7 7h1M7 17h1",desktop:"M3 4h18v13H3zM12 17v4M8 21h8",
  settings:"M3 7h5m4 0h9M3 17h10m4 0h4M8 5h4v4H8ZM13 15h4v4h-4Z",
  success:"M4 12l5 5L20 6",error:"M12 5v9M12 18v.5",clock:"M12 3a9 9 0 1 0 .01 18A9 9 0 0 0 12 3ZM12 7v5l3 2",
  logout:"M11 4H4v16h7M9 12h12m-5-5 5 5-5 5",
  check:"M12 3l8 3v6c0 5-4 8-8 10-4-2-8-5-8-10V6ZM8 12l3 3 5-6",
};
function icon(name){
  const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
  for (const [k,v] of Object.entries({viewBox:"0 0 24 24",width:18,height:18,fill:"none",stroke:"currentColor",
    "stroke-width":1.75,"stroke-linejoin":"round","stroke-linecap":"round","aria-hidden":"true"})) svg.setAttribute(k,v);
  const path=document.createElementNS(ns,"path");
  path.setAttribute("d",paths[name]||paths.settings);svg.append(path);return svg;
}
function mark(){
  const svg=icon("fish"), p=svg.firstChild;
  p.setAttribute("d","M2 12C6 4 14 5 18 10L22 7V17L18 14C14 19 6 20 2 12Z");
  p.setAttribute("fill","currentColor");p.setAttribute("stroke-width","1.2");
  const eye=p.cloneNode();eye.setAttribute("d","M7.3 11.6a.8.8 0 1 1 0 .1Z");eye.setAttribute("stroke","white");
  svg.append(eye);return svg;
}
function el(tag,cls,txt=""){const e=node(tag,txt);e.className=cls;return e;}
function randomId(){return Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,"0")).join("");}
function authorLabel(){
  const heading=el("small","byline",displayName),fish=el("i","fish-mark");fish.append(mark());
  heading.prepend(fish);return heading;
}
async function requestError(response){
  let detail;try{detail=(await response.json()).detail;}catch{}
  const first=Array.isArray(detail)?detail[0]:null;
  const label={401:"访问密钥无效，请重新登录。",402:"已达到调用预算，请检查用量设置。",403:"当前身份没有这项权限。",
    409:"状态已变化，请刷新后重试。",413:"内容太大，请分段或缩小文件。",422:"有一项内容不符合要求，请检查填写的范围。",
    429:"当前任务较多，请稍后再试。",502:"模型暂时没有响应，请稍后再试。",503:"服务暂时不可用，请稍后再试。"};
  const field=first?.loc?.at(-1);
  const reason=field==="preferences"?"偏好中请不要填写链接、账号、密码或密钥。":
    (typeof detail==="string"&&/[\u4e00-\u9fff]/.test(detail)?detail:label[response.status]||detail);
  return Error(typeof reason==="string"?reason.slice(0,220):"请求未完成（"+response.status+"）");
}
function badge(unread){
  for(const n of document.querySelectorAll("#nav [data-target=reminders], .heading-settings, #openInbox")){
    n.classList.toggle("unread",unread);
    if(unread)n.setAttribute("aria-description","收件箱有新消息");
    else n.removeAttribute("aria-description");
  }
}
async function pollBadge(){
  if(document.visibilityState==="visible"&&$("reminders").hidden){
    try{badge((await api("inbox/latest")).unread);}catch{}
  }
  setTimeout(pollBadge,60000);
}
let recentNotice=null;
const seenObserver=new IntersectionObserver(entries=>{
  if(entries.some(entry=>entry.isIntersecting&&entry.target.id==="inbox")&&recentNotice&&!$("reminders").hidden){
    const id=recentNotice;
    api("inbox/seen?notice="+encodeURIComponent(id),"POST").then(r=>{
      if(r.seen&&recentNotice===id)badge(false);
    }).catch(()=>{});
    seenObserver.disconnect();
  }
},{threshold:.12});
function setMenu(open){
  document.body.classList.toggle("nav-open",open);
  $("menuOpen").setAttribute("aria-expanded",String(open));
  $("scrim").hidden=!open;
  if(open)$("menuClose").focus();
}
function prepareShell(){
  $("menuOpen").hidden=false;
  $("sideFoot").replaceChildren(el("span","foot-name",role==="chat"?"个人工作区":"管理工作区"),$("session"),$("logout"));
  $("logout").prepend(icon("logout"));
  document.body.dataset.role=role;
  if(role==="chat")pollBadge();
}
for(const elem of document.querySelectorAll(".fish-mark"))elem.append(mark());
for(const [id,name] of Object.entries({menuOpen:"menu",menuClose:"close",sendButton:"send",jump:"down",
    imageButton:"image",fileButton:"file",recordButton:"mic"})){
  const span=$(id).querySelector("span"); $(id).replaceChildren(icon(name)); if(span)$(id).append(span);
}
$("menuOpen").onclick=()=>setMenu(true);
$("menuClose").onclick=$("scrim").onclick=()=>{setMenu(false);$("menuOpen").focus();};
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&document.body.classList.contains("nav-open"))$("menuClose").click();});
matchMedia("(max-width: 800px)").addEventListener("change",()=>setMenu(false));

let scrollFrame=0;
function scrollChat(force=false) {
  if(force)following=true;
  if(scrollFrame||!following)return;
  scrollFrame=requestAnimationFrame(()=>{
    scrollFrame=0;
    if(following){$("thread").scrollTop=$("thread").scrollHeight;$("jump").hidden=true;}
  });
}
$("thread").addEventListener("scroll",()=>{
  const t=$("thread");
  following=t.scrollHeight-t.scrollTop-t.clientHeight<70;
  $("jump").hidden=following;
},{passive:true});
$("jump").onclick=()=>scrollChat(true);
function textNode(text){
  const div=el("div","rich-text");
  // Split once by fenced blocks. All untrusted values go into text nodes.
  const blocks=String(text).split(/^\s*```([^\n`]*)\n([\s\S]*?)^```[ \t]*$/gm);
  function inline(parent,value){
    for(const piece of value.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/)){
      if(/^\*\*[^*\n]+\*\*$/.test(piece))parent.append(node("strong",piece.slice(2,-2)));
      else if(/^`[^`\n]+`$/.test(piece))parent.append(el("code","inline-code",piece.slice(1,-1)));
      else if(piece)parent.append(document.createTextNode(piece));
    }
  }
  for(let i=0;i<blocks.length;){
    for(const part of blocks[i++].trim().split(/\n{2,}/)){
      if(!part)continue;
      const p=node("p","");inline(p,part);div.append(p);
    }
    if(i===blocks.length)break;
    const lang=blocks[i++].trim().slice(0,32),source=blocks[i++];
    const box=el("div","code-box"),bar=el("div","code-bar",lang||"代码"),pre=node("pre","");
    const copy=button("复制",async()=>{
      if(!navigator.clipboard)throw Error("当前连接不支持直接复制，请选中文字后复制。");
      await navigator.clipboard.writeText(source);copy.textContent="已复制";
      setTimeout(()=>copy.textContent="复制",1800);
    });
    bar.append(copy);pre.append(node("code",source.trimEnd()));box.append(bar,pre);div.append(box);
  }
  return div;
}
function sourceCard(source,bubble){
  const url=source?.url;
  let parsed;try{parsed=new URL(url);}catch{return;}
  if(!["https:","http:"].includes(parsed.protocol)||parsed.username||parsed.password)return;
  const link=el("a","citation",source.title||parsed.hostname);
  link.href=url;link.title=url;link.target="_blank";link.rel="noopener noreferrer";
  link.prepend(el("span","","↗ "));bubble.append(link);
}
function duration(ms){
  if(!Number.isFinite(ms))return "";
  if(ms<1000)return Math.max(0,ms)+" ms";
  if(ms<60000)return (ms/1000).toFixed(1)+" 秒";
  return Math.floor(ms/60000)+" 分 "+Math.floor(ms/1000)%60+" 秒";
}
const states={started:"进行中",running:"进行中",ok:"完成",confirmed:"已确认",waiting:"待确认",error:"失败",
  retry:"重试",interrupted:"中断",unknown:"结果未知",cancelled:"已取消",stopped:"已停止",
  paused:"已暂停",failed:"未完成",completed:"已完成",denied:"未授权",blocked:"受限"};
const stages={waiting:"正在等候",model:"正在思考",verify:"正在核对结果",retry:"正在重试连接",split:"正在拆分操作",
  continue:"正在续写",oversize:"正在分段处理",after:"正在整理结果"};
function jsonPreview(raw){
  if(!raw)return "";
  try{return JSON.stringify(JSON.parse(raw),null,2);}catch{return String(raw);}
}
function brief(raw){
  try{
    const obj=JSON.parse(raw);
    for(const k of ["path","query","url","command","name","filename","location","city","key","directory","target"]){
      if(typeof obj[k]==="string")return obj[k].replace(/\s+/g," ").slice(0,90);
    }
  }catch{}
  return "";
}
function stepView(item){
  const details=el("details","action-step"),summary=node("summary","");
  const dot=el("span","step-mark"),label=el("span","step-label",shortTool(item.name)),
    preview=el("span","step-preview"),stamp=el("span","step-state"),timer=el("span","step-ms"),
    arrow=icon("more"),more=el("div","step-more");
  arrow.classList.add("chevron");
  summary.append(dot,label,preview,stamp,timer,arrow);details.append(summary,more);
  const current={};
  function update(change){
    Object.assign(current,change);
    const state=current.state||"started";
    details.dataset.state=state;
    preview.textContent=brief(current.arguments);
    stamp.textContent=current.verified&&state==="ok"?"已核验":states[state]||"已记录";
    label.title=current.name;
    timer.textContent=duration(current.ms);
    const running=["running","started"].includes(state);
    dot.replaceChildren(running?el("i","spinner"):icon(state==="ok"?(current.verified?"check":"success"):
      (state==="error"||state==="failed"?"error":"clock")));
    more.replaceChildren(node("strong",current.name));
    for(const [title,txt] of [["输入",current.arguments],[current.error?"错误":"返回摘要",current.error||current.result]]){
      if(txt)more.append(node("small",title),node("pre",jsonPreview(txt)));
    }
  }
  update(item);
  return {details,update};
}
function createTurn(){
  const turn=line("assistant",""),bubble=turn.querySelector(".message-bubble"),
    list=el("div","action-list"),answer=el("div","answer");
  bubble.append(list,answer);return {turn,bubble,list,answer};
}
function renderHistory(entries){
  let group=null;
  const pending=new Map();
  for(const m of entries){
    if(m.role==="user"){
      const parsed=parseAttachment(m.body||"");line("user",parsed.text,parsed.attachment);group=null;
    }else if(m.tool_calls?.length){
      group ||= createTurn();
      for(const c of m.tool_calls){
        const view=stepView({name:c.function?.name||"调用工具",arguments:c.function?.arguments||""});
        group.list.append(view.details); pending.set(c.id,view);
      }
    }else if(m.role==="tool"){
      const result=m.body||m.content||"";
      const view=pending.get(m.tool_call_id);
      const item={result,ms:m.ms,verified:m.verified,state:m.state||(/^\s*\{\s*"error"/.test(result)?"error":"ok")};
      if(view){view.update(item);pending.delete(m.tool_call_id);}
      else{group ||= createTurn();group.list.append(stepView({name:"工具结果",...item}).details);}
    }else if(m.role==="assistant"){
      group ||= createTurn();
      const parsed=parseAttachment(m.body||m.content||"");
      const clean=m.sources?.length?parsed.text.split("\n\n[已查询来源]\n")[0]:parsed.text;
      if(clean)group.answer.append(textNode(clean));
      if(parsed.attachment?.items)addFiles(group.answer,parsed.attachment.items);
      for(const s of m.sources||[])sourceCard(s,group.answer);
      group=null;
    }
  }
}
function liveMessage(){
  const group=createTurn(), pending=new Map(), row=el("div","work-state"),
        title=el("span","","正在处理"), time=el("span","work-time"),start=performance.now();
  row.append(el("i","spinner"),title,time);group.bubble.insertBefore(row,group.answer);
  const clock=setInterval(()=>{time.textContent=Math.floor((performance.now()-start)/1000)+" 秒";},1000);
  function stage(key){
    title.textContent=pending.size?"正在执行 "+pending.size+" 项操作":stages[key]||"正在处理";
  }
  function receive(e){
    if(e.task_id)group.taskId=e.task_id;
    if(e.type==="attempt")stage(group.list.childElementCount?"after":"model");
    else if(e.type==="stage")stage(e.stage);
    else if(e.type==="tool"){
      if(e.phase==="start"){
        const item=stepView(e);pending.set(e.id,item);group.list.append(item.details);
      }else{
        pending.get(e.id)?.update(e);pending.delete(e.id);
      }
      stage("after");
    }else if(e.type==="verified")pending.get(e.id)?.update({verified:true});
    else if(e.type==="progress"){
      const report=el("div","report");
      report.append(icon("clock"),el("span","report-time",duration(e.elapsed*1000)),node("span",e.summary));
      group.list.append(report);
    }else return;
    scrollChat();
  }
  function finish(result){
    row.remove();clearInterval(clock);
    for(const item of pending.values())item.update({state:"interrupted"});
    const answer=result.reply||result.reason||(result.task_id?"可在任务页查看进度。":"没有收到完整回复。");
    group.answer.append(textNode(answer));
    if(result.attachments?.length)addFiles(group.answer,result.attachments);
    for(const s of result.sources||[])sourceCard(s,group.answer);
    if(result.proposal)proposal(result.proposal.confirmation,result.proposal.tool,result.proposal.arguments);
    if(result.task_id&&result.status!=="completed"){
      const visit=button("查看任务",async()=>{selectedTask=result.task_id;await show("tasks");});
      visit.className="quiet";group.answer.append(visit);
    }
    scrollChat();
  }
  return Object.assign(group,{receive,finish,controller:new AbortController()});
}
async function streamTurn(response,live){
  if(!response.ok)throw await requestError(response);
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer="",result=null;
  function handle(chunk){
    if(!chunk.trim())return;
    const e=JSON.parse(chunk);
    if(e.type==="final") result=e.result;
    else if(e.type==="error")throw Error(e.detail||"服务暂时无法完成这项任务。");
    else live.receive(e);
  }
  try{
    while(true){
      const {value,done}=await reader.read();
      buffer+=decoder.decode(value,{stream:!done});
      const lines=buffer.split("\n");buffer=lines.pop();
      for(const part of lines)handle(part);
      if(done){handle(buffer);break;}
    }
    if(!result)throw Error("连接中断了，可在任务页检查已完成的步骤。");
    return result;
  }finally{reader.releaseLock();}
}
$("send").onsubmit=guard(async()=>{
  if(activeReply)return;
  const text=$("message").value.trim(),image=queuedImage,file=queuedFile;
  if(!text&&!image&&!file)return;
  const display=text||(image?"请描述这张图片。":"请阅读这个文件并总结重点。");
  if(image&&display.length>8000)throw Error("图片问题请控制在 8,000 字以内。");
  historyVersion++;scrollChat(true);
  line("user",display,image?{kind:"image",url:URL.createObjectURL(image.file)}:file?{kind:"file",name:file.name}:null);
  $("message").value="";$("message").style.height="auto";clearAttachment();
  const live=activeReply=liveMessage(),headers={Authorization:"Bearer "+token};
  $("sendButton").hidden=true;$("stopReply").hidden=false;$("stopReply").disabled=false;
  $("newConversation").disabled=true;
  let url="/api/chat/live"+threadQuery(),data=companion?{text,request_id:randomId()}:{text};
  if(image){
    url="/api/vision"+threadQuery()+"&live=1&prompt="+encodeURIComponent(display+"\n\n[OpenFish image attached]");
    data=image.file;
  }else if(file){
    url="/api/chat/file"+threadQuery()+"&live=1";
    data={name:file.name,text,content:file.content};
  }
  if(!(data instanceof Blob)){headers["Content-Type"]="application/json";data=JSON.stringify(data);}
  try{
    const response=await fetch(url,{method:"POST",headers,body:data,cache:"no-store",signal:live.controller.signal});
    const result=await streamTurn(response,live);
    live.finish(result);
    loadThreads().catch(()=>status("暂时无法刷新模型信息。"));
  }catch(err){
    const stopped=err.name==="AbortError";
    live.finish({reply:stopped?"已停止等待。如有正在执行的操作，可以到任务页查看。":
      (err instanceof TypeError?"连接中断。已执行的步骤可在任务页查看。":err.message),task_id:live.taskId});
    if(!stopped&&!$("message").value&&!image&&!file)$("message").value=text;
  }finally{
    activeReply=null;
    $("newConversation").disabled=false;$("sendButton").hidden=false;$("stopReply").hidden=true;
  }
});
$("stopReply").onclick=guard(async()=>{
  const live=activeReply;if(!live)return;
  $("stopReply").disabled=true;
  try{
    if(live.taskId)await api("tasks/"+live.taskId+"/cancel","POST");
    else live.controller.abort();
  }catch(err){
    if(activeReply===live){$("stopReply").disabled=false;throw err;}
  }
});

let selectedTask="",taskVersion=0;
function taskItem(t){
  const box=el("div","row task-row"),body=el("div","task-title");
  const text=t.prompt.split("\n")[0]||"后台任务";
  body.append(node("strong",text.slice(0,96)),el("small","task-stats",
    memoryTime(t.created)+"  ·  "+t.attempts+" 次工具调用"));
  const actions=el("div","task-actions");
  actions.append(button("查看步骤",async()=>{selectedTask=t.id;await showTasks({focus:true});}));
  const controls=[["暂停","pause",["running"]],["恢复","resume",["paused","interrupted"]],
    ["取消任务","cancel",["running","paused","interrupted","waiting"]]];
  for(const [title,op,allowed] of controls)if(allowed.includes(t.status)){
    actions.append(button(title,async e=>{
      const btn=e.currentTarget;btn.disabled=true;clearTimeout(taskPoll);
      try{await api("tasks/"+t.id+"/"+op,"POST");selectedTask=t.id;await showTasks();}
      finally{btn.disabled=false;}
    }));
  }
  if(t.status==="waiting")actions.append(button("前往确认",()=>show("conversation")));
  const pill=el("span","task-pill",states[t.status]||t.status);pill.dataset.state=t.status;
  box.append(body,pill,actions);box.dataset.id=t.id;
  return box;
}
function taskDetail(t){
  const panel=$("stepList"),opened=new Set([...panel.querySelectorAll("details[open]")].map(e=>e.id));
  const heading=el("div","panel-title"),close=button("收起",()=>{selectedTask="";panel.hidden=true;panel.replaceChildren();});
  close.className="quiet";heading.append(node("h2",t.prompt||"执行明细"),close);
  const stats=el("p","help",[states[t.status]||t.status,t.rounds+" 轮",t.attempts+" 次工具尝试",
    Number(t.usage.tokens).toLocaleString()+" Token","$"+(t.usage.micro_usd/1e6).toFixed(6)].join(" · "));
  panel.hidden=false;panel.replaceChildren(heading,stats);
  for(const step of Object.values(t.steps))panel.append(el("p","task-plan",(states[step.state]||step.state)+" · "+step.text));
  const list=el("div","action-list");
  for(const item of t.records){
    const {details}=stepView(item);
    details.id="task-"+t.id+"-"+item.seq;details.open=opened.has(details.id);list.append(details);
  }
  panel.append(list);
  if(t.reply||t.reason) panel.append(textNode(t.reply||t.reason));
  else if(t.status==="running")panel.append(el("small","help","此页将自动更新。"));
}
async function showTasks({focus=false}={}){
  const version=++taskVersion;
  clearTimeout(taskPoll);
  const rows=await api("tasks?brief=1");
  if(version!==taskVersion||$("tasks").hidden)return;
  const busy=rows.some(t=>t.status==="running");
  const list=$("taskList"),sig=JSON.stringify(rows);
  if(sig!==list._sig){
    list.replaceChildren(...rows.map(taskItem));list._sig=sig;
    if(!rows.length)list.append(node("p","还没有任务。你可以在对话中直接交代事情。"));
  }
  if(selectedTask){
    const detail=await api("tasks/"+selectedTask+"/progress");
    if(version!==taskVersion||detail.id!==selectedTask||$("tasks").hidden)return;
    const panel=$("stepList"),stamp=JSON.stringify(detail);
    if(panel.hidden||stamp!==panel._stamp){taskDetail(detail);panel._stamp=stamp;}
    if(focus)panel.scrollIntoView({block:"start"});
  }
  if(busy)taskPoll=setTimeout(guard(()=>showTasks()),3500);
}
$("newTask").onsubmit=guard(async()=>{
  const r=await api("tasks","POST",{text:$("taskText").value});
  selectedTask=r.task_id;$("taskText").value="";await showTasks({focus:true});
});
$("refreshTasks").onclick=guard(()=>showTasks());

let contactData;
const checkText={
  deferred:"现在还早，稍后再看看",cancelled:"已取消这次联系",restored:"已恢复备份，主动联系已关闭",off:"已关闭",scheduled:"将在下个检查时间判断",quiet:"现在是静默时段",daily:"已达到今日条数",
  cooldown:"上次联系不久，继续等待",busy:"正在聊天或执行任务",no_topic:"最近没有适合跟进的新话题",
  do_not_disturb:"已尊重你的免打扰要求",recent:"刚聊过，稍后再看",unchanged:"没有新话题，保持安静",
  budget:"自主活动额度不足",checking:"正在判断是否适合联系",changed:"聊天或偏好有变化，已取消这次联系",
  skipped:"这次无需联系",invalid:"内容未通过检查，未发送",duplicate:"最近说过相似的话，未重复发送",
  created:"已放入收件箱",failed:"判断未完成，已跳过",interrupted:"上次判断中断，未发送",
};
const deliveryText={web:"仅收件箱",pending:"等待推送",sending:"正在投递",sent:"平台已接收",
  failed:"推送失败，已保留在这里",uncertain:"推送结果未知，未重复发送"};
function clockHour(value){return String(value).padStart(2,"0")+":00";}
for(const id of ["quiet_start","quiet_end"])for(let h=0;h<24;h++)$(id).append(new Option(clockHour(h),String(h)));
const prefNumbers=["interval_minutes","idle_minutes","cooldown_minutes","daily_limit","quiet_start","quiet_end","progress_seconds"];
function contactHints(){
  const s=contactData.state;
  const active=$("contactEnabled").checked;
  $("contactOptions").hidden=!active;
  for(const e of $("contactOptions").querySelectorAll("input,select,textarea"))e.disabled=!active;
  const progress=Number($("progress_seconds").value);
  $("qqProgress").disabled=!progress;
  $("progressHint").textContent=progress?"工具开始和结束实时显示。QQ 只在文字任务中汇报，至少间隔 30 秒，每次任务最多 2 条。":
    "仍会逐行显示工具的开始和结果。";
  $("deliveryHint").textContent=$("contactDelivery").value==="qq"?
    (s.qq_ready?"QQ 通路已连接。":"QQ 暂未连接，请检查机器人绑定。")+"平台可能限制主动消息，未送达的内容仍可在这里查看。":
    "只保存在这里，不会向 QQ 发送主动消息。";
  const period=s.quiet_start===s.quiet_end?"未设置全局静默":"全局静默 "+clockHour(s.quiet_start)+" 至 "+clockHour(s.quiet_end);
  $("checkAllowance").textContent=s.timezone+" · "+period+"。两段静默时间都会生效，个人起止时间相同可关闭个人静默。"+
    "有新话题且满足条件时才调用模型，和其他自主活动共用每天 "+s.max_runs+" 次额度。";
}
function scheduleTime(epoch,tz){
  const offset=/^UTC([+-])(\d\d):(\d\d)$/.exec(tz);
  const delta=offset?(offset[1]==="-"?-1:1)*(+offset[2]*60+(+offset[3])):0;
  try{
    return new Intl.DateTimeFormat("zh-CN",{timeZone:offset?"UTC":tz,month:"numeric",day:"numeric",
      hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date((epoch+60*delta)*1000));
  }catch{return memoryTime(epoch)+"（本机时间）";}
}
function contactState(s){
  const line1=el("div","activity-line"),line2=el("p","help");
  line1.append(el("i",s.enabled?"indicator on":"indicator"),node("strong",checkText[s.status]||"等待检查"));
  line2.textContent=s.enabled?["今天已判断 "+s.checks+" 次，生成 "+s.messages+" 条",
    s.delivery?"最近一条"+deliveryText[s.delivery]:"",
    s.last_check?"上次检查 "+scheduleTime(s.last_check,s.timezone):"",
    s.next_at?"下次检查 "+scheduleTime(s.next_at,s.timezone):""].filter(Boolean).join(" · "):"开启后才会根据最近的对话主动联系你。";
  $("contactActivity").replaceChildren(line1,line2);
}
async function loadContact(data){
  contactData=data||await api("outreach");
  const {settings:p,state:s}=contactData;
  $("contactForm").hidden=false;
  $("allowContact").hidden=!s.available;
  $("contactEnabled").checked=p.enabled;
  $("contactDelivery").value=p.delivery;
  $("contactPreferences").value=p.preferences;
  if(![...$("progress_seconds").options].some(o=>Number(o.value)===p.progress_seconds))
    $("progress_seconds").append(new Option("每 "+p.progress_seconds+" 秒",p.progress_seconds));
  for(const k of prefNumbers)$(k).value=p[k];
  $("qqProgress").checked=p.qq_progress;
  $("qqProgressLine").hidden=!s.available;
  contactHints();contactState(s);
  if(!s.available)$("contactActivity").replaceChildren(node("span","主动联系在 Linux 云端模式下可用。"));
}
$("contactForm").oninput=()=>{$("contactSaved").textContent="尚未保存";contactHints();};
$("contactForm").onsubmit=guard(async()=>{
  const pref={enabled:$("contactEnabled").checked,delivery:$("contactDelivery").value,
    preferences:$("contactPreferences").value.trim(),qq_progress:$("qqProgress").checked};
  for(const k of prefNumbers){
    const valid=!$(k).disabled&&$(k).value!==""&&$(k).validity.valid;
    pref[k]=valid?Number($(k).value):contactData.settings[k];
  }
  const submit=$("contactForm").querySelector("button");submit.disabled=true;
  try{
    await loadContact(await api("outreach","PUT",pref));
    $("contactSaved").textContent="已保存"+(pref.enabled?"，将在下次检查时生效。":"。");
  }finally{submit.disabled=false;}
});
async function refreshInbox(refreshState=false){
  clearTimeout(inboxPoll);
  if($("reminders").hidden)return;
  const messages=await api("inbox");
  const holder=$("inbox");
  if(refreshState&&contactData){
    const info=await api("outreach");contactData.state=info.state;
    if(info.state.available){contactState(info.state);contactHints();}
  }
  if($("reminders").hidden)return;
  holder.replaceChildren();
  recentNotice=messages[0]?.id;
  seenObserver.disconnect();
  if(recentNotice)seenObserver.observe(holder);
  for(const n of messages){
    const card=el("div","notice"),origin=n.id.startsWith("checkin:")?"主动联系":"提醒";
    card.append(node("small",[origin,memoryTime(n.created),deliveryText[n.push_state]||""].filter(Boolean).join(" · ")),node("p",n.body));
    holder.append(card);
  }
  if(!messages.length){badge(false);holder.append(node("p","收到的主动消息和到期提醒会显示在这里。"));}
  inboxPoll=setTimeout(guard(()=>refreshInbox(true)),60000);
}
$("refreshInbox").onclick=guard(()=>refreshInbox(true));
$("openInbox").onclick=()=>$("inboxArea").scrollIntoView({block:"start"});
const toMicro=amount=>Math.round(Number(amount)*1e6);
const limitFields=[
  ["iterations","模型轮数",1,50],["calls","工具尝试次数",1,150],["parallel","并行读取数",1,8],
  ["seconds","总时限（秒）",1,1800],["tool_seconds","单工具时限（秒）",1,180],["retries","只读重试次数",0,2],
  ["tool_input_kib","单次工具输入（KiB）",8,256],["tool_result_kib","单次工具返回（KiB）",8,256],
  ["tokens","总 Token 上限",0,5000000],["micro_usd","支出上限（美元）",0,1000],["autonomous_daily_runs","每天自主活动次数",0,50],
];
function renderLimits(cfg){
  const box=$("limits");box.replaceChildren(node("legend","每项任务的执行上限"));
  const fields=el("div","form-grid");
  for(const [key,title,min,max] of limitFields){
    const label=node("label",title),input=document.createElement("input");
    input.type="number";input.required=true;input.dataset.key=key;input.min=min;input.max=max;
    input.step=key==="micro_usd"?"0.000001":"1";input.value=cfg[key]/(key==="micro_usd"?1e6:1);
    label.append(input);fields.append(label);
  }
  box.append(fields,el("p","help","建议工具输入和返回各用 128 KiB。过大的请求会拆分，长结果会保留摘要。实际容量还受模型上下文限制。自主活动次数包括主动联系判断，设为 0 即停用。"));
}
function renderOutputs(profiles){
  const holder=$("outputCards");holder.replaceChildren();
  for (const [key,p] of Object.entries(profiles)){
    if(p.configured_output==null||!p.tasks.some(t=>["chat","reason","vision","organize"].includes(t)))continue;
    const form=el("form","model-output"),title=el("div","model-name"),label=node("label","单次输出 Token"),input=document.createElement("input");
    title.append(node("strong",p.model),node("small",key+" · 原始设置 "+p.configured_output.toLocaleString()));
    input.name="tokens";input.type="number";input.min=1;input.max=65536;input.required=true;input.value=p.output_limit;label.append(input);
    const submit=node("button","应用"),note=el("output","help");
    async function apply(tokens){
      submit.disabled=true;reset.disabled=true;
      try{
        const out=await api("admin/output","PUT",{name:key,model:p.model,tokens});
        input.value=out.output_limit;p.output_limit=out.output_limit;
        note.textContent="已生效，单次最多 "+out.output_limit.toLocaleString()+" Token。";
      }finally{submit.disabled=false;reset.disabled=false;}
    }
    const reset=button("还原",()=>apply(0));reset.className="quiet";
    form.onsubmit=guard(()=>apply(Number(input.value)));
    form.append(title,label,submit,reset,note);holder.append(form);
  }
  $("outputPanel").hidden=!holder.children.length;
}
