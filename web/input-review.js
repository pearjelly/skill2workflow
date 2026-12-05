(function () {
  const URL = "/api/v1/draft-input-preflights";
  const VERSION = "skill2workflow-workflow-preflight-0.1.0";
  const HTTP_VERSION = "skill2workflow-workflow-preflight-0.2.0";
  const REQUEST_VERSION = "skill2workflow-workflow-preflight-0.3.0";
  const MAPPING_MEDIA = "application/vnd.skill2workflow.draft-mapping-review.v1+json";
  // Only local workflow policy is assessed here, never live service policy.
  const REQUEST_FINDINGS = {
    missing_request: ["http_request_missing", null, "Configure an HTTP request for this node."],
    missing_url: ["http_url_missing", "url", "Enter an HTTP or HTTPS URL."],
    invalid_url: ["http_url_invalid", "url", "Correct the request URL, including its host and port."],
    invalid_metadata: ["http_request_metadata_invalid", null, "Review the HTTP method and headers."],
    body_too_large: ["http_request_body_too_large", "body", "Reduce the request body to at most 1 MiB when encoded."],
    workflow_origin_blocked: ["http_workflow_origin_blocked", "allowed_origins", "The request URL is outside this workflow’s allowed origins. Review the destination."],
  };
  const HTTP_ISSUES = {
    http_query_value_invalid: "Use a string, number, or boolean for query mappings; arrays, objects and null cannot be query values.",
    http_body_parent_invalid: "Use an object for the body and each body mapping parent; a mapped field cannot be nested inside a scalar or array.",
    http_url_too_large: "Reduce mapped query data so the final URL is at most 16,384 UTF-8 bytes.",
    http_body_too_large: "Reduce mapped data so the final JSON body is at most 1 MiB of UTF-8 bytes.",
    http_mapping_invalid: "Review this node's HTTP mapping configuration with CLI preflight --http-mapping-checks.",
  };
  const INPUT_BYTES = 1024 * 1024;
  const REPORT_BYTES = 64 * 1024;
  const REQUEST_DEADLINE_MS = 60000;
  const encoder = new TextEncoder();
  const {parseUniqueJson, DuplicateKeyError, UnicodeError} = window.skill2workflowEditorJson;
  const HAS_JSON_CONTENT = /[^ \t\r\n]/; // Only JSON whitespace counts as omitted.
  function testInputProblem(raw, location = "Test input JSON") {
    if (raw.length > INPUT_BYTES || encoder.encode(raw).length > INPUT_BYTES) return "Test input JSON exceeds 1 MiB. Shorten the input and check again.";
    if (!HAS_JSON_CONTENT.test(raw)) return null;
    let overflow = false;
    try {
      const value = parseUniqueJson(raw, token => {
        // Python decodes integer tokens exactly; only fractions and exponents
        // use floating point. The parsed JS values are never sent to the helper.
        if (/[.eE]/.test(token) && !Number.isFinite(Number(token))) overflow = true;
      }, true);
      if (!object(value)) return "Use a JSON object, such as {}, in " + location + ".";
      if (overflow) return "Use finite JSON numbers. A decimal or exponent in " + location + " is out of range.";
    } catch (error) {
      if (error instanceof DuplicateKeyError) {
        let line = 1;
        for (let i = 0; i < error.offset; i++) {
          if (raw[i] === "\r" || (raw[i] === "\n" && raw[i - 1] !== "\r")) line++;
        }
        return "Repeated field on line " + line + " of " + location + ". Keep one declaration for that field in its object.";
      }
      if (error instanceof UnicodeError) return "Incomplete Unicode text in " + location + ". Correct the character or its escape.";
      return "Use valid JSON in " + location + ".";
    }
    return null;
  }
  function object(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
  function count(value, max) { return Number.isInteger(value) && value >= 0 && value <= max; }
  function safePath(value) {
    return Array.isArray(value) && value.length > 0 && value.length <= 16 && value[0] === "input"
      && value.every(part => typeof part === "string" && part.length <= 128 || count(part, 1000000));
  }
  function declaredSchema(schema, path, mappingPointer = false) {
    for (let part of path.slice(1)) {
      if (!object(schema)) return null;
      // Mapping paths are JSON Pointers; array indexes arrive as strings.
      if (mappingPointer && schema.type === "array" && typeof part === "string" && /^[0-9]+$/.test(part)) part = Number(part);
      if (schema.type === "object" && typeof part === "string" && object(schema.properties)
        && Object.prototype.hasOwnProperty.call(schema.properties, part)) schema = schema.properties[part];
      else if (schema.type === "array" && count(part, 1000000)) schema = schema.items;
      else return null;
    }
    return object(schema) ? schema : null;
  }
  function inputExplanation(input, workflow, detailed) {
    const fallback = "Input does not match the contract. Review Full input schema.";
    const path = input.error_path, code = input.error_code;
    const pointer = parts => JSON.stringify(parts.slice(1).map(part => String(part).replace(/~/g, "~0").replace(/\//g, "~1")).reduce((a, b) => a + "/" + b, ""));
    if (code === "input_unknown_property") {
      if (detailed) {
        const parent = declaredSchema(workflow.input_schema, path);
        return parent && parent.type === "object" && parent.additionalProperties === false
          ? "Remove undeclared fields from " + (path.length === 1 ? "the input object." : "the object at " + pointer(path) + ".") : fallback;
      }
      const parentPath = path.slice(0, -1), parent = declaredSchema(workflow.input_schema, parentPath);
      const key = path[path.length - 1];
      if (path.length < 2 || !parent || parent.type !== "object" || parent.additionalProperties !== false
        || typeof key !== "string" || object(parent.properties) && Object.prototype.hasOwnProperty.call(parent.properties, key)) return fallback;
      return "Remove undeclared fields from " + (parentPath.length === 1 ? "the input object." : "the object at " + pointer(parentPath) + ".");
    }
    const schema = declaredSchema(workflow.input_schema, path);
    if (!schema) return fallback;
    const location = path.length === 1 ? "the input object" : pointer(path);
    if (code === "input_required") {
      const parent = declaredSchema(workflow.input_schema, path.slice(0, -1));
      return parent && Array.isArray(parent.required) && parent.required.includes(path[path.length - 1])
        ? "Add required field " + location + " to the JSON object." : fallback;
    }
    if (code === "input_type") {
      const types = {string: "a JSON string (text in quotes)", integer: "a whole number", number: "a number",
        boolean: "true or false", object: "a JSON object", array: "a JSON array", null: "null"};
      return Object.prototype.hasOwnProperty.call(types, schema.type) ? "Use " + types[schema.type] + " at " + location + "." : fallback;
    }
    if (code === "input_enum" && Array.isArray(schema.enum)) return "Value at " + location + " is not allowed. Choose a value from Full input schema.";
    const rules = {
      input_string_too_short: ["minLength", "short", "at least"], input_string_too_long: ["maxLength", "long", "at most"],
      input_number_too_small: ["minimum", "small", "at least"], input_number_too_large: ["maximum", "large", "at most"]
    };
    if (!Object.prototype.hasOwnProperty.call(rules, code)) return fallback;
    const [key, adjective, direction] = rules[code], bound = schema[key], isText = key.endsWith("Length");
    if (typeof bound !== "number" || !Number.isFinite(bound) || (Number.isInteger(bound) && !Number.isSafeInteger(bound))
      || (isText ? schema.type !== "string" || !Number.isSafeInteger(bound) || bound < 0 : !["number", "integer"].includes(schema.type))) return fallback;
    return (isText ? "Text" : "Number") + " at " + location + " is too " + adjective + ". Use " + direction + " " + bound
      + (isText ? " character" + (bound === 1 ? "" : "s") : "") + ".";
  }

  function missingMappingExplanation(path, node) {
    const prefix = "Missing required mapping source" + (node ? " · " + (node.title || node.id) : "") + ". ";
    const mappings = node?.connector?.request?.input_mapping;
    const index = path[3];
    if (path.length !== 5 || path[0] !== "connector" || path[1] !== "request" || path[2] !== "input_mapping"
      || path[4] !== "from" || !Array.isArray(mappings) || !count(index, mappings.length - 1)) {
      return prefix + "Review the required input mappings in the draft.";
    }
    const entry = mappings[index], source = entry?.from;
    if (!object(entry) || (entry.required !== undefined && entry.required !== true)) {
      return prefix + "Review the required input mappings in the draft.";
    }
    if (typeof source !== "string" || !source.startsWith("/input/") || source === "/input/" || source.length > 512)
      return prefix + "Review the source of mapping #" + (index + 1) + " in this node’s request.";
    const tokens = source.slice("/input/".length).split("/").map(t => t.replace(/~1/g, "/").replace(/~0/g, "~"));
    if (tokens.length === 1) return prefix + "In Test input JSON, add the top-level field " + JSON.stringify(tokens[0]) + ".";
    // Older DSLs can use a literal tilde. Show its canonical JSON Pointer spelling.
    const relative = "/" + tokens.map(t => t.replace(/~/g, "~0").replace(/\//g, "~1")).join("/");
    return prefix + "In Test input JSON, this mapping expects a value at " + JSON.stringify(relative) + " (JSON Pointer).";
  }

  function cancelResponseStream(stream) {
    try { Promise.resolve(stream.cancel()).catch(function () {}); }
    catch (_error) { /* Cancellation is best-effort; keep the original failure. */ }
  }

  async function readReport(response, signal, limit) {
    if (Number(response.headers.get("Content-Length")) > limit) {
      if (response.body) cancelResponseStream(response.body);
      throw new Error("invalid report");
    }
    const reader = response.body.getReader();
    const cancelOnAbort = function () { cancelResponseStream(reader); };
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let total = 0, text = "";
    try {
      if (signal.aborted) { cancelOnAbort(); throw new Error("response aborted"); }
      signal.addEventListener("abort", cancelOnAbort, { once: true });
      while (true) {
        const chunk = await reader.read();
        if (signal.aborted) throw new Error("response aborted");
        if (chunk.done) break;
        total += chunk.value.byteLength;
        if (total > limit) throw new Error("invalid report");
        text += decoder.decode(chunk.value, { stream: true });
      }
      text += decoder.decode();
      return JSON.parse(text);
    } catch (error) {
      cancelResponseStream(reader);
      throw error;
    } finally {
      signal.removeEventListener("abort", cancelOnAbort);
      reader.releaseLock();
    }
  }

  function requestDeadline(controller) {
    let timedOut = false, listener;
    const aborted = new Promise(function (_resolve, reject) {
      listener = function () { reject(new Error("request aborted")); };
      controller.signal.addEventListener("abort", listener, { once: true });
    });
    const timer = setTimeout(function () { timedOut = true; controller.abort(); }, REQUEST_DEADLINE_MS);
    return {
      wait: function (promise) {
        Promise.resolve(promise).then(function (value) {
          if (controller.signal.aborted && value && value.body && typeof value.body.cancel === "function") {
            cancelResponseStream(value.body);
          }
        }, function () {});
        return Promise.race([promise, aborted]);
      },
      get timedOut() { return timedOut; },
      close: function () { clearTimeout(timer); controller.signal.removeEventListener("abort", listener); },
    };
  }

  function requestFindings(report, workflow) {
    const nodes = workflow.nodes.filter(n => n.type === "tool_call" && object(n.connector) && ["http", "http_assert"].includes(n.connector.id));
    if (!Array.isArray(report.http_requests) || report.http_requests.length !== nodes.length) throw new Error("incomplete request review");
    const findings = [];
    for (const [i, entry] of report.http_requests.entries()) {
      if (!object(entry) || entry.node_id !== nodes[i].id || typeof entry.status !== "string"
        || Object.keys(entry).length !== 2) throw new Error("wrong request node");
      const spec = nodes[i].connector.request;
      if ((entry.status === "missing_request") !== !object(spec)
        || (entry.status === "missing_url") !== (object(spec) && (spec.url == null || spec.url === ""))) throw new Error("wrong request evidence");
      if (entry.status === "configured") continue;
      if (!Object.prototype.hasOwnProperty.call(REQUEST_FINDINGS, entry.status)) throw new Error("unknown request status");
      const [code, field, message] = REQUEST_FINDINGS[entry.status];
      const issue = report.issues[findings.length];
      if (findings.length < 64 && (!object(issue) || issue.node_id !== entry.node_id || issue.code !== code
        || JSON.stringify(issue.path) !== JSON.stringify(field ? ["connector","request",field] : ["connector","request"]))) throw new Error("missing request issue");
      findings.push(message);
    }
    if (findings.length > report.summary.blocked_node_count) throw new Error("missing blocked nodes");
    return findings;
  }

  function validateReport(report, workflow, detailed, requests) {
    if (!object(report) || report.schema_version !== (requests ? REQUEST_VERSION : detailed ? HTTP_VERSION : VERSION) || typeof report.ready !== "boolean"
      || !object(report.workflow) || !object(report.input) || !object(report.summary)
      || !Array.isArray(report.nodes) || !Array.isArray(report.issues) || !object(report.safety)
      || report.nodes.length > 1000 || report.issues.length > 64
      || !["valid", "invalid"].includes(report.input.status)
      || report.safety.side_effect_free !== true || report.safety.connector_calls !== false
      || report.safety.credentials_resolved !== false || report.safety.raw_values_included !== false) throw new Error("invalid report");
    for (const key of ["id", "version", "status"]) {
      if (report.workflow[key] !== workflow.workflow[key]) throw new Error("wrong draft");
    }
    for (const key of ["node_count", "connector_node_count", "side_effecting_node_count", "mapping_count", "blocked_node_count", "issue_count"]) {
      if (!count(report.summary[key], 2000000)) throw new Error("invalid report");
    }
    if (report.summary.node_count !== report.nodes.length || report.summary.issue_count !== report.issues.length
      || report.ready !== (report.input.status === "valid" && report.issues.length === 0)
      || (report.ready && report.summary.blocked_node_count !== 0)) throw new Error("invalid report");
    if (report.input.status === "valid" ? report.input.error_code !== null || report.input.error_path !== null
      : typeof report.input.error_code !== "string" || !/^[a-z][a-z0-9_]{0,127}$/.test(report.input.error_code)
        || !safePath(report.input.error_path)) throw new Error("invalid report");
    const findings = requests ? requestFindings(report, workflow) : [];
    for (const [i, issue] of report.issues.entries()) {
      if (!object(issue) || !(["input_invalid", "required_mapping_input_missing"].includes(issue.code)
          || i < findings.length
          || detailed && Object.prototype.hasOwnProperty.call(HTTP_ISSUES, issue.code))
        || issue.severity !== "error" || !(issue.node_id === null || typeof issue.node_id === "string")
        || !Array.isArray(issue.path) || issue.path.length > 16
        || issue.path.some(part => !(typeof part === "string" && part.length <= 128) && !count(part, 1000000))) throw new Error("invalid report");
      if (issue.code === "input_invalid" && (report.input.status !== "invalid" || issue.node_id !== null
        || JSON.stringify(issue.path) !== JSON.stringify(report.input.error_path))) throw new Error("invalid report");
      if (Object.prototype.hasOwnProperty.call(HTTP_ISSUES, issue.code)) {
        const node = workflow.nodes.find(node => node.id === issue.node_id);
        if (!node || node.type !== "tool_call" || !object(node.connector) || !["http", "http_assert"].includes(node.connector.id)
          || !object(node.connector.request) || !Array.isArray(node.connector.request.input_mapping)
          || !node.connector.request.input_mapping.length || report.input.status !== "valid"
          || JSON.stringify(issue.path) !== '["connector","request","input_mapping"]') throw new Error("invalid report");
      }
    }
    if (report.issues.filter(issue => issue.code === "input_invalid").length !== (report.input.status === "invalid" && findings.length < 64 ? 1 : 0)) throw new Error("invalid report");
    return findings;
  }

  function blockedReviewMessage(report, workflow, detailed, requests) {
    const message = requests ? "Check blocked. Correct the input or request configuration below and check again."
      : "Input blocked. Correct the fields or mappings below and check again.";
    if (!detailed) return message;
    // Per-node counts survive the 64-issue cap, including when static URL
    // findings take all available issue slots.
    const inputBlocked = report.input.status === "invalid" || report.nodes.some(node =>
      Number.isInteger(node?.input_mapping?.missing_required_count) && node.input_mapping.missing_required_count > 0);
    const hasHttpMappings = inputBlocked && workflow.nodes.some(node => node.type === "tool_call"
      && ["http", "http_assert"].includes(node.connector?.id) && Array.isArray(node.connector.request?.input_mapping)
      && node.connector.request.input_mapping.length > 0);
    return hasHttpMappings ? message + " HTTP mapping values were not checked." : message;
  }

  // Indices are evidence from the same assessment as the report, never a
  // server-supplied field name, UI string, or instruction to navigate.
  function mappingLocations(report, workflow, indices) {
    if (!Array.isArray(indices) || indices.length !== report.issues.length) throw new Error("invalid mapping indices");
    return report.issues.map((issue, i) => {
      const code = issue.code, index = indices[i];
      const missing = code === "required_mapping_input_missing";
      if (!missing && !Object.prototype.hasOwnProperty.call(HTTP_ISSUES, code)) {
        if (index !== null) throw new Error("unexpected mapping index");
        return null;
      }
      const pos = workflow.nodes.findIndex(n => n.id === issue.node_id), node = workflow.nodes[pos];
      const request = node?.connector?.request, entries = request?.input_mapping;
      if (node && missing && index === null &&
          (node.type !== "tool_call" || !["http","http_assert"].includes(node.connector?.id))) return null;
      if (node?.type !== "tool_call" || !["http","http_assert"].includes(node.connector?.id)
          || !Array.isArray(entries) || !entries.length || workflow.nodes.some((n, j) => j !== pos && n.id === node.id)
          || (index !== null && !count(index, Math.min(entries.length - 1, 1999)))) throw new Error("unbound mapping");
      const entry = entries[index];
      let suffix = "", advice = "";
      if (missing || code === "http_query_value_invalid" || (code === "http_body_parent_invalid" && index !== null)) {
        const key = code === "http_body_parent_invalid" ? "to" : "from";
        if (index === null || !object(entry) || typeof entry.from !== "string" || typeof entry.to !== "string"
            || (missing && (entry.required === false || JSON.stringify(issue.path) !== JSON.stringify(["connector","request","input_mapping",index,"from"])))
            || (code === "http_query_value_invalid" && !entry.to.startsWith("/query/"))
            || (key === "to" && !entry.to.startsWith("/body/"))) throw new Error("wrong mapping field");
        suffix = "/input_mapping/" + index + "/" + key;
        if (code === "http_query_value_invalid" && entry.from.startsWith("/input/") && entry.from.length <= 4096) {
          const path = entry.from.slice(1).split("/").map(p => p.replace(/~1/g, "/").replace(/~0/g, "~"));
          const type = declaredSchema(workflow.input_schema, path, true)?.type;
          if (["object", "array", "null"].includes(type)) advice = " The input schema requires " +
            ({object:"an object",array:"an array",null:"null"})[type] + " here. Choose a scalar source or a body target your API accepts.";
        }
      } else if (code === "http_body_parent_invalid") {
        if (request.body == null || object(request.body)) throw new Error("wrong root body");
        suffix = "/body";
      } else if (index !== null) {
        if (code !== "http_mapping_invalid") throw new Error("aggregate result has no single mapping");
        suffix = "/input_mapping/" + index;
      }
      const origin = node.metadata?.source;
      const line = origin?.kind === "ordered_step" && count(origin.line, 2097152) && origin.line > 0
        ? " (recorded Skill line " + origin.line + ")" : "";
      return {index, text:"Source field: /nodes/" + pos + "/connector/request" + suffix + line + "." + advice};
    });
  }

  function renderRequestFinding(item, message, index, node, workflow, onInspect) {
    const reason = document.createElement("span");
    reason.id = "http-request-finding-" + index;
    reason.textContent = message;
    const name = node.title || node.id;
    const duplicate = workflow.nodes.some(other => other.id !== node.id && (other.title || other.id) === name);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "http-notice-action";
    button.textContent = "Inspect: " + name + (duplicate ? " (" + node.id + ")" : "");
    button.setAttribute("aria-controls", "node-form");
    button.setAttribute("aria-describedby", reason.id);
    button.addEventListener("click", onInspect);
    item.replaceChildren(reason, button);
  }

  function readFileBytes(file, signal) {
    const reader = new FileReader();
    const abort = () => reader.abort();
    signal.addEventListener("abort", abort, {once:true});
    return new Promise((resolve, reject) => {
      reader.onload = () => resolve(reader.result);
      reader.onerror = reader.onabort = () => reject(new Error("file read failed"));
      reader.readAsArrayBuffer(file.slice(0, INPUT_BYTES + 1));
    }).finally(() => signal.removeEventListener("abort", abort));
  }

  function create(options) {
    const els = options.elements;
    let source = null, revision = 0, controller = null, readingFile = false;
    let pickerRevision = null;
    function status(message, state) {
      els.status.textContent = message;
      els.status.dataset.state = state;
    }
    function invalidate() {
      revision++;
      readingFile = false;
      if (controller) { controller.abort(); controller = null; }
      els.issues.replaceChildren();
      els.check.disabled = !source;
      if (els.requests) els.requests.disabled = !source;
      status(source ? "Not checked. Check this draft with the current input." : "Load source DSL to check input.", "unchecked");
    }
    function reset(workflow) {
      source = workflow;
      els.input.value = "";
      if (els.loadFile) els.loadFile.disabled = !source;
      if (els.file) { els.file.value = ""; els.file.disabled = !source; }
      if (els.httpChecks) { els.httpChecks.checked = false; els.httpChecks.disabled = !source; }
      els.input.disabled = !source;
      els.clear.disabled = !source;
      els.fields.replaceChildren();
      els.schema.value = "";
      els.schemaDetails.hidden = true;
      const schema = workflow && workflow.input_schema;
      const properties = object(schema) && object(schema.properties) ? schema.properties : {};
      const required = object(schema) && Array.isArray(schema.required) ? schema.required : [];
      const names = Object.keys(properties);
      const fieldCount = names.length + (names.length === 1 ? " field" : " fields");
      els.summary.textContent = !source ? "Source unavailable" : schema ? fieldCount + " · " + required.length + " required" : "No declared schema";
      els.panel.open = Boolean(schema);
      if (!schema) {
        const item = document.createElement("li");
        item.textContent = source ? "No declared input schema. Required connector mappings can still need input." : "A graph without embedded source DSL cannot be checked.";
        els.fields.appendChild(item);
      } else {
        names.slice(0, 128).forEach(name => {
          const item = document.createElement("li");
          const property = properties[name];
          item.textContent = name + " · " + (object(property) && typeof property.type === "string" ? property.type : "unspecified")
            + " · " + (required.includes(name) ? "Required" : "Optional");
          els.fields.appendChild(item);
        });
        try {
          const encoded = JSON.stringify(schema, null, 2);
          els.schema.value = encoder.encode(encoded).length <= REPORT_BYTES ? encoded : "Schema is too large to display. Validate the source DSL.";
        } catch (_error) { els.schema.value = "Schema cannot be displayed. Validate the source DSL."; }
        els.schemaDetails.hidden = false;
      }
      invalidate();
    }
    async function loadInputFile() {
      const file = els.file.files[0];
      els.file.value = ""; // Allow another selection of the same file, without retaining its name.
      const openedAt = pickerRevision;
      pickerRevision = null;
      if (!file || !source || (openedAt !== null && openedAt !== revision)) return;
      invalidate();
      const current = revision, previous = els.input.value;
      const refuse = reason => status(reason + " Existing input was kept.", "error");
      if (!count(file.size, INPUT_BYTES)) { refuse("Choose a UTF-8 JSON file of at most 1 MiB."); return; }
      controller = new AbortController();
      const signal = controller.signal, deadline = requestDeadline(controller);
      readingFile = true; els.check.disabled = true;
      if (els.requests) els.requests.disabled = true;
      status("Reading input file…", "reading");
      function ownsRead() {
        if (current !== revision) return false;
        if (els.input.value !== previous) { invalidate(); return false; }
        return true;
      }
      try {
        const bytes = await deadline.wait(readFileBytes(file, signal));
        if (!ownsRead()) return;
        if (bytes.byteLength !== file.size) { refuse("The file changed while reading. Choose it again."); return; }
        let raw;
        try {
          // Preserve a BOM for JSON admission, just like CLI --input.
          raw = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(bytes);
        } catch (_error) { refuse("The file must be valid UTF-8. Correct its encoding and choose it again."); return; }
        const problem = testInputProblem(raw, "the selected file");
        if (problem || !HAS_JSON_CONTENT.test(raw)) { refuse(problem || "The file must contain a JSON object, such as {}."); return; }
        els.input.value = raw;
        status("Input file loaded. Not checked yet.", "unchecked");
      } catch (_error) {
        if (ownsRead()) refuse(deadline.timedOut ? "Reading the input file timed out. Choose it again." : "Could not read the input file. Choose it again or paste its text.");
      } finally {
        deadline.close();
        if (current === revision) {
          readingFile = false; controller = null; els.check.disabled = !source;
          if (els.requests) els.requests.disabled = !source;
        }
      }
    }
    async function check(mode) {
      if (readingFile) return; // Never check the previous text while replacing it.
      invalidate();
      if (!source) return;
      let workflow, snapshot, raw;
      const requests = mode === "requests";
      const mappingSelected = Boolean(els.httpChecks && els.httpChecks.checked);
      const detailed = requests || mappingSelected;
      try {
        workflow = options.getWorkflow();
        if (!workflow) { status("Fix the errors listed under Validation, then check the draft again.", "error"); return; }
        snapshot = JSON.stringify(workflow);
      } catch (_error) {
        status("Could not read the current workflow. Review the draft and check again.", "error");
        return;
      }
      raw = els.input.value;
      const problem = testInputProblem(raw);
      if (problem) { status(problem, "error"); return; }
      // Send the original JSON text so browser number rounding never changes the payload.
      const body = "{\"workflow\":" + snapshot + (HAS_JSON_CONTENT.test(raw) ? ",\"input\":" + raw : "")
        + (requests ? ',"report_version":"0.3.0"' : detailed ? ',"report_version":"0.2.0"' : "") + "}";
      if (encoder.encode(snapshot).length > 2 * INPUT_BYTES || encoder.encode(body).length > 3 * INPUT_BYTES + 1024) {
        status("This draft exceeds the local check's size limit. Use the CLI preflight.", "error"); return;
      }
      // Reading the editor can apply a late form edit and invalidate prior
      // results. This request owns the revision *after* that reconciliation.
      const current = revision;
      function stillCurrent() {
        if (current !== revision) return false;
        let matches = els.input.value === raw && Boolean(els.httpChecks && els.httpChecks.checked) === mappingSelected;
        if (matches) {
          try { matches = JSON.stringify(options.getWorkflow()) === snapshot; }
          catch (_error) { matches = false; }
        }
        // The read itself may have retired us, even if the DSL is equivalent.
        if (current !== revision) return false;
        if (!matches) {
          invalidate(); status("The draft or input changed. Check input again.", "unchecked");
        }
        return matches;
      }
      controller = new AbortController();
      const requestController = controller, signal = requestController.signal;
      els.check.disabled = true;
      if (els.requests) els.requests.disabled = true;
      status(requests ? "Checking input and HTTP request configuration…" : detailed ? "Checking input and HTTP mapping details…" : "Checking input and required mappings…", "checking");
      let deadline;
      try {
        deadline = requestDeadline(requestController);
        const response = await deadline.wait(window.skill2workflowEditorHelper.post(URL, {
          headers: { "Content-Type": "application/json", Accept: detailed ? MAPPING_MEDIA + ", application/json" : "application/json" }, body, signal }));
        if (current !== revision) return;
        if (!response || [404, 405, 501].includes(response.status)) {
          if (stillCurrent()) status("Start skill2workflow ui to check input. Static hosting cannot run this check.", "unavailable");
          return;
        }
        if (!response.ok) throw new Error("unavailable");
        const located = (response.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase() === MAPPING_MEDIA;
        if (located && !detailed) throw new Error("unexpected mapping review");
        const result = await deadline.wait(readReport(response, signal, REPORT_BYTES + (located ? 512 : 0)));
        if (!stillCurrent()) return;
        if (located && (!object(result) || Object.keys(result).length !== 2 ||
            !object(result.report) || !Array.isArray(result.mapping_indices))) throw new Error("invalid mapping review");
        const report = located ? result.report : result;
        const findings = validateReport(report, workflow, detailed, requests);
        const locations = located ? mappingLocations(report, workflow, result.mapping_indices) : [];
        const requestCount = requests ? report.http_requests.length : 0;
        const inspect = (findings.length || locations.some(Boolean)) && options.requestNavigator ? options.requestNavigator() : null;
        status(report.ready ? (requests ? (requestCount ? "Input and " + requestCount + " HTTP request configuration" + (requestCount === 1 ? "" : "s") + " passed. Endpoints were not contacted."
          : "Input passed. This draft has no built-in HTTP requests to check.") : detailed ? "Input ready. Schema, required sources and HTTP mapping details pass; no workflow was run."
          : "Input ready. Schema and required mapping sources pass; no workflow was run.")
          : blockedReviewMessage(report, workflow, detailed, requests), report.ready ? "ready" : "blocked");
        for (const [i, issue] of report.issues.entries()) {
          const item = document.createElement("li");
          const node = workflow.nodes.find(node => node.id === issue.node_id);
          const finding = (i < findings.length && issue.code === "http_url_invalid" && options.requestUrlCorrection
            && options.requestUrlCorrection(node.connector.request)) || findings[i];
          const location = locations[i];
          let message = finding || (issue.code === "input_invalid" ? inputExplanation(report.input, workflow, detailed)
            : Object.prototype.hasOwnProperty.call(HTTP_ISSUES, issue.code) ? HTTP_ISSUES[issue.code] : missingMappingExplanation(issue.path, node));
          if (finding && node) {
            message += " · /nodes/" + workflow.nodes.indexOf(node) + "/" + issue.path.join("/");
          }
          if (location) message += " " + location.text;
          if ((finding || location) && inspect) {
            renderRequestFinding(item, message, i, node, workflow, function () {
              if (current !== revision) return;
              if (els.input.value === raw && Boolean(els.httpChecks && els.httpChecks.checked) === mappingSelected) {
                const opened = location ? inspect(node.id, issue.code, location.index) : inspect(node.id, issue.code);
                if (opened === "source-only" || opened === "review-mappings") {
                  item.replaceChildren();
                  item.textContent = message + " The graph’s mappings differ from the checked DSL. " + (opened === "review-mappings"
                    ? "Use the inspector action to align the graph, or edit the source DSL to change execution."
                    : "Review the field in the source DSL.");
                  return;
                }
                if (opened) return;
              }
              invalidate();
              status(requests ? "The draft or input changed. Check HTTP requests again." : "The draft or input changed. Check input again.", "unchecked");
              (requests ? els.requests : els.check).focus();
            });
          } else {
            item.textContent = message + (node && (finding || Object.prototype.hasOwnProperty.call(HTTP_ISSUES, issue.code))
              ? " · " + (node.title || node.id) : "");
          }
          els.issues.appendChild(item);
        }
        if (report.issues.length === 64) {
          const item = document.createElement("li"); item.textContent = requests ? "Report limit reached. Correct these issues and check again." : "Report limit reached. Review the draft's remaining mappings."; els.issues.appendChild(item);
        }
      } catch (_error) {
        if (stillCurrent()) {
          status(deadline && deadline.timedOut
            ? "Input check timed out. No readiness result was produced; retry with skill2workflow ui."
            : requests ? "Could not check HTTP requests. Use an up-to-date skill2workflow ui or CLI preflight --http-request-checks. No readiness result was produced."
            : detailed ? "Could not run detailed HTTP mapping checks. Start an up-to-date skill2workflow ui or use CLI preflight --http-mapping-checks. No readiness result was produced."
            : "Could not check input. Use valid JSON without duplicate keys, validate DSL, and retry with skill2workflow ui.", "error");
        }
      } finally {
        if (deadline) deadline.close();
        if (current === revision) { controller = null; els.check.disabled = !source; if (els.requests) els.requests.disabled = !source; }
      }
    }
    els.input.addEventListener("input", invalidate);
    if (els.file && els.loadFile) {
      els.loadFile.addEventListener("click", () => {
        if (source) { pickerRevision = revision; els.file.click(); }
      });
      els.file.addEventListener("change", loadInputFile);
    }
    if (els.httpChecks) els.httpChecks.addEventListener("change", invalidate);
    els.check.addEventListener("click", check);
    if (els.requests) els.requests.addEventListener("click", () => check("requests"));
    els.clear.addEventListener("click", function () { els.input.value = ""; invalidate(); });
    return { reset, invalidate, check };
  }
  window.skill2workflowInputReview = { create };
})();
