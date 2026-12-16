/* One-click PDF export controller for /workspace/report (print-to-PDF lifecycle). */

const button = document.getElementById("export-pdf");
const root = document.getElementById("root");

const readiness = {
  mounted: false,
  supplements: false,
  governanceExpected: false,
  governanceDone: false,
  enabled: false,
  meta: null,
  routeKey: typeof location !== "undefined" ? `${location.pathname}${location.search}` : "",
  generation: 0,
};

let savedState = null;
let fallbackTimer = null;
let governanceTimer = null;

function sanitizeFilenamePart(value) {
  return String(value || "")
    .replace(/[\u0000-\u001f\u007f/\\:*?"<>|]/g, " ")
    .replace(/\s+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 60);
}

function buildReportTitle() {
  const meta = readiness.meta;
  if (!meta) return document.title;
  const company = sanitizeFilenamePart(meta.company);
  const ticker = sanitizeFilenamePart(meta.ticker);
  const stamp = typeof meta.createdAt === "string" && /^\d{4}-\d{2}-\d{2}/.test(meta.createdAt)
    ? meta.createdAt.slice(0, 10).replaceAll("-", "")
    : "";
  const parts = [company, ticker, "研报", stamp].filter(Boolean);
  return parts.length >= 2 ? parts.join("_") : document.title;
}

export function preparePrint() {
  if (savedState) return;
  const details = Array.from(
    document.querySelectorAll("#root details, #workspace-report-notes details, .report-export-notes details"),
  );
  savedState = {
    title: document.title,
    details: details.map((node) => [node, node.open]),
  };
  for (const node of details) {
    if (
      !node.hidden
      && node.id !== "report-transcript"
      && !node.hasAttribute("data-print-skip-auto-open")
    ) {
      node.open = true;
    }
  }
  const nextTitle = buildReportTitle();
  if (nextTitle) document.title = nextTitle;
}

export function restorePrint() {
  if (!savedState) return;
  for (const [node, wasOpen] of savedState.details) {
    if (node.isConnected) node.open = wasOpen;
  }
  document.title = savedState.title;
  savedState = null;
}

function clearTimers() {
  if (fallbackTimer) {
    clearTimeout(fallbackTimer);
    fallbackTimer = null;
  }
  if (governanceTimer) {
    clearTimeout(governanceTimer);
    governanceTimer = null;
  }
}

function resetReadiness(newRouteKey) {
  document.getElementById("print-warning").hidden = true;
  for (const id of ["export-word", "word-error", "compare-report", "copy-summary"]) {
    const item = document.getElementById(id);
    if (item) item.hidden = true;
  }
  clearTimers();
  readiness.generation += 1;
  readiness.mounted = false;
  readiness.supplements = false;
  readiness.governanceExpected = false;
  readiness.governanceDone = false;
  readiness.enabled = false;
  readiness.meta = null;
  if (newRouteKey !== undefined) readiness.routeKey = newRouteKey;
  if (button) {
    button.disabled = true;
    button.title = "报告加载完成后可导出 PDF";
  }
}

function markEnabled({partialReason = ""} = {}) {
  if (readiness.enabled || !button) return;
  readiness.enabled = true;
  clearTimers();
  const gen = readiness.generation;
  const finish = () => {
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        if (readiness.generation !== gen || !readiness.enabled) return;
        button.disabled = false;
        const renderErrors = Array.isArray(readiness.meta?.renderErrors) ? readiness.meta.renderErrors : [];
        if (partialReason || renderErrors.length) {
          button.dataset.printState = "partial";
          const note = partialReason || `部分附加模块渲染异常（${renderErrors.join("、")}）`;
          const warning = document.getElementById("print-warning");
          warning.hidden = false;
          warning.textContent = note;
          button.title = `${note}；仍可在打印对话框中选择“另存为 PDF”打印当前已加载章节`;
        } else {
          button.dataset.printState = "ready";
          button.title = "导出 A4 高清矢量 PDF（在系统打印对话框中选择“另存为 PDF”）";
        }
      });
    });
  };
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(finish, finish);
  } else {
    finish();
  }
}

function checkReady() {
  if (readiness.enabled) return;
  if (!readiness.mounted || !readiness.supplements) return;
  if (readiness.governanceExpected && !readiness.governanceDone) return;
  markEnabled();
}

function applySupplementsMeta(detail) {
  if (!detail || typeof detail !== "object") return;
  readiness.meta = detail;
  readiness.supplements = true;
  readiness.governanceExpected = Boolean(detail.isAShare && detail.type === "equity_research");
  if (readiness.governanceExpected && !readiness.governanceDone) {
    const gen = readiness.generation;
    if (governanceTimer) clearTimeout(governanceTimer);
    governanceTimer = setTimeout(() => {
      if (readiness.generation === gen && !readiness.governanceDone) {
        readiness.governanceDone = true;
        markEnabled({partialReason: "治理附加模块加载超时，当前按部分就绪状态开放打印"});
      }
    }, 2500);
  }
  inspectDom();
}

function inspectDom() {
  if (!root) return;
  const currentRoute = `${location.pathname}${location.search}`;
  if (currentRoute !== readiness.routeKey) {
    resetReadiness(currentRoute);
  }
  const hasDetailPage = Boolean(root.querySelector('[data-testid="artifact-detail-page"]'));
  if (!hasDetailPage && (readiness.mounted || readiness.enabled)) {
    resetReadiness(currentRoute);
    return;
  }
  if (!readiness.mounted && hasDetailPage) {
    readiness.mounted = true;
    const gen = readiness.generation;
    if (fallbackTimer) clearTimeout(fallbackTimer);
    // Fallback so compact / error pages without supplements still become printable with disclosure.
    fallbackTimer = setTimeout(() => {
      if (readiness.generation === gen && !readiness.enabled && root.querySelector('[data-testid="artifact-detail-page"]')) {
        markEnabled({partialReason: "附加研究模块尚未全部加载，当前按部分就绪状态开放打印"});
      }
    }, 3000);
  }
  if (readiness.governanceExpected && !readiness.governanceDone
      && root.querySelector(".workspace-a-share-governance")) {
    readiness.governanceDone = true;
  }
  checkReady();
}

if (button) {
  window.addEventListener("workspace-report:supplements-ready", (event) => {
    const currentRoute = `${location.pathname}${location.search}`;
    if (currentRoute !== readiness.routeKey) resetReadiness(currentRoute);
    applySupplementsMeta(event.detail || {});
  });

  window.addEventListener("popstate", () => {
    resetReadiness(`${location.pathname}${location.search}`);
    inspectDom();
  });

  if (root) {
    const observer = new MutationObserver(() => {
      inspectDom();
    });
    observer.observe(root, {childList: true, subtree: true});
    if (window.__workspaceReportMeta) {
      applySupplementsMeta(window.__workspaceReportMeta);
    } else {
      inspectDom();
    }
  }

  window.addEventListener("beforeprint", preparePrint);
  window.addEventListener("afterprint", restorePrint);

  // Only fall back to matchMedia("print") when beforeprint/afterprint is unavailable,
  // avoiding premature Safari WebKit restorePrint() while the native print sheet is still open.
  if (!("onbeforeprint" in window)) {
    const printQuery = window.matchMedia ? window.matchMedia("print") : null;
    if (printQuery && typeof printQuery.addEventListener === "function") {
      printQuery.addEventListener("change", (event) => {
        if (event.matches) preparePrint();
        else restorePrint();
      });
    }
  }

  button.addEventListener("click", async () => {
    if (button.disabled || readiness.routeKey !== location.pathname + location.search) return;
    const generation = readiness.generation;
    await document.fonts.ready;
    if (generation !== readiness.generation || button.disabled) return;
    preparePrint();
    window.print();
  });
}
