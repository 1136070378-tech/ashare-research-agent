import {element as el} from "./shared.js?v=3";

const num = (x, d = 2) => Number.isFinite(x) ? x.toLocaleString("zh-CN", {
  minimumFractionDigits:d, maximumFractionDigits:d,
}) : "—";
const pct = x => Number.isFinite(x) ? num(x * 100) + "%" : "—";
const percent = x => Number.isFinite(x) ? num(x) + "%" : "—";
const note = t => el("p", t, "note");
const tag = (s,style="") => el("span",s,"tag " + style);
function block(cls, ...children) {
  const box = el("div", undefined, cls);
  box.append(...children);
  return box;
}

function section(title, ...children) {
  const panel = el("section", undefined, "panel");
  panel.append(el("h2",title), ...children);
  return panel;
}

function header(title, caption, metrics) {
  const card = section(title, note(caption), block("metrics",...metrics.map(([label,value]) =>
    block("metric",el("small",label),el("strong",String(value))))));
  card.classList.add("summary");
  return card;
}

function list(root,title,items,warn=false) {
  if (!items?.length) return;
  const ul = el("ul");
  for (const text of items) ul.append(el("li",text));
  const box = section(title,ul);
  if (warn) box.classList.add("warnbox");
  root.append(box);
}

function table(labels, rows) {
  const t=el("table");
  const tr=t.createTHead().insertRow();
  labels.forEach(s=>tr.append(el("th",s)));
  const body=t.createTBody();
  for(const {values,highlight} of rows) {
    const row=body.insertRow();
    if(highlight) row.className="accent";
    for (const val of values) {
      const td=row.insertCell();
      if (val instanceof Node) td.append(val);
      else td.textContent=val ?? "—";
    }
  }
  return block("scroll",t);
}

function reference(sources,docs) {
  return note("依据　"+[...new Set(sources.map(s=>"公告 "+(docs.findIndex(d=>d.file===s.file)+1)+" · 第 "+s.page+" 页"))].join("　/　"));
}

export function showNotices(root,data,links=new Map()) {
  const docs=data.notices;
  const passed=data.checks.filter(c=>c.status==="通过").length;
  root.append(header(data.company+" · 公告更新",data.ticker+"　"+(data.report_date?"基准研报 "+data.report_date:"独立阅读，未关联研报"),
    [["已读公告",docs.length+" 份"],data.checks.length?["复算通过",passed+" / "+data.checks.length]:["金额与股数复算","无适用项"],
      ["建议调整",data.updates.filter(u=>u.action==="调整").length+" 项"],["留待跟踪",data.todos.length+" 项"]]));
  const changed = [...docs].reverse().find(d=>d.facts.some(f=>f.key==="old_dps") && d.facts.some(f=>f.key==="dps"));
  if (changed) {
    const value=key=>changed.facts.find(f=>f.key===key)?.value;
    const change=el("p", (changed.period||changed.date||"")+" 每股分红　"+value("old_dps")+" → "+value("dps"), "advice");
    if(value("rounding"))change.append("　·　"+value("rounding"));
    root.firstElementChild.append(change);
  }
  const events=section("披露进展");
  for(const [i,d] of docs.entries()) {
    const details=el("details",undefined,"evidence");
    details.append(el("summary","查看 "+d.facts.length+" 条证据与页码"));
    const grid=block("facts");
    for(const f of d.facts) {
      const label=note(f.label+"　·　");
      const page="第 "+f.page+" 页";
      if(links.has(d.file)) {
        const link=el("a",page);
        link.href=links.get(d.file)+"#page="+f.page;
        link.target="_blank";link.rel="noopener noreferrer";
        label.append(link);
      } else label.append(page);
      grid.append(block("fact",label,el("strong",f.value),note(f.quote)));
    }
    details.append(note(d.file),grid);
    const highlights=d.facts.filter(f=>["old_dps","annual_dps","dps","buy_shares","buy_cost","forecast","old_limit","limit"].includes(f.key));
    const item=block("item",
      block("line",block("row",tag("公告 "+(i+1)),el("strong",d.date || "日期未识别"),el("span",d.title || d.file)),
        tag(d.status, "neutral")),note([d.relation,d.period].filter(Boolean).join("　·　")));
    if(highlights.length)item.append(el("p",highlights.map(f=>f.label+"　"+f.value).join("　·　"),"advice"));
    item.append(details);
    events.append(item);
  }
  const advice=section("旧研报应如何更新");
  for(const u of data.updates) {
    const item=block("item",block("row",tag(u.action,u.action==="调整"?"warn":u.action==="保留"?"ok":""),el("h3",u.label)));
    if(u.original) item.append(el("blockquote","原文　"+u.original));
    item.append(el("p",u.suggestion,"advice"),reference(u.sources,docs));
    advice.append(item);
  }
  if(!data.updates.length) advice.append(note("暂未找到可以明确更新的内容，请结合公告日期与原页判断。"));
  if(!data.report_date) advice.firstChild.textContent="对研究判断的影响";
  root.append(advice,events);
  if(data.checks.length) root.append(section("金额与股数复算",table(["核对项目","复算过程","结果","状态"],
    data.checks.map(c=>({values:[block("wrap",el("b",c.label),reference(c.sources,docs)),block("wrap",el("span",c.formula)),
      block("wrap",el("strong",c.result)),tag(c.status,c.status==="通过"?"ok":"warn")]})))));
  list(root,"下一步跟踪",data.todos);
  list(root,"阅读提示",[...data.warnings,...data.duplicates.map(name=>"已跳过重复公告　"+name)],true);
}

export function showReview(root,data) {
  const {summary:s,rows}=data;
  root.append(header(data.ticker+" · 预测复盘","基准研报 "+data.as_of+"　/　核对截至 "+data.cutoff,
    [["可跟踪条目",s.total],["已核对",s.matched],["暂作对照",s.provisional??0],["尚未到期",s.pending],["待补证或核查",s.missing]]));
  if(!rows.length) root.append(section("暂未找到可跟踪预测",note("请检查原报告是否保存年度营收预测、年度机构 EPS、目标价或分项估值。")));
  else {
    const scoreTable=table(["预测来源与指标","预测值","实际值","预测 − 实际","绝对误差率","基准误差率","状态"],
      rows.map((r,i)=>{
        const rev=r.metric==="revenue";
        const unit=rev?"亿元":"元/股";
        const money=x=>Number.isFinite(x)?num(x/(rev?1e8:1),rev?2:4):"—";
        return {values:[block("wrap",el("b",(i+1)+"　"+r.year+" 年 · "+r.label),note(r.source+"（"+unit+"）")),
          money(r.forecast),money(r.actual),money(r.error),percent(r.error_pct),percent(r.baseline_error_pct),
          tag(r.status,r.status==="已核对"?"ok":r.status==="未到期"?"neutral":"warn")]};
      }));
    root.append(section("原预测与实际表现",note("误差率按预测与实际差额的绝对值除以实际值绝对值计算。收入和 EPS 与上年持平比较，价格与报告时价格比较。"),
      scoreTable));
    const panel=section("偏差解释与待核实证据");
    rows.forEach((r,i)=>{
      const item=block("item",block("line",el("h3",(i+1)+"　"+r.year+" 年 · "+r.source+" · "+r.label),
        tag(r.status==="已核对" && r.better === true?"优于基准":r.status,"neutral")),
        note("预测日 "+r.forecast_date+"　·　对照期末 "+r.due_date+"　·　"+r.basis),el("p",r.explanation,"advice"));
      if(r.basis_note) item.append(note(r.basis_note));
      if(r.actual_date) item.append(note((r.actual_source||"资料")+"　"+r.actual_date_kind+" "+r.actual_date));
      if(Number.isFinite(r.baseline)) item.append(note("基准　"+r.baseline_source+"　"+num(r.baseline,r.metric==="revenue"?2:4)+" "+r.unit));
      if(r.evidence?.length) item.append(el("p","建议核实　"+r.evidence.join("、"),"citation"));
      panel.append(item);
    });
    root.append(panel);
  }
  list(root,"复盘边界",data.warnings,true);
}

function curve(data) {
  const rows=data.frontier.filter(p=>Number.isFinite(p.margin));
  if(!rows.length) return note("在所列增速与 0%–100% 利润率范围内未找到有效解。");
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  function draw(tag,attrs,content) {
    const node=document.createElementNS(svg.namespaceURI,tag);
    for(const [k,v] of Object.entries(attrs)) node.setAttribute(k,v);
    if(content!==undefined) node.textContent=content;
    svg.append(node);
    return node;
  }
  svg.setAttribute("viewBox","0 0 760 278");
  svg.setAttribute("class","diagram");
  svg.setAttribute("role","img");
  svg.setAttribute("aria-label","支撑同一价格所需的营收增速与 EBITDA 利润率，逐点结果见下表");
  const min=rows[0].growth, max=rows.at(-1).growth, h=data.history;
  const x=g=>max===min?390:65+640*(g-min)/(max-min);
  const y=m=>226-196*m;
  const label=(x,y,t,anchor="middle",fill="#50647e")=>draw("text",{x,y,fill,"font-size":13,"text-anchor":anchor},t);
  if(h.margin_n>=2) {
    const top=y(Math.min(1,h.margin_max)),bottom=y(Math.max(0,h.margin_min));
    if(bottom>top) draw("rect",{x:65,y:top,width:640,height:bottom-top,fill:"#c7eee2"});
  }
  for(let i=0;i<=4;i++){
    const yy=y(i/4);
    draw("line",{x1:65,x2:705,y1:yy,y2:yy,stroke:"#d7e1ef","stroke-dasharray":"4 3"});
    label(52,yy+4,i*25+"%","end");
    if(max>min||i===2) label(max===min?390:65+i*160,248,num(100*(min+(max-min)*i/4),1)+"%");
  }
  label(65,16,"EBITDA 利润率","start");label(390,273,"年营收增速");
  draw("polyline",{points:rows.map(r=>[x(r.growth),y(r.margin)].join(",")).join(" "),fill:"none",stroke:"#175bda","stroke-width":2.6});
  for(const r of rows) {
    const focus=r.label.includes("自定义");
    const c=draw("circle",{cx:x(r.growth),cy:y(r.margin),r:focus?7:4.7,fill:focus?"#be5506":"#175bda",stroke:"#fff","stroke-width":1.5});
    const title=document.createElementNS(svg.namespaceURI,"title");
    title.textContent=r.label+"　"+pct(r.growth)+" → "+pct(r.margin);c.append(title);
  }
  return block("scroll",svg);
}

export function showReverse(root,data) {
  if(!data.available){root.append(section("本份报告无法反推",note(data.reason)));return;}
  const h=data.history;
  const box=header("支撑 "+num(data.price)+" 元股价的经营条件",data.price_source+"　·　显式预测 "+data.horizon+" 年　·　其余参数固定",
    [["基准 EBITDA 利润率",pct(data.base_margin)],["对应年营收增速",pct(data.implied_growth)],["加权平均资本成本",pct(data.wacc)],["永续增长率",pct(data.terminal_growth)]]);
  box.append(el("p",data.summary,"advice"));
  const range=(k)=>h[k+"_n"]>=2?pct(h[k+"_min"])+" 至 "+pct(h[k+"_max"])+"（"+h[k+"_n"]+" 期）":"有效样本不足";
  const history="历史营收增速 "+range("growth")+"　/　EBITDA 利润率 "+range("margin");
  root.append(box,section("同一价格下的增速与利润率",note(history),curve(data),
    note("蓝点为可求解的情景，连线仅辅助阅读。"+(h.margin_n>=2?"浅绿带为历史利润率范围。":"")+
      (data.frontier.some(r=>r.label.includes("自定义") && r.margin!==null)?"橙点为自定义增速。":"")),
    table(["情景","年营收增速","所需利润率","偏离基准（百分点）","回代股价（元）","与历史利润率对比"],data.frontier.map(r=>({
      values:[r.label,pct(r.growth),pct(r.margin),r.margin_gap===null?"—":num(Math.abs(r.margin_gap)<1e-7?0:r.margin_gap*100),
        num(r.price),block("wrap",el("span",r.status))],highlight:r.label.includes("自定义")})))));
  list(root,"下一份财报要验证什么",data.checks);
  list(root,"模型假设与限制",data.notes);
}
