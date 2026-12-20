"use strict";
const taskLabels={chat:"聊天",reason:"推理",organize:"整理",vision:"视觉",asr:"语音识别",tts:"语音合成",embedding:"语义检索"};
let routeValues={},catalog={},editing="",listSequence=0;

function renderRoutes(d) {
  const box=$("routes");
  box.replaceChildren(node("legend","主备模型 · 从上到下尝试，最多三个"));
  for (const [key,title] of Object.entries(taskLabels)){
    const group=node("div",""); group.className="routeGroup"; group.id="route-"+key;
    group.append(node("strong",title));
    const order=routeValues[key]??=[];
    function label(name){return name==="mock"?"本机模拟":name+" · "+(d.profiles[name]?.model||"已失效")}
    order.forEach((name,i)=>{
      const line=node("div","");line.className="routeLine";
      const move=(delta)=>{order.splice(i,1);if(delta)order.splice(i+delta,0,name);renderRoutes(d)};
      const up=button("上移",()=>move(-1)),down=button("下移",()=>move(1));
      up.disabled=i===0;down.disabled=i===order.length-1;
      line.append(node("span",(i?"备用 "+i:"主用")+"　"+label(name)),up,down,button("移除",()=>move(0)));
      group.append(line);
    });
    if(order.length<3){
      const select=node("select","");select.setAttribute("aria-label","添加"+title+"模型");
      select.add(new Option("＋ 添加"+title+"模型",""));
      for(const [name,p] of Object.entries(d.profiles)){
        if(p.tasks.includes(key)&&!order.includes(name))select.add(new Option(label(name),name));
      }
      select.disabled=select.options.length<2;
      select.onchange=()=>{if(select.value)order.push(select.value);renderRoutes(d)};
      group.append(select);
    }
    box.append(group);
  }
}

function providerFields(){
  return {vendor:$("vendor").value,base:$("base").value.trim(),space:$("space").value.trim(),
          loopback:$("loop").checked,key:$("pKey").value,retain:editing};
}
function resetList(clearKey=true){
  ++listSequence;
  if(clearKey)$("pKey").value="";
  $("liveModels").replaceChildren();
  $("listLine").hidden=true;
  $("fetchModels").disabled=false;
  $("modelNote").textContent="可直接手填模型 ID";
  const {vendor,base,space}=providerFields();
  const template=catalog.presets[vendor][1];
  $("baseLine").hidden=$("loopLine").hidden=vendor!=="custom";
  $("spaceLine").hidden=!template.includes("{space}");
  $("space").required=!$("spaceLine").hidden;
  $("base").required=!$("baseLine").hidden;
  $("receiver").textContent="密钥接收地址　"+(template.replace("{space}",space||"〈业务空间〉")||base||"请填入你信任的基址");
}
function prices(){
  const input_rate=Math.round(1000*$("inPrice").value),output_rate=Math.round(1000*$("outPrice").value),fixed_cap=Math.round(1e6*$("capPrice").value);
  const cap=fixed_cap+Math.ceil(input_rate*$("input_limit").value/1000)+Math.ceil(output_rate*$("output_limit").value/1000);
  $("priceNote").textContent="每次最多预占 "+cap+" 微美元";
  return {input_rate,output_rate,fixed_cap};
}
function editModel(name=""){
  const p=catalog.items[name];
  editing=name;
  $("modelForm").reset();
  $("modelHeading").textContent=p?"编辑模型 · "+name:"添加模型";
  $("pName").value=name||"model_"+Math.random().toString(36).slice(2,7);
  $("vendor").value=p?.vendor||"openai";$("base").value=p?.base||"";$("space").value=p?.space||"";
  $("loop").checked=!!p?.loopback;
  for(const id of ["pName","vendor","base","space","loop"])$(id).disabled=!!p;
  $("pKey").placeholder=p?.has_key?"•••••••• 已保存，留空保留":"仅在本机保存";
  $("modelId").value=p?.model||"";
  $("skills").replaceChildren(node("legend","选择已确认的模型能力"));
  for(const [key,title] of Object.entries({...taskLabels,functions:"工具调用",streaming:"流式输出"})){
    const label=node("label",title),input=node("input","");
    input.type="checkbox";input.value=key;input.id="cap-"+key;
    input.checked=p?!!(p.tasks.includes(key)||p[key]):key==="chat";
    label.prepend(input);$("skills").append(label);
  }
  if(p){
    for(const k of ["input_limit","output_limit"])$(k).value=p[k];
    $("inPrice").value=p.input_rate/1000;$("outPrice").value=p.output_rate/1000;$("capPrice").value=p.fixed_cap/1e6;
    $("free").checked=p.free;
  }
  resetList();prices();
}
async function loadModels(){
  $("pKey").value="";
  $("modelForm").hidden=true;
  catalog=await api("admin/providers");
  $("vendor").replaceChildren(...Object.entries(catalog.presets).map(([key,[name]])=>new Option(name,key)));
  $("modelCards").replaceChildren();
  for(const [name,p] of Object.entries(catalog.items)){
    row("modelCards",name+" · "+p.model+"\n"+catalog.presets[p.vendor][0]+" · "+(p.has_key?"已保存密钥":"无密钥"),
      button("编辑",()=>{editModel(name);$("modelHeading").scrollIntoView()}),
      button("删除",async()=>{if(confirm("删除本机配置 "+name+" 和关联的密钥？")){await api("admin/providers/"+name,"DELETE");await loadModels()}}));
  }
  $("modelForm").hidden=false;editModel();
}
$("vendor").onchange=()=>{$("base").value=$("space").value=$("modelId").value="";$("loop").checked=false;resetList()};
for(const id of ["base","space","loop","pKey"])$(id).oninput=()=>resetList(id!=="pKey");
$("modelForm").oninput=prices;
$("newProfile").onclick=()=>editModel();
$("fetchModels").onclick=guard(async()=>{
  resetList(false);
  const request=listSequence;
  $("modelNote").textContent="正在读取目录…";$("fetchModels").disabled=true;
  try{
    const data=await api("admin/providers/list","POST",providerFields());
    if(request!==listSequence)return;
    $("modelNote").textContent="实时目录 · "+data.ids.length+" 项"+(data.partial?"（部分，可手填其他 ID）":"")+" · 未测试推理";
    $("liveModels").replaceChildren(new Option("选择一个模型",""),...data.ids.map(x=>new Option(x,x)));
    $("listLine").hidden=false;
  }catch(error){if(request===listSequence)$("modelNote").textContent=error.message+" · 可手填模型 ID"}
  finally{if(request===listSequence)$("fetchModels").disabled=false}
});
$("liveModels").onchange=()=>{if($("liveModels").value)$("modelId").value=$("liveModels").value};
$("modelForm").onsubmit=guard(async()=>{
  const tasks=Object.keys(taskLabels).filter(k=>$("cap-"+k).checked);
  const price=prices();
  if(!tasks.length)throw Error("至少选择一项任务能力");
  if(!Object.values(price).some(Boolean)&&!$("free").checked)throw Error("请填入价格，或明确确认免费");
  const data={...providerFields(),...price,name:$("pName").value,model:$("modelId").value.trim(),tasks,
    functions:$("cap-functions").checked,streaming:$("cap-streaming").checked,free:$("free").checked,
    input_limit:Number($("input_limit").value),output_limit:Number($("output_limit").value)};
  await api("admin/providers","PUT",data);
  await loadModels();status("模型已保存，请到「配置」选择主备顺序");
});
