import assert from "node:assert/strict";
const { chromium } = await import(process.env.SKILL2WORKFLOW_PLAYWRIGHT_MODULE);
const [runId, cancelId, alice, bob, viewer, operator, admin] = process.argv.slice(2);
const browser = await chromium.launch({ channel: "chrome", headless: true });

async function openRun(page, port, id, role) {
  await page.goto("http://127.0.0.1:" + port + "/web/");
  return selectRun(page, id, role);
}

async function selectRun(page, id, role) {
  const access = page.waitForResponse(r => r.url().endsWith("/api/v1/workspace-access"));
  await page.getByRole("button", { name: "Control plane", exact: true }).click();
  assert.deepEqual(await (await access).json(), { role });
  await page.getByRole("button", { name: "Runs", exact: true }).click();
  await page.getByRole("button", { name: id, exact: true }).click();
  await page.locator("article header").getByText("waiting", { exact: true }).waitFor();
}

async function stallRead(page, path) {
  await page.evaluate(path => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const reply = await fetch(...args);
      if (reply.url.endsWith(path)) {
        window.fetch = fetch;
        reply.json = () => new Promise((_, reject) => { window.finishOldRead = () => reject(Error("obsolete lookup")); });
      }
      return reply;
    };
  }, path);
}

async function rejectStale(page) {
  await page.evaluate(async () => {
    window.finishOldRead();
    delete window.finishOldRead;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

async function approve(page, repeat = false) {
  const receipt = page.waitForResponse(r => r.url().includes("/resume?wait_ms="));
  const button = page.getByRole("button", { name: "Approve", exact: true });
  if (repeat) {
    // Both native submissions arrive before Preact can disable the button.
    await button.evaluate(btn => { btn.form.requestSubmit(btn); btn.form.requestSubmit(btn); });
  } else await button.click();
  return receipt;
}

try {
  const items = '[{"units":2,"meta":{"confirmed":true}}]';
  const waitingApprover = await browser.newPage();
  // An old access lookup can finish decoding after navigating back with a fresh role.
  await waitingApprover.goto("http://127.0.0.1:" + bob + "/web/");
  await stallRead(waitingApprover, "/api/v1/workspace-access");
  await waitingApprover.getByRole("button", {name: "Control plane", exact: true}).click();
  await waitingApprover.waitForFunction(() => !!window.finishOldRead);
  await waitingApprover.getByRole("button", {name: "Source", exact: true}).click();
  await selectRun(waitingApprover, runId, "approver");
  const draft = waitingApprover.getByLabel("ticket", { exact: true });
  await draft.fill("unfinished review");
  await rejectStale(waitingApprover);
  assert.equal(await draft.count(), 1, "stale access failure hid the current approval");
  assert.equal(await draft.inputValue(), "unfinished review");
  await draft.evaluate(field => field.setSelectionRange(3, 9));
  const snapshotRow = await waitingApprover.getByRole("button", { name: runId, exact: true }).elementHandle();
  let refreshedSnapshots = 0;
  waitingApprover.on("request", req => {
    if (req.url().endsWith("/api/v1/control-snapshot")) refreshedSnapshots++;
  });
  const history = await browser.newPage();
  let topologyReads = 0;
  history.on("request", req => { if (req.url().includes("/api/v1/workflow-definitions/")) topologyReads++; });
  // Exercise a failed read, then fetch the actual published topology on explicit refresh.
  await history.route("**/api/v1/workflow-definitions/**", route => route.fulfill({status: 503}), {times: 1});
  await openRun(history, viewer, runId, "viewer");
  await history.getByRole("alert").filter({hasText: "HTTP 503"}).waitFor();
  await history.getByRole("button", {name: "Refresh", exact: true}).click();
  const unused = history.getByRole("button", {name: "Failure (failure)", exact: true});
  await unused.click();
  await history.getByText("No events for this node in the current window.").waitFor();
  const start = history.getByRole("button", { name: "Start (start)", exact: true });
  await start.focus();
  await start.press("Enter");
  assert.equal(await start.getAttribute("aria-pressed"), "true", "keyboard selection must inspect the graph node");
  const timeline = history.getByRole("list", {name: "Run event history"});
  const firstEvent = timeline.getByRole("button").first();
  const pinned = await firstEvent.textContent();
  await firstEvent.press("Enter");
  const showing = history.getByRole("status", {name: "Replay position"});
  assert.equal(await showing.textContent(), pinned);
  for (const [index, port] of [alice, bob].entries()) {
    const page = index ? waitingApprover : await browser.newPage();
    if (!index) await openRun(page, port, runId, "approver");
    await page.getByRole("heading", { name: "Review nested request" }).waitFor();
    await page.getByText(index + " of 2 approvals recorded.").waitFor();
    assert.equal(await page.getByRole("button", { name: "Cancel run", exact: true }).count(), 0);
    if (!index) {
      await page.getByLabel("ticket", { exact: true }).fill("reviewed");
      const filter = page.getByLabel("Filter records", { exact: true });
      await filter.fill("no matching runs");
      assert.equal(await page.getByLabel("ticket", { exact: true }).inputValue(), "reviewed");
      await filter.fill("");
      const cleared = page.getByLabel("empty_text", { exact: true });
      await cleared.fill("x");
      await cleared.press("Backspace");
      await page.getByLabel("amount", { exact: true }).fill("9007199254740993");
      await page.getByLabel("items", { exact: true }).fill(items);
      await page.getByLabel("accepted", { exact: true }).selectOption("false");
      await page.getByLabel("optional", { exact: true }).fill("null");
    } else {
      // Alice's vote arrives over the live stream while Bob is editing the same gate.
      assert.equal(await draft.inputValue(), "unfinished review");
      assert.deepEqual(await draft.evaluate(el => [el === document.activeElement, el.selectionStart, el.selectionEnd]),
        [true, 3, 9]);
      assert.equal(await snapshotRow.evaluate(node => node.isConnected), true);
      assert.equal(refreshedSnapshots, 0);
      await page.getByRole("button", { name: "Edit form as JSON" }).click();
      const form = page.getByLabel("Approval form JSON");
      assert.deepEqual(JSON.parse(await form.inputValue()), { ticket: "unfinished review" });
      const good = '{"ticket":"reviewed","amount":9007199254740993,"accepted":false,"optional":null,"extra":-0.0,"items":' + items + '}';
      await form.fill(good.replace('"units":2', '"units":"invalid"'));
      assert.equal((await approve(page)).status(), 400);
      await page.getByRole("alert").filter({ hasText: "HTTP 400" }).waitFor();
      await form.fill(good);
    }
    let submissions = 0;
    page.on("request", req => { if (req.url().includes("/resume?wait_ms=")) submissions++; });
    const response = await approve(page, !index);
    assert.equal(response.status(), 200);
    assert.match(response.request().postData(), /"amount":9007199254740993/);
    assert.equal((await response.json()).status, index === 0 ? "waiting" : "completed");
    if (!index) {
      await page.getByText("Your approval is recorded.").waitFor();
      assert.equal(await page.getByRole("button", { name: "Approve", exact: true }).count(), 0);
    }
    assert.equal(submissions, 1, "one decision must send one approval request");
    await page.close();
  }

  await history.locator("article header").getByText("completed", {exact: true}).waitFor();
  assert.equal(await showing.textContent(), pinned, "SSE completion must preserve the historical event");
  assert.equal(await start.getAttribute("aria-pressed"), "true");
  assert.equal(await timeline.getByRole("button", {name: pinned, exact: true}).count(), 0,
    "the pinned event is outside the terminal detail window");
  await history.getByRole("button", {name: "Follow latest event"}).click();
  assert.equal(await start.getAttribute("aria-pressed"), "false");
  assert.equal(await history.locator("g.studio-node.running").count(), 1);
  assert.equal(topologyReads, 2, "immutable topology should survive run status changes after one retry");
  await timeline.getByRole("button").first().click();
  await history.getByRole("button", {name: cancelId, exact: true}).click();
  await history.getByRole("heading", {name: cancelId, exact: true}).waitFor();
  assert.equal(await showing.count(), 0, "a different run owns a fresh replay position");
  await history.close();

  const observer = await browser.newPage();
  const streamPath = "/api/v1/runs/" + cancelId + "/events/stream";
  let connections = 0;
  observer.on("request", req => { if (req.url().endsWith(streamPath)) connections++; });
  const stream = observer.waitForResponse(r => r.url().endsWith(streamPath));
  await openRun(observer, viewer, cancelId, "viewer");
  await observer.getByText("Review nested request · Waiting for approval").waitFor();
  assert.equal((await stream).status(), 200);
  assert.equal(await observer.getByRole("button", { name: /^(Approve|Reject|Cancel run)$/ }).count(), 0);
  const denied = await observer.evaluate(async id => {
    const response = await fetch("/runs/" + id + "/cancel", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}"
    });
    return response.status;
  }, cancelId);
  assert.equal(denied, 403);
  const administrator = await browser.newPage();
  await openRun(administrator, admin, cancelId, "admin");
  await administrator.getByText("This gate is assigned to other approvers.").waitFor();
  assert.equal(await administrator.getByRole("button", { name: /^(Approve|Reject)$/ }).count(), 0);
  const controller = await browser.newPage();
  await openRun(controller, operator, cancelId, "operator");
  await controller.getByText("Review nested request · Waiting for approval").waitFor();
  assert.equal(await controller.getByRole("button", { name: /^(Approve|Reject)$/ }).count(), 0);
  let cancellations = 0;
  controller.on("request", req => { if (req.url().endsWith("/cancel")) cancellations++; });
  const cancel = controller.getByRole("button", { name: "Cancel run", exact: true });
  const confirm = controller.getByRole("button", { name: "Confirm cancellation", exact: true });
  await cancel.click();
  await controller.getByRole("button", {name: "Keep running", exact: true}).press("Enter");
  assert.equal(await confirm.count(), 0);
  assert.equal(cancellations, 0);
  await cancel.click();
  await confirm.evaluate(button => { button.click(); button.click(); });
  await observer.locator("article header").getByText("cancelled", { exact: true }).waitFor();
  await observer.locator("article li").filter({ hasText: "run_cancelled" }).waitFor();
  assert.equal(cancellations, 1, "one cancellation must send one request");
  const atTerminal = connections;
  await new Promise(resolve => setTimeout(resolve, 1200));
  assert.equal(connections, atTerminal);

  for (const [page, mayPublish] of [[observer, false], [administrator, true]]) {
    await page.getByRole("button", { name: "Topology", exact: true }).click();
    await page.getByText("Valid DSL", { exact: true }).waitFor();
    const reviewReads = [];
    const record = req => {
      const name = new URL(req.url()).pathname.split("/").at(-1);
      if (["workflow-release-preflights", "workflow-release-target-reviews"].includes(name)) reviewReads.push(name);
    };
    page.on("request", record);
    const target = page.waitForResponse(r => r.url().endsWith("/api/v1/workflow-release-target-reviews"));
    await page.getByRole("button", { name: "Review publication" }).click();
    const review = await (await target).json();
    page.off("request", record);
    assert.deepEqual(reviewReads, ["workflow-release-target-reviews"], "one review must validate and inspect the target");
    await page.getByText(review.candidate_checksum, { exact: true }).waitFor();
    const publication = page.getByRole("button", { name: "Publish this version" });
    if (mayPublish) {
      const receipt = page.waitForResponse(r => r.url().endsWith("/api/v1/workflow-releases"));
      await publication.click();
      assert.equal((await (await receipt).json()).checksum, review.candidate_checksum);
      await page.getByText("Published workflow_approval_flow@0.1.0").waitFor();
      await page.getByRole("button", {name:"Source", exact:true}).click();
      const source = page.getByLabel("Workflow DSL source");
      const conflict = JSON.parse(await source.inputValue());
      conflict.workflow.name += " revised";
      await source.fill(JSON.stringify(conflict));
      await page.getByRole("button", {name:"Apply source", exact:true}).click();
      await page.getByRole("button", {name:"Topology", exact:true}).click();
      await page.getByText("Valid DSL", {exact:true}).waitFor();
      const refusal = page.waitForResponse(r => r.url().endsWith("/api/v1/workflow-release-target-reviews"));
      await page.getByRole("button", {name:"Review publication", exact:true}).click();
      assert.equal((await (await refusal).json()).target.state, "conflict");
      await page.getByRole("alert").filter({hasText:"This version cannot be published"}).waitFor();
      assert.equal(await publication.count(), 0);
    } else {
      assert.equal(await publication.count(), 0);
    }
  }

  await stallRead(administrator, "/api/v1/control-snapshot");
  await administrator.getByRole("button", {name: "Control plane", exact: true}).click();
  await administrator.waitForFunction(() => !!window.finishOldRead);
  const registry = administrator.waitForResponse(response => response.url().endsWith("/api/v1/workflows"));
  await administrator.getByRole("button", {name: "Operator tools", exact: true}).click();
  const {versions} = await (await registry).json();
  const id = "workflow_approval_flow", item = versions.find(row => row.workflow_id === id && row.version === "0.1.0");
  const versionButton = administrator.getByRole("button", {name: id, exact: true});
  await versionButton.click();
  const changes = [];
  administrator.on("request", req => {
    if (/\/api\/v1\/workflow-(promotions|deprecations)$/.test(req.url())) changes.push(req.postDataJSON());
  });
  await administrator.getByRole("button", {name: "Deprecate version", exact: true}).press("Enter");
  const oldPrompt = administrator.getByRole("button", {name: "Confirm deprecate", exact: true});
  await oldPrompt.waitFor();
  await rejectStale(administrator);
  assert.equal(await administrator.getByRole("alert").filter({hasText: "obsolete lookup"}).count(), 0,
    "a hidden snapshot must not report an error in the active registry");
  assert.equal(await oldPrompt.count(), 1, "a stale snapshot must not dismiss a pending registry review");
  const nextRead = administrator.waitForRequest(req => ["/api/v1/control-snapshot", "/api/v1/workflows"].includes(new URL(req.url()).pathname));
  await administrator.getByRole("button", {name: "Refresh", exact: true}).press("Enter");
  assert.equal(new URL((await nextRead).url()).pathname, "/api/v1/workflows", "refresh must read the visible inventory");
  await oldPrompt.waitFor({state: "detached"});
  assert.deepEqual(changes, [], "refreshing a review must not commit it");
  await versionButton.click();
  for (const [action, label] of [["promote", "Promote to production"], ["deprecate", "Deprecate version"]]) {
    await administrator.getByRole("button", {name: label, exact: true}).press("Enter");
    const prompt = administrator.locator("[role=group]").filter({hasText: action + " · " + id});
    assert.deepEqual(await prompt.getByRole("button").allTextContents(), ["Confirm " + action, "Keep existing state"]);
    await prompt.getByRole("button", {name: "Keep existing state"}).press("Enter");
    await prompt.waitFor({state: "detached"});
  }
  assert.deepEqual(changes, [], "preparing and dismissing registry changes must not write");
  await administrator.getByRole("button", {name: "Promote to production", exact: true}).click();
  const promoted = administrator.waitForResponse(response => response.url().endsWith("/api/v1/workflow-promotions"));
  await administrator.getByRole("button", {name: "Confirm promote", exact: true}).click();
  assert.equal((await promoted).ok(), true);
  const previous = versions.find(row => row.workflow_id === id && row.aliases.includes("production"));
  assert.deepEqual(changes, [{workflow_id: id, version: item.version, alias: "production", expected_current_version: previous?.version || ""}]);

  const inventory = administrator.locator("section.studio-table");
  await inventory.getByRole("button", {name: "schedules", exact: true}).click();
  await inventory.getByRole("button", {name: "schedule_hourly_report", exact: true}).click();
  const dispatchPage = administrator.waitForResponse(r => r.url().includes("/dispatch-pages?"));
  await inventory.getByRole("button", {name: "Load dispatch evidence"}).click();
  const [dispatch] = (await (await dispatchPage).json()).dispatches;
  assert.equal(dispatch.status, "uncertain");
  await inventory.getByRole("button", {name: dispatch.dispatch_id, exact: true}).click();
  await inventory.getByLabel("Review outcome").selectOption("effect_not_observed");
  await inventory.getByRole("button", {name: "Record review"}).press("Enter");
  const reviewPath = "/api/v1/recurring-schedule-dispatches/" + dispatch.dispatch_id + "/review";
  const receipt = administrator.waitForResponse(r => r.url().endsWith(reviewPath) && r.ok());
  // Count fetch calls synchronously; a later abort says nothing about whether a POST reached the service.
  const requests = await inventory.getByRole("button", {name: "Confirm review for " + dispatch.dispatch_id}).evaluate((btn, path) => {
    const send = window.fetch, writes = [];
    window.fetch = function(url, init) {
      if (String(url).endsWith(path)) writes.push(JSON.parse(init.body));
      return send.call(this, url, init);
    };
    try { btn.click(); btn.click(); } finally { window.fetch = send; }
    return writes;
  }, reviewPath);
  await receipt;
  assert.deepEqual(requests, [{expected_completed_at: dispatch.completed_at, outcome: "effect_not_observed"}],
    "one confirmed dispatch conclusion must issue one guarded write");

  await controller.getByRole("button", { name: "Operator tools" }).click();
  // Request one row per page from the real service to exercise cursors on this small fixture.
  const pages = "**/api/v1/runs?*";
  await controller.route(pages, route => {
    const url = new URL(route.request().url());
    url.searchParams.set("max_items", "1");
    return route.continue({url: url.href});
  });
  const tools = controller.locator("section.studio-table");
  await tools.getByRole("button", { name: "runs", exact: true }).click();
  const first = tools.locator("tbody tr").first().getByRole("button");
  const firstId = await first.innerText();
  const secondReply = controller.waitForResponse(r => new URL(r.url()).searchParams.has("cursor"));
  await tools.getByRole("button", { name: "Load older records" }).click();
  const second = (await (await secondReply).json()).runs[0].run_id;
  assert.notEqual(firstId, second);
  await tools.getByRole("button", {name: second, exact: true}).waitFor();
  assert.equal(await first.innerText(), firstId);
  await tools.getByRole("button", {name: "Reload", exact: true}).click();
  await tools.getByRole("button", {name: second, exact: true}).waitFor({state:"detached"});
  await tools.getByRole("button", {name: firstId, exact: true}).waitFor();
  await controller.unroute(pages);
  await tools.getByRole("button", { name: "versions", exact: true }).click();
  await controller.getByRole("button", { name: "workflow_approval_flow", exact: true }).click();
  const triggerInput = controller.getByLabel("Trigger input JSON");
  const rawTrigger = '{"count":9007199254740993}';
  await triggerInput.fill(rawTrigger.slice(0, -4));
  await triggerInput.pressSequentially(rawTrigger.slice(-4));
  const previewInput = controller.waitForRequest(req => req.url().includes("/api/v1/workflow-preflights/"));
  await controller.getByRole("button", { name: "Check trigger input" }).click();
  assert.ok((await previewInput).postData().includes(rawTrigger), "preflight must read the latest exact numeric token");
  await controller.getByRole("button", { name: "Start run", exact: true }).click();
  const triggered = controller.waitForResponse(r => r.url().includes("/api/v1/triggers/"));
  await controller.getByRole("button", { name: "Confirm trigger" }).click();
  const triggerResponse = await triggered;
  assert.ok(triggerResponse.request().postData().includes(rawTrigger));
  const started = await triggerResponse.json();
  assert.equal(started.run_status, "waiting");
  await controller.getByRole("button", { name: "Review started run" }).click();
  await controller.getByRole("heading", { name: started.run_id, exact: true }).waitFor();

  // A common prefix keeps existing records, focus and scroll while the user types.
  await observer.getByRole("button", { name: "Control plane", exact: true }).click();
  await observer.getByLabel("Snapshot source").selectOption("file");
  const snapshot = await observer.evaluate(async () => (await fetch("/examples/control-plane-snapshot.json")).json());
  snapshot.runs = Array.from({ length: 400 }, (_, i) => ({...snapshot.runs[0], run_id: "run_" + i}));
  snapshot.summary.run_count = snapshot.runs.length;
  await observer.locator("input[type=file]").setInputFiles({
    name: "runs.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(snapshot))
  });
  await observer.getByRole("button", { name: "run_399", exact: true }).waitFor();
  const firstRow = observer.locator("tbody tr").first();
  await firstRow.scrollIntoViewIfNeeded();
  await firstRow.hover();
  const beforeWheel = await observer.evaluate(() => scrollY);
  await observer.mouse.wheel(0, 600);
  await observer.waitForFunction(y => scrollY > y, beforeWheel);

  const search = observer.getByLabel("Filter records", { exact: true });
  await search.focus();
  await observer.keyboard.insertText("unmatched input ".repeat(2048));
  await observer.waitForFunction(() => !document.querySelector("tbody tr"));
  assert.equal(await search.evaluate(input => document.activeElement === input), true);
  await search.fill("");
  await observer.waitForFunction(() => document.querySelector("tbody")?.rows.length === 400);
  const position = await search.evaluate(input => {
    scrollTo(0, input.getBoundingClientRect().top + scrollY - 40);
    return scrollY;
  });
  assert.ok(position > 0);
  const row = await observer.locator("tbody tr").nth(42).elementHandle();
  await observer.keyboard.type("run_");
  assert.equal(await search.evaluate(input => document.activeElement === input), true);
  assert.equal(await observer.evaluate(() => scrollY), position);
  assert.equal(await row.evaluate(node => node === document.querySelectorAll("tbody tr")[42]), true);
  await search.fill("");
  const ime = await observer.context().newCDPSession(observer);
  await ime.send("Input.imeSetComposition", { text: "审批", selectionStart: 2, selectionEnd: 2 });
  assert.equal(await search.inputValue(), "审批");
  assert.equal(await observer.locator("tbody tr").count(), 400);
  await ime.send("Input.insertText", { text: "审批" });
  await ime.detach();
  await observer.waitForFunction(() => !document.querySelector("tbody tr"));
  await search.fill("run_42");
  await observer.getByRole("button", { name: "run_42", exact: true }).focus();
  await observer.keyboard.press("Enter");
  await observer.locator("pre").filter({hasText: '"run_id": "run_42"'}).waitFor();

  // Refining the table must leave the selected record's separate detail projection alone.
  await observer.evaluate(() => {
    const original = JSON.stringify;
    let projections = 0;
    JSON.stringify = function (value, ...args) {
      if (value?.run_id === "run_42") projections++;
      return original.call(this, value, ...args);
    };
    window.finishRecordProbe = () => { JSON.stringify = original; return projections; };
  });
  for (const [value, count] of [["run_4",11], ["run_42",1], ["",400]]) {
    await search.fill(value);
    await observer.waitForFunction(n => document.querySelector("tbody")?.rows.length === n, count);
  }
  assert.equal(await observer.evaluate(() => window.finishRecordProbe()), 0, "filter re-serialized the selected record");
  await observer.locator("pre").filter({hasText: '"run_id": "run_42"'}).waitFor();

  // A late file read must not replace a newer import or clear its error.
  await observer.evaluate(() => {
    const parse = JSON.parse;
    let attempts = 0;
    JSON.parse = (text, reviver) => {
      if (typeof text === "string" && text.includes('"run_id":"superseded_import"')) attempts++;
      return parse(text, reviver);
    };
    window.discardedSnapshotParses = () => { JSON.parse = parse; return attempts; };
    const read = File.prototype.arrayBuffer;
    File.prototype.arrayBuffer = async function () {
      if (this.name !== "slow.json") return read.call(this);
      File.prototype.arrayBuffer = read;
      const bytes = await read.call(this);
      await new Promise(resolve => { window.finishSnapshotRead = resolve; });
      return bytes;
    };
  });
  const picker = observer.getByLabel("Open snapshot");
  const superseded = {...snapshot, runs: [{...snapshot.runs[0], run_id: "superseded_import"}, ...snapshot.runs.slice(1)]};
  await picker.setInputFiles({name: "slow.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(superseded))});
  await observer.waitForFunction(() => !!window.finishSnapshotRead);
  await picker.setInputFiles({name: "invalid.json", mimeType: "application/json", buffer: Buffer.from("{}")});
  const refusal = observer.getByRole("alert");
  await refusal.filter({hasText: "Unrecognized control-plane snapshot."}).waitFor();
  await observer.evaluate(async () => {
    window.finishSnapshotRead();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  assert.equal(await observer.locator(".studio-table tbody tr").count(), 0);
  assert.equal(await refusal.textContent(), "Unrecognized control-plane snapshot.");
  assert.equal(await observer.evaluate(() => window.discardedSnapshotParses()), 0);

} finally {
  await browser.close();
}
