// Run via python tests/run_export_browser.py <output-directory> [viewport-width]
// so Word and the price audit use the same fixture as the browser.
const {chromium} = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const assert = require("node:assert/strict");
const artifact = require("./fixtures/export.json");
const out = process.argv[2];
if (!out) throw Error("Specify a temporary output directory.");
fs.mkdirSync(out, {recursive: true});
const save = name => path.join(out, name);
const width = Number(process.argv[3] || 1440);
const settings = {locale:"zh-CN", viewport:{width,height:960}};
const errors = [];
async function print(page, name) {
  await page.evaluate(() => document.fonts.ready);
  await page.pdf({format:"A4", preferCSSPageSize:true, printBackground:true, path:save(name+".pdf")});
  const status = await page.evaluate(() => ({
    charts: Array.from(document.querySelectorAll(".recharts-wrapper svg.recharts-surface"), node => [node.clientWidth,node.clientHeight]),
    chapters: document.querySelectorAll('[data-testid^="chapter-"]').length,
    markers: ["F6","V9","R7","D5","E7"].filter(m => document.body.innerText.includes(m) || Array.from(document.querySelectorAll(".report-text,.value-evidence-chip")).some(node=>node.textContent.includes(m)||node.title.includes(m))),
    index: document.querySelectorAll(".report-index").length
  }));
  console.log(name, status);
  fs.writeFileSync(save(name+".txt"),await page.locator("body").innerText());
  return status;
}
async function run(browser) {
  const page = await browser.newPage(settings);
  page.setDefaultTimeout(12000);
  page.on("pageerror",e=>errors.push(e.message));
  await page.addInitScript(()=>{
    window.print=()=>{window.printed=true};
    delete window.showSaveFilePicker;
  });
  await page.route("**/*",route=>{
    const {pathname:p} = new URL(route.request().url());
    const file = p==="/workspace/report"?"frontend/report.html":
      p.startsWith("/workspace-assets/")?"frontend/assets/"+p.slice(18):
      p.startsWith("/assets/")?"static"+p:null;
    if(file && fs.existsSync(file))return route.fulfill({path:file});
    if (p.startsWith("/api/local/reports/") && process.env.EXPORT_TEST_PORT) {
      return route.continue({url:"http://127.0.0.1:"+process.env.EXPORT_TEST_PORT+p});
    }
    if(p==="/api/artifacts/"+artifact.id)return route.fulfill({json:artifact});
    return route.fulfill({json:p.includes("/timeline")?[]:{}});
  });
  await page.goto("http://127.0.0.1:"+(process.env.EXPORT_TEST_PORT || "8765")+"/workspace/report?id="+artifact.id,{waitUntil:"networkidle"});
  const pdf = page.locator("#export-pdf");
  const buttons = await page.locator('button:visible').allTextContents();
  console.log("Toolbar",buttons);
  if(process.env.EXPORT_TEST_PORT){
    const [word]=await Promise.all([page.waitForEvent("download"),page.locator("#export-word").click()]);
    await word.saveAs(save("report.docx"));
    assert.ok(fs.statSync(save("report.docx")).size>5000);
  }
  const before = await page.locator("details[open]").count();
  await pdf.click();
  await page.waitForFunction(()=>window.printed);
  const live = await print(page,"direct");
  const after = await page.locator("details[open]").count();
  const [dl] = await Promise.all([page.waitForEvent("download"),page.getByText("导出 HTML",{exact:false}).first().click()]);
  await dl.saveAs(save("report.html"));
  const offline = await browser.newPage(settings);
  offline.on("pageerror",e=>errors.push(e.message));
  await offline.route(/^https?:/,r=>{errors.push(r.request().url());return r.abort()});
  await offline.goto(pathToFileURL(path.resolve(save("report.html"))).href,{waitUntil:"networkidle"});
  const reopened = await print(offline,"offline");
  assert.deepEqual(errors,[]);
  assert.ok(await page.locator("#compare-report").isVisible());
  assert.ok(await page.locator("#copy-summary").isVisible());
  assert.equal(buttons.filter(s=>s.includes("PDF")).length,1);
  assert.equal(before,after);
  assert.ok(live.chapters>=10);
  assert.equal(reopened.chapters,live.chapters);
  for (const result of [live,reopened]) {
    assert.equal(result.charts.length,3);
    assert.equal(result.markers.length,5);
    assert.ok(result.charts.every(([w,h])=>w>0 && h>0));
  }
}
(async()=>{
 const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true});
 try{await run(browser)}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
