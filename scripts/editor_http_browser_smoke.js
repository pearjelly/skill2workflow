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
  if (authoringReads.length) throw Error("control review fetched an authoring workflow");
  await button("Topology").click();
  page.off("request", recordAuthoring);
  await page.getByText("Valid DSL", {exact:true}).waitFor();
  await load(bundleDsl);
  await page.getByRole("heading", {name:"sales-follow-up"}).waitFor();
  await preflight("missing_url");
  await save("Save DSL","original.dsl.json");
  await save("Save graph","original.graph.json");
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
  await button("Control plane").click();
  await page.getByLabel("Snapshot source").selectOption("sample");
  await page.locator("tbody tr").first().waitFor();
  return {export_pairs:4,preflights:2,roundtrip:true,topology:true,recovered:true};
}
