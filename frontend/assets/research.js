import {api, byId as $, element as el, message, reportUrl} from "./shared.js?v=3";
import {showNotices, showReview, showReverse} from "./research-view.js";

const picker=$("report-picker"), later=$("later");
const reports=new Map(), pending=new Map();
const url=new URL(location.href);
const renderers={notices:showNotices,review:showReview,reverse:showReverse};
const captions={notices:"公告更新",review:"预测复盘",reverse:"反向估值"};
const result=id=>$(id).querySelector(".results");
const status=id=>$(id).querySelector(':scope > [role="status"]');
let lastReview;
const localPdfs=new Map();

function tab(id) {
  for(const b of document.querySelectorAll("[data-panel]")){
    const active=b.dataset.panel===id;
    $(b.dataset.panel).hidden=!active;
    if(active)b.setAttribute("aria-current","page");
    else b.removeAttribute("aria-current");
  }
  url.searchParams.set("tab",id);
  history.replaceState(null,"",url);
}
for(const b of document.querySelectorAll("[data-panel]"))b.onclick=()=>tab(b.dataset.panel);
const initial=url.searchParams.get("tab");
tab(Object.hasOwn(renderers,initial)?initial:"notices");

function clear(id) {
  if(id==="notices"){
    for(const url of localPdfs.values()) URL.revokeObjectURL(url);
    localPdfs.clear();
  }
  pending.get(id)?.abort();
  pending.delete(id);
  result(id).replaceChildren();
  message(status(id),"");
  if(id==="review") {
    lastReview=null;
    $("ai-panel").hidden=true;
    $("reflect").disabled=false;
    message($("ai-status"),"");
  }
  const form=$(id).querySelector("form");
  form.querySelector(".primary").disabled=id!=="notices"&&!picker.value;
}
function select() {
  clearFilings();
  const key=picker.value, row=reports.get(key);
  $("code").value=row?.code||"";
  $("code").disabled=!!row;
  $("open-report").hidden=!row;
  if(row) {
    $("open-report").href=reportUrl(key);
    url.searchParams.set("id",key);
  } else url.searchParams.delete("id");
  history.replaceState(null,"",url);
  $("pdfs").value="";
  $("records").replaceChildren();
  $("basis").value="";
  $("price").value="";
  $("growth").value="";
  later.length=1;
  for(const r of reports.values()) {
    if(row&&r.security===row.security&&r.day>row.day)later.add(new Option(r.label,r.id));
  }
  for(const id of Object.keys(renderers))clear(id);
  for(const id of ["review","reverse"]){
    if(!row)message(status(id),"请先在页面上方选择基准研报。还没有报告时，可先返回工作台生成一份。");
  }
  $("add-record").disabled=!row;
}
picker.onchange=select;
// A verified revenue basis only applies to the selected pair of snapshots.
later.onchange=()=>{$("basis").value="";clear("review");};

async function init(){
  const key=url.searchParams.get("id");
  picker.disabled=true;
  $("notice-form").inert=true;
  $("check-forecasts").disabled=true;
  $("add-record").disabled=true;
  $("solve").disabled=true;
  try{
    for(let offset=0;;offset+=100) {
      const data=await api("/api/local/research/reports?offset="+offset);
      for(const row of data.items){
        if(reports.has(row.id))continue;
        const localTime=new Date(row.time).toLocaleString("zh-CN",{hour12:false,timeZone:"Asia/Shanghai"});
        row.label=row.ticker+"　"+localTime+(row.id==="workspace-legacy"?" · 旧导出":"");
        reports.set(row.id,row);
        picker.add(new Option(row.label,row.id));
      }
      if(!data.more)break;
    }
    if(key&&reports.has(key))picker.value=key;
    else if(key)message($("history-status"),"没有找到对应的 A 股研报，请重新选择。","warn");
    select();
  } catch(error) {
    select();
    message($("history-status"),error.message,"error");
  } finally {picker.disabled=false;$("notice-form").inert=false;}
}
init();

function clearFilings() {
  pending.get("filings")?.abort();
  pending.delete("filings");
  $("filings").replaceChildren();
  $("discover").disabled=false;
}

$("code").addEventListener("input",clearFilings);
$("discover").onclick=async()=>{
  clearFilings();
  const ticker=$("code").value;
  const box=$("filings");
  if(!/^[0-9]{6}$/.test(ticker)){
    box.textContent="请先填写六位证券代码或选择基准研报。";
    return;
  }
  const task=new AbortController();
  pending.set("filings",task);
  const query=new URLSearchParams({ticker});
  if(picker.value)query.set("baseline",picker.value);
  $("discover").disabled=true;
  box.textContent="正在查询东方财富…";
  try{
    const data=await api("/api/local/research/filings?"+query,{signal:task.signal});
    if(task.signal.aborted)return;
    const head="最近 40 条内"+(data.cutoff?"筛选 "+data.cutoff+" 起的记录":"")+"，共 "+data.items.length+" 条。";
    box.replaceChildren(el("p",head+"打开链接下载原文后，在上方选择 PDF。标题仅用于发现线索。","help"));
    for(const item of data.items){
      const a=el("a",item.title);
      a.href=item.link;a.target="_blank";a.rel="noopener noreferrer";
      const row=el("p",undefined,"filing");
      row.append(el("span",item.date||"日期待核","note"),a);
      if(item.same_day)row.append(el("span","同日待核","tag warn"));
      box.append(row);
    }
  }catch(error){if(!task.signal.aborted)box.textContent=error.message;}
  finally{if(!task.signal.aborted)$("discover").disabled=false;}
};

function pdfFile(file) {
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve({name:file.name,content:reader.result.split(",")[1]});
    reader.onerror=()=>reject(new Error("读取失败，请重新选择文件。"));
    reader.readAsDataURL(file);
  });
}

function addRecord(){
  const node=$("record").content.firstElementChild.cloneNode(true);
  const field=name=>node.querySelector("[name="+name+"]");
  field("basis").onchange=()=>{
    const price=field("basis").value==="不复权收盘价";
    for(const [name,active] of [["year",!price],["trade_date",price]]){
      field(name).closest("label").hidden=!active;
      field(name).required=active;
      field(name).disabled=!active;
    }
    field("value").value="";
  };
  node.querySelector("button").onclick=()=>{node.remove();clear("review");};
  $("records").append(node);
  field("basis").focus();
  clear("review");
}
$("add-record").onclick=addRecord;

function actuals(){
  return [...$("records").children].map(node=>{
    const get=k=>node.querySelector("[name="+k+"]").value.trim();
    const basis=get("basis");
    const metric=basis==="基本每股收益"?"eps":basis==="不复权收盘价"?"price":"revenue";
    const trade_date=metric==="price"?get("trade_date"):undefined;
    return {metric,basis,ticker:reports.get(picker.value).security,trade_date,year:Number(trade_date?.slice(0,4)||get("year")),
      value:Number(get("value")),source:get("source"),disclosed_at:get("disclosed_at")};
  });
}

async function save(id,panel,label){
  const snapshot=panel.cloneNode(true);
  snapshot.querySelectorAll("button").forEach(node=>node.remove());
  snapshot.querySelectorAll('a[href^="blob:"]').forEach(node=>node.replaceWith(node.textContent));
  for(const d of snapshot.querySelectorAll("details"))d.open=true;
  const page=document.implementation.createHTMLDocument(captions[id]+" · "+label);
  page.documentElement.lang="zh-CN";
  const meta=el("meta");
  meta.setAttribute("charset","utf-8");page.head.prepend(meta);
  const viewport=el("meta");
  viewport.name="viewport";viewport.content="width=device-width,initial-scale=1";page.head.append(viewport);
  const css=[...document.styleSheets].map(sheet=>[...sheet.cssRules].map(r=>r.cssText).join("\n")).join("\n");
  page.head.append(el("style",css));
  page.body.className="lab";
  const main=el("main",undefined,"layout");
  main.append(el("h1",captions[id]),el("p",label,"help"),snapshot);
  page.body.append(main);
  const link=el("a");
  link.download=captions[id]+"_"+(reports.get(picker.value)?.code||"公告")+".html";
  link.href=URL.createObjectURL(new Blob(["<!doctype html>",page.documentElement.outerHTML],{type:"text/html;charset=utf-8"}));
  link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
}

async function run(id) {
  clear(id);
  const task=new AbortController();
  pending.set(id,task);
  const button=$(id).querySelector("form .primary");
  button.disabled=true;
  message(status(id),"正在本机分析…");
  const report=picker.value||null;
  let body={report};
  try{
    if(id==="notices"){
      const files=[...$("pdfs").files];
      if(files.length>8||files.some(f=>f.size>8388608)||files.reduce((sum,f)=>sum+f.size,0)>25165824){
        throw new Error("最多 8 份，每份上限 8 MiB，合计上限 24 MiB。");
      }
      body.ticker=$("code").value||null;
      body.files=await Promise.all(files.map(pdfFile));
    }else if(id==="review"){
      body.later=later.value||null;
      body.actuals=actuals();
      body.verified_revenue_basis=$("basis").value||null;
    }else{
      body.price=$("price").value?Number($("price").value):null;
      body.growth=$("growth").value?Number($("growth").value)/100:null;
    }
    const data=await api("/api/local/research/"+id,{method:"POST",data:body,signal:task.signal});
    if(task.signal.aborted)return;
    const panel=result(id);
    if(id==="notices"){
      for(const file of $("pdfs").files){
        localPdfs.set(file.name,URL.createObjectURL(new Blob([file],{type:"application/pdf"})));
      }
    }
    renderers[id](panel,data,localPdfs);
    const label=reports.get(report)?.label||"单独核对公告";
    const download=el("button","保存本次结果","button secondary");
    download.type="button";
    download.onclick=()=>save(id,panel,label).catch(()=>message(status(id),"本次保存失败，请重试。","error"));
    panel.firstElementChild?.append(download);
    if(id==="review"&&data.summary.matched){
      lastReview=body;
      $("ai-panel").hidden=false;
    }
    message(status(id),"");
  }catch(error){
    if(!task.signal.aborted)message(status(id),error.message,"error");
  }finally{
    if(!task.signal.aborted)button.disabled=false;
  }
}
for(const id of Object.keys(renderers)){
  const form=$(id).querySelector("form");
  form.onsubmit=e=>{e.preventDefault();run(id);};
  form.oninput=()=>clear(id);
}
$("reverse-form").onreset=()=>{clear("reverse");if(picker.value)setTimeout(()=>$("reverse-form").requestSubmit(),0);};
$("reflect").onclick=async()=>{
  const body=lastReview;
  if(!body||!confirm("使用当前配置的模型分析已核对的比较数字？此操作可能产生费用。"))return;
  $("reflect").disabled=true;
  message($("ai-status"),"正在生成复盘…");
  try{
    const reply=await api("/api/local/research/reflect?confirm=true",{method:"POST",data:body});
    if(lastReview!==body)return;
    result("review").querySelector(".reflection")?.remove();
    const box=el("section",undefined,"panel reflection");
    box.append(el("h2","AI 反思 · "+reply.model),el("p",reply.reflection,"citation"));
    result("review").append(box);
    message($("ai-status"),"完成，模型解释请与证据交叉核实。","ok");
  }catch(error){if(lastReview===body)message($("ai-status"),error.message,"error");}
  finally{if(lastReview===body)$("reflect").disabled=false;}
};
