// Executed by the already-provisioned Playwright CLI against the installed wheel.
async (page, {origin, directory, url, bundleDsl}) => {
  const button = name => page.getByRole("button", {name, exact: true});
  async function save(label, file) {
    const download = page.waitForEvent("download");
    await button(label).click();
    await (await download).saveAs(directory + "/" + file);
  }
  const input = page.locator("input[type=file]").first();
  async function load(file) {
    await input.setInputFiles(file);
    await page.getByText("Valid DSL", {exact: true}).waitFor();
  }
  async function preflight(status) {
    await page.getByLabel("Check scope").selectOption("0.3.0");
    const reply = page.waitForResponse(r => r.url().endsWith("/api/v1/draft-input-preflights"));
    await button("Check input").click();
    const result = await (await reply).json();
    if (!result.http_requests.some(row => row.status === status)) throw Error("unexpected HTTP preflight");
    await page.locator("pre").filter({hasText:status}).waitFor();
  }
  const authoringReads = [];
  const recordAuthoring = req => {
    if (req.url().includes("/examples/workflows/") || req.url().endsWith("/workflow-validations"))
      authoringReads.push(req.url());
  };
  page.on("request", recordAuthoring);
  await page.goto(origin + "/web/control.html");
  await page.getByLabel("Snapshot source").selectOption("sample");
  await page.locator("tbody tr").first().waitFor();
  const filter = page.getByLabel("Filter records");
  const runRows = page.locator("tbody tr");
  const ids = await runRows.getByRole("button").allTextContents();
  if (ids.length < 2) throw Error("expected two sample runs");
  await filter.fill(ids[1]);
  await runRows.filter({hasText:ids[0]}).waitFor({state:"detached"});
  await filter.fill("");
  await button(ids[0]).press("Enter");
  const detail = page.locator(".studio-monitor pre.studio-json:visible");
  if (JSON.parse(await detail.innerText()).run_id !== ids[0]) throw Error("restored row opened another record");
  await button("Registry").click();
  await page.getByRole("columnheader", {name:"version",exact:true}).waitFor();
  // Activate a restored row in the same task as the new table's first commit.
  await button("Runs").evaluate(async (tab, id) => {
    tab.click();
    await Promise.resolve();
    const row = [...document.querySelectorAll("tbody button")].find(button => button.textContent === id);
    if (!row) throw Error("runs did not reappear after the table switch");
    row.click();
  }, ids[1]);
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 0)))));
  if (JSON.parse(await detail.innerText({timeout:2000})).run_id !== ids[1]) throw Error("table switch cleared the new selection");
  if (authoringReads.length) throw Error("control review fetched an authoring workflow");
  await button("Topology").click();
  const valid = page.getByText("Valid DSL", {exact:true});
  await valid.waitFor();
  // Returning to the same accepted draft must not resubmit its entire DSL.
  const observed = authoringReads.length;
  await button("Source").click();
  await button("Topology").click();
  await valid.waitFor();
  await page.evaluate(() => new Promise(resolve => setTimeout(resolve, 400)));
  if (authoringReads.length !== observed) throw Error("unchanged draft was submitted for validation again");
  page.off("request", recordAuthoring);

  // A failed read belongs to no draft. Retry it on re-entry, using the newly edited bytes.
  await page.route("**/api/v1/workflow-validations", route => route.fulfill({
    status: 503, contentType: "application/json", body: '{"error":"unavailable"}',
  }), {times: 1});
  const titleField = page.getByLabel("Title", {exact:true});
  await titleField.fill("Retry local validation");
  await page.getByRole("alert").waitFor();
  if (await valid.count() || await button("Review publication").isEnabled())
    throw Error("a changed draft retained the previous validation after an error");
  await button("Source").click();
  const retried = page.waitForRequest("**/api/v1/workflow-validations");
  await button("Topology").click();
  const retry = (await retried).postDataJSON().workflow;
  if (!retry.nodes.some(node => node.title === "Retry local validation")) throw Error("validation retried stale bytes");
  await valid.waitFor();
  await button("Save DSL").click();
  await load(bundleDsl);
  await page.getByRole("heading", {name:"sales-follow-up"}).waitFor();
  await preflight("missing_url");
  await save("Save DSL","original.dsl.json");
  await save("Save graph","original.graph.json");
  {
    // Deliver a real graph-import reply after the user starts editing a clean node.
    const held = Promise.withResolvers(), release = Promise.withResolvers();
    await page.route("**/api/v1/graph-imports", async route => {
      const reply = await route.fetch();
      held.resolve(reply.ok());
      await release.promise;
      await route.fulfill({response: reply});
    }, {times: 1});
    await input.setInputFiles(directory + "/original.graph.json");
    if (!await held.promise) throw Error("installed graph import failed");
    const nodeDetails = page.getByText("Node configuration", {exact: true});
    await nodeDetails.click();
    const pendingNode = page.getByLabel("Node JSON");
    const beforeImport = await pendingNode.inputValue();
    await pendingNode.fill("{");
    const imported = page.waitForResponse("**/api/v1/graph-imports");
    release.resolve();
    await (await imported).finished();
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    if (await pendingNode.inputValue() !== "{") throw Error("late graph import discarded unapplied node JSON");
    if (!await button("Replace draft").isDisabled()) throw Error("replacement was enabled over an unapplied edit");
    await button("Keep current draft").click();
    if (await pendingNode.inputValue() !== "{") throw Error("keeping the draft changed the pending node JSON");
    await button("Discard").click();
    if (await pendingNode.inputValue() !== beforeImport) throw Error("late import changed the committed node");
    await nodeDetails.click();
  }
  const geometry = () => page.locator(".studio-graph svg").evaluate(svg => ({
    nodes: [...svg.querySelectorAll("g.studio-node")].map(n => [n.getAttribute("aria-label"), n.getAttribute("transform")]),
    edges: [...svg.querySelectorAll("polyline")].map(e => e.getAttribute("points")),
  }));
  const originalGeometry = await geometry();
  await button("Source").click();
  await page.getByLabel("Workflow DSL source").waitFor();
  await button("Topology").click();
  if (JSON.stringify(await geometry()) !== JSON.stringify(originalGeometry))
    throw Error("reopening an unchanged workflow changed its layout");
  await button("Source").click();
  const source = page.getByLabel("Workflow DSL source");
  const draft = JSON.parse(await source.inputValue());
  draft.nodes.find(node => node.connector?.id === "http").connector.request.url = url;
  await source.fill(JSON.stringify(draft));
  await button("Topology").click();
  await page.getByText("Apply or discard the pending edits first.").waitFor();
  if (JSON.parse(await source.inputValue()).nodes.length !== draft.nodes.length)
    throw Error("tab change lost the pending source");
  await button("Apply source").click();
  await button("Topology").click();
  await page.getByText("Valid DSL",{exact:true}).waitFor();
  await preflight("configured");
  await save("Save DSL","corrected.dsl.json");
  await save("Save graph","corrected.graph.json");
  const imported = page.waitForResponse(r=>r.url().endsWith("/api/v1/graph-imports"));
  await load(directory+"/corrected.graph.json");
  if (!(await imported).ok()) throw Error("graph import failed");
  await button("Source").click();
  if (JSON.stringify(JSON.parse(await source.inputValue())) !== JSON.stringify(draft)) {
    const loaded = JSON.parse(await source.inputValue());
    if (loaded.workflow.id !== draft.workflow.id || loaded.nodes.find(node => node.connector?.id === "http").connector.request.url !== url)
      throw Error("graph round trip changed edited node");
  }
  await button("Topology").click();
  await button("Add node").click();
  await page.getByText(/validation issue/).first().waitFor();
  if ((await geometry()).nodes.length !== originalGeometry.nodes.length + 1)
    throw Error("adding an unconnected node did not update the canvas");
  await button("Delete node").click();
  await page.getByText("Valid DSL",{exact:true}).waitFor();
  const start = draft.nodes.find(node=>node.id===draft.entry);
  const glyph = node => button(node.title + " (" + node.type + ")");
  const startGlyph = glyph(start);
  const successor = draft.nodes.find(node => node.id === start.on_success);
  const target = page.getByRole("combobox", {name: /^next\b/i});
  const title = page.getByLabel("Title", {exact:true});
  await startGlyph.click();
  await title.fill("Revised entry");
  const revised = button("Revised entry (start)");
  const revisedEntry = page.getByRole("combobox", {name:"Entry"}).getByRole("option", {name:"Revised entry", exact:true});
  if (await revisedEntry.getAttribute("value") !== start.id) throw Error("renamed entry option is stale");
  if (await target.getByRole("option", {name:"Revised entry · " + start.id, exact:true}).getAttribute("value") !== start.id)
    throw Error("renamed transition target option is stale");
  await glyph(successor).press("Enter");
  await page.getByRole("heading", {name:successor.title,exact:true}).waitFor();
  await revised.press("Space");
  await page.getByRole("heading", {name:"Revised entry",exact:true}).waitFor();
  await title.fill(start.title);
  await button("Fit graph").click();
  await page.getByText("Node configuration", {exact:true}).click();
  const config = page.getByLabel("Node JSON");
  const originalNode = await config.inputValue();
  await config.fill("{");
  const end = glyph(draft.nodes.find(node => node.type === "end"));
  await startGlyph.locator(".port").first().dragTo(end.locator("rect"));
  await end.press("Enter");
  if (await target.inputValue() !== start.on_success || await startGlyph.getAttribute("aria-pressed") !== "true")
    throw Error("a graph gesture changed the workflow while its node configuration was pending");
  await button("Apply").click();
  await page.getByRole("alert").waitFor();
  await button("Source").click();
  if (await config.inputValue() !== "{") throw Error("tab change lost the incomplete configuration");
  await button("Discard").click();
  if (await config.inputValue() !== originalNode) throw Error("discard changed the selected node");
  // A form integration can finish the current edit and submit in the same task.
  await config.fill(originalNode.slice(0, -1));
  await config.evaluate(async field => {
    field.setRangeText("}", field.value.length, field.value.length, "end");
    field.dispatchEvent(new InputEvent("input", {bubbles:true, inputType:"insertText", data:"}"}));
    field.closest("details").querySelector("button").click();
    await Promise.resolve();
  });
  if (!await button("Apply").isDisabled() || await config.inputValue() !== originalNode)
    throw Error("applying a node read the previous text before its final input event");
  // Insert a node between start and its former destination, using visible ports.
  await button("Add node").click();
  await target.selectOption(start.on_success);
  await button("Fit graph").click();
  await startGlyph.locator(".port").first().dragTo(button("step (step)").locator("rect"));
  await startGlyph.click();
  if (await target.inputValue() !== "step") throw Error("dragging the entry port did not update its destination");
  await page.getByText("Valid DSL",{exact:true}).waitFor();
  await save("Save DSL","topology.dsl.json");
  await save("Save graph","topology.graph.json");
  // A corrupt visual link must never replace a changed draft without an explicit recovery choice.
  const recover = button("Open embedded DSL");
  await input.setInputFiles(directory + "/damaged.graph.json");
  await recover.waitFor();
  await button("Keep current draft").click();
  await button("Source").click();
  if (!JSON.parse(await source.inputValue()).nodes.some(node => node.id === "step"))
    throw Error("cancelling recovery discarded the edited topology");
  await button("Topology").click();
  await input.setInputFiles(directory + "/damaged.graph.json");
  await recover.click();
  await save("Save DSL","recovered.dsl.json");
  await save("Save graph","recovered.graph.json");
  const version = page.getByLabel("DSL version");
  const newTypes = page.getByLabel("New node type");
  for (const [v, decision, groups] of [["0.1.0",false,false], ["0.2.0",true,false], ["0.3.0",true,true]]) {
    await version.selectOption(v);
    const values = await newTypes.locator("option").allTextContents();
    if (values.includes("decision") !== decision || values.includes("parallel") !== groups)
      throw Error("node palette does not match the selected DSL version");
  }
  // Exercise the served source editor, then validate its corrected expression through the service.
  await button("Source").click();
  const condition = {and: [{path:"/input/amount", gt:0}, {not:{path:"/input/blocked", equals:true}}]};
  const expression = JSON.stringify({schema_version:"0.3.0", workflow:draft.workflow, entry:"start",
    nodes:[{id:"start",type:"start",title:"Start",on_success:"end"}, {id:"end",type:"end",title:"End"}],
    edges:[{id:"route",from:"start",to:"end",label:"next",condition}]});
  for (const token of ["9007199254740993", "-0.0"]) {
    const unsafe = expression.replace('"gt":0', '"gt":' + token);
    await source.fill(unsafe);
    await button("Apply source").click();
    await page.getByRole("alert").getByText("A JSON number cannot be represented without changing its value or type.").waitFor();
    if (await source.inputValue() !== unsafe) throw Error("source editor rounded the refused number");
  }
  for (const invalid of [{nodes: [null]}, {edges: [{from: "start", to: 1}]},
    {nodes: [{id:"split", title:"Split", type:"parallel", branches:[{to:"end"}]}]},
    {nodes: [{id:"choice", title:"Choice", type:"decision", branches:["end"]}]}]) {
    const malformed = JSON.stringify({...draft, ...invalid});
    await source.fill(malformed);
    await button("Apply source").click();
    await page.getByRole("alert").getByText("Open a Workflow DSL document with workflow identity, nodes and edges.").waitFor();
    if (await source.inputValue() !== malformed) throw Error("a refused import changed its draft");
  }
  async function applyExpression(text) {
    await source.fill(text);
    await button("Apply source").click();
    await button("Topology").click();
  }
  await applyExpression(expression.replace('"gt":0', '"gt":"invalid"'));
  await page.locator(".studio-issues li").getByText("guard_condition_invalid", {exact:true}).waitFor();
  if (await button("Check input").isEnabled()) throw Error("invalid expression allowed preflight");
  await button("Source").click();
  await applyExpression(expression);
  await page.getByText("Valid DSL", {exact:true}).waitFor();
  await save("Save DSL", "expression.dsl.json");

  const scope = page.getByLabel("Check scope"), testInput = page.getByLabel("Test input");
  const report = page.locator("section").filter({has:page.getByRole("heading", {name:"Preflight",exact:true})})
    .locator(":scope > pre");
  const endpoint = "**/api/v1/draft-input-preflights";
  const raw = '{"amount":9007199254740993,"offset":-0.0,"typed":1.0,"private":"private-input-canary"}';
  // A file chosen first must not overwrite JSON typed while its real bytes are being read.
  await page.evaluate(() => {
    const read = File.prototype.arrayBuffer;
    File.prototype.arrayBuffer = async function () {
      File.prototype.arrayBuffer = read;
      const bytes = await read.call(this);
      await new Promise(resolve => { window.finishInputRead = resolve; });
      return bytes;
    };
  });
  await page.getByLabel("Open input JSON").setInputFiles(directory + "/expression.dsl.json");
  await page.waitForFunction(() => !!window.finishInputRead);
  await testInput.fill(raw);
  await page.evaluate(async () => {
    window.finishInputRead();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  if (await testInput.inputValue() !== raw) throw Error("an earlier file replaced typed preflight input");
  await scope.selectOption("0.2.0");
  async function checkCurrent(expectedVersion) {
    const reply = page.waitForResponse(endpoint);
    await button("Check input").click();
    const response = await reply;
    const data = await response.json();
    if (!response.ok() || data.ready !== true || !response.request().postData().endsWith('"input":' + raw + '}') ||
        data.schema_version !== "skill2workflow-workflow-preflight-" + expectedVersion)
      throw Error("preflight altered raw numeric input or report version");
    await report.waitFor();
    const rendered = await report.textContent();
    if (rendered.includes("private-input-canary") || JSON.stringify(JSON.parse(rendered)) !== JSON.stringify(data))
      throw Error("rendered report lost evidence or exposed an input value");
  }
  await checkCurrent("0.2.0");
  const excessFields = JSON.stringify(Object.fromEntries(Array.from({length:129}, (_, i) => ["field" + i, 0])));
  await testInput.fill(excessFields);
  await button("Check input").click();
  const preflightError = page.getByRole("alert").filter({hasText:"Request failed (HTTP 400)."});
  await preflightError.waitFor();
  await testInput.fill(raw);
  await preflightError.waitFor({state:"detached"});

  // Hold the delivered service bytes after the response body has finished reading. Transport
  // cancellation can no longer recall these replies, and either completion order is possible.
  await page.evaluate(() => {
    const original = window.fetch;
    window.heldPreflights = [];
    window.restorePreflightFetch = () => { window.fetch = original; };
    window.fetch = async (...args) => {
      const result = await original(...args);
      if (!result.url.endsWith("/api/v1/draft-input-preflights")) return result;
      const buffered = new Response(await result.arrayBuffer(), {status:result.status, headers:result.headers});
      await new Promise(release => window.heldPreflights.push({status:result.status, release}));
      return buffered;
    };
  });
  async function heldCheck(status) {
    const i = await page.evaluate(() => window.heldPreflights.length);
    if (!(await button("Check input").isEnabled())) throw Error("current draft cannot start a new preflight");
    await button("Check input").click();
    await page.waitForFunction(i => window.heldPreflights.length > i, i);
    if (await page.evaluate(i => window.heldPreflights[i].status, i) !== status)
      throw Error("unexpected installed preflight status");
    return async () => page.evaluate(async i => {
      window.heldPreflights[i].release();
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }, i);
  }
  const oldScope = await heldCheck(200);
  await scope.selectOption("0.3.0");
  const newerScope = await heldCheck(200);
  await newerScope();
  await report.filter({hasText:"skill2workflow-workflow-preflight-0.3.0"}).waitFor();
  const newerReport = await report.textContent();
  await oldScope();
  if (await report.textContent() !== newerReport || await page.locator(".studio-alert").count())
    throw Error("stale preflight success replaced the newer report");

  // More than 128 top-level input fields produce a real 400. Correct the input while it is pending.
  await testInput.fill(excessFields);
  const refusedInput = await heldCheck(400);
  await testInput.fill(raw);
  const correctedInput = await heldCheck(200);
  await refusedInput();
  if (await button("Check input").isEnabled() || await report.count() || await page.locator(".studio-alert").count())
    throw Error("stale preflight failure cleared the in-flight correction or displayed an error");
  await correctedInput();
  await report.filter({hasText:"skill2workflow-workflow-preflight-0.3.0"}).waitFor();
  await page.getByRole("button", {name:"Check input", disabled:false}).waitFor();
  await page.evaluate(() => window.restorePreflightFetch());
  await checkCurrent("0.3.0");

  // The compiler owns numeric diagnostics. Render a real refusal and recover through the same file control.
  const compile = "**/api/v1/skill-compiles";
  const refusal = page.waitForResponse(compile);
  await input.setInputFiles(directory + "/numeric-bad.md");
  const refused = await refusal;
  if (refused.status() !== 400 || refused.headers()["cache-control"] !== "no-store" ||
      refused.request().postDataJSON().diagnostic_version !== "0.6.0") throw Error("wrong Skill refusal");
  const alert = page.locator(".studio-docs").getByRole("alert");
  await alert.waitFor();
  if (await alert.textContent() !== "number precision loss on line 2.") throw Error("unexpected Skill feedback");
  await button("Source").click();
  if (JSON.stringify(JSON.parse(await source.inputValue())) !== expression)
    throw Error("refused Skill changed the current workflow");
  await button("Topology").click();
  const correction = page.waitForResponse(compile);
  await input.setInputFiles(directory + "/SKILL.md");
  if (!(await correction).ok()) throw Error("corrected Skill import failed");
  await page.getByRole("heading", {name:"skill-workflow",exact:true}).waitFor();
  await page.getByText("Valid DSL", {exact:true}).waitFor();
  if (await alert.count()) throw Error("correction retained the old error");
  await save("Save DSL", "numeric.dsl.json");
  await button("Control plane").click();
  await page.getByLabel("Snapshot source").selectOption("sample");
  await page.locator("tbody tr").first().waitFor();
  return {export_pairs:4,preflights:2,roundtrip:true,topology:true,recovered:true,
    expression_export:true,raw_input:true,stale_preflights:2,skill_correction:true};
}
