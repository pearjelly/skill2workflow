(function () {
  const URL = "/api/v1/draft-input-preflights";
  const VERSION = "skill2workflow-workflow-preflight-0.1.0";
  const HTTP_VERSION = "skill2workflow-workflow-preflight-0.2.0";
  const REQUEST_VERSION = "skill2workflow-workflow-preflight-0.3.0";
  // Only local workflow policy is assessed here, never live service policy.
  const MAPPING_MEDIA = "application/vnd.skill2workflow.draft-mapping-review.v1+json";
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
  const encoder = new TextEncoder();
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

  async function readReport(response, limit) {
    if (Number(response.headers.get("Content-Length")) > limit) throw new Error("invalid report");
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let total = 0, text = "";
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        total += chunk.value.byteLength;
        if (total > limit) { await reader.cancel(); throw new Error("invalid report"); }
        text += decoder.decode(chunk.value, { stream: true });
      }
      text += decoder.decode();
      return JSON.parse(text);
    } finally { reader.releaseLock(); }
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

  function create(options) {
    const els = options.elements;
    let source = null, revision = 0, controller = null;
    function status(message, state) {
      els.status.textContent = message;
      els.status.dataset.state = state;
    }
    function invalidate() {
      revision++;
      if (controller) { controller.abort(); controller = null; }
      els.issues.replaceChildren();
      els.check.disabled = !source; if (els.requests) els.requests.disabled = !source;
      status(source ? "Not checked. Check this draft with the current input." : "Load source DSL to check input.", "unchecked");
    }
    function reset(workflow) {
      source = workflow;
      els.input.value = "";
      els.input.disabled = !source;
      els.clear.disabled = !source;
      els.fields.replaceChildren();
      els.schema.value = "";
      els.schemaDetails.hidden = true;
      const schema = workflow && workflow.input_schema;
      const properties = object(schema) && object(schema.properties) ? schema.properties : {};
      const required = object(schema) && Array.isArray(schema.required) ? schema.required : [];
      const names = Object.keys(properties);
      els.summary.textContent = !source ? "Source unavailable" : schema ? names.length + " fields · " + required.length + " required" : "No declared schema";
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
    async function check(requests = false) {
      invalidate();
      if (!source) return;
      const current = revision;
      let workflow, snapshot, raw;
      try {
        workflow = options.getWorkflow();
        if (!workflow) { status("Fix the draft's DSL errors, then check input again.", "error"); return; }
        snapshot = JSON.stringify(workflow);
        raw = els.input.value;
        if (encoder.encode(raw).length > INPUT_BYTES) throw new Error("size");
        if (raw.trim()) {
          const parsed = JSON.parse(raw, (_key, value) => {
            if (typeof value === "number" && !Number.isFinite(value)) throw new Error("finite");
            return value;
          });
          if (!object(parsed)) throw new Error("object");
        }
      } catch (_error) {
        status("Use a finite JSON object of at most 1 MiB. Correct the input and check again.", "error");
        return;
      }
      // Send the original JSON text so browser number rounding never changes the payload.
      const body = "{\"workflow\":" + snapshot + (requests ? ',"report_version":"0.3.0"' : "") + (raw.trim() ? ",\"input\":" + raw : "") + "}";
      if (encoder.encode(snapshot).length > 2 * INPUT_BYTES || encoder.encode(body).length > 3 * INPUT_BYTES + 1024) {
        status("This draft exceeds the local check's size limit. Use the CLI preflight.", "error"); return;
      }
      controller = new AbortController();
      const signal = controller.signal;
      els.check.disabled = true;
      if (els.requests) els.requests.disabled = true;
      status("Checking input and required mappings…", "checking");
      try {
        const response = await fetch(URL, { method: "POST", credentials: "omit", cache: "no-store",
          headers: { "Content-Type": "application/json", Accept: requests ? MAPPING_MEDIA + ", application/json" : "application/json" }, body, signal });
        if (current !== revision) return;
        if ([404, 405, 501].includes(response.status)) {
          status("Start skill2workflow ui to check input. Static hosting cannot run this check.", "unavailable"); return;
        }
        if (!response.ok) throw new Error("unavailable");
        const located = (response.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase() === MAPPING_MEDIA;
        if (located && !requests) throw new Error("unexpected mapping review");
        const result = await readReport(response, REPORT_BYTES + (located ? 512 : 0));
        if (located && (!object(result) || Object.keys(result).length !== 2)) throw new Error("invalid mapping review");
        const report = located ? result.report : result;
        const findings = validateReport(report, workflow, requests, requests);
        const locations = located ? mappingLocations(report, workflow, result.mapping_indices) : [];
        if (current !== revision) return;
        if (els.input.value !== raw || JSON.stringify(options.getWorkflow()) !== snapshot) {
          invalidate(); status("The draft or input changed. Check input again.", "unchecked"); return;
        }
        const readyText = requests ? "HTTP requests checked: " + report.http_requests.length + ". Input and request checks passed."
          : "Input ready. Schema and required mapping sources pass; no workflow was run.";
        status(report.ready ? readyText : blockedReviewMessage(report, workflow, requests, requests), report.ready ? "ready" : "blocked");
        for (const [i, issue] of report.issues.entries()) {
          const item = document.createElement("li");
          const node = workflow.nodes.find(node => node.id === issue.node_id);
          const index = issue.path[3];
          const mapping = node && node.connector && node.connector.request && node.connector.request.input_mapping;
          const pointer = Array.isArray(mapping) && count(index, 2000) && mapping[index] && mapping[index].from;
          const requestMessage = findings[i] || HTTP_ISSUES[issue.code];
          item.textContent = requestMessage ? requestMessage + " · /nodes/" + workflow.nodes.indexOf(node) + "/" + issue.path.join("/")
            : issue.code === "input_invalid" ? inputExplanation(report.input, workflow, requests)
            : "Missing required mapping source " + (typeof pointer === "string" ? pointer : issue.path.join(" / "))
              + (node ? " · " + (node.title || node.id) : "");
          if (locations[i]) item.textContent += " " + locations[i].text;
          els.issues.appendChild(item);
        }
        if (report.issues.length === 64) {
          const item = document.createElement("li"); item.textContent = "Report limit reached. Review the draft's remaining mappings."; els.issues.appendChild(item);
        }
      } catch (_error) {
        if (current === revision) status("Could not check input. Use valid JSON without duplicate keys, validate DSL, and retry with skill2workflow ui.", "error");
      } finally {
        if (current === revision) { controller = null; els.check.disabled = !source; if (els.requests) els.requests.disabled = !source; }
      }
    }
    els.input.addEventListener("input", invalidate);
    els.check.addEventListener("click", () => check());
    if (els.requests) els.requests.addEventListener("click", () => check(true));
    els.clear.addEventListener("click", function () { els.input.value = ""; invalidate(); });
    return { reset, invalidate, check };
  }
  window.skill2workflowInputReview = { create };
})();
