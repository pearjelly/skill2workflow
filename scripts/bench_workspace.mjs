// Compare the same offline run filter on both workspaces using one Chromium process.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { chromium } from "../web/node_modules/playwright/index.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
const reopen = process.argv.includes("--topology-reopen");
const titleEdit = process.argv.includes("--topology-title");
const topology = titleEdit || reopen;
const baseline = process.argv.slice(2).find(arg => !arg.startsWith("--")) || (reopen ? "19a9ba8" : titleEdit ? "29d2741" : "2a432eb");
const observeDom = process.argv.includes("--observe-dom");
const runs = 400;
const fixture = JSON.parse(readFileSync(new URL("../examples/control-plane-snapshot.json", import.meta.url)));
fixture.runs = Array.from({ length: runs }, (_, index) => ({
  ...fixture.runs[index % 2], run_id: "run_bench_" + String(index).padStart(4, "0"),
}));
fixture.summary.run_count = runs;
fixture.summary.run_status_counts = { completed: runs / 2, failed: runs / 2 };
const upload = { name: "bench.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(fixture)) };
const query = fixture.runs[42].run_id;
const browser = await chromium.launch({ channel: "chrome", headless: true });
const versions = topology ? ["baseline", "candidate"].map(name => ({ name, page: "index.html" })) : [
  { name: "baseline", page: "control.html", filter: "#filter-input", rows: "#run-rows" },
  { name: "candidate", page: "index.html?view=control", filter: "[aria-label='Filter records']", rows: ".studio-table tbody" },
];

function editingFixture() {
  const workflow = JSON.parse(readFileSync(root + "examples/workflows/approval-flow.workflow.json"));
  const step = workflow.nodes.find(n => n.type === "step");
  const steps = Array.from({length: 98}, (_, i) => {
    const { on_failure, ...node } = step;
    return {...node, id: "step_" + i, title: "Step " + i, produces: [], on_success: i === 97 ? "end" : "step_" + (i + 1)};
  });
  workflow.nodes = [{...workflow.nodes[0], on_success: steps[0].id}, ...steps, workflow.nodes.at(-1)];
  workflow.edges = workflow.nodes.slice(0, -1).map((node, i) => ({
    ...workflow.edges[0], id: "edge_" + i, from: node.id, to: node.on_success,
  }));
  return {name: "hundred-nodes.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(workflow))};
}

// Historical commits hold their bundles in Git. Later baselines can use the
// prepared assets of a detached checkout, verified against that commit's hashes.
function baselineFile(path) {
  const directory = process.env.WORKSPACE_BASELINE_ASSETS;
  if (directory && /^web\/assets\/(vendor|workspace)\.js$/.test(path)) {
    const name = path.split("/").at(-1);
    const fingerprint = execFileSync("git", ["show", baseline + ":web/workspace.sha256"], { cwd: root, encoding: "utf8" });
    const bytes = readFileSync(directory + "/" + name);
    assert.ok(fingerprint.split("\n").includes(createHash("sha256").update(bytes).digest("hex") + "  " + name),
      "prepared baseline asset must match " + baseline + ":" + path);
    return bytes;
  }
  return execFileSync("git", ["show", baseline + ":" + path], { cwd: root });
}

async function open(version) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.route("**/*", async route => {
    const path = new URL(route.request().url()).pathname.slice(1);
    if (!/^(?:web|examples)\/[a-zA-Z0-9_./-]+$/.test(path) || path.includes("..")) {
      return route.fulfill({ status: 404, body: "{}" });
    }
    const body = version.name === "baseline"
      ? baselineFile(path)
      : readFileSync(root + path);
    const mime = { html: "text/html", css: "text/css", js: "text/javascript", json: "application/json" };
    return route.fulfill({ contentType: mime[path.split(".").pop()], body });
  });
  await page.goto("http://workspace.test/web/" + version.page);
  if (topology) {
    const title = page.getByLabel("Title", {exact:true});
    await title.waitFor();
    await page.getByLabel("Open DSL or SKILL.md").setInputFiles(editingFixture());
    await page.waitForFunction(() => document.querySelectorAll("svg .studio-node").length === 100);
    return {...version, page, title};
  }
  if (version.name === "candidate") {
    await page.getByLabel("Snapshot source").selectOption("file");
  }
  await page.locator(version.name === "baseline" ? "#snapshot-file" : "input[type=file]").setInputFiles(upload);
  if (version.name === "baseline") await page.locator("[data-view=runs]").click();
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Performance.enable");
  await page.evaluate(([selector, rows, query, observeDom]) => {
    document.addEventListener("keydown", (event) => {
      if (!event.target.matches(selector)) return;
      const trial = window.filterTrial;
      if (!trial) return;
      trial.firstKey ??= performance.now();
      trial.lastKey = performance.now();
    }, true);
    document.addEventListener("input", (event) => {
      if (!event.target.matches(selector)) return;
      const trial = window.filterTrial;
      if (!trial?.firstKey) return;
      const start = performance.now();
      requestAnimationFrame(() => trial.frames.push(performance.now() - start));
      if (event.target.value === query) {
        const hasMatch = () => {
          const matches = document.querySelector(rows)?.rows;
          return matches?.length === 1 && matches[0].textContent.includes(query);
        };
        if (observeDom) {
          if (hasMatch()) trial.dom = performance.now();
          else {
            const observer = new MutationObserver(() => {
              if (hasMatch()) {
                trial.dom = performance.now();
                observer.disconnect();
              }
            });
            observer.observe(document.body, { childList: true, characterData: true, subtree: true });
          }
        }
        const checkResult = () => {
          if (hasMatch()) trial.result = performance.now();
          else if (window.filterTrial === trial) requestAnimationFrame(checkResult);
        };
        requestAnimationFrame(checkResult);
      }
    }, true);
  }, [version.filter, version.rows, query, observeDom]);
  return { ...version, page, cdp };
}

async function measure({ page, cdp, filter, rows }) {
  const input = page.locator(filter);
  await input.fill("");
  await page.waitForFunction(([sel, count]) => document.querySelector(sel)?.rows.length === count, [rows, runs]);
  await input.focus();
  const metric = async () => {
    const { metrics } = await cdp.send("Performance.getMetrics");
    return Object.fromEntries(metrics.map(({ name, value }) => [name, value]));
  };
  const start = await metric();
  await page.evaluate(() => { window.filterTrial = { frames: [] }; });
  await page.keyboard.type(query, { delay: 8 });
  await page.waitForFunction(([sel, value]) => {
    const list = document.querySelector(sel)?.rows;
    return list?.length === 1 && list[0].textContent.includes(value);
  }, [rows, query]);
  const timings = await page.evaluate(async () => {
    await new Promise(resolve => requestAnimationFrame(resolve));
    const now = performance.now();
    const { firstKey, lastKey, frames, result, dom } = window.filterTrial;
    return { settled_ms: now - firstKey, first_key_to_result_ms: result - firstKey,
             last_key_to_result_ms: result - lastKey, dom_ms: dom === undefined ? null : dom - lastKey, frames };
  });
  assert.equal(timings.frames.length, query.length);
  assert.ok(Number.isFinite(timings.last_key_to_result_ms));
  if (observeDom) assert.ok(Number.isFinite(timings.dom_ms));
  const frames = [...timings.frames].sort((a, b) => a - b);
  const end = await metric();
  return { settled_ms: timings.settled_ms, first_key_to_result_ms: timings.first_key_to_result_ms,
           last_key_to_result_ms: timings.last_key_to_result_ms,
           ...(observeDom ? { last_key_to_matching_dom_ms: timings.dom_ms } : {}),
           input_to_frame_median_ms: (frames[(frames.length - 1) >> 1] + frames[frames.length >> 1]) / 2,
           input_to_frame_p95_ms: frames[Math.ceil(frames.length * .95) - 1],
           main_thread_ms: 1000 * (end.TaskDuration - start.TaskDuration),
           script_ms: 1000 * (end.ScriptDuration - start.ScriptDuration) };
}

async function measureTitle({page, title}, i) {
  const value = "Flow " + i;
  await title.focus();
  await title.press("ControlOrMeta+a");
  await title.evaluate((input, value) => {
    window.titleTrial = {frames: []};
    const observe = event => {
      if (event.target !== input) return;
      const start = performance.now(), trial = window.titleTrial;
      const finalInput = event.target.value === value;
      trial.first ??= start;
      requestAnimationFrame(() => {
        const now = performance.now();
        trial.frames.push(now - start);
        if (finalInput && !trial.result &&
            document.querySelector("g[aria-pressed=true]")?.getAttribute("aria-label") === value + " (start)") {
          trial.result = now;
        }
      });
      trial.last = start;
      if (finalInput) document.removeEventListener("input", observe, true);
    };
    document.addEventListener("input", observe, true);
  }, value);
  await page.keyboard.type(value, {delay: 8});
  await page.waitForFunction(() => window.titleTrial.result);
  return page.evaluate(() => {
    const {first, last, frames, result} = window.titleTrial;
    return {first_input_to_matching_frame_ms: result - first, last_input_to_matching_frame_ms: result - last,
      input_to_frame_median_ms: frames.sort((a,b) => a-b)[Math.floor(frames.length / 2)]};
  });
}

async function measureReopen({ page }) {
  const tab = name => page.getByRole("button", {name, exact: true});
  await tab("Source").click();
  await page.getByLabel("Workflow DSL source").waitFor();
  await tab("Topology").evaluate(button => {
    window.reopened = null;
    button.addEventListener("click", () => {
      const start = performance.now();
      function frame() {
        const nodes = document.querySelectorAll(".studio-graph svg .studio-node");
        if (nodes.length === 100 && nodes[0].getAttribute("aria-label") === "Start (start)")
          window.reopened = performance.now() - start;
        else requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
    }, { once: true, capture: true });
  });
  await tab("Topology").click();
  await page.waitForFunction(() => window.reopened !== null);
  return {click_to_graph_frame_ms: await page.evaluate(() => window.reopened)};
}

try {
  const opened = [];
  for (const version of versions) opened.push(await open(version));
  const samples = { baseline: [], candidate: [] };
  for (let iteration = 0; iteration < 9; iteration++) {
    // Alternate order and discard two warmups to reduce startup and ordering bias.
    for (const surface of iteration % 2 ? [...opened].reverse() : opened) {
      await surface.page.bringToFront();
      const measurement = reopen ? await measureReopen(surface) : titleEdit ? await measureTitle(surface, iteration) : await measure(surface);
      if (iteration >= 2) samples[surface.name].push(measurement);
    }
  }
  const medians = Object.fromEntries(Object.entries(samples).map(([name, values]) => [
    name, Object.fromEntries(Object.keys(values[0]).map(key => [
      key, +values.map(v => v[key]).sort((a, b) => a - b)[3].toFixed(2),
    ])),
  ]));
  assert.equal(samples.baseline.length, 7);
  console.log(JSON.stringify({ chromium: browser.version(), baseline, ...(topology ? {fixture_nodes: 100, operation: reopen ? "reopen topology from source" : "edit selected title",
      fixture_bytes: editingFixture().buffer.length} : {fixture_runs: runs, fixture_bytes: upload.buffer.length, query}), repetitions: 7, medians, samples }, null, 2));
} finally {
  await browser.close();
}
