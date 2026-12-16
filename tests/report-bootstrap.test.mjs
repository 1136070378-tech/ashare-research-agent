import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";

test("report entry and lazy chunks share one application module URL", async () => {
  // Query strings are part of ES module identity. A stale back-import starts
  // a second React root and crashes while removing the Suspense placeholder.
  const files = ["frontend/report.html", "static/index.html",
    "static/assets/ArtifactDetailPage-CJmWQ8aB.js",
    "static/assets/SettingsPage-DbnZXDzN.js", "static/assets/bundle-RXG3Kco_.js"];
  const urls = await Promise.all(files.map(async file => {
    const source = await readFile(new URL("../" + file, import.meta.url), "utf8");
    const matches = [...source.matchAll(/(?:src=["']|(?:from|import)["'])([^"']*index-FEqZq3m-\.js(?:\?[^"']*)?)["']/g)];
    assert.equal(matches.length, 1, file);
    return new URL(matches[0][1], "https://report.invalid/assets/").href;
  }));
  assert.equal(new Set(urls).size, 1, urls.join("\n"));
});
