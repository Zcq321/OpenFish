"use strict";
const $ = (id) => document.getElementById(id);
let token = "",
  role = "",
  dashboard = {},
  files = {};
function node(tag, text) {
  const n = document.createElement(tag);
  n.textContent = text;
  return n;
}
function button(label, action) {
  const b = node("button", label);
  b.type = "button";
  b.onclick = guard(action);
  return b;
}
function guard(fn) {
  return async (e) => {
    e?.preventDefault();
    status("");
    try {
      await fn(e);
    } catch (err) {
      status(err.message);
    }
  };
}
async function api(path, method = "GET", value) {
  const headers = { Authorization: "Bearer " + token };
  let body;
  if (value instanceof Blob) {
    body = value;
  } else if (value !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(value);
  }
  const r = await fetch("/api/" + path, {
    method,
    headers,
    body,
    cache: "no-store",
  });
  if (!r.ok) throw await requestError(r);
  const type = r.headers.get("Content-Type") || "";
  if (!type.includes("application/json")) return r.blob();
  return r.json();
}
function saveFile(blob, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
function row(parent, text, ...actions) {
  const d = node("div", text);
  d.className = "row";
  d.append(...actions);
  $(parent).append(d);
}
function status(t) {
  $("status").textContent = t;
  clearTimeout(status.timer);
  if (t) status.timer = setTimeout(() => $("status").textContent = "", 6500);
}
function memoryTime(value) {
  return value ? new Date(value * 1000).toLocaleString() : "时间未知（旧数据）";
}
const tabs = {
  chat: {
    conversation: "对话",
    tasks:"任务",
    memory: "记忆",
    personality: "人格",
    attachments: "资料",
    reminders: "提醒",
  },
  admin: { system: "概览", models:"模型", config: "配置", maintenance: "渠道与备份" },
};
let companion = false, displayName="大肥鱼", memoryPage=0, pastCursor=0, semanticMode=false;
let activeThread = "main",
  queuedImage = null,
  queuedFile = null,
  recording = null;
async function show(id) {
  setMenu(false);
  document.body.dataset.view=id;
  clearTimeout(taskPoll);
  if(id!=="reminders") clearTimeout(inboxPoll);
  for (const key of [...Object.keys(tabs.chat), ...Object.keys(tabs.admin)])
    $(key).hidden = key !== id;
  for (const b of $("nav").children)
    b.setAttribute("aria-current", String(b.dataset.target === id));
  if(!deskSession || $("stopDesktop").hidden)clearTimeout(deskTimer);
  if(id!=="models")$("pKey").value="";
  if(id==="models")await loadModels();
  else if (id === "desktop") await loadDesktop();
  else if (id === "conversation") {
    if (!activeReply) await loadConversation();
    else if (following) scrollChat(true);
  }
  else if(id==="tasks")await showTasks();
  else if (id === "memory") await memories();
  else if (id === "timeline") await past();
  else if (id === "personality") {
    files = await api("persona");
    $("filename").replaceChildren(
      ...Object.keys(files).map((s) => node("option", s)),
    );
    $("filename").onchange();
  } else if (id === "reminders") await jobs();
  else if (role === "admin") await admin();
}
$("sign").onsubmit = guard(async () => {
  token = $("key").value.trim();
  const me = await api("me");
  role = me.role;
  if(role==="chat"){
    const data=await api("threads");
    if(data.agent_id){
      companion=true;
      displayName=data.name||"OpenFish";
      tabs.chat={conversation:"对话", tasks:"任务", memory:"记忆", timeline:"历史经历",
        personality:"人格", reminders:"主动与提醒", attachments:"资料与媒体"};
      document.body.classList.add("companion");
      $("agentName").textContent=displayName;
      $("threadSidebar").hidden=true;
      $("toggleHistory").hidden=true;
      for(const id of ["layerTools","memoryHint","exportTimeline","exportMemory","personaHint","exportIdentity"])$(id).hidden=false;
      const settingsLink=button("进度与主动联系",()=>show("reminders"));
      settingsLink.className="quiet heading-settings";
      settingsLink.title="设置进度汇报与主动联系";
      settingsLink.prepend(icon("settings"));
      document.querySelector(".chat-heading").append(settingsLink);
      $("session").title=data.agent_id;
    }
  }
  document.body.classList.add("chat-ready");
  if (me.desktop) tabs.chat.desktop = "桌面";
  $("key").value = "";
  $("login").hidden = true;
  $("logout").hidden = false;
  $("work").hidden = false;
  $("session").textContent =
    (role === "chat" ? "聊天" : "管理") + " · " + me.owner;
  $("nav").replaceChildren();
  for (const [id, label] of Object.entries(tabs[role])) {
    const b = button(label, () => show(id));
    b.dataset.target = id;
    b.prepend(icon(id));
    $("nav").append(b);
  }
  prepareShell();
  await show(Object.keys(tabs[role])[0]);
});
$("logout").onclick = () => location.reload();
function threadQuery(id = activeThread) { return "?thread=" + encodeURIComponent(id); }
function parseAttachment(text) {
  const file = text.match(/\n\n\[OpenFish file attachment: ([^\]]+)\]\n<untrusted-attachment>\n([\s\S]*)\n<\/untrusted-attachment>$/);
  if (file) return {text:text.slice(0,file.index),attachment:{kind:"file",name:file[1]}};
  const sent = text.match(/\n\n\[已发送文件\]\n([\s\S]*)$/);
  if (sent) {
    const items = sent[1].split("\n").filter(Boolean).map((row) => {
      const m = row.match(/^-\s+(.+?)\s+\((\d+) bytes\)\s*(\S*)\s*$/);
      return m ? {kind:"file",name:m[1],size:Number(m[2]),url:m[3]||null} : null;
    }).filter(Boolean);
    if (items.length) return {text:text.slice(0,sent.index),attachment:{kind:"files",items}};
  }
  const image = text.match(/\n\n\[OpenFish image attached\]$/);
  if (image) return {text:text.slice(0,image.index),attachment:{kind:"image",name:"图片"}};
  return {text,attachment:null};
}
function fileSize(size) {
  if (!size && size !== 0) return "";
  if (size < 1024) return size + " B";
  if (size < 1048576) return (size / 1024).toFixed(1) + " KB";
  return (size / 1048576).toFixed(1) + " MB";
}
async function downloadAttachment(item) {
  if (!item.url) return;
  const name = item.url.split("/").pop();
  const blob = await api("files/" + encodeURIComponent(name));
  saveFile(blob, item.name || "download");
}
function addFiles(bubble,items){
  const wrap=node("div","");wrap.className="attachment-files";
  for(const item of items){
    const row=node("div","");row.className="attachment-file";
    row.append(node("span","📄 "+item.name+(item.size?" · "+fileSize(item.size):"")));
    if(item.url)row.append(button("下载",()=>downloadAttachment(item)));
    wrap.append(row);
  }
  bubble.append(wrap);
}
function line(kind, text, attachment = null) {
  const a=node("article",""); a.className="message "+(kind==="user"?"from-user":"from-assistant");
  if(kind!=="user")a.append(authorLabel());
  const bubble=node("div",""); bubble.className="message-bubble";
  if(attachment?.kind==="image"&&attachment.url){const img=document.createElement("img");img.className="message-image";img.src=attachment.url;img.alt="本轮附加图片";if(attachment.url.startsWith("blob:"))img.onload=()=>URL.revokeObjectURL(attachment.url);bubble.append(img);}
  if(text)bubble.append(textNode(text));
  if(attachment?.kind==="files"){addFiles(bubble,attachment.items||[]);
  } else if(attachment){const badge=node("span",attachment.kind==="image"?"▧ 图片":"📄 "+attachment.name);badge.className="attachment-badge";bubble.append(badge);}
  a.append(bubble); $("chatWelcome").hidden=true; $("thread").append(a); scrollChat(); return a;
}

const TOOL_TITLES={shell:"运行命令",file_read:"读取文件",file_write:"写入文件",file_edit:"编辑文件",file_patch:"应用补丁",file_list:"查看目录",file_search:"搜索工作区",web_search:"联网搜索",search:"联网搜索",web_read:"读取网页",current_time:"读取时间",memory_search:"检索记忆",memory_list:"列出记忆",memory_get:"读取记忆",memory_history:"记忆历史",file_send:"发送文件",qq_send:"发送 QQ 消息",remind:"设置提醒",task_step:"更新计划",weather:"查询天气",douyin_video:"读取抖音视频",douyin_comments:"读取评论",process_start:"启动进程",process_status:"查看进程",process_logs:"读取日志",process_stop:"停止进程",self_reflect:"记录想法",history_search:"检索经历",history_read:"回看原文",
  schedule_agent:"管理定时任务",persona_list:"列出人格文档",persona_read:"读取人格文档",persona_write:"更新人格文档",
  persona_reset:"重置人格文档",persona_restore:"恢复人格文档",persona_history:"查看人格历史",
  memory_save:"保存记忆",memory_add:"新增记忆",memory_edit:"编辑记忆",memory_update:"更新记忆",memory_forget:"删除记忆",
  memory_restore:"恢复记忆",memory_revert:"回退记忆版本"};
function shortTool(name){return TOOL_TITLES[name]||name;}
async function loadThreads() {
  const data=await api("threads"); $("chatModel").textContent=data.model?data.model:"OpenFish · 私人工作区";
  if(data.agent_id){
    $("oldThreads").replaceChildren();
    for(const item of data.items||[]){
      const entry=node("option",item.title);
      entry.value=item.thread;
      $("oldThreads").append(entry);
    }
    displayName=data.name || displayName;
    $("agentName").textContent=displayName;
    $("chatModel").title=data.model||"";
    $("message").placeholder="给"+displayName+"发送消息…";
    $("message").setAttribute("aria-label","发送给"+displayName);
    return;
  }
  const list=$("threadList");list.replaceChildren();
  for(const item of data.items||[]){
    const title=(item.title||"新对话").replace(/[\r\n]+/g," ").trim();
    const entry=button(title||"新对话",async()=>{if(activeReply)return status("请先等当前回复结束。");activeThread=item.thread;$("threadSidebar").classList.remove("open");await loadConversation();});
    entry.className="thread-entry";entry.title=title;entry.setAttribute("aria-current",String(item.thread===activeThread));list.append(entry);
  }
  if(!(data.items||[]).some(item=>item.thread===activeThread)&&activeThread!=="main"){
    const entry=button("新对话",async()=>loadConversation());entry.className="thread-entry";entry.setAttribute("aria-current","true");list.prepend(entry);
  }
}
async function loadConversation(refreshThreads=true) {
  const requested=activeThread, turn=++historyVersion;
  const [entries, proposals] = await Promise.all([api("history"+threadQuery()),api("proposals")]);
  if(turn!==historyVersion||requested!==activeThread||activeReply)return;
  $("thread").replaceChildren($("chatWelcome"));$("chatWelcome").hidden=false;
  renderHistory(entries);
  $("proposal").replaceChildren();
  for(const p of proposals)proposal(p.id,p.name,JSON.parse(p.args));
  if(refreshThreads)await loadThreads();
  scrollChat(true);
}
function newConversation(){
  if(activeReply)return status("请先等当前回复结束。");
  activeThread=randomId();
  $("threadSidebar").classList.remove("open");
  return loadConversation();
}
$("newConversation").onclick=guard(newConversation);
$("toggleHistory").onclick=()=>{const open=$("threadSidebar").classList.toggle("open");$("toggleHistory").setAttribute("aria-expanded",String(open));};
for(const suggestion of document.querySelectorAll(".suggestion"))suggestion.onclick=()=>{$("message").value=suggestion.textContent;$("message").focus();};
function proposal(id, name, args) {
  row(
    "proposal",
    name + " · " + JSON.stringify(args),
    button("确认执行", async () => {
      const r = await api("confirm/" + id, "POST");
      if (r.filename) saveFile(new Blob([r.text]), r.filename);
      await show("conversation");
      status("已执行");
    }),
    button("拒绝并停止任务",async()=>{await api("proposals/"+id+"/decline","POST");await show("conversation")}),
  );
}
function clearAttachment(){if(queuedImage?.url)URL.revokeObjectURL(queuedImage.url);queuedImage=null;queuedFile=null;$("attachmentPreview").replaceChildren();$("attachmentPreview").hidden=true;$("imageInput").value="";$("fileInput").value="";}
function showAttachment(){const preview=$("attachmentPreview");preview.replaceChildren();const item=queuedImage||queuedFile;if(!item){preview.hidden=true;return;}const chip=node("div","");chip.className="attachment-chip";if(queuedImage){const img=document.createElement("img");img.src=queuedImage.url;img.alt="图片预览";chip.append(img);}chip.append(node("span",item.name));chip.append(button("×",clearAttachment));preview.append(chip);preview.hidden=false;}
$("imageButton").onclick=()=>$("imageInput").click();
$("imageInput").onchange=guard(async()=>{const file=$("imageInput").files[0];if(!file)return;if(!/^image\/(png|jpeg)$/.test(file.type)||file.size>700000)throw Error("请选 PNG 或 JPEG 图片，文件不超过 700 KB。");clearAttachment();queuedImage={file,name:file.name,url:URL.createObjectURL(file)};showAttachment();});
$("fileButton").onclick=()=>$("fileInput").click();
$("fileInput").onchange=guard(async()=>{const file=$("fileInput").files[0];if(!file)return;if(!/\.(txt|md|csv|json|yaml|yml|html|css|js|ts|py|toml|xml|log)$/i.test(file.name))throw Error("请选择文本或代码文件。");if(file.size>131072)throw Error("文本或代码附件上限为 128 KiB。");const content=await file.text();if(!content.trim())throw Error("文件内容为空。");clearAttachment();queuedFile={name:file.name,content};showAttachment();});

function pcmWav(decoded){
  const rate=16000,length=Math.floor(decoded.length*rate/decoded.sampleRate);if(!length||length>rate*30)throw Error("录音最多 30 秒，请重新录制。");
  const samples=new Int16Array(length),ratio=decoded.sampleRate/rate;
  for(let i=0;i<length;i++){const source=Math.min(decoded.length-1,Math.floor(i*ratio));let value=0;for(let ch=0;ch<decoded.numberOfChannels;ch++)value+=decoded.getChannelData(ch)[source]/decoded.numberOfChannels;samples[i]=Math.max(-1,Math.min(1,value))*(value<0?32768:32767);}
  const buffer=new ArrayBuffer(44+samples.length*2),view=new DataView(buffer),str=(at,s)=>{for(let i=0;i<s.length;i++)view.setUint8(at+i,s.charCodeAt(i));};
  str(0,"RIFF");view.setUint32(4,36+samples.length*2,true);str(8,"WAVE");str(12,"fmt ");view.setUint32(16,16,true);view.setUint16(20,1,true);view.setUint16(22,1,true);view.setUint32(24,rate,true);view.setUint32(28,rate*2,true);view.setUint16(32,2,true);view.setUint16(34,16,true);str(36,"data");view.setUint32(40,samples.length*2,true);for(let i=0;i<samples.length;i++)view.setInt16(44+i*2,samples[i],true);return new Blob([buffer],{type:"audio/wav"});
}
async function toggleRecording(){
  if(recording){recording.recorder.stop();return;}
  if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)throw Error("当前浏览器不支持录音。");
  const stream=await navigator.mediaDevices.getUserMedia({audio:true}),recorder=new MediaRecorder(stream),state={recorder,stream,chunks:[],started:Date.now(),timer:null,limit:null};recording=state;
  recorder.ondataavailable=e=>{if(e.data.size)state.chunks.push(e.data);};
  recorder.onerror=()=>{stream.getTracks().forEach(t=>t.stop());recording=null;$("recordButton").classList.remove("recording");status("录音失败，请检查麦克风权限。");};
  recorder.onstop=async()=>{
    clearInterval(state.timer);clearTimeout(state.limit);stream.getTracks().forEach(t=>t.stop());recording=null;$("recordButton").classList.remove("recording");$("recordButton").setAttribute("aria-label","开始录音");$("recordStatus").textContent="正在转写…";
    try{const source=new Blob(state.chunks,{type:recorder.mimeType||"audio/webm"}),context=new AudioContext();let wav;try{wav=pcmWav(await context.decodeAudioData(await source.arrayBuffer()));}finally{await context.close();}const result=await api("asr","POST",wav),input=$("message");input.value=(input.value?input.value.trim()+"\n":"")+result.text;input.dispatchEvent(new Event("input"));input.focus();status("语音已转写，确认文字后按发送。");}catch(err){status("语音转写失败："+err.message);}finally{$("recordStatus").textContent="";}
  };
  recorder.start(250);$("recordButton").classList.add("recording");$("recordButton").setAttribute("aria-label","停止录音");
  const tick=()=>{if(recording!==state)return;const n=Math.min(30,Math.floor((Date.now()-state.started)/1000));$("recordStatus").textContent=`录音中 ${String(Math.floor(n/60)).padStart(2,"0")}:${String(n%60).padStart(2,"0")} · 再点结束`;};tick();state.timer=setInterval(tick,500);state.limit=setTimeout(()=>{if(recording===state)recorder.stop();},30000);
}
$("recordButton").onclick=guard(toggleRecording);
$("message").oninput=()=>{const input=$("message");input.style.height="auto";input.style.height=Math.min(190,input.scrollHeight)+"px";};
$("message").onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();if(!activeReply)$("send").requestSubmit();}};
async function showSelf() {
  const v=await api("self"),auto=v.auto.enabled;
  const labels={opinion:"观点",lesson:"心得",goal:"目标",interest:"兴趣",
    paused:"已暂停",active:"进行中",closed:"已归档",started:"已开始",unchanged:"无需变动",saved:"已记录",failed:"未写入",restored:"备份已恢复"};
  const send=async arg=>{
    const r=await api("chat","POST",{text:"/self "+arg});
    status(r.reply);
    await memories(memoryPage);
  };
  $("selfControls").replaceChildren(button("记录共同目标",()=>{
    const body=prompt("想一起做什么？（320 字以内）");
    if(body?.trim())return send("goal "+body.trim());
  }),button(auto?"关闭空闲回顾":"开启空闲回顾",()=>send(auto?"auto off":"auto on")));
  $("autoHint").textContent="空闲回顾"+(auto?"已开启":"已关闭")+" · 开启后空闲满 30 分钟且积累 6 轮新对话时，每天至多调用一次聊天模型，计入预算。"+
    (v.auto.status?" 最近一次 "+v.auto.day+" · "+(labels[v.auto.status]||v.auto.status):"");
  $("selfNotes").replaceChildren();
  const format=n=>"#"+n.id+" · "+labels[n.category]+" · "+labels[n.phase]+" · v"+n.version+" · "+memoryTime(n.updated_at)+"\n"+n.body+"\n缘由 · "+n.why;
  const refs=n=>n.refs.map(id=>button("原文 #"+id,()=>viewEvent(id)));
  if(!v.entries.length)$("selfNotes").append(node("p","还没有记录。可以从一个共同目标开始。"));
  for(const n of v.entries){
    const actions=[button("变化记录",async()=>{
      const history=await api("self/"+n.id);
      $("selfNotes").replaceChildren(button("返回",showSelf));
      for(const h of history)row("selfNotes",format(h)+"\n",...refs(h));
    }),button(n.phase==="active"?"暂停":"恢复",()=>send((n.phase==="active"?"pause ":"resume ")+n.id))];
    if(n.phase!=="closed")actions.push(button("归档",()=>send("close "+n.id)));
    row("selfNotes",format(n)+"\n",...actions);
  }
}
async function memories(page=0) {
  $("selfShelf").hidden=!companion;
  if(companion){
    $("selfShelf").ontoggle=guard(async()=>{if($("selfShelf").open)await showSelf();});
    if($("selfShelf").open)await showSelf();
  }
  memoryPage=Number.isInteger(page)?page:0;
  $("records").replaceChildren();
  const list=await api(companion?"layers?"+new URLSearchParams({q:$("query").value,layer:$("layer").value,offset:memoryPage*50,...dates("mem")}):"memory?q="+encodeURIComponent($("query").value));
  $("memoryPages").hidden=!companion||(!memoryPage&&list.length<50);
  $("prevMem").disabled=!memoryPage;
  $("nextMem").disabled=list.length<50;
  if(!list.length)$("records").append(node("p","没有符合条件的记忆。"));
  for (const m of list) {
    const extra=[];
    const manage=async(action,target)=>{
      await api("memory/"+m.id+"/manage","POST",{version:m.version,action,target});
      await memories(memoryPage);
    };
    if(companion){
      for(const eid of JSON.parse(m.refs||"[]").slice(-4))extra.push(button("原文 #"+eid,()=>viewEvent(eid)));
      if(m.deleted){
        row("records","#"+m.id+" · "+m.body, ...extra,button("恢复",async()=>{
          await api("memory/"+m.id,"PATCH",{expected:m.version,deleted:false});
          await memories(memoryPage);
        }));
        continue;
      }
      if(!m.source.startsWith("self:")){
      extra.push(button(m.kind==="core"?"移回长期库":"确认并设为核心",()=>manage(m.kind==="core"?"unpin":"pin")));
      if(m.proposal==="pending")extra.push(button("忽略建议",()=>manage("dismiss")));
      extra.push(button("合并",async()=>{
        const target=Number(prompt("把哪条记忆合并到 #"+m.id+"？请输入编号。被合并的记录将移入已删除。"));
        if(target)await manage("merge",target);
      }));
      }
    }
    row(
      "records",
      (companion?"#"+m.id+" · "+(m.kind==="core"?"核心":"长期")+" · "+localLabel(m.category||m.kind)+" · 重要度 "+m.importance+(m.proposal==="pending"?" · 待确认":"")+"\n":"") + localLabel(m.kind) + " · " + (m.source.startsWith("self:")?"成长记录":m.source) + " · " + localLabel(m.provenance) + " · v" + m.version +
        "\n创建：" + memoryTime(m.created_at) + " · 最近修改：" + memoryTime(m.updated_at) +
        "\n" + m.body,
      ...extra,
      button("修改", async () => {
        const body = prompt("记忆内容", m.body);
        if (body !== null) {
          await api("memory/" + m.id, "PATCH", { expected: m.version, body });
          await memories();
        }
      }),
      button("版本", async () => {
        const vs = await api("memory/" + m.id + "/versions");
        const v = prompt(
          vs.map((x) => "v" + x.version + " · " + x.action + " · " + memoryTime(x.changed_at) +
            " · " + x.actor + " · " + x.source + (x.refs?" · 档案 "+x.refs:"") + "\n" + x.body).join("\n\n") +
            "\n输入要恢复的版本",
        );
        if (v) {
          await api("memory/" + m.id, "PATCH", {
            expected: m.version,
            rollback: Number(v),
          });
          await memories();
        }
      }),
      button("删除", async () => {
        if (confirm("删除这条记忆？")) {
          await api("memory/" + m.id, "PATCH", {
            expected: m.version,
            deleted: true,
          });
          await memories();
        }
      }),
    );
  }
}
async function showPersonaHistory() {
  const name = $("filename").value;
  if (!name) return;
  const versions = await api("persona/" + encodeURIComponent(name) + "/versions");
  $("personaVersions").textContent = versions.length
    ? versions.map((v) => "v" + v.version + " · " + v.action + " · " + memoryTime(v.changed_at) +
        " · " + v.actor + " · " + v.source + " · task " + (v.task_id || "—") +
        "\n" + v.body.slice(0, 500) + (v.body.length > 500 ? "…" : "")).join("\n\n")
    : "当前使用内置默认文本，尚无修改记录。";
}
$("find").onsubmit = guard(memories);
$("note").onsubmit = guard(async () => {
  await api("memory", "POST", { kind: $("kind").value, body: $("body").value });
  $("body").value = "";
  await memories();
});
$("filename").onchange = () => {
  $("markdown").value = files[$("filename").value];
  showPersonaHistory().catch((err) => status(err.message));
};
$("personaHistory").onclick = guard(showPersonaHistory);
$("person").onsubmit = guard(async () => {
  const name = $("filename").value;
  await api("persona/" + name, "PUT", { body: $("markdown").value });
  files[name] = $("markdown").value;
  await showPersonaHistory();
  status("已保存");
});
$("export").onclick = guard(async () =>
  saveFile(await api("persona-export"), "OpenFish-persona.zip"),
);
$("import").onchange = guard(async () => {
  await api("persona-import", "POST", $("import").files[0]);
  await show("personality");
});
async function jobs() {
  const [g] = await Promise.all([api("greeting"), loadContact(), refreshInbox()]);
  $("genabled").value = g.enabled ? "1" : "0";
  $("ghour").value = g.hour;
  $("gbody").value = g.body;
  $("jobs").replaceChildren();
  for (const j of await api("jobs"))
    row(
      "jobs",
      new Date(j.due * 1000).toLocaleString() + " · " + j.body,
      ...(j.delivered
        ? []
        : [
            button("取消", async () => {
              await api("jobs/" + j.id, "DELETE");
              await jobs();
            }),
          ]),
    );
}
$("job").onsubmit = guard(async () => {
  await api("jobs", "POST", {
    body: $("jobbody").value,
    due: Math.floor(new Date($("due").value).getTime() / 1000),
  });
  await jobs();
});
async function admin() {
  dashboard = await api("admin");
  const d = dashboard,
    c = d.settings;
  $("metrics").replaceChildren();
  for (const [label, val] of [
    ["RSS MiB", d.runtime.rss_kib / 1024],
    ["PSS MiB", d.runtime.pss_kib / 1024],
    ["核心进程 RSS MiB", d.runtime.core_rss_kib / 1024],
    ["任务子进程 RSS MiB", d.runtime.task_subprocess_rss_kib / 1024],
    ["服务进程树 RSS MiB", d.runtime.process_tree_rss_kib / 1024],
    ["长期记忆", d.memory_count],["已处理请求",d.runtime.requests],["准入拒绝",d.runtime.rejected],["平均请求 ms",d.runtime.mean_ms],
  ]) {
    const item = node("div", label);
    item.append(node("b", Number.isFinite(val) ? Number(val.toFixed(1)) : "—"));
    $("metrics").append(item);
  }
  $("usage").replaceChildren();
  if(!d.usage.length)row("usage","尚无模型调用");
  for(const x of d.usage)row("usage",x.day+" · "+x.model+" · "+x.state+" · "+x.calls+" 次 · $"+(x.micro_usd/1000000).toFixed(6)+" · "+x.input_tokens+" 输入 / "+x.output_tokens+" 输出 token");
  $("unfreeze").hidden=!d.billing_frozen;
  $("unfreeze").onclick=guard(async()=>{if(confirm("已核对本次冻结的供应商用量与配置价格，并允许继续调用？")){await api("admin/unfreeze","POST",{freeze_id:d.freeze_id,reviewed:true});await admin()}});
  $("log").textContent = d.log
    .map(
      (x) =>
        new Date(x.at * 1000).toISOString() + " · " + x.event + " " + x.detail,
    )
    .join("\n");
  $("day").value = c.day/1e6;
  $("month").value = c.month/1e6;
  routeValues=structuredClone(c.routes); renderRoutes(d);
  renderLimits(c.agent);
  renderOutputs(d.profiles);
  $("timezone").value=c.timezone;

  $("backupHours").value = c.backup_hours;
  $("bot").value = c.qq_bot;
  $("qs").value = c.quiet_start;
  $("qe").value = c.quiet_end;
  $("profiles").textContent =
    "可用模型 · " + Object.keys(d.profiles).join(" / ");
  $("toolbox").replaceChildren(node("legend", "工具授权"));
  for (const t of d.allowed_tools) {
    const l = node("label", shortTool(t)),
      i = node("input", "");
    i.type = "checkbox";
    i.value = t;
    i.checked = c.tools.includes(t);
    l.title=t;
    l.prepend(i);
    if(shortTool(t)!==t)l.append(node("small",t));
    $("toolbox").append(l);
  }
  $("bindings").replaceChildren();
  for (const b of d.bindings)
    row(
      "bindings",
      b.channel + " → " + b.owner,
      button("解除", async () => {
        await api("admin/bind/" + encodeURIComponent(b.channel), "DELETE");
        await admin();
      }),
    );
  $("backups").replaceChildren();
  for (const n of d.backups)
    row(
      "backups",
      n,
      button("恢复内容", async () => {
        if (confirm("恢复所有身份的人格、历史与记忆到这个快照？")) {
          await api("admin/restore/" + n, "POST");
          await admin();
        }
      }),
    );
}
$("settings").onsubmit = guard(async () => {
  await api("admin/settings", "PUT", {
    day: toMicro($("day").value),
    month: toMicro($("month").value),
    routes:routeValues,
    timezone:$("timezone").value,agent:Object.fromEntries([...$("limits").querySelectorAll("input")].map(x=>[x.dataset.key,x.dataset.key==="micro_usd"?toMicro(x.value):Number(x.value)])),
    tools: [...$("toolbox").querySelectorAll(":checked")].map((x) => x.value),
    qq_bot: $("bot").value,
    backup_hours: Number($("backupHours").value),
    quiet_start: Number($("qs").value),
    quiet_end: Number($("qe").value),
  });
  await admin();
  status("配置已保存");
});
$("issue").onclick = guard(async () => {
  const identity=await api("admin/identity","POST");$("issued").textContent="身份 "+identity.owner+" · 聊天密钥 "+identity.chat_token;
});
$("bind").onsubmit = guard(async () => {
  if ($("platform").value === "qq")
    await api("admin/bind", "POST", {
      qq_user: $("qquser").value,
      owner: $("owner").value,
    });
  else
    await api("admin/telegram/bind", "POST", {
      user_id: Number($("qquser").value),
      owner: $("owner").value,
    });
  await admin();
});
$("backup").onclick = guard(async () => {
  await api("admin/backup", "POST");
  await admin();
});
$("refresh").onclick = guard(admin);

$("docUp").onsubmit = guard(async () => {
  const f = $("docFile").files[0];
  const r = await api("files/" + encodeURIComponent(f.name), "POST", f);
  status("已保存资料 #" + r.id);
});
$("vis").onsubmit = guard(async () => {
  $("mediaResult").textContent = (
    await api(
      "vision?prompt=" + encodeURIComponent($("picPrompt").value),
      "POST",
      $("pic").files[0],
    )
  ).reply;
});
$("asr").onsubmit = guard(async () => {
  $("mediaResult").textContent = (
    await api("asr", "POST", $("audioFile").files[0])
  ).text;
});
$("tts").onsubmit = guard(async () =>
  saveFile(
    await api("tts", "POST", { text: $("speech").value }),
    "openfish.wav",
  ),
);
$("semantic").onsubmit = guard(async () => {
  $("mediaResult").textContent = (
    await api("semantic", "POST", { text: $("semQuery").value })
  )
    .map((x) => x.source + " · " + x.body)
    .join("\n");
});
$("greet").onsubmit = guard(async () => {
  await api("greeting", "PUT", {
    enabled: $("genabled").value === "1",
    hour: Number($("ghour").value),
    body: $("gbody").value,
  });
  status("问候已保存");
});

let deskTimer, deskSession, deskModels={},tickets={},pollNumber=0;
const deskStates={select:"请在目标窗口授权",selecting:"正在核对前台控件",ready:"等待本机授权",thinking:"正在观察",busy:"协作中",approve:"协作中",paused:"已交还",completed:"任务完成",declined:"已交还",stopped:"已交还，请检查窗口、内容和时限",cancelled:"已停止",budget:"已停止 · 预算不足或计费已冻结"};
function refreshScope(){
  const mock=$("deskTarget").value==="mock",general=$("deskTarget").value==="window";
  const action=$("deskAction").value,scroll=action.startsWith("scroll");
  $("deskEntry").hidden=action!=="fill";$("deskText").required=action==="fill";
  $("scrollLine").hidden=!scroll;
  const external=general&&action==="fill";
  $("deskExternalLabel").hidden=!external;
  $("deskExternal").required=external;
  $("deskExternal").checked=false;
  $("deskConsent").checked=false;
  $("deskConsent").required=!!$("deskModel").value && $("deskModel").value!=="mock";
  const steps=action==="fill"?2:scroll?Number($("scrollCount").value):1;
  const remote=$("deskConsent").required;
  if(!$("deskModel").value){
    $("deskNotice").textContent="请先在管理端配置支持工具调用的视觉路由。模拟窗口需要将 mock 加入视觉路由。";
    $("deskConsentLabel").hidden=true;
    return;
  }
  $("deskConsentLabel").hidden=!remote;
  $("deskNotice").textContent="仅本次 · 最多 "+steps+" 步，最多 "+steps+" 张图交给所选模型 · 60 秒内结束。"+
    (mock?"模拟窗口不会操作电脑。":(general?"指向无遮挡的前台控件，Ctrl+Alt+F6 选定。填写前请先点入普通权限应用的空白标准编辑框，鼠标留在框内。":"请将空白草稿置于前台。")+
    "核对浮窗后按 Ctrl+Alt+F8 授权整个会话。点击停止或按 Ctrl+Alt+F11 结束。");
}
$("deskText").oninput=refreshScope;
$("deskAction").onchange=$("deskModel").onchange=$("scrollCount").onchange=refreshScope;
$("deskTarget").onchange=()=>{
 const mock=$("deskTarget").value==="mock",general=$("deskTarget").value==="window";
 $("deskModel").replaceChildren();
 for(const [key,title] of Object.entries(deskModels))if(!mock||key==="mock")$("deskModel").add(new Option(title,key));
 if(deskModels.mock)$("deskModel").value="mock";
 $("deskStart").querySelector("button").disabled=!$("deskModel").value;
 for(const option of $("deskAction").options)
   option.disabled=(option.value.startsWith("scroll")&&!mock&&!general);
 if($("deskAction").selectedOptions[0].disabled)$("deskAction").value="observe";
 refreshScope();
};
function paintDesktop(s){
 deskSession=s;
 const active=s&&["select","selecting","ready","thinking","busy","approve","paused"].includes(s.state);
 $("deskStart").hidden=!!active;
 $("logout").hidden=!!active;
 $("stopDesktop").hidden=!active;
 const reasons={permissions:"目标权限不兼容，请使用普通权限窗口或 OpenFish 临时便签",control:"无法核对控件，请选择已聚焦、无遮挡的标准编辑框",window:"窗口、焦点或画面发生变化，已交还控制",timeout:"会话已超时，请重新选择目标",model_stop:"模型选择停止，没有执行这一步",model:"模型未返回可用结果，请检查模型和用量"};
 $("deskStatus").textContent=s?(reasons[s.handoff]||deskStates[s.state]):"尚未开始";
 $("deskPreview").hidden=!s||s.target!=="mock";
 $("deskPreview").textContent=s?"模拟便签　"+(s.mock_value||"空白"):"";
 $("deskHint").textContent=s?.result?"观察结果（仅供参考）　"+s.result:s?.automatic?
   "已完成 "+s.done+" / "+s.steps+" 步"+(active?" · 剩余 "+s.seconds+" 秒"+(s.target==="mock"?"":" · 见本机浮窗，Ctrl+Alt+F11 停止"):""):"";
}
async function loadDesktop(){
 clearTimeout(deskTimer);
 const id=++pollNumber;
 const d=await api("desktop");
 if(id!==pollNumber)return;
 $("deskAdmin").hidden=!d.elevated;
 if(d.mode==="windows"&&$("deskTarget").options.length===1){
   $("deskTarget").add(new Option("协作 · 选择前台应用窗口","window"));
   $("deskTarget").add(new Option("OpenFish 临时便签","pad"));
   $("deskTarget").add(new Option("经典记事本 · 未命名空白草稿","notepad"));
 }
 if(JSON.stringify(d.models)!==JSON.stringify(deskModels)||!$("deskModel").options.length){
   deskModels=d.models;$("deskTarget").onchange();
 }
 tickets=d.permits||{};
 paintDesktop(d.session);
 if(!$("stopDesktop").hidden)deskTimer=setTimeout(guard(loadDesktop),180);
}
$("deskStart").onsubmit=guard(async()=>{
 const action=$("deskAction").value,model=$("deskModel").value;
 if(!model||!tickets[model])throw Error("请在管理台的视觉路由添加支持工具调用的模型，或重新打开桌面页面");
 const submit=$("deskStart").querySelector("button");
 submit.disabled=true;
 try{
   const s=await api("desktop","POST",{target:$("deskTarget").value,model,action,automatic:true,permit:tickets[model],
      count:action.startsWith("scroll")?Number($("scrollCount").value):1,
      external_fill:$("deskExternal").checked,remote_consent:$("deskConsent").checked,text:action==="fill"?$("deskText").value:""});
   $("deskText").value="";paintDesktop(s);
 }finally{
   submit.disabled=false;$("deskConsent").checked=false;$("deskExternal").checked=false;
   await loadDesktop();
 }
});
$("stopDesktop").onclick=guard(async()=>{
 const s=deskSession;
 if(!s)return;
 ++pollNumber;clearTimeout(deskTimer);
 $("deskStatus").textContent="正在停止";
 try {paintDesktop(await api("desktop/command","POST",{id:s.id,key:s.key,event:"stop"}))}
 finally{await loadDesktop()}
});


const localLabels={personal_note:"个体记录",interest:"兴趣",lesson:"心得",unchanged:"无需变动",saved:"已保存",cancelled:"已取消",failed:"失败",preference:"偏好",knowledge:"知识",conversation:"重要对话",task:"任务经历",opinion:"观点",summary:"阶段总结",event:"事件",goal:"长期目标",relationship:"关系",agreement:"约定",experience:"经验",
  external:"外部资料",episodic:"情景",semantic:"语义",core:"核心",model_inference:"模型推测",user_fact:"用户陈述",legacy_unverified:"旧版未核实",external_data:"外部来源",task_event:"执行记录",model_text:"模型文字",verified:"已核验",completed:"流程结束",tools_returned:"工具已返回",no_successful_tool:"没有成功的工具调用",verified_artifact:"产物已核验",model_only:"仅有模型回复",error:"失败",proposed:"已提议",started:"执行中",ok:"成功",manual:"手动",auto:"自动"};
const localLabel=x=>localLabels[x]||x;
const eventNames={
  user:"你",assistant:"回复",model_text:"未核验文字",task_start:"任务开始",task_state:"任务状态",persona_change:"人格修订",task_outcome:"任务证据",delegation:"委托回执",plan:"任务步骤",
  tool_request:"工具提议",tool_review:"参数与授权检查",tool_execute:"实际调用",tool_result:"工具返回",
  reflection:"成长记录",artifact:"已核验产物",activity:"自主活动",notice:"主动消息",delivery:"发送状态",
  compact:"上下文压缩",refresh:"上下文刷新",interrupted:"处理中断",legacy_trace:"旧版执行记录",legacy_attempt:"旧版工具尝试"
};
for(const [kind,label] of Object.entries(eventNames)){
  const option=node("option",label);option.value=kind;$("pastKind").append(option);
}
function dates(prefix){
  const result={};
  for(const suffix of ["From","To"]){
    const value=$(prefix+suffix).value;
    if(!value)continue;
    const date=new Date(value+"T00:00:00");
    if(suffix==="To")date.setDate(date.getDate()+1);
    result[suffix==="From"?"since":"until"]=Math.floor(+date/1000);
  }
  return result;
}
function eventCard(item){
  const card=node("article","");card.className="past-card";
  const top=node("div","");top.className="past-head";
  const meta=JSON.parse(item.meta||"{}");
  top.append(node("b",eventNames[item.kind]||item.kind),node("span",item.channel+" · "+memoryTime(item.at)),
    node("small","#"+item.id));
  card.append(top);
  if(meta.name||item.state||meta.path)card.append(node("small",[meta.name,localLabel(item.state),meta.path].filter(Boolean).join(" · ")));
  const body=node("p",item.body||"");card.append(body);
  const actions=node("div","");actions.className="actions";
  if(item.kind==="reflection"&&meta.mid){
    body.textContent="#"+meta.mid+" · "+localLabel(meta.category)+" · v"+meta.version;
    for(const id of (meta.refs||[])) actions.append(button("来源 #"+id,()=>viewEvent(id)));
  }
  const details=node("pre","");details.hidden=true;card.append(details,actions);
  let offset=0;
  const expand=button("查看原文",async()=>{
    const r=await api("archive/"+item.id+"?offset="+offset);
    body.textContent=(offset?body.textContent:"")+r.body;offset+=r.body.length;
    details.hidden=false;
    details.textContent=JSON.stringify({thread:r.thread,task:r.task,...JSON.parse(r.meta)},null,2);
    expand.hidden=offset>=r.size;
    expand.textContent="继续读取";
  });
  if(item.body||item.size)actions.append(expand);
  if(item.task)actions.append(button("同一任务",async()=>{
    $("pastFilter").reset();$("pastTask").value=item.task;
    $("pastFilter").querySelector("details").open=true;
    await past();
  }));
  const remove=button("删除",async()=>{
    const scope=item.task?"本次交流或任务的全部记录":"这条经历";
    if(!confirm("永久删除"+scope+"和直接关联的记忆（含版本）？这也会清空活跃摘要。独立备份和已生成的文件仍会保留。"))return;
    await api("archive/"+item.id+"?confirm="+item.id,"DELETE");
    await past();
  });
  remove.className="danger";actions.append(remove);
  return card;
}
async function viewEvent(eid){
  const data=await api("archive/"+eid);
  await show("timeline");
  $("pastRows").replaceChildren(eventCard(data));$("morePast").hidden=true;
  $("historyHint").textContent="记忆来源 · #"+eid;
}
async function past(append=false,semantic=false){
  if(!append){pastCursor=0;semanticMode=semantic;$("pastRows").replaceChildren();}
  const filter={q:$("pastQuery").value.trim(),kind:$("pastKind").value,task:$("pastTask").value.trim(),
    thread:$("pastThread").value.trim(),source:$("pastSource").value,before:pastCursor,...dates("past")};
  if(semanticMode&&!filter.q)throw Error("请先输入想回忆的内容。");
  const rows=semanticMode?await api("archive/semantic","POST",filter):await api("archive?"+new URLSearchParams(filter));
  for(const item of rows)$("pastRows").append(eventCard(item));
  $("historyHint").textContent=!$("pastRows").children.length?"没有符合条件的经历。":semanticMode?"每 24 条按语义相关性排序":"按归档顺序排列 · 时间按本机时区显示";
  $("morePast").hidden=rows.length<(semanticMode?24:30);
  if(rows.length)pastCursor=Math.min(...rows.map(r=>r.id));
}
$("pastFilter").onsubmit=guard(()=>past());
$("pastFilter").onreset=()=>{$("morePast").hidden=true;};
$("pastFilter").querySelector("button[type=reset]").onclick=guard(async()=>{$("pastFilter").reset();await past();});
$("morePast").onclick=guard(()=>past(true));
$("semanticPast").onclick=guard(async()=>{
  if(confirm("将关键词和每页最多 24 条经历的片段发送至已配置的向量模型排序，可能产生费用。继续吗？"))await past(false,true);
});
for(const id of ["layer","memFrom","memTo"])$(id).onchange=guard(()=>memories());
$("prevMem").onclick=guard(()=>memories(memoryPage-1));
$("nextMem").onclick=guard(()=>memories(memoryPage+1));
for(const [name,section] of [["Timeline","timeline"],["Memory","memories"],["Identity","identity"]]){
  $("export"+name).onclick=guard(async()=>saveFile(await api("export/"+section),"openfish-"+section+".jsonl"));
}
