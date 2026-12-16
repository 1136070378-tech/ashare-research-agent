import assert from "node:assert/strict";
import test from "node:test";
import {beginReport, enableWord, printSummary} from "../frontend/assets/report-export.js";
import {reportInsights} from "../frontend/assets/report-insights.js";

function element() {
  return {
    children: [], textContent: "", hidden: false, isConnected: true,
    append(...items) { this.children.push(...items); },
    prepend(...items) { this.children.unshift(...items); },
  };
}

function setup(t) {
  const controls = {"export-word": element(), "word-error": element()};
  const globals = {
    document: {getElementById: id => controls[id], createElement: element},
    location: {pathname: "/workspace/report", search: "?id=A"},
    fetch: async () => { throw Error("Unexpected request"); },
  };
  for (const [k, v] of Object.entries(globals)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, k);
    Object.defineProperty(globalThis,k,{configurable:true,writable:true,value:v});
    t.after(() => old ? Object.defineProperty(globalThis,k,old) : delete globalThis[k]);
  }
  return controls["export-word"];
}

test("switching versions invalidates pending audits and Word downloads", async t => {
  const button = setup(t);
  const container = element();
  const activeA = beginReport(container, {id:"A"});
  enableWord({id:"A"},activeA);
  const requests = [];
  let finish;
  globalThis.fetch = url => {
    requests.push(url);
    return new Promise(resolve => { finish = resolve; });
  };
  const oldClick = button.onclick;
  const pending = oldClick();
  location.search = "?id=B";
  await oldClick();
  assert.deepEqual(requests, ["/api/local/reports/A/word"]);
  const activeB = beginReport(container,{id:"B"});
  assert.equal(button.hidden,true);
  assert.equal(activeA(),false);
  assert.equal(beginReport(container,{id:"A"})(),false);
  assert.equal(activeB(),true);
  enableWord({id:"B"},activeB);
  finish({ok:true,blob:async () => new Blob(["old"])});
  await pending;
  assert.equal(document.getElementById("word-error").hidden,true);
  assert.equal(button.disabled,false);
  assert.equal(button.textContent,"导出 Word");
  beginReport(container,{id:"B"});
  assert.equal(activeB(),false);
  assert.equal(button.onclick,null);
});

test("legacy snapshots use the legacy download and show a dependency error", async t => {
  const button = setup(t);
  location.search = "?legacy=1";
  const a = {id:"original-id"};
  enableWord(a,beginReport(element(),a));
  let path;
  globalThis.fetch = async url => {
    path = url;
    return {ok:false,json:async () => ({detail:"请安装 python-docx"})};
  };
  await button.onclick();
  assert.equal(path,"/api/local/reports/workspace-legacy/word");
  assert.match(document.getElementById("word-error").textContent, /python-docx/);
  assert.equal(button.disabled,false);
});

function textOf(node) {
  return node.textContent + node.children.map(textOf).join("");
}

test("only an unrestricted cover promotes a recommendation and DCF assumptions", t => {
  setup(t);
  for (const [override,restricted] of [
    [{},false],
    [{valuation_withheld:true},true],
    [{valuation_synthesis:{valuation_withheld:true}},true],
    [{numeric_audit:{artifact_status:"blocked"}},true],
    [{valuation_synthesis:{financial_sector:true}},true],
    [{currency:{quote_currency:"USD",reporting_currency:"CNY"}},true],
  ]) {
    const a = {ticker:"600519.SH", outputs:{structured:{
      currency:{quote_currency:"CNY",reporting_currency:"CNY"},
      financial_modeling:{wacc:0.09}, thesis:{key_takeaways:["旧目标价 180 元"]}, ...override,
    }}};
    const {blocked} = reportInsights(a);
    assert.equal(Boolean(blocked),restricted);
    const cover = textOf(printSummary(a,blocked));
    assert.equal(cover.includes("旧目标价"), !restricted);
    assert.equal(cover.includes("9.00%"), !restricted);
    assert.equal(cover.includes("仅供核查"), restricted);
  }
});
