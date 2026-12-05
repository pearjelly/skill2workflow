// Executed by the optional installed-wheel smoke with Playwright CLI's page.
async (page, {origin, directory, url, bundleDsl, wiringRecovery, choiceReview, sparseGate, retainedGate, firstPrompt, mappingReview, mappingHandoff, connectorHandoff, retryHandoff, staticHandoff, inputParity, exampleInput, checklistCapacity, fallbackReview, captures}) => {
  const assert = (ok, message) => { if (!ok) throw new Error(message); };
  page.setDefaultTimeout(8000);
  let refused = 0, preflights = 0, validations = 0, compiles = 0, pageErrors = 0;
  page.on('pageerror', () => pageErrors++);
  await page.context().route('**/*', async route => {
    const request = route.request(), target = request.url();
    const path = target.startsWith(origin + '/') ? target.slice(origin.length) : '';
    if (request.method() === 'HEAD' && path === '/web/index.html' && request.postData() === null) return route.continue();
    if (request.method() === 'GET' && (path.startsWith('/web/') || path === '/favicon.ico'
        || /^\/examples\/workflows\/[\w-]+\.workflow\.json$/.test(path))) return route.continue();
    if (request.method() === 'POST' && path === '/api/v1/workflow-validations') {
      validations++; return route.continue();
    }
    if (request.method() === 'POST' && path === '/api/v1/skill-compiles') {
      compiles++; return route.continue();
    }
    if (request.method() === 'POST' && path === '/api/v1/draft-input-preflights') {
      preflights++; return route.continue();
    }
    refused++; return route.abort();
  });
  if (!retainedGate && fallbackReview !== 'retained') {
    await page.goto(origin + '/web/');
    await page.getByText('Graph structure is valid.', {exact:true}).waitFor();
  }
  async function pickTestInput(name) {
    await page.locator('#test-input-file').setInputFiles(directory + '/' + name);
  }
  if (fallbackReview) {
    const choice = page.locator('#compile-fallback-choice'), compile = page.locator('#compile-skill');
    const keep = page.getByRole('button', {name:'Keep current draft', exact:true});
    const replace = page.getByRole('button', {name:'Replace with generated step', exact:true});
    const body = page.getByRole('textbox', {name:'Body JSON', exact:true});
    const field = page.getByRole('textbox', {name:'URL', exact:true}), sample = '{"record":"example"}';
    const input = page.locator('#draft-input-json'), notice = page.locator('#http-draft-notice');
    const focused = locator => locator.evaluate(el => el === document.activeElement);
    if (fallbackReview === 'retained') {
      await keep.waitFor(); await keep.press('Enter');
      assert(await body.inputValue() === '{' && await field.inputValue() === url
        && /pending/i.test(await notice.innerText()) && await input.inputValue() === sample
        && await focused(compile), 'keeping the draft lost unfinished HTTP edits, input or focus');
      await page.getByRole('button', {name:'Discard this node’s unfinished edits', exact:true}).click();
      return {kept_unfinished:true};
    }
    await page.getByRole('combobox', {name:'Example workflow'}).selectOption({label:'Sales Follow-Up'});
    await page.getByRole('button', {name:'Load Example'}).click();
    await page.getByRole('button', {name:'Find missing HTTP request', exact:true}).press('Enter');
    const panel = page.locator('#workflow-input-panel');
    if (!await panel.evaluate(el => el.open)) await panel.locator('summary').first().click();
    await input.fill(sample);
    if (fallbackReview === 'dirty') { await body.fill('{'); await field.fill(url); }
    await page.locator('#skill-input').setInputFiles(directory + '/SKILL.md');
    await page.getByText('SKILL staged', {exact:true}).waitFor();
    if (fallbackReview === 'dirty') return {staged_unfinished:true};
    const dsl = () => page.evaluate(() => JSON.stringify(window.skill2workflowEditor.toWorkflowDsl()));
    const original = await dsl();
    await compile.press('Enter'); await keep.waitFor();
    assert(await focused(keep) && await dsl() === original && await input.inputValue() === sample
      && await notice.isVisible(), 'zero selected steps replaced the original draft or misplaced focus');
    for (const [width,height] of [[1280,800],[640,900],[390,844]]) {
      await page.setViewportSize({width,height});
      const fits = await choice.evaluate(el => [el, ...el.querySelectorAll('button')].every(node => {
        const r = node.getBoundingClientRect();
        return r.width > 0 && r.left >= 0 && r.right <= window.innerWidth && r.top >= 0 && r.bottom <= window.innerHeight;
      }) && document.documentElement.scrollWidth <= document.documentElement.clientWidth);
      assert(fits, 'fallback actions outside the viewport at width ' + width);
      if (captures) await page.screenshot({path:captures + '/fallback-' + width + '.png'});
    }
    await keep.press('Enter');
    assert(!await choice.isVisible() && await focused(compile) && await dsl() === original, 'Keep lost the current draft');
    await compile.press('Enter'); await keep.waitFor();
    await page.getByRole('button', {name:'Clear input', exact:true}).click();
    assert(!await choice.isVisible() && await input.inputValue() === '' && await dsl() === original,
      'a choice for the previous test input remained actionable');
    await input.fill(sample);
    await compile.press('Enter'); await keep.waitFor(); await keep.press('Tab');
    assert(await focused(replace), 'replacement not keyboard reachable after Keep');
    await replace.press('Enter'); await page.getByText('Compiled SKILL.md', {exact:true}).waitFor();
    const loaded = JSON.parse(await dsl());
    assert(compiles === 3 && loaded.nodes.length === 4 && await input.inputValue() === ''
      && !await choice.isVisible() && await focused(page.locator('#fit-view')), 'fallback did not consume the reviewed result once');
    async function save(label, name) {
      const [file] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', {name:label,exact:true}).click()]);
      await file.saveAs(directory + '/' + name);
    }
    await save('Save DSL', 'fallback.workflow.json'); await save('Save Graph', 'fallback.graph.json');
    await page.locator('#skill-input').setInputFiles(directory + '/corrected.md');
    await page.getByText('SKILL staged', {exact:true}).waitFor(); await compile.press('Enter');
    await page.getByText('Compiled SKILL.md', {exact:true}).waitFor();
    assert(compiles === 4 && JSON.parse(await dsl()).nodes.some(node => node.type === 'human_gate')
      && !await choice.isVisible() && !preflights && !refused && !pageErrors, 'authored approval did not load directly');
    await save('Save Graph', 'corrected.graph.json');
    await page.setViewportSize({width:1280,height:800});
    return {explicit_fallback:true};
  }
  if (checklistCapacity) {
    await page.locator('#skill-input').setInputFiles(directory + '/SKILL.md');
    await page.getByRole('button', {name:'Compile SKILL', exact:true}).click();
    await page.getByText('Compiled SKILL.md', {exact:true}).waitFor();
    async function save(label, name) {
      const [file] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', {name:label,exact:true}).click()]);
      await file.saveAs(directory + '/' + name);
    }
    await save('Save DSL', 'full.dsl.json');
    await save('Save Graph', 'full.graph.json');
    await page.getByLabel('Load JSON').setInputFiles(directory + '/over-limit.workflow.json');
    await page.getByText(/1001 nodes; the canvas limit is 1000.*explain workflow\.json --node-page 1 --format text.*current draft was kept/i).waitFor();
    await save('Save DSL', 'retained.dsl.json');
    assert(compiles === 1 && !preflights && !refused && !pageErrors, 'unexpected activity in checklist import');
    return {canvas_limit_checked:true};
  }
  if (exampleInput) {
    await page.getByRole('combobox', {name:'Example workflow'}).selectOption({label:'HTTP Action + Typed Input'});
    await page.getByRole('button', {name:'Load Example'}).click();
    await page.locator('#input-contract-fields').getByText('record_id · string · Required', {exact:true}).waitFor();
    await pickTestInput('example.input.json');
    await page.getByText('Input file loaded. Not checked yet.', {exact:true}).waitFor();
    assert(!preflights && await page.getByLabel('Test input JSON', {exact:true}).inputValue() === exampleInput,
      'loading the CLI sample changed or prematurely checked it');
    const [response] = await Promise.all([page.waitForResponse(r => r.url() === origin + '/api/v1/draft-input-preflights'),
      page.getByRole('button', {name:'Check HTTP requests',exact:true}).click()]);
    const {report} = await response.json();
    await page.locator('#input-preflight-status[data-state="ready"]').waitFor();
    assert(response.ok() && report.ready && preflights === 1 && !refused && !pageErrors, 'sample was not ready');
    return report;
  }
  if (inputParity) {
    await page.getByLabel('Load JSON').setInputFiles(directory + '/integer-input.workflow.json');
    await page.getByText('integer-input.workflow.json', {exact:false}).first().waitFor();
    const input = page.getByLabel('Test input JSON', {exact:true});
    const basic = page.getByRole('button',{name:'Check input',exact:true});
    const requests = page.getByRole('button',{name:'Check HTTP requests',exact:true});
    const status = page.locator('#input-preflight-status');
    for (const [sample,reason] of [['{"test":0,\n"\\u0074est":1}', /repeated field.*line 2/i],
      ['\u00a0', /valid JSON/], ['{"test":"\\ud800"}', /Unicode/]]) {
      await input.fill(sample); await requests.click();
      await page.locator('#input-preflight-status[data-state="error"]').waitFor();
      assert(reason.test(await status.innerText()) && await input.inputValue() === sample && !preflights,
        'invalid test input was submitted, changed, or given the wrong correction');
    }
    const reports = [];
    for (const [i, raw] of inputParity.entries()) {
      await pickTestInput(i === 3 ? 'negative.input.json' : 'positive.input.json');
      await page.getByText('Input file loaded. Not checked yet.',{exact:true}).waitFor();
      assert(preflights === i && await input.inputValue() === raw, 'file selection checked or changed test input');
      if (i === 0) {
        await pickTestInput('ambiguous.input.json');
        await page.getByText(/Repeated field on line 2 of the selected file.*Existing input was kept/).waitFor();
        assert(await input.inputValue() === raw && !preflights, 'refused file replaced or submitted existing input');
        for (const width of [390,640,1280]) {
          await page.setViewportSize({width,height:800});
          const fits = await page.locator('.input-source-row').evaluate(row => row.scrollWidth <= row.clientWidth
            && document.documentElement.scrollWidth <= document.documentElement.clientWidth);
          assert(fits,'input file control overflowed at width ' + width);
        }
      }
      if (i === 1) await page.locator('#check-http-mappings').check();
      const [reply] = await Promise.all([page.waitForResponse(r => r.url() === origin + '/api/v1/draft-input-preflights'),
        (i >= 2 ? requests : basic).click()]);
      const data = await reply.json(), report = data.report || data;
      assert(reply.status() === 200 && reply.request().postData().includes(',"input":' + raw)
        && await input.inputValue() === raw, 'submitted input did not match its original JSON text');
      await page.locator('#input-preflight-status[data-state="' + (i === 3 ? 'blocked' : 'ready') + '"]').waitFor();
      reports.push(report);
    }
    const [file] = await Promise.all([page.waitForEvent('download'), page.getByRole('button',{name:'Save DSL',exact:true}).click()]);
    await file.saveAs(directory + '/integer-input.saved.json');
    assert(preflights === 4 && validations === 1 && !refused && !pageErrors, 'unexpected input-review activity');
    return reports;
  }
  if (mappingHandoff || connectorHandoff || retryHandoff) {
    const kind = retryHandoff ? 'retry' : mappingHandoff ? 'mapping' : 'connector';
    const file = kind + '-conflict.graph.json';
    await page.getByLabel('Load JSON').setInputFiles(directory + '/' + file);
    await page.getByText(file, {exact:false}).first().waitFor();
    async function save(label, name) {
      const event = page.waitForEvent('download');
      await page.getByRole('button', {name:label,exact:true}).click();
      await (await event).saveAs(directory + '/' + name);
    }
    await save('Save Graph',kind + '-recovery.graph.json');
    const status = page.locator('#status-pill');
    if (retryHandoff) {
      assert(await status.innerText() === 'Graph saved (unused retry fields)', 'unused override not identified');
      await save('Download graph without unused retries', 'retry-pair.graph.json');
      await save('Save DSL', 'retry-pair.dsl.json');
      await save('Save Graph','retry-again.graph.json');
      assert(await status.innerText() === 'Graph saved (unused retry fields)', 'copy changed the working graph');
      await page.getByLabel('Load JSON').setInputFiles(directory + '/retry-pair.graph.json');
      await page.getByText('retry-pair.graph.json', {exact:false}).first().waitFor();
      await save('Save Graph','retry-reopened.graph.json');
      assert(await status.innerText() === 'Graph saved' && !preflights && !refused && !pageErrors,
        'clean copy did not reopen as a matching graph');
      await page.getByLabel('Load JSON').setInputFiles(directory + '/numeric.graph.json');
      await page.getByText('numeric.graph.json', {exact:false}).first().waitFor();
      await page.locator('#graph-canvas').click({position:{x:42, y:30}});
      const deadline = page.locator('#node-timeout');
      assert(await page.locator('#node-id').inputValue() === retryHandoff
        && await deadline.inputValue() === 'Invalid numeric value', 'selection coerced the invalid node timeout');
      let invalidDownloads = 0;
      const unexpected = () => invalidDownloads++;
      page.on('download', unexpected);
      await page.getByRole('button', {name:'Save Graph',exact:true}).click();
      assert(await status.innerText() === 'Invalid DSL' && !invalidDownloads, 'invalid timeout allowed export');
      page.off('download', unexpected);
      await deadline.fill('2.5e3');
      await save('Save DSL','numeric.dsl.json');
      await save('Save Graph','numeric-pair.graph.json');
      assert(await status.innerText() === 'Graph saved' && !preflights && !refused && !pageErrors,
        'corrected integer edits did not produce a matching handoff');
      const count = page.getByRole('textbox',{name:'Retries after first attempt'}), delay = page.locator('#node-retry-backoff');
      const preview = page.locator('#retry-preview');
      await count.fill('1');
      await delay.fill('');
      const mixed = await preview.innerText();
      await save('Save DSL','retry-mixed.dsl.json');
      await count.fill('0');
      assert(/no retries \(node override\).*125 ms \(workflow default; unused\)/.test(await preview.innerText()),
        'zero count still implied retries or a delay');
      await count.fill('-');
      assert((await preview.innerText()).includes('unfinished edits') && !(await preview.innerText()).includes('per visit'),
        'invalid input left a stale dispatch limit');
      await count.fill('');
      assert(/up to 2 retries \(workflow default\).*125 ms \(workflow default\)/.test(await preview.innerText()),
        'clearing count did not restore the inherited limit');
      await save('Save Graph', 'retry-inherited.graph.json');
      assert(!preflights && !refused && !pageErrors,'reviewing retry settings issued an unexpected request or page error');
      return {retry_handoff:true, mixed_preview:mixed};
    }
    assert((await status.innerText()).includes(kind + ' difference'), 'unmarked connector conflict');
    const review = page.getByRole('button',{name:mappingHandoff ? 'Review HTTP mapping difference' : 'Review connector difference'});
    const use = page.getByRole('button',{name:mappingHandoff ? 'Use DSL mappings in graph' : 'Match graph connector to DSL'});
    const ids = mappingHandoff ? [mappingHandoff] : connectorHandoff;
    for (const [i,id] of ids.entries()) {
      await review.press('Enter');
      assert(await page.locator('#node-id').inputValue() === id && await use.evaluate(el => el === document.activeElement),
        'wrong node or repair action did not take keyboard focus');
      if (connectorHandoff) {
        const hint = await page.locator('#request-omissions-hint').innerText();
        assert(hint.includes(i === 0 ? 'credential bindings' : 'assertion criteria') && !hint.includes('private-'),
          'incorrect or unredacted connector hint');
      }
      await use.press('Enter');
      if (i + 1 < ids.length) {
        await save('Save Graph',kind + '-partial.graph.json');
        assert((await status.innerText()).includes(kind + ' difference'), 'partial repair hid the remaining difference');
      }
    }
    assert(!await review.isVisible() && !await use.isVisible() && !validations && !preflights, 'unexpected repair side effect');
    await save('Save DSL',kind + '-pair.dsl.json');
    await save('Save Graph',kind + '-pair.graph.json');
    assert(await page.locator('#status-pill').innerText() === 'Graph saved' && !preflights && !refused && !pageErrors,
      'incomplete graph mapping handoff');
    return {[kind + '_handoff']:true};
  }
  if (mappingReview) {
    const load = async name => {
      await page.getByLabel('Load JSON').setInputFiles(directory + '/' + name);
      await page.getByText(name, {exact:false}).first().waitFor();
    };
    await load('mapping-draft.json');
    const input = page.locator('#draft-input-json'), status = page.locator('#input-preflight-status');
    const check = page.getByRole('button', {name:'Check HTTP requests', exact:true});
    await input.fill(mappingReview.input);
    await check.click(); await page.locator('#input-preflight-status[data-state="blocked"]').waitFor();
    const row = page.locator('#input-preflight-issues li').filter({hasText:mappingReview.pointer});
    assert((await row.innerText()).includes('recorded Skill line ' + mappingReview.line)
      && (await row.innerText()).includes('input schema requires an object'), 'wrong mapping or schema advice');
    const inspect = row.getByRole('button', {name:/Inspect:/});
    await inspect.focus(); await inspect.press('Enter');
    const config = page.locator('#node-assertion-config');
    const selection = await config.evaluate(el => ({text:el.value.slice(el.selectionStart, el.selectionEnd),
      focused:el === document.activeElement, before:el.value.slice(0, el.selectionStart)}));
    assert(selection.focused && selection.text === '"/input/customer"' && selection.before.includes('"/query/first"')
      && await config.getAttribute('readonly') !== null, 'wrong mapping field selected');
    assert(await page.locator('#node-id').inputValue() === mappingReview.id && preflights === 1,
      'inspection opened the wrong node or sent another request');
    await input.fill('{}');
    assert(await status.getAttribute('data-state') === 'unchecked' && !await inspect.count(), 'stale mapping action retained');
    await load('mapping-fixed.json'); await input.fill(mappingReview.input); await check.click();
    await page.locator('#input-preflight-status[data-state="ready"]').waitFor();
    assert(!await inspect.count() && preflights === 2 && !refused && !pageErrors, 'mapping repair failed');
    return {mapping_review:true};
  }
  if (sparseGate || retainedGate || firstPrompt) {
    const expected = sparseGate || retainedGate || firstPrompt;
    async function download(label, target) {
      const event = page.waitForEvent('download');
      await page.getByRole('button', {name:label, exact:true}).click();
      const file = await event;
      assert(file.suggestedFilename() === expected.name + (label === 'Save DSL' ? '.workflow.json' : '.litegraph.json'),
        'download not named for the embedded workflow');
      await file.saveAs(directory + '/' + target);
    }
    if (firstPrompt) {
      const load = async name => {
        await page.getByLabel('Load JSON').setInputFiles(directory + '/' + name);
        await page.getByText(name, {exact:false}).first().waitFor();
        await page.locator('#graph-canvas').click({position:{x:42, y:30}});
        assert(await page.locator('#node-id').inputValue() === expected.id, 'wrong gate in first-prompt fixture');
      };
      await load('legacy-action.graph.json');
      const prompt = page.getByRole('textbox', {name:'Approval prompt', exact:true});
      const note = page.getByRole('textbox', {name:'Action instruction', exact:true});
      assert(await prompt.isEditable() && await prompt.inputValue() === '' && await note.isEditable()
        && await note.inputValue() === 'Legacy\nnote', 'missing prompt was disabled or replaced the legacy note');
      await download('Save DSL', 'first-untouched.dsl.json');
      await prompt.fill(expected.revised);
      await download('Save DSL', 'first-edited.dsl.json');
      await download('Save Graph', 'first-edited.graph.json');
      await load('first-edited.graph.json');
      assert(await prompt.inputValue() === expected.revised && await note.inputValue() === 'Legacy\nnote',
        'opening the saved graph lost a field');
      const find = page.getByRole('button', {name:'Find missing HTTP request', exact:true});
      await find.click();
      await page.getByRole('textbox', {name:'URL', exact:true}).fill(url);
      assert(!await find.isVisible(), 'correcting the request did not clear its notice');
      await download('Save DSL', 'first-ready.dsl.json');
      await download('Save Graph', 'first-ready.graph.json');
      assert(!refused && !preflights && !pageErrors, 'unexpected activity while adding a first approval prompt');
      return {first_prompt:true};
    }
    if (retainedGate) {
      await page.getByText(/Graph header workflow\.version differs.*draft was kept/).waitFor();
      assert(!(await page.locator('#skill-compile-feedback').innerText()).includes('canary'), 'header value disclosed');
      assert(await page.locator('#node-id').inputValue() === expected.id
        && await page.locator('#node-action').inputValue() === expected.revised, 'failed import discarded the working edit');
      await download('Save DSL', 'retained.dsl.json');
      await download('Save Graph', 'retained.graph.json');
      await page.getByLabel('Load JSON').setInputFiles(directory + '/unsupported-format.json');
      await page.getByText(/Graph format version is missing or unsupported.*draft was kept/).waitFor();
      assert(await page.locator('#node-action').inputValue() === expected.revised, 'format refusal replaced the edited node');
      assert(!refused && !preflights && !pageErrors, 'unexpected activity after refused import');
      return {header_checked:true};
    }
    await page.getByLabel('Load JSON').setInputFiles(directory + '/partial-header.json');
    await page.getByText('partial-header.json', {exact:false}).first().waitFor();
    // Export before selecting the gate: unvisited inspector fields must be complete too.
    await download('Save Graph', 'approval.graph.json');
    // The fixture puts only this gate at the top left, at the minimum fit zoom.
    await page.locator('#graph-canvas').click({position:{x:42, y:30}});
    assert(await page.locator('#node-id').inputValue() === sparseGate.id, 'fixture approval was not selected');
    assert(await page.locator('#node-action').inputValue() === sparseGate.prompt
      && await page.locator('#node-timeout').inputValue() === '4200', 'inherited approval details are hidden');
    await download('Save DSL', 'approval.dsl.json');
    await download('Save Graph', 'approval-selected.graph.json');
    await page.locator('#node-action').fill(sparseGate.revised);
    assert(!refused && !preflights && !pageErrors, 'unexpected activity during the approval handoff');
    return {approval_visible:true};
  }
  if (choiceReview) {
    await page.getByLabel('Load JSON').setInputFiles(directory + '/mixed-requests.json');
    const picker = page.getByRole('combobox', {name:'Request to inspect'});
    const status = page.locator('#http-draft-notice');
    const id = page.locator('#node-id'), field = page.getByRole('textbox', {name:'URL', exact:true});
    const inFocus = el => el.evaluate(node => node === document.activeElement);
    const source = t => t.pointer + ' (recorded Skill line ' + t.line + ')';
    await page.getByRole('button', {name:'Find missing HTTP request', exact:true}).press('Enter');
    assert(await inFocus(field) && await id.inputValue() === choiceReview.http.id, 'wrong starting action');
    await picker.focus();
    const assertionOption = picker.getByRole('option', {name:/\(read-only\)$/});
    await picker.selectOption(await assertionOption.getAttribute('value'));
    const message = await status.innerText();
    assert(await inFocus(picker) && await id.inputValue() === choiceReview.http.id
      && message.includes('Chosen assertion: Use lowercase') && message.includes(source(choiceReview.http_assert))
      && !message.includes(source(choiceReview.http)), 'choice did not preview its own source in place');
    await picker.press('Tab');
    assert(await inFocus(page.getByRole('button', {name:'Inspect HTTP assertion', exact:true})), 'Tab missed the chosen action');
    await page.keyboard.press('Enter');
    assert(await id.inputValue() === choiceReview.http_assert.id && await inFocus(page.locator('#node-assertion-url')),
      'explicit choice did not focus the read-only assertion');
    // Check the description exposed by Chrome, not just nearby visible text.
    const ax = await page.context().newCDPSession(page);
    try {
      const endpointDescription = async () => {
        const {nodes} = await ax.send('Accessibility.getFullAXTree');
        return nodes.find(n => n.role?.value === 'textbox' && n.name?.value === 'Endpoint')?.description?.value || '';
      };
      const describesAssertion = text => text.includes('Use lowercase') && text.includes(source(choiceReview.http_assert))
        && text.includes('Read-only') && !text.includes(source(choiceReview.http)) && !text.includes('example.invalid');
      assert(describesAssertion(await endpointDescription()), 'focused Endpoint lacks its own correction or source');
      await picker.selectOption(await picker.getByRole('option', {name:/missing URL$/}).getAttribute('value'));
      assert((await status.innerText()).includes(source(choiceReview.http))
        && describesAssertion(await endpointDescription()), 'picker preview replaced the open Endpoint description');
    } finally {
      await ax.detach();
    }
    await page.getByRole('button', {name:'Find missing HTTP request', exact:true}).press('Enter');
    await field.fill(url);
    assert(await inFocus(field) && !await picker.isVisible()
      && await page.getByRole('button', {name:'Inspect HTTP assertion', exact:true}).isVisible()
      && (await status.innerText()).includes(source(choiceReview.http_assert)), 'repair did not leave only the assertion');
    assert(!validations && !preflights && !refused && !pageErrors, 'preview had unexpected browser activity');
    return {choice_preview:true};
  }
  if (wiringRecovery) {
    const load = file => page.getByLabel('Load JSON').setInputFiles(directory + '/' + file);
    const messages = page.locator('#validation-list');
    const feedback = messages.getByText(/graph link does not match its ports/i);
    const reconnect = page.getByRole('button', {name:'Reconnect missing ports', exact:true});
    await load('disconnected.json'); await feedback.waitFor();
    for (const width of [390, 640, 1280]) {
      await page.setViewportSize({width, height:800});
      assert(await feedback.evaluate(el => el.scrollWidth <= el.clientWidth
        && document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'wiring feedback overflow');
      assert(await reconnect.isVisible() && await reconnect.evaluate(el => el.scrollWidth <= el.clientWidth),
        'reconnect action did not fit at width ' + width);
    }
    assert(await messages.getAttribute('aria-live') === 'polite', 'wiring feedback is not announced');
    assert(await page.evaluate(() => {
      try { window.skill2workflowEditor.toWorkflowDsl(); } catch (error) { return /link.*ports/i.test(error.message); }
      return false;
    }), 'editor API projected a DSL from disconnected wiring');
    let downloads = 0;
    page.on('download', () => downloads++);
    for (const name of ['Validate DSL', 'Save DSL']) {
      const button = page.getByRole('button', {name, exact:true});
      await button.focus(); await button.press('Enter'); await feedback.waitFor();
    }
    const panel = page.locator('#workflow-input-panel');
    if (!await panel.evaluate(el => el.open)) await panel.locator('summary').first().click();
    await page.getByRole('button', {name:'Check HTTP requests'}).click();
    await page.locator('#input-preflight-status[data-state="error"]').waitFor();
    assert(!downloads && !validations && !preflights, 'broken wiring allowed a DSL download or helper request');
    await save('recovery', 'Save Graph', 'graph');
    await page.getByText('Graph saved (wiring mismatch)', {exact:true}).waitFor();
    await reconnect.focus(); await reconnect.press('Enter');
    await messages.getByText('Graph structure is valid.', {exact:true}).waitFor();
    assert(!await reconnect.isVisible() && await messages.evaluate(el => el === document.activeElement),
      'port repair did not return keyboard focus to its result');
    assert(downloads === 1 && !validations && !preflights, 'port repair automatically saved or checked the workflow');
    await save('reconnected', 'Save DSL', 'dsl'); await save('reconnected', 'Save Graph', 'graph');
    await load('corrected.graph.json');
    await messages.getByText('Graph structure is valid.', {exact:true}).waitFor();
    await page.getByRole('button', {name:'Validate DSL'}).click();
    await page.getByText('Workflow valid', {exact:true}).waitFor();
    assert(downloads === 3 && validations === 2 && !refused && !preflights && !pageErrors, 'wiring recovery was incomplete');
    return {wiring_recovery:true};
  }
  await page.locator('#skill-input').setInputFiles(directory + '/browser-example.md');
  await page.getByRole('button', {name:'Compile SKILL', exact:true}).click();
  await page.getByText(staticHandoff ? 'Local compiler unavailable' : 'Compiled SKILL.md', {exact:true}).waitFor();
  assert(compiles === (staticHandoff ? 0 : 1), 'unexpected compile submission count');
  if (!staticHandoff) {
    // The compiled graph is a new draft. Save it before loading the next example.
    await Promise.all([page.waitForEvent('download'), page.getByRole('button', {name:'Save Graph', exact:true}).click()]);
  }
  if (bundleDsl) {
    await page.getByLabel('Load JSON').setInputFiles(bundleDsl);
  } else {
    await page.getByRole('combobox', {name:'Example workflow'}).selectOption({label:'Sales Follow-Up'});
    await page.getByRole('button', {name:'Load Example'}).click();
  }
  const find = page.getByRole('button', {name:'Find missing HTTP request', exact:true});
  const field = page.getByRole('textbox', {name:'URL', exact:true}), notice = page.locator('#http-draft-notice');
  await find.focus(); await find.press('Enter');
  const fieldFocused = () => field.evaluate(el => el === document.activeElement);
  assert(await fieldFocused() && await field.inputValue() === '', 'navigation did not focus the missing URL');
  assert(await field.getAttribute('aria-invalid') === 'true' && /needs an HTTP\(S\) URL/.test(await notice.innerText()),
    'missing request was not marked before editing');
  for (const width of [390, 640, 1280]) {
    await page.setViewportSize({width, height:800});
    const presentation = await notice.evaluate(el => {
      const style = getComputedStyle(el);
      const page = document.documentElement;
      return {
        fits: el.scrollWidth <= el.clientWidth && page.scrollWidth <= page.clientWidth,
        font: style.fontFamily,
        borders: ['Top', 'Right', 'Bottom', 'Left'].map(side => style['border' + side + 'Width']),
      };
    });
    assert(presentation.fits && presentation.borders.every(border => border === '1px'),
      'missing-request notice overflow or asymmetric border at width ' + width);
    assert(presentation.font === await notice.evaluate(el => getComputedStyle(el.parentElement).fontFamily),
      'missing-request notice did not inherit the local editor font stack');
  }

  const body = page.getByRole('textbox', {name:'Body JSON', exact:true});
  const discard = page.getByRole('button', {name:'Discard this node’s unfinished edits', exact:true});
  async function discardUnfinished(appliedUrl) {
    assert(!await discard.isVisible(), 'discard shown without an unfinished edit');
    await body.fill('{');
    await field.fill('https://example.invalid/unapplied');
    if (!appliedUrl) {
      assert(/entered URL.*pending/i.test(await notice.innerText()), 'unapplied URL was reported as ready');
      for (const width of [390, 640, 1280]) {
        await page.setViewportSize({width, height:800});
        assert(await discard.evaluate(el => el.scrollWidth <= el.clientWidth
          && document.documentElement.scrollWidth <= document.documentElement.clientWidth),
        'discard action overflowed at width ' + width);
      }
    }
    await discard.focus(); await discard.press('Enter');
    assert(await body.evaluate(el => el === document.activeElement) && await body.inputValue() === ''
      && await field.inputValue() === appliedUrl, 'discard did not restore the applied form and focus');
    assert(!await discard.isVisible() && await find.isVisible() === !appliedUrl
      && !/pending/i.test(await notice.innerText()), 'discard left stale draft guidance');
  }

  async function checkRequest(expected, requestStatus) {
    const panel = page.locator('#workflow-input-panel');
    const handoff = page.locator('#http-validation-handoff');
    const open = page.getByRole('button',{name:'Open HTTP checks'});
    const check = page.getByRole('button', {name:'Check HTTP requests'});
    const before = preflights;
    await page.getByRole('button',{name:'Validate DSL'}).click();
    await handoff.waitFor();
    assert((await handoff.innerText()).includes('needs review') === (expected === 'blocked'), 'guidance described the wrong URL');
    if (staticHandoff) {
      assert(await page.locator('#status-pill').innerText() === 'Local checks only' && !await open.isVisible()
        && (await handoff.innerText()).includes('preflight FILE --http-request-checks'), 'static validation claimed helper evidence');
      if (!await panel.evaluate(el => el.open)) await panel.locator('summary').first().click();
    } else {
      await open.press('Enter');
      assert(await panel.evaluate(el => el.open) && await check.evaluate(el => el === document.activeElement),
        'HTTP-check handoff did not open the input panel and focus the explicit action');
    }
    assert(preflights === before, 'DSL validation or navigation automatically checked the test input');
    if (staticHandoff) {
      await pickTestInput('static.input.json');
      await page.getByText('Input file loaded. Not checked yet.',{exact:true}).waitFor();
      assert(await page.locator('#draft-input-json').inputValue() === '{"example":"browser-only-input"}',
        'static file import did not populate the input');
      await page.locator('#check-draft-input').click();
      await page.locator('#input-preflight-status[data-state="unavailable"]').waitFor();
      await page.locator('#check-http-mappings').check();
      await page.locator('#check-draft-input').click();
      await page.locator('#input-preflight-status[data-state="unavailable"]').waitFor();
      await check.click();
      await page.locator('#input-preflight-status[data-state="unavailable"]').waitFor();
      assert(!preflights && !validations, 'static preview submitted a workflow or test input');
      return;
    }
    const [reply] = await Promise.all([page.waitForResponse(r => r.url() === origin + '/api/v1/draft-input-preflights'),
      check.click()]);
    const {report} = await reply.json();
    assert(reply.status() === 200 && report.ready === (expected === 'ready') && report.http_requests.length === 1
      && report.http_requests[0].status === requestStatus, 'installed preflight returned unexpected request evidence');
    await page.locator('#input-preflight-status[data-state="' + expected + '"]').waitFor();
  }
  async function save(phase, button, suffix) {
    const [download] = await Promise.all([
      page.waitForEvent('download', {timeout:10000}), page.getByRole('button', {name:button, exact:true}).click(),
    ]);
    await download.saveAs(directory + '/' + phase + '.' + suffix + '.json');
    if (staticHandoff && button === 'Save DSL') assert(await page.locator('#status-pill').innerText() === 'DSL saved (local checks)',
      'static download was not labeled local-only');
  }
  await discardUnfinished('');
  await checkRequest('blocked', 'missing_url');
  assert(staticHandoff || (await page.locator('#input-preflight-issues').innerText()).includes('Run CRM update command'),
    'blocked preflight did not identify the CRM action');
  await save('original', 'Save DSL', 'dsl'); await save('original', 'Save Graph', 'graph');
  for (const [value, missing] of [[url, false], ['', true], [url, false]]) {
    await field.fill(value);
    assert(await fieldFocused(), 'editing lost URL focus');
    assert(await field.getAttribute('aria-invalid') === String(missing), 'field validation did not update on input');
    assert(await find.isVisible() === missing, 'navigation does not match the draft');
    assert(await page.locator('#input-preflight-status').getAttribute('data-state') === 'unchecked',
      'old preflight survived an edit');
    const message = await notice.innerText();
    assert((missing ? /needs an HTTP\(S\) URL/ : /No missing HTTP request URL/).test(message), 'incorrect draft notice');
  }
  assert(preflights === (staticHandoff ? 0 : 1), 'editing unexpectedly ran a preflight');
  await discardUnfinished(url);
  await checkRequest('ready', 'configured');
  await save('corrected', 'Save DSL', 'dsl'); await save('corrected', 'Save Graph', 'graph');
  assert(refused === 0 && pageErrors === 0, 'unexpected page request or uncaught browser error');
  return {missing_corrected_missing:true, request_preflights:preflights};
}
