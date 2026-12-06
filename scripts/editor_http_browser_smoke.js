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
  await page.goto(origin + "/web/");
  await page.getByText("Valid DSL", {exact:true}).waitFor();
  await load(bundleDsl);
  await page.getByRole("heading", {name:"sales-follow-up"}).waitFor();
  await preflight("missing_url");
  await save("Save DSL","original.dsl.json");
  await save("Save graph","original.graph.json");
  await button("Source").click();
  const source = page.getByLabel("Workflow DSL source");
  const draft = JSON.parse(await source.inputValue());
  draft.nodes.find(node => node.connector?.id === "http").connector.request.url = url;
  await source.fill(JSON.stringify(draft));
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
  await button("Delete node").click();
  await page.getByText("Valid DSL",{exact:true}).waitFor();
  // Insert a node between start and its former destination, using visible ports.
  const start = draft.nodes.find(node=>node.id===draft.entry);
  await button("Add node").click();
  await page.getByRole("combobox",{name:/^next\b/i}).selectOption(start.on_success);
  await page.getByRole("button",{name:start.title+" ("+start.type+")",exact:true}).click();
  await page.getByRole("combobox",{name:/^next\b/i}).selectOption("step");
  await page.getByText("Valid DSL",{exact:true}).waitFor();
  await save("Save DSL","topology.dsl.json");
  await save("Save graph","topology.graph.json");
  await button("Control plane").click();
  await page.getByLabel("Snapshot source").selectOption("sample");
  await page.locator("tbody tr").first().waitFor();
  return {export_pairs:3,preflights:2,roundtrip:true,topology:true};
}
