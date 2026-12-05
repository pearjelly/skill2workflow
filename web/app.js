(function () {
  const GRAPH_VERSION = "skill2workflow-litegraph-0.1.0";
  const SKILL_COMPILE_URL = "/api/v1/skill-compiles";
  const SKILL_COMPILE_REVIEW_SCHEMA_VERSION = "skill2workflow-skill-compile-review-0.1.0";
  const WORKFLOW_VALIDATION_URL = "/api/v1/workflow-validations";
  const WORKFLOW_VALIDATION_SCHEMA_VERSION = "skill2workflow-local-workflow-validation-0.1.0";
  const MAX_SKILL_INPUT_BYTES = 2 * 1024 * 1024;
  const MAX_SKILL_COMPILE_RESPONSE_BYTES = 2 * 1024 * 1024;
  const LOCAL_REQUEST_DEADLINE_MS = 60000;
  const MAX_EXAMPLE_RESPONSE_BYTES = 8 * 1024 * 1024;
  const MAX_WORKFLOW_VALIDATION_RESPONSE_BYTES = 32 * 1024;
  const MAX_SKILL_COMPILE_REVIEW_COUNT = 10000;
  const MAX_WORKFLOW_VALIDATION_ERROR_COUNT = 100000;
  const MAX_WORKFLOW_VALIDATION_ERRORS = 100;
  const MAX_WORKFLOW_VALIDATION_NODE_INDEX = 100000;
  const HTTP_URL_LINE_BREAK = /[\r\n]/;
  const MAX_HTTP_URL_BYTES = 16384;
  const HTTP_URL_HINTS = {
    incomplete: "Enter an HTTP(S) URL with a host.",
    non_text: "The URL is not text. Replace it with an http:// or https:// address.",
    scheme_case: "Use lowercase http:// or https:// at the start of the URL. Keep the rest of the address unchanged.",
    url_too_long: "Shorten the URL to at most 16,384 UTF-8 bytes, including its query and fragment.",
    line_break: "Remove the line break from the URL. The address must be a single line.",
    port_range: "Use a numeric port from 0 to 65535, or omit the port.",
    port_syntax: "For compatibility across Python versions, use only digits 0–9 for a port from 0 to 65535, or omit it.",
    userinfo: "Remove the username or password from the URL; configure credentials separately.",
    path_encoding: "Percent-encode spaces, controls and non-ASCII characters in the URL path.",
    query_encoding: "Percent-encode spaces, controls and non-ASCII characters in the query string.",
    query_tab: "Replace the literal tab in the query string with %09.",
  };
  const KNOWN_WORKFLOW_VALIDATION_CODES = new Set([
    "allowed_origin_entry_invalid", "allowed_origins_invalid", "allowed_origins_too_many",
    "connector_binding_invalid", "connector_binding_missing", "connector_id_invalid", "duplicate_edge_id", "duplicate_node_id",
    "edge_id_invalid", "edge_not_declared_by_transition", "edge_not_object", "edge_source_invalid", "edge_source_missing",
    "edge_target_invalid", "edge_target_missing",
    "edges_not_list", "end_node_missing", "entry_missing", "fallback_transition_unsupported",
    "http_assertion_invalid", "human_gate_failure_missing", "input_mapping_invalid",
    "input_mapping_required_invalid", "input_mapping_source_invalid", "input_mapping_target_invalid",
    "input_schema_additional_properties_invalid", "input_schema_depth_exceeded", "input_schema_enum_invalid",
    "input_schema_invalid", "input_schema_keyword_invalid", "input_schema_keyword_unsupported",
    "input_schema_length_range_invalid", "input_schema_node_invalid", "input_schema_number_range_invalid",
    "input_schema_properties_invalid", "input_schema_properties_too_many", "input_schema_property_name_invalid",
    "input_schema_required_invalid", "input_schema_required_unknown", "input_schema_root_invalid",
    "input_schema_too_large", "input_schema_type_invalid", "node_id_invalid", "node_not_object", "node_success_missing",
    "node_timeout_invalid", "node_transition_target_invalid", "node_transition_target_missing", "node_type_invalid",
    "nodes_not_list", "policies_invalid",
    "policy_timeout_invalid", "policy_workflow_timeout_invalid", "response_mode_invalid", "retry_backoff_invalid",
    "retry_invalid", "retry_max_attempts_invalid", "terminal_edge_source", "terminal_transition_declared",
    "transition_edge_missing", "unreachable_nodes", "unsupported_schema_version", "workflow_invalid",
    "workflow_metadata_invalid", "workflow_not_object",
    "agent_dependency_missing", "agent_dependency_not_dominating", "agent_instruction_missing",
    "agent_node_type", "agent_requires_invalid", "agent_schema_version",
    "connector_request_missing", "decision_branch_invalid", "decision_branches_invalid",
    "decision_condition_invalid", "decision_default_missing", "decision_edge_invalid",
    "decision_schema_version", "decision_source_missing", "decision_target_missing",
    "decision_transition_invalid", "node_title_invalid", "workflow_cycle",
    "workflow_field_invalid",
  ]);
  const SKILL_COMPILE_REVIEW_NOTICES = {
    checklist_not_found: "No supported ordered steps were found. This draft uses the compiler's generic review step.",
    human_gate_not_inferred: "No human approval node was inferred. Add a human gate before real-world effects when approval is required.",
    verification_not_inferred: "No verification node was inferred. Use an explicit executable check, such as an HTTP assertion, to check results automatically.",
  };
  const NODE_TYPES = ["start", "step", "human_gate", "tool_call", "verification", "instruction", "decision", "failure", "end"];
  const TYPE_THEME = {
    start: { color: "#1769aa", background: "#eaf4fc" },
    step: { color: "#3b5b92", background: "#edf2fb" },
    human_gate: { color: "#8a5a00", background: "#fff4dc" },
    tool_call: { color: "#00796b", background: "#e7f6f3" },
    verification: { color: "#5d3fd3", background: "#f0edff" },
    instruction: { color: "#4f5b66", background: "#eef1f4" },
    decision: { color: "#6b46a4", background: "#f4edff" },
    failure: { color: "#b42318", background: "#fdeceb" },
    end: { color: "#087443", background: "#e9f7ef" },
  };
  const STATUS_THEME = {
    not_started: "#7d8794",
    running: "#1769aa",
    waiting: "#a15c07",
    completed: "#087443",
    approved: "#087443",
    rejected: "#b42318",
    failed: "#b42318",
    cancelled: "#5d6673",
    interrupted: "#b42318",
  };
  const TERMINAL_TYPES = new Set(["end", "failure"]);
  const EXAMPLES = {
    "approval-flow.workflow.json": "../examples/workflows/approval-flow.workflow.json",
    "sales-follow-up.workflow.json": "../examples/workflows/sales-follow-up.workflow.json",
    "customer-service-escalation.workflow.json": "../examples/workflows/customer-service-escalation.workflow.json",
    "risk-review.workflow.json": "../examples/workflows/risk-review.workflow.json",
    "risk-routing.workflow.json": "../examples/workflows/risk-routing.workflow.json",
    "operations-analysis.workflow.json": "../examples/workflows/operations-analysis.workflow.json",
    "http-connector.workflow.json": "../examples/workflows/http-connector.workflow.json",
    "http-action-flow.workflow.json": "../examples/workflows/http-action-flow.workflow.json",
    "http-operation-retry.workflow.json": "../examples/workflows/http-operation-retry.workflow.json",
    "two-stage-http.workflow.json": "../examples/workflows/two-stage-http.workflow.json",
  };

  let graph;
  let canvas;
  let selectedNode = null;
  let httpInspectorSnapshot = null;
  const connectorComparisons = new WeakMap();
  let inspectorTextSnapshot = null;
  let appliedInspectorFields = null;
  const pendingInspectorEdits = new Map();
  let pendingErrorControl = null;
  const PENDING_EDIT_MESSAGE = "A node has pending invalid input. Correct the unfinished field before saving.";
  const PORT_MISMATCH = "A graph link does not match its ports. Reconnect the link or reload the original DSL.";
  const BRANCH_MISMATCH = "Graph topology does not match Workflow DSL. Restore the original branch connections.";
  let scheduledConnectionGraph = null;
  const INSPECTOR_EDIT_FIELDS = ["nodeTitle", "nodeDescription", "nodeTimeout", "nodeAction", "nodeActionOther", "nodeRetryMax", "nodeRetryBackoff", "nodeHttpMethod", "nodeHttpUrl", "nodeHttpHeaders", "nodeHttpBody", "nodeHttpTimeout"];
  let currentWorkflow = {};
  let currentWorkflowDsl = null;
  let validationErrors = [];
  let stagedSkillMarkdown = null;
  let skillReadPending = false;
  let skillCompileLoading = false;
  let pendingCompileFallback = null;
  let workflowValidationRevision = 0;
  let workflowValidationController = null;
  let skillSelectionRevision = 0;
  let skillCompileRevision = 0;
  let skillCompileController = null;
  let draftLoadRevision = 0;
  let pendingDraftLoad = null;
  let exampleLoadController = null;
  let fileLoadController = null;
  let inputReview = null;
  let httpDraftNoticeWasShown = false;
  let httpRequestChoices = [];
  let renderedValidationErrors = null;
  let retryReviewCopy = null;
  let replacingDraft = false;
  let savedGraphDraftSnapshot = null;
  let draftNeedsGraphDownload = false;

  const els = {};
  const PRECISION_WARNING = "This draft contains a number whose precision or integer/decimal type cannot be preserved by the browser. Use a lossless editor and CLI validation instead.";
  const DUPLICATE_JSON_WARNING = "This JSON repeats a field name within an object. Keep one declaration per field.";
  class DraftPrecisionError extends Error {}
  const {parseUniqueJson, DuplicateKeyError: DraftDuplicateKeyError} = window.skill2workflowEditorJson;
  class InvalidUtf8Error extends Error {}
  class FileBytesUnavailableError extends Error {}
  class MultipleSkillSignaturesError extends Error {}
  class UnsafeGraphAssignmentError extends Error {}
  class GraphHandoffError extends Error {}

  window.addEventListener("DOMContentLoaded", init);

  function init() {
    cacheElements();
    if (!window.LiteGraph || !window.LGraph || !window.LGraphCanvas) {
      setStatus("LiteGraph unavailable", "invalid");
      return;
    }

    registerNodeTypes();
    graph = new LGraph();
    bindDraftGraphChanges();
    canvas = new LGraphCanvas(els.canvas, graph);
    canvas.background_image = "";
    canvas.render_canvas_border = false;
    canvas.onNodeSelected = function (node) {
      renderInspector(node);
    };
    canvas.onNodeDeselected = function () {
      renderInspector(null);
    };
    window.skill2workflowEditor = {
      get graph() {
        return graph;
      },
      get canvas() {
        return canvas;
      },
      validateGraph: validateGraph,
      toWorkflowDsl: function () {
        const issue = currentWorkflowDsl && graphWiringIssue(currentWorkflowDsl, currentLinks());
        if (issue) throw new Error(issue);
        return currentWorkflowDsl ? workflowDslFromGraph() : null;
      },
    };

    bindEvents();
    inputReview = window.skill2workflowInputReview.create({
      elements: {
        panel: els.workflowInputPanel, summary: document.getElementById("input-contract-summary"),
        fields: document.getElementById("input-contract-fields"), schema: document.getElementById("input-schema-json"),
        schemaDetails: document.getElementById("input-schema-details"), input: els.testInput,
        file: document.getElementById("test-input-file"), loadFile: document.getElementById("load-test-input"),
        httpChecks: els.mappingChecks,
        requests: els.checkDraftRequests,
        check: document.getElementById("check-draft-input"), clear: els.clearTestInput,
        status: document.getElementById("input-preflight-status"), issues: document.getElementById("input-preflight-issues"),
      }, getWorkflow: workflowFromEditor, requestNavigator, requestUrlCorrection,
    });
    resizeCanvas();
    graph.start();
    markGraphDraftReference(false);
    loadSample(true);
  }

  function cacheElements() {
    els.canvas = document.getElementById("graph-canvas");
    els.exampleSelect = document.getElementById("example-select");
    els.loadSample = document.getElementById("load-sample");
    els.fileInput = document.getElementById("file-input");
    els.skillInput = document.getElementById("skill-input");
    els.compileSkill = document.getElementById("compile-skill");
    els.fallbackChoice = document.getElementById("compile-fallback-choice");
    els.fallbackMessage = document.getElementById("compile-fallback-message");
    els.keepCompileDraft = document.getElementById("keep-compile-draft");
    els.useCompileFallback = document.getElementById("use-compile-fallback");
    els.testInput = document.getElementById("draft-input-json");
    els.mappingChecks = document.getElementById("check-http-mappings");
    els.clearTestInput = document.getElementById("clear-draft-input");
    els.skillCompileFeedback = document.getElementById("skill-compile-feedback");
    els.nodeForm = document.getElementById("node-form");
    els.fitView = document.getElementById("fit-view");
    els.validateGraph = document.getElementById("validate-graph");
    els.exportDraft = document.getElementById("export-http-draft");
    els.saveWorkflow = document.getElementById("save-workflow");
    els.saveGraph = document.getElementById("save-graph");
    els.status = document.getElementById("status-pill");
    els.nodeHeading = document.getElementById("node-heading");
    els.nodeId = document.getElementById("node-id");
    els.nodeType = document.getElementById("node-type");
    els.nodeExecutionNote = document.getElementById("node-execution-note");
    els.nodeStatus = document.getElementById("node-status");
    els.nodeOverlay = document.getElementById("node-overlay");
    els.nodeTitle = document.getElementById("node-title");
    els.nodeDescription = document.getElementById("node-description");
    els.nodeTimeout = document.getElementById("node-timeout");
    els.nodeAction = document.getElementById("node-action");
    els.nodeActionLabel = document.getElementById("node-action-label");
    els.nodeActionOther = document.getElementById("node-action-other");
    els.nodeActionOtherLabel = document.getElementById("node-action-other-label");
    els.nodeActionOtherField = document.getElementById("node-action-other-field");
    els.nodeRetryMax = document.getElementById("node-retry-max");
    els.nodeRetryBackoff = document.getElementById("node-retry-backoff");
    els.retryHint = document.getElementById("retry-hint");
    els.retryPreview = document.getElementById("retry-preview");
    els.connectorSection = document.getElementById("connector-section");
    els.decisionSection = document.getElementById("decision-section");
    els.nodeDecision = document.getElementById("node-decision");
    els.nodeConnectorId = document.getElementById("node-connector-id");
    els.nodeConnectorKind = document.getElementById("node-connector-kind");
    els.httpSection = document.getElementById("http-section");
    els.nodeHttpMethod = document.getElementById("node-http-method");
    els.nodeHttpUrl = document.getElementById("node-http-url");
    els.httpUrlFeedback = document.getElementById("http-url-feedback");
    els.nodeHttpHeaders = document.getElementById("node-http-headers");
    els.nodeHttpBody = document.getElementById("node-http-body");
    els.nodeHttpTimeout = document.getElementById("node-http-timeout");
    els.nodeHttpConfig = document.getElementById("node-http-config");
    els.nodeSource = document.getElementById("node-source");
    els.assertionSection = document.getElementById("assertion-section");
    els.nodeAssertionMethod = document.getElementById("node-assertion-method");
    els.nodeAssertionUrl = document.getElementById("node-assertion-url");
    els.assertionUrlFeedback = document.getElementById("assertion-url-feedback");
    els.nodeAssertionRules = document.getElementById("node-assertion-rules");
    els.nodeAssertionSuccess = document.getElementById("node-assertion-success");
    els.nodeAssertionFailure = document.getElementById("node-assertion-failure");
    els.nodeAssertionConfig = document.getElementById("node-assertion-config");
    els.validationList = document.getElementById("validation-list");
    els.httpValidationHandoff = document.getElementById("http-validation-handoff");
    els.openHttpChecks = document.getElementById("open-http-checks");
    els.workflowInputPanel = document.getElementById("workflow-input-panel");
    els.checkDraftRequests = document.getElementById("check-draft-requests");
    els.downloadRetryCopy = document.getElementById("download-retry-copy");
    els.inspectorEditError = document.getElementById("inspector-edit-error");
    els.reviewPendingEdit = document.getElementById("review-pending-edit");
    els.discardPendingEdit = document.getElementById("discard-pending-edit");
    els.reconnectPorts = document.getElementById("reconnect-ports");
    els.httpDraftNotice = document.getElementById("http-draft-notice");
    els.httpRequestPicker = document.getElementById("http-request-picker");
    els.httpRequestChoice = document.getElementById("http-request-choice");
    els.findHttpRequest = document.getElementById("find-http-request");
    els.reviewRequestOmissions = document.getElementById("review-request-omissions");
    els.restoreRequestFields = document.getElementById("restore-request-fields");
    els.requestOmissionsHint = document.getElementById("request-omissions-hint");
    els.skillReviewPanel = document.getElementById("skill-review-panel");
    els.skillReviewList = document.getElementById("skill-review-list");
  }

  function bindEvents() {
    window.addEventListener("resize", resizeCanvas);
    window.addEventListener("beforeunload", function (event) {
      captureLateInspectorEdit();
      if (!pendingInspectorEdits.size && !hasUnsavedGraphDraft()) return;
      event.preventDefault();
      event.returnValue = "";
    });
    els.loadSample.addEventListener("click", function () { return loadSample(false); });
    els.fitView.addEventListener("click", fitGraph);
    els.validateGraph.addEventListener("click", validateCurrentWorkflow);
    els.exportDraft.addEventListener("click", exportHttpDraft);
    els.saveWorkflow.addEventListener("click", saveWorkflow);
    els.saveGraph.addEventListener("click", saveGraph);
    if (els.openHttpChecks) els.openHttpChecks.addEventListener("click", function () {
      if (els.openHttpChecks.hidden) return;
      els.workflowInputPanel.open = true;
      const target = els.checkDraftRequests.disabled ? els.workflowInputPanel.querySelector("summary") : els.checkDraftRequests;
      target.focus();
    });
    if (els.downloadRetryCopy) els.downloadRetryCopy.addEventListener("click", function () {
      if (!retryReviewCopy) return;
      downloadJson(retryReviewCopy, (retryReviewCopy.workflow.name || "workflow") + ".review.litegraph.json");
      setStatus("Graph copy saved", "valid");
    });
    if (els.reviewPendingEdit) els.reviewPendingEdit.addEventListener("click", reviewPendingEdit);
    if (els.discardPendingEdit) els.discardPendingEdit.addEventListener("click", discardPendingEdit);
    if (els.reconnectPorts) els.reconnectPorts.addEventListener("click", reconnectMissingPorts);
    if (els.findHttpRequest) els.findHttpRequest.addEventListener("click", focusMissingHttpRequest);
    if (els.httpRequestChoice) els.httpRequestChoice.addEventListener("change", refreshHttpDraftNotice);
    if (els.reviewRequestOmissions) els.reviewRequestOmissions.addEventListener("click", reviewRequestRepair);
    if (els.restoreRequestFields) els.restoreRequestFields.addEventListener("click", restoreRequestFields);
    els.fileInput.addEventListener("change", loadSelectedFile);
    els.skillInput.addEventListener("change", stageSelectedSkill);
    els.compileSkill.addEventListener("click", compileStagedSkill);
    els.keepCompileDraft?.addEventListener("click", keepCompileDraft);
    els.useCompileFallback?.addEventListener("click", useCompileFallback);
    els.workflowInputPanel?.addEventListener("input", discardChangedFallback);
    els.workflowInputPanel?.addEventListener("change", discardChangedFallback);
    els.clearTestInput?.addEventListener("click", discardChangedFallback);
    // Each editable control synchronously refreshes its draft notice. The
    // bubbling event retires outstanding checks, without scanning it again.
    els.nodeForm.addEventListener("input", invalidateInspectorReviews);
    els.nodeTitle.addEventListener("input", updateSelectedNode);
    els.nodeDescription.addEventListener("input", updateSelectedNode);
    els.nodeTimeout.addEventListener("input", updateSelectedNode);
    els.nodeAction.addEventListener("input", updateSelectedNode);
    els.nodeActionOther.addEventListener("input", updateSelectedNode);
    els.nodeRetryMax.addEventListener("input", updateSelectedNode);
    els.nodeRetryBackoff.addEventListener("input", updateSelectedNode);
    els.nodeHttpMethod.addEventListener("input", updateSelectedNode);
    els.nodeHttpUrl.addEventListener("input", updateSelectedNode);
    els.nodeHttpHeaders.addEventListener("input", updateSelectedNode);
    els.nodeHttpBody.addEventListener("input", updateSelectedNode);
    els.nodeHttpTimeout.addEventListener("input", updateSelectedNode);
  }

  function registerNodeTypes() {
    NODE_TYPES.forEach(function (nodeType) {
      function WorkflowNode() {
        this.properties = {
          workflow_node_id: "",
          node_type: nodeType,
          description: "",
          run_status: "not_started",
          source: {},
        };
        this.size = [260, 110];
        if (nodeType !== "start") {
          this.addInput("in", "flow");
        }
        if (nodeType === "decision") {
          this.addOutput("default", "flow");
        } else if (!TERMINAL_TYPES.has(nodeType)) {
          this.addOutput("success", "flow");
          if (nodeType !== "start") {
            this.addOutput("failure", "flow");
          }
        }
      }

      WorkflowNode.title = titleForType(nodeType);
      WorkflowNode.desc = "skill2workflow " + nodeType;
      WorkflowNode.prototype.onDrawForeground = drawNodeOverlay;
      WorkflowNode.prototype.onConnectionsChange = function () {
        const owner = this.graph;
        if (!owner || owner !== graph || replacingDraft) return;
        if (inputReview) inputReview.invalidate();
        invalidateWorkflowValidation();
        const wasPending = invalidateDraftLoadsForEdit();
        if (wasPending) setStatus("Draft changed", "idle");
        refreshHttpDraftNotice();
        if (scheduledConnectionGraph !== owner) {
          scheduledConnectionGraph = owner;
          window.requestAnimationFrame(function () {
            if (scheduledConnectionGraph !== owner) return;
            scheduledConnectionGraph = null;
            if (owner === graph) validateGraph();
          });
        }
      };
      WorkflowNode.prototype.onConnectOutput = function (slot, type, input, targetNode) {
        return connectionAllowed(this, slot, targetNode);
      };

      LiteGraph.registerNodeType("skill2workflow/" + nodeType, WorkflowNode);
    });
  }

  function bindDraftGraphChanges() {
    function invalidateForNodeChange() {
      if (replacingDraft) return;
      if (inputReview) inputReview.invalidate();
      invalidateWorkflowValidation();
      const wasPending = invalidateDraftLoadsForEdit();
      if (wasPending) setStatus("Draft changed", "idle");
    }
    graph.onNodeAdded = function () {
      refreshHttpDraftNotice();
      if (!replacingDraft) validateGraph();
      invalidateForNodeChange();
    };
    graph.onNodeRemoved = function (node) {
      pendingInspectorEdits.delete(node);
      if (node === selectedNode) renderInspector(null);
      refreshHttpDraftNotice();
      if (!replacingDraft) validateGraph();
      invalidateForNodeChange();
    };
  }

  function drawNodeOverlay(ctx) {
    const props = this.properties || {};
    const status = props.run_status || "not_started";
    const nodeType = props.node_type || "step";
    const statusColor = STATUS_THEME[status] || "#637083";
    const typeTheme = TYPE_THEME[nodeType] || TYPE_THEME.step;
    const width = this.size ? this.size[0] : 260;
    const height = this.size ? this.size[1] : 110;

    ctx.save();
    ctx.fillStyle = statusColor;
    ctx.beginPath();
    roundedRect(ctx, width - 82, 8, 72, 20, 4);
    ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.font = "10px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(status.replace("_", " "), width - 46, 22);

    ctx.fillStyle = typeTheme.color;
    ctx.font = "11px sans-serif";
    ctx.textAlign = "left";
    ctx.fillText(props.workflow_node_id || nodeType, 12, height - 14);
    ctx.restore();
  }

  function roundedRect(ctx, x, y, width, height, radius) {
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + width - radius, y);
    ctx.quadraticCurveTo(x + width, y, x + width, y + radius);
    ctx.lineTo(x + width, y + height - radius);
    ctx.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
    ctx.lineTo(x + radius, y + height);
    ctx.quadraticCurveTo(x, y + height, x, y + height - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
  }

  function invalidateDraftLoads(clearSkill) {
    invalidateWorkflowValidation();
    draftLoadRevision++;
    pendingDraftLoad = null;
    skillReadPending = false;
    if (exampleLoadController) exampleLoadController.abort();
    exampleLoadController = null;
    if (fileLoadController) fileLoadController.abort();
    fileLoadController = null;
    skillSelectionRevision++;
    cancelSkillCompile();
    if (clearSkill) {
      stagedSkillMarkdown = null;
      if (els.skillInput) els.skillInput.value = "";
      updateSkillCompileControls();
    }
  }

  function invalidateDraftLoadsForEdit() {
    const wasReadingSkill = skillReadPending;
    const wasPending = pendingDraftLoad !== null || skillCompileLoading || wasReadingSkill || pendingCompileFallback !== null;
    if (!wasPending) return false;
    invalidateDraftLoads(false);
    if (wasReadingSkill) {
      setSkillCompileFeedback("Reading SKILL.md was cancelled because the draft changed. Choose the Skill again."
        + (stagedSkillMarkdown ? " The previous Skill is still staged; Compile SKILL will use it." : ""));
    }
    return true;
  }

  function beginDraftLoad(clearSkill) {
    invalidateDraftLoads(clearSkill === true);
    const operation = { revision: draftLoadRevision, snapshot: compileDraftSnapshot() };
    pendingDraftLoad = operation;
    return operation;
  }

  function ownsDraftLoad(operation) {
    if (pendingDraftLoad !== operation || operation.revision !== draftLoadRevision) return false;
    if (captureLateInspectorEdit()) return false;
    if (compileDraftSnapshot() !== operation.snapshot) {
      invalidateDraftLoadsForEdit();
      setStatus("Draft changed", "idle");
      return false;
    }
    return true;
  }

  function confirmDiscardPendingInspectorEdits() {
    captureLateInspectorEdit();
    if (!pendingInspectorEdits.size && !hasUnsavedGraphDraft()) return true;
    const message = pendingInspectorEdits.size
      ? "Replacing the draft will discard unfinished invalid node edits and may discard other graph changes. Correct them and use Save Graph to keep the draft. Continue?"
      : "The graph draft has changed. Use Save Graph to keep the draft and its layout before replacing it. Continue?";
    try {
      if (typeof window.confirm !== "function") throw new Error("confirmation unavailable");
      return window.confirm(message) === true;
    } catch (_error) {
      setStatus("Confirmation unavailable; draft kept", "invalid");
      setSkillCompileFeedback("Confirmation unavailable. Your current draft was kept; correct any invalid fields and save the graph before trying to replace it.");
      return false;
    }
  }

  function markGraphDraftReference(needsDownload) {
    draftNeedsGraphDownload = Boolean(needsDownload);
    try {
      savedGraphDraftSnapshot = compileDraftSnapshot();
    } catch (_error) {
      savedGraphDraftSnapshot = null;
      draftNeedsGraphDownload = true;
    }
  }

  function hasUnsavedGraphDraft() {
    if (!graph) return false;
    if (draftNeedsGraphDownload) return true;
    if (savedGraphDraftSnapshot === null) return false;
    try {
      return compileDraftSnapshot() !== savedGraphDraftSnapshot;
    } catch (_error) {
      return true;
    }
  }

  function localCancellationController() {
    if (typeof AbortController === "function") return new AbortController();
    const listeners = new Set();
    const signal = {
      aborted: false,
      addEventListener: function (name, listener) { if (name === "abort") listeners.add(listener); },
      removeEventListener: function (name, listener) { if (name === "abort") listeners.delete(listener); },
    };
    return { signal: signal, abort: function () {
      if (signal.aborted) return;
      signal.aborted = true;
      listeners.forEach(function (listener) { listener(); });
      listeners.clear();
    } };
  }

  async function loadSample(allowInitialFallback) {
    const exampleName = els.exampleSelect && els.exampleSelect.value ? els.exampleSelect.value : "approval-flow.workflow.json";
    if (!Object.prototype.hasOwnProperty.call(EXAMPLES, exampleName)) {
      invalidateDraftLoads(false);
      setSkillCompileFeedback("This example is unavailable in this editor version. Choose another example or load its Workflow DSL with Load JSON.");
      setStatus("Example load failed", "invalid");
      return;
    }
    if (!confirmDiscardPendingInspectorEdits()) return;
    const operation = beginDraftLoad(false);
    const nativeAbort = typeof AbortController === "function";
    const controller = localCancellationController();
    exampleLoadController = controller;
    setStatus("Loading", "idle");
    const exampleUrl = EXAMPLES[exampleName];
    let deadline;
    try {
      deadline = localRequestDeadline(controller);
      const response = await deadline.wait(fetch(exampleUrl, { cache: "no-store", credentials: "omit", signal: nativeAbort ? controller.signal : undefined }));
      if (!ownsDraftLoad(operation)) return;
      if (!response.ok) {
        throw new Error("example workflow unavailable");
      }
      const documentJson = parseDraftJson(await deadline.wait(readBoundedUtf8Response(response, MAX_EXAMPLE_RESPONSE_BYTES, controller.signal)));
      if (!ownsDraftLoad(operation)) return;
      setSkillCompileFeedback("");
      loadDocument(documentJson, exampleName);
    } catch (error) {
      if (ownsDraftLoad(operation)) {
        if (error instanceof DraftPrecisionError) {
          setSkillCompileFeedback(PRECISION_WARNING);
          setStatus("Example load failed", "invalid");
        } else if (error instanceof DraftDuplicateKeyError) {
          setSkillCompileFeedback(DUPLICATE_JSON_WARNING + " Your current draft was kept; load a corrected JSON file.");
          setStatus("Example load failed", "invalid");
        } else if (allowInitialFallback === true) {
          loadDocument(defaultWorkflow(), "embedded-example");
          setSkillCompileFeedback((deadline && deadline.timedOut ? "The example loading timed out. " : "The example could not be loaded. ")
            + "An embedded example is open; try loading the example again.");
        } else {
          setSkillCompileFeedback((deadline && deadline.timedOut ? "The example loading timed out. " : "The example could not be loaded. ")
            + "Your current draft was kept; try again.");
          setStatus("Example load failed", "invalid");
        }
      }
    } finally {
      if (deadline) deadline.close();
      if (pendingDraftLoad === operation) pendingDraftLoad = null;
      if (exampleLoadController === controller) exampleLoadController = null;
    }
  }

  async function loadSelectedFile(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) {
      return;
    }
    event.target.value = "";
    if (!confirmDiscardPendingInspectorEdits()) return;
    const operation = beginDraftLoad();
    const controller = localCancellationController();
    fileLoadController = controller;
    let deadline;
    setStatus("Loading JSON", "idle");
    try {
      deadline = localRequestDeadline(controller);
      const text = await deadline.wait(readDraftFileUtf8(file, controller.signal));
      if (!ownsDraftLoad(operation)) return;
      loadDocument(parseDraftJson(text), file.name);
    } catch (error) {
      if (!ownsDraftLoad(operation)) return;
      setSkillCompileFeedback(error instanceof DraftPrecisionError ? PRECISION_WARNING
        : error instanceof InvalidUtf8Error ? "The JSON file is not valid UTF-8. Your current draft was kept; save the file as UTF-8 and choose it again."
        : error instanceof FileBytesUnavailableError ? "This browser cannot verify UTF-8 JSON files. Your current draft was kept; use a browser with UTF-8 file support."
        : error instanceof DraftDuplicateKeyError ? DUPLICATE_JSON_WARNING + " Your current draft was kept; choose the corrected JSON file and try again."
        : deadline && deadline.timedOut ? "JSON file reading timed out. Your current draft was kept; choose the file again."
          + (stagedSkillMarkdown ? " The previous Skill is still staged; Compile SKILL will use it." : "")
        : "Could not load JSON. Choose a valid Workflow DSL or LiteGraph JSON file and try again.");
      setStatus("JSON load failed", "invalid");
    } finally {
      if (deadline) deadline.close();
      if (fileLoadController === controller) fileLoadController = null;
      if (pendingDraftLoad === operation) pendingDraftLoad = null;
    }
  }

  async function stageSelectedSkill(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    // Staging doesn't replace the graph. Capture edits that predate this read
    // without asking for discard permission or cancelling the new selection.
    captureLateInspectorEdit();
    const operation = beginDraftLoad(false);
    const controller = localCancellationController();
    fileLoadController = controller;
    let deadline;
    skillReadPending = true;
    updateSkillCompileControls();
    setStatus("Reading SKILL", "idle");
    event.target.value = "";
    try {
      if (typeof file.size !== "number" || file.size < 1 || file.size > MAX_SKILL_INPUT_BYTES) {
        throw new Error("SKILL.md is outside the 2 MiB limit");
      }
      if (typeof TextDecoder !== "function") {
        throw new Error("this browser cannot verify UTF-8 SKILL.md input");
      }
      deadline = localRequestDeadline(controller);
      const bytes = await deadline.wait(file.arrayBuffer());
      if (!ownsDraftLoad(operation)) return;
      if (bytes.byteLength > MAX_SKILL_INPUT_BYTES) throw new Error("SKILL.md is outside the 2 MiB limit");
      const markdown = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      // TextDecoder already consumed one optional signature. Never send a second
      // to the parser as if it were the first, or hide the frontmatter delimiter.
      if (markdown.startsWith("\uFEFF")) throw new MultipleSkillSignaturesError();
      if (!markdown) throw new Error("SKILL.md is empty");
      stagedSkillMarkdown = markdown;
      validateGraph();
      setStatus("SKILL staged", "idle");
    } catch (error) {
      if (!ownsDraftLoad(operation)) return;
      setSkillCompileFeedback((deadline && deadline.timedOut ? "Reading SKILL.md timed out. Choose the file again."
        : error instanceof MultipleSkillSignaturesError ? "SKILL.md has multiple leading UTF-8 byte order marks. Save with at most one and choose the file again."
        : "Could not read SKILL.md. Choose a UTF-8 file between 1 byte and 2 MiB.")
        + (stagedSkillMarkdown ? " The previous Skill is still staged; Compile SKILL will use it." : ""));
      setStatus("SKILL rejected", "invalid");
    } finally {
      if (deadline) deadline.close();
      if (fileLoadController === controller) fileLoadController = null;
      if (pendingDraftLoad === operation) {
        pendingDraftLoad = null;
        skillReadPending = false;
        updateSkillCompileControls();
      }
    }
  }

  function cancelSkillCompile() {
    skillCompileRevision++;
    if (skillCompileController) skillCompileController.abort();
    skillCompileController = null;
    skillCompileLoading = false;
    clearCompileFallback();
    setSkillCompileFeedback("");
    updateSkillCompileControls();
  }

  function setSkillCompileFeedback(message) {
    if (!els.skillCompileFeedback) return;
    els.skillCompileFeedback.textContent = message;
    els.skillCompileFeedback.hidden = !message;
    resizeCanvas();
  }

  function cancelResponseStream(stream) {
    try { Promise.resolve(stream.cancel()).catch(function () {}); }
    catch (_error) { /* Cancellation is best-effort; keep the original failure. */ }
  }

  function localRequestDeadline(controller) {
    let timedOut = false;
    let abortListener;
    const aborted = new Promise(function (_resolve, reject) {
      abortListener = function () { reject(new Error("request aborted")); };
      controller.signal.addEventListener("abort", abortListener, { once: true });
    });
    const timer = setTimeout(function () { timedOut = true; controller.abort(); }, LOCAL_REQUEST_DEADLINE_MS);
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
      close: function () {
        clearTimeout(timer);
        controller.signal.removeEventListener("abort", abortListener);
      },
    };
  }

  async function readBoundedUtf8Response(response, maxBytes, signal) {
    const body = response.body;
    if (!body || typeof body.getReader !== "function") throw new Error("response stream unavailable");
    const length = response.headers && response.headers.get("Content-Length");
    if (length !== null && length !== undefined && /^\d+$/.test(length)
        && Number(length) > maxBytes) {
      cancelResponseStream(body);
      throw new Error("response too large");
    }
    return readUtf8Stream(body, maxBytes, signal);
  }

  function decodeUtf8(decoder, bytes, stream = false) {
    try { return decoder.decode(bytes, { stream }); }
    catch (_error) { throw new InvalidUtf8Error(); }
  }

  async function readDraftFileUtf8(file, signal) {
    if (typeof TextDecoder !== "function") throw new FileBytesUnavailableError();
    // Local operator-selected DSL and LiteGraph files have no network response cap.
    if (typeof file.stream === "function") return readUtf8Stream(file.stream(), Infinity, signal);
    if (typeof file.arrayBuffer !== "function") throw new FileBytesUnavailableError();
    const bytes = await file.arrayBuffer();
    if (signal.aborted) throw new Error("file read cancelled");
    return decodeUtf8(new TextDecoder("utf-8", { fatal: true }), bytes);
  }

  async function readUtf8Stream(body, maxBytes, signal) {
    const reader = body.getReader();
    const cancelOnAbort = function () { cancelResponseStream(reader); };
    try {
      if (signal) {
        if (signal.aborted) {
          cancelOnAbort();
          throw new Error("response aborted");
        }
        signal.addEventListener("abort", cancelOnAbort, { once: true });
      }
      const decoder = new TextDecoder("utf-8", { fatal: true });
      let total = 0, text = "";
      while (true) {
        const chunk = await reader.read();
        if (signal && signal.aborted) throw new Error("response aborted");
        if (chunk.done) break;
        total += chunk.value.byteLength;
        if (total > maxBytes) throw new Error("response too large");
        text += decodeUtf8(decoder, chunk.value, true);
      }
      return text + decodeUtf8(decoder);
    } catch (error) {
      cancelResponseStream(reader);
      throw error;
    } finally {
      if (signal) signal.removeEventListener("abort", cancelOnAbort);
      reader.releaseLock();
    }
  }

  function compileDraftSnapshot() {
    return JSON.stringify({ workflow: currentWorkflowDsl, graph: graph ? graph.serialize() : null });
  }

  function helperRouteUnsupported(status) {
    return status === 404 || status === 405 || status === 501;
  }

  async function skillCompileFailure(response, markdown, evidence, extended, signal) {
    const fallback = "SKILL.md was rejected. Review its frontmatter, process sections and step declarations; choose the corrected file and compile again.";
    if (helperRouteUnsupported(response.status)) {
      return "Use skill2workflow ui instead of a static HTTP server to compile SKILL.md.";
    }
    if (response.status === 413) return "The local compile request exceeds its size limit. Shorten the Skill or use the CLI compile command.";
    if (response.status !== 400) return "Local SKILL compilation is unavailable. Check the helper and retry.";
    try {
      const text = await readBoundedUtf8Response(response, 1024, signal);
      const payload = JSON.parse(text);
      if (plainObject(payload) && payload.error === "skill compile body is malformed" && !payload.diagnostic) {
        return "The local helper could not accept this compile request. Update skill2workflow ui or use the CLI compile command.";
      }
      if (!plainObject(payload) || payload.error !== "skill compile rejected" || Object.keys(payload).length !== 2
        || !plainObject(payload.diagnostic)) return fallback;
      const diagnostic = payload.diagnostic;
      const expectedVersion = "skill2workflow-skill-compile-diagnostic-"
        + (extended === "0.6.0" ? "0.6.0" : extended === "0.5.0" ? "0.5.0" : extended === "0.4.0" ? "0.4.0" : extended === "0.3.0" ? "0.3.0" : extended ? "0.2.0" : "0.1.0");
      if (Object.keys(diagnostic).length !== 3 || diagnostic.schema_version !== expectedVersion
        || !Object.prototype.hasOwnProperty.call(diagnostic, "line") || typeof diagnostic.code !== "string"
        || diagnostic.line !== null && (!Number.isSafeInteger(diagnostic.line) || diagnostic.line < 1
          || diagnostic.line > markdown.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/).length)) return fallback;
      const location = diagnostic.line === null ? "" : " near line " + diagnostic.line;
      const recovery = " Choose the corrected SKILL.md and compile again.";
      if (extended !== "0.6.0" && diagnostic.code === "skill_invalid" && diagnostic.line === null) evidence.generic = true;
      if ((extended === "0.3.0" || extended === "0.4.0" || extended === "0.5.0" || extended === "0.6.0") && diagnostic.code === "http_scheme_case" && diagnostic.line !== null) {
        evidence.httpScheme = true;
        return "An HTTP request URL has an uppercase or mixed-case scheme" + location
          + ". Use lowercase http:// or https://." + recovery;
      }
      if ((extended === "0.4.0" || extended === "0.5.0" || extended === "0.6.0") && diagnostic.code === "http_target_unescaped" && diagnostic.line !== null) {
        evidence.httpTarget = true;
        return "An HTTP request URL contains unescaped characters" + location
          + ". Remove tabs from the URL; percent-encode intended tabs, other controls, spaces and non-ASCII characters in its path or query." + recovery;
      }
      if ((extended === "0.5.0" || extended === "0.6.0") && diagnostic.line !== null && diagnostic.code === "unclosed_html_comment") {
        evidence.comment = true;
        return "An HTML comment is unclosed" + location + ". Close it with -->." + recovery;
      }
      if ((extended === "0.5.0" || extended === "0.6.0") && diagnostic.line !== null && diagnostic.code === "ambiguous_html_comment") {
        evidence.comment = true;
        return "An HTML comment ends with ambiguous content" + location + ". Move visible text or declarations to a separate line." + recovery;
      }
      if (extended === "0.6.0" && diagnostic.line !== null && diagnostic.code === "number_precision_loss") {
        evidence.number = true;
        return "A declared JSON number cannot be represented without changing its value" + location
          + ". Use an exact integer or a decimal the compiler can preserve unchanged; reduce precision only if intended." + recovery;
      }
      if (extended && diagnostic.code === "unclosed_fence" && diagnostic.line !== null) {
        evidence.unclosed = true;
        return "A code fence is unclosed" + location + ". Close it with a matching fence and container." + recovery;
      }
      if (diagnostic.code === "frontmatter_duplicate_key") return "A frontmatter field is repeated" + location + ". Keep one declaration per field." + recovery;
      if (diagnostic.code === "frontmatter_invalid") return "Invalid frontmatter" + location + ". Check quoting, indentation and text-block headers." + recovery;
      if (diagnostic.code === "frontmatter_unsupported") return "Unsupported frontmatter form" + location + ". Use supported strings, | or > text blocks, or a flat metadata map." + recovery;
    } catch (_error) { /* A failed diagnostic is not evidence of a specific source error. */ }
    return fallback;
  }

  async function compileStagedSkill() {
    if (!stagedSkillMarkdown || skillCompileLoading || skillReadPending || pendingCompileFallback) return;
    if (!confirmDiscardPendingInspectorEdits()) return;
    const startedAtButton = document.activeElement === els.compileSkill;
    const markdown = stagedSkillMarkdown;
    const input = els.testInput?.value, mappings = els.mappingChecks?.checked;
    invalidateDraftLoads(false);
    const selection = skillSelectionRevision;
    const revision = ++skillCompileRevision;
    const ownsCompile = () => revision === skillCompileRevision && selection === skillSelectionRevision
      && !captureLateInspectorEdit();
    let snapshot;
    let deadline, controller, knownRejected = false;
    let failure = "Could not compile SKILL.md. Check the local helper and retry, or use the CLI compile command.";
    setSkillCompileFeedback("");
    skillCompileLoading = true;
    updateSkillCompileControls();
    setStatus("Compiling SKILL", "idle");
    try {
      snapshot = compileDraftSnapshot();
      skillCompileController = new AbortController();
      controller = skillCompileController;
      deadline = localRequestDeadline(controller);
      const waitForCompile = deadline.wait;
      const postCompile = (options) => window.skill2workflowEditorHelper.post(SKILL_COMPILE_URL, options);
      const response = await waitForCompile(postCompile({
        signal: skillCompileController.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ skill_markdown: markdown, diagnostics: true }),
      }));
      if (!ownsCompile()) return;
      if (!response) {
        setSkillCompileFeedback("Use skill2workflow ui to compile SKILL.md. Static preview kept the file in your browser.");
        setStatus("Local compiler unavailable", "idle");
        return;
      }
      if (!response.ok) {
        const evidence = {};
        failure = await waitForCompile(skillCompileFailure(response, markdown, evidence, false, controller.signal));
        if (!ownsCompile()) return;
        if (evidence.generic) {
          knownRejected = true;
          try {
            const extended = await waitForCompile(postCompile({
              signal: skillCompileController.signal,
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ skill_markdown: markdown, diagnostics: true, diagnostic_version: "0.2.0" }),
            }));
            if (!ownsCompile()) return;
            if (extended && !extended.ok) {
              const extra = {};
              const message = await waitForCompile(skillCompileFailure(extended, markdown, extra, true, controller.signal));
              if (!ownsCompile()) return;
              if (extra.unclosed) failure = message;
              if (extra.generic) {
                const httpDiagnostic = await waitForCompile(postCompile({
                  signal: skillCompileController.signal,
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ skill_markdown: markdown, diagnostics: true, diagnostic_version: "0.3.0" }),
                }));
                if (!ownsCompile()) return;
                if (httpDiagnostic && !httpDiagnostic.ok) {
                  const httpEvidence = {};
                  const httpMessage = await waitForCompile(skillCompileFailure(httpDiagnostic, markdown, httpEvidence, "0.3.0", controller.signal));
                  if (!ownsCompile()) return;
                  if (httpEvidence.httpScheme) failure = httpMessage;
                  if (httpEvidence.generic) {
                    const targetDiagnostic = await waitForCompile(postCompile({
                      signal: skillCompileController.signal,
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ skill_markdown: markdown, diagnostics: true, diagnostic_version: "0.4.0" }),
                    }));
                    if (!ownsCompile()) return;
                    if (targetDiagnostic && !targetDiagnostic.ok) {
                      const targetEvidence = {};
                      const targetMessage = await waitForCompile(skillCompileFailure(targetDiagnostic, markdown, targetEvidence, "0.4.0", controller.signal));
                      if (!ownsCompile()) return;
                      if (targetEvidence.httpTarget) failure = targetMessage;
                      if (targetEvidence.generic) {
                        const commentDiagnostic = await waitForCompile(postCompile({
                          signal: skillCompileController.signal,
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({ skill_markdown: markdown, diagnostics: true, diagnostic_version: "0.5.0" }),
                        }));
                        if (!ownsCompile()) return;
                        if (commentDiagnostic && !commentDiagnostic.ok) {
                          const commentEvidence = {};
                          const commentMessage = await waitForCompile(skillCompileFailure(commentDiagnostic, markdown, commentEvidence, "0.5.0", controller.signal));
                          if (!ownsCompile()) return;
                          if (commentEvidence.comment) failure = commentMessage;
                          if (commentEvidence.generic) {
                            const numberDiagnostic = await waitForCompile(postCompile({
                              signal: skillCompileController.signal,
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ skill_markdown: markdown, diagnostics: true, diagnostic_version: "0.6.0" }),
                            }));
                            if (!ownsCompile()) return;
                            if (numberDiagnostic && !numberDiagnostic.ok) {
                              const numberEvidence = {};
                              const numberMessage = await waitForCompile(skillCompileFailure(numberDiagnostic, markdown, numberEvidence, "0.6.0", controller.signal));
                              if (!ownsCompile()) return;
                              if (numberEvidence.number) failure = numberMessage;
                            }
                          }
                        }
                      }
                    }
                  }
                }
              }
            }
          } catch (_error) { /* Older or unavailable helpers retain the generic refusal. */ }
        }
        throw new Error("compile rejected");
      }
      failure = "The helper returned an invalid compiled draft. Retry with skill2workflow ui or use the CLI compile command.";
      const compiledPayload = parseDraftJson(await waitForCompile(readBoundedUtf8Response(response, MAX_SKILL_COMPILE_RESPONSE_BYTES, controller.signal)));
      const compiled = parseSkillCompileResponse(compiledPayload);
      if (!ownsCompile()) return;
      if (compileDraftSnapshot() !== snapshot) { setStatus("Draft changed; compile again", "idle"); return; }
      if (compiled.review.ordered_step_count === 0) {
        if (els.testInput?.value !== input || els.mappingChecks?.checked !== mappings) {
          setStatus("Draft changed; compile again", "idle");
          return;
        }
        const message = "No authored steps were found. Your draft is unchanged. Add a list under ## Checklist and choose the Skill again.";
        setStatus("No authored steps", "idle");
        if (!els.fallbackChoice || !els.fallbackMessage || !els.keepCompileDraft || !els.useCompileFallback) {
          setSkillCompileFeedback(message);
          return;
        }
        pendingCompileFallback = {compiled, snapshot, input, mappings};
        els.fallbackChoice.hidden = false;
        els.fallbackMessage.textContent = message + " Replacing the draft clears its test input and loads one step that only records progress.";
        if (startedAtButton && (document.activeElement === els.compileSkill || document.activeElement === document.body)) {
          els.keepCompileDraft.focus?.();
        }
        resizeCanvas();
        return;
      }
      loadDocument(compiled.workflow, "Compiled SKILL.md", compiled.review);
    } catch (error) {
      if (!ownsCompile()) return;
      if (snapshot !== undefined && compileDraftSnapshot() !== snapshot) { setStatus("Draft changed; compile again", "idle"); return; }
      setSkillCompileFeedback(deadline && deadline.timedOut ? (knownRejected
        ? "SKILL.md was rejected, but additional diagnostics timed out. The draft and staged Skill are unchanged; check the local helper and retry."
        : "SKILL compilation timed out. The draft and staged Skill are unchanged; check the local helper and retry.")
        : error instanceof DraftPrecisionError ? PRECISION_WARNING
        : error instanceof DraftDuplicateKeyError ? "The helper returned JSON with a repeated field name. Your draft and staged Skill were kept; update skill2workflow ui or use CLI compile."
        : failure);
      setStatus("SKILL compile failed", "invalid");
    } finally {
      if (deadline) deadline.close();
      if (revision === skillCompileRevision) {
        skillCompileController = null;
        skillCompileLoading = false;
        updateSkillCompileControls();
      }
    }
  }

  function clearCompileFallback() {
    pendingCompileFallback = null;
    if (els.fallbackChoice) els.fallbackChoice.hidden = true;
    if (els.fallbackMessage) els.fallbackMessage.textContent = "";
  }

  function keepCompileDraft() {
    if (!pendingCompileFallback) return;
    clearCompileFallback();
    updateSkillCompileControls();
    setStatus("Draft kept", "idle");
    els.compileSkill.focus?.();
    resizeCanvas();
  }

  function discardChangedFallback() {
    if (!pendingCompileFallback) return;
    clearCompileFallback();
    updateSkillCompileControls();
    setStatus("Draft changed; compile again", "idle");
    resizeCanvas();
  }

  function useCompileFallback() {
    const pending = pendingCompileFallback;
    if (!pending) return;
    let unchanged = false;
    try {
      unchanged = !captureLateInspectorEdit() && pendingCompileFallback === pending &&
        compileDraftSnapshot() === pending.snapshot && els.testInput?.value === pending.input &&
        els.mappingChecks?.checked === pending.mappings;
    } catch (_error) { /* If the current draft cannot be compared, keep it. */ }
    if (!unchanged) {
      discardChangedFallback();
      els.compileSkill.focus?.();
      return;
    }
    // This is the very reply reviewed above, not a second compilation.
    loadDocument(pending.compiled.workflow, "Compiled SKILL.md", pending.compiled.review);
    els.fitView.focus?.();
  }

  function updateSkillCompileControls() {
    els.compileSkill.disabled = !stagedSkillMarkdown || skillCompileLoading || skillReadPending || Boolean(pendingCompileFallback);
    els.compileSkill.textContent = skillCompileLoading ? "Compiling SKILL…" : "Compile SKILL";
  }

  function loadDocument(documentJson, label, skillCompileReview) {
    invalidateDraftLoads(false);
    if (els.fileInput) els.fileInput.value = "";
    let replacingLiveGraph = false;
    try {
      const normalized = normalizeDocument(documentJson);
      const graphJson = normalized.graphJson;
      // Configure away from the live canvas: LiteGraph can throw after it has
      // already cleared a graph when serialized nodes or groups are malformed.
      assertGraphIdentities(graphJson);
      const nextGraph = new LGraph();
      const canvasDocument = deepClone(graphJson);
      if (graphJson === documentJson && normalized.workflowDsl) {
        reconcileGraphHeader(canvasDocument, normalized.workflowDsl);
        restoreInheritedInspectorFields(canvasDocument, normalized.workflowDsl);
      }
      nextGraph.configure(canvasDocument);
      assertGraphIdentitiesPreserved(graphJson, nextGraph);
      const nextWorkflowDsl = normalized.workflowDsl ? deepClone(normalized.workflowDsl) : null;
      invalidateDraftLoads(true);
      const oldGraph = graph;
      const wasRunning = oldGraph && oldGraph.status === LGraph.STATUS_RUNNING;
      replacingDraft = true;
      replacingLiveGraph = true;
      if (canvas) canvas.setGraph(nextGraph);
      graph = nextGraph;
      bindDraftGraphChanges();
      if (wasRunning) {
        oldGraph.stop();
        graph.start();
      }
      pendingInspectorEdits.clear();
      renderedValidationErrors = null;
      httpDraftNoticeWasShown = false;
      if (els.httpDraftNotice) {
        els.httpDraftNotice.hidden = true;
        els.httpDraftNotice.textContent = "";
      }
      renderSkillCompileReview(null);
      currentWorkflow = canvasDocument.workflow || {};
      currentWorkflowDsl = nextWorkflowDsl;
      if (inputReview) inputReview.reset(currentWorkflowDsl);
      applyNodeTheme(new Set());
      renderInspector(null);
      validateGraph();
      renderSkillCompileReview(skillCompileReview || null);
      fitGraph();
      setStatus(label || "Loaded", validationErrors.length ? "invalid" : "valid");
      markGraphDraftReference(Boolean(skillCompileReview));
    } catch (error) {
      setSkillCompileFeedback(error instanceof GraphHandoffError
        ? error.message + " Your current draft was kept."
        : error instanceof UnsafeGraphAssignmentError
        ? "This graph contains prototype or runtime override fields. Remove those structural fields before importing it. Your current draft was kept."
        : replacingLiveGraph
        ? "Could not finish loading this workflow or graph. Check the current graph before saving or retrying."
        : "Could not load this workflow or graph. Your current draft was kept; choose a valid file or try again.");
      setStatus("Load failed", "invalid");
    } finally {
      replacingDraft = false;
      refreshHttpDraftNotice();
    }
  }

  function parseSkillCompileResponse(payload) {
    if (!plainObject(payload) || !plainObject(payload.workflow) || !plainObject(payload.review)) {
      throw new Error("local SKILL compilation returned an invalid response");
    }
    const review = payload.review;
    if (review.schema_version !== SKILL_COMPILE_REVIEW_SCHEMA_VERSION) {
      throw new Error("local SKILL compilation returned an unsupported review");
    }
    const countFields = [
      "ordered_step_count",
      "executable_node_count",
      "human_gate_count",
      "verification_node_count",
      "hard_gate_count",
    ];
    countFields.forEach(function (field) {
      if (!Number.isSafeInteger(review[field]) || review[field] < 0 || review[field] > MAX_SKILL_COMPILE_REVIEW_COUNT) {
        throw new Error("local SKILL compilation returned an invalid review");
      }
    });
    if (!Array.isArray(review.notices) || review.notices.length > MAX_SKILL_COMPILE_REVIEW_COUNT + 3) {
      throw new Error("local SKILL compilation returned an invalid review");
    }
    const seenNotices = new Set();
    review.notices.forEach(function (notice) {
      const inferred = typeof notice === "string" && /^inferred_node:[1-9][0-9]*:(step|human_gate|verification):[^:\r\n]*$/.test(notice);
      if ((!Object.prototype.hasOwnProperty.call(SKILL_COMPILE_REVIEW_NOTICES, notice) && !inferred) || seenNotices.has(notice)) {
        throw new Error("local SKILL compilation returned an invalid review");
      }
      seenNotices.add(notice);
    });
    const fallback = review.ordered_step_count === 0;
    if (fallback !== seenNotices.has("checklist_not_found") || (fallback && (
        review.executable_node_count !== 1 || review.human_gate_count !== 0 || review.verification_node_count !== 0 ||
        !Array.isArray(payload.workflow.nodes) || payload.workflow.nodes.length !== 4 ||
        payload.workflow.nodes.map(node => node?.type).sort().join(",") !== "end,failure,start,step"))) {
      throw new Error("local SKILL compilation returned an inconsistent fallback review");
    }
    return { workflow: payload.workflow, review: review };
  }

  function checkCanvasCapacity(nodes) {
    const limit = typeof LiteGraph !== "undefined" && LiteGraph.MAX_NUMBER_OF_NODES;
    if (Number.isInteger(limit) && nodes.length > limit) {
      throw new GraphHandoffError("This draft has " + nodes.length + " nodes; the canvas limit is " + limit
        + ". Review the source with the CLI: skill2workflow explain workflow.json --node-page 1 --format text."
        + " For a Skill, replace workflow.json with --skill SKILL.md.");
    }
  }

  function normalizeDocument(documentJson) {
    if (documentJson.version === GRAPH_VERSION && Array.isArray(documentJson.nodes) && Array.isArray(documentJson.links)) {
      checkCanvasCapacity(documentJson.nodes);
      const sourceWorkflow = documentJson.extra && documentJson.extra.source_workflow;
      return {
        graphJson: documentJson,
        workflowDsl: sourceWorkflow && sourceWorkflow.nodes ? sourceWorkflow : null,
      };
    }
    if (Array.isArray(documentJson.nodes) && Array.isArray(documentJson.edges) && documentJson.workflow) {
      checkCanvasCapacity(documentJson.nodes);
      return {
        graphJson: workflowDslToLiteGraph(documentJson),
        workflowDsl: documentJson,
      };
    }
    if (Array.isArray(documentJson.nodes) && Array.isArray(documentJson.links)) {
      throw new GraphHandoffError("Graph format version is missing or unsupported. Open the source DSL or re-export with a compatible editor.");
    }
    throw new Error("Expected Workflow DSL JSON or skill2workflow LiteGraph JSON.");
  }

  function reconcileGraphHeader(view, source) {
    if (view.workflow != null && !plainObject(view.workflow)) {
      throw new GraphHandoffError("The graph workflow header must be an object. Check the file against the intended source.");
    }
    const header = view.workflow ?? (view.workflow = {});
    const meta = plainObject(source.workflow) ? source.workflow : {};
    for (const key of ["id", "name", "version", "status", "description", "entry"]) {
      const value = key === "entry" ? source.entry
        : key === "description" && meta.description === undefined ? "" : meta[key];
      // Invalid or absent source fields aren't evidence for a conflicting label.
      // Allow the existing DSL validator to explain malformed drafts.
      if (typeof value !== "string" || (!value && key !== "description")) continue;
      if (Object.prototype.hasOwnProperty.call(header, key) && header[key] !== value) {
        throw new GraphHandoffError("Graph header workflow." + key + " differs from the embedded Workflow DSL. Check the intended source and choose the matching file.");
      }
      header[key] = value;
    }
  }

  // Sparse legacy graph properties are patches. Make the values that write-back
  // retains visible before the first selection and in both downloads.
  function restoreInheritedInspectorFields(view, workflow) {
    const meta = workflow.workflow;
    if (!meta || !view.workflow || typeof meta.id !== "string" || !meta.id
        || typeof meta.version !== "string" || !meta.version
        || meta.id !== view.workflow.id || meta.version !== view.workflow.version
        || !Array.isArray(workflow.nodes) || workflow.nodes.length !== view.nodes.length) return;
    const sources = new Map(), matched = new Set();
    for (const node of workflow.nodes) {
      if (!node || typeof node.id !== "string" || !node.id || sources.has(node.id)) return;
      sources.set(node.id, node);
    }
    for (const visual of view.nodes) {
      const id = visual.properties && visual.properties.workflow_node_id;
      if (!sources.has(id) || matched.has(id) || !graphNodeTypeMatches(sources.get(id), visual)) return;
      matched.add(id);
    }
    const owns = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
    for (const visual of view.nodes) {
      const props = visual.properties, source = sources.get(props.workflow_node_id);
      if (!owns(props, "timeout_ms") && Number.isInteger(source.timeout_ms)
          && source.timeout_ms >= 0 && source.timeout_ms <= 86400000) props.timeout_ms = source.timeout_ms;
      if (!plainObject(source.action)) continue;
      if (props.action == null) {
        props.action = deepClone(source.action);
      } else if (plainObject(props.action) && (!owns(props.action, "kind") || props.action.kind === source.action.kind)) {
        for (const key of ["kind", "prompt", "instruction"]) {
          if (!owns(props.action, key) && owns(source.action, key)) props.action[key] = deepClone(source.action[key]);
        }
      }
    }
  }

  function graphIdentityKey(value) {
    if ((typeof value !== "string" && typeof value !== "number") || value === "") throw new Error("Invalid graph identity");
    const key = String(value);
    if (key === "__proto__" || key === "prototype" || key === "constructor") throw new Error("Invalid graph identity");
    return key;
  }

  function graphLinkIdentity(link) {
    if (Array.isArray(link) && link.length >= 5) return link.slice(0, 5);
    if (plainObject(link)) return [link.id, link.origin_id, link.origin_slot, link.target_id, link.target_slot];
    throw new Error("Invalid graph link");
  }

  function assertGraphIdentities(graphJson) {
    assertSafeGraphAssignments(graphJson);
    const nodes = new Set();
    graphJson.nodes.forEach(function (node) {
      if (!plainObject(node)) throw new Error("Invalid graph node");
      const key = graphIdentityKey(node.id);
      if (nodes.has(key)) throw new Error("Duplicate graph node");
      nodes.add(key);
    });
    const links = new Set();
    graphJson.links.forEach(function (link) {
      const identity = graphLinkIdentity(link);
      if (identity.some(function (value) { return value === undefined; })) throw new Error("Incomplete graph link");
      const key = graphIdentityKey(identity[0]);
      if (links.has(key)) throw new Error("Duplicate graph link");
      links.add(key);
    });
  }

  function assertSafeGraphAssignments(graphJson) {
    function checkFields(value, prototype) {
      if (!plainObject(value)) return;
      Object.keys(value).forEach(function (key) {
        if (key === "__proto__" || key === "constructor" || key === "prototype"
            || prototype && typeof prototype[key] === "function") {
          throw new UnsafeGraphAssignmentError("Unsafe graph assignment");
        }
      });
    }
    checkFields(graphJson, LGraph.prototype);
    graphJson.nodes.forEach(function (node) {
      if (!plainObject(node)) return;
      const registered = Object.prototype.hasOwnProperty.call(LiteGraph.registered_node_types, node.type)
        ? LiteGraph.registered_node_types[node.type] : LiteGraph.LGraphNode;
      checkFields(node, registered.prototype);
      if (Object.prototype.hasOwnProperty.call(node, "graph")) throw new UnsafeGraphAssignmentError("Unsafe graph assignment");
      // LiteGraph merges direct node object fields into existing runtime
      // objects. Nested connector payloads and source metadata are data, not
      // assignment targets, and deliberately retain their literal JSON keys.
      Object.keys(node).forEach(function (key) { checkFields(node[key], null); });
    });
  }

  function assertGraphIdentitiesPreserved(graphJson, configuredGraph) {
    const result = configuredGraph.serialize();
    if (result.nodes.length !== graphJson.nodes.length || result.links.length !== graphJson.links.length) throw new Error("Graph identity changed");
    result.nodes.forEach(function (node, index) {
      if (node.id !== graphJson.nodes[index].id) throw new Error("Graph node identity changed");
    });
    const links = new Map(result.links.map(function (link) { return [graphIdentityKey(link[0]), link.slice(0, 5)]; }));
    graphJson.links.forEach(function (link) {
      const original = graphLinkIdentity(link);
      const saved = links.get(graphIdentityKey(original[0]));
      if (!saved || original.some(function (value, index) { return value !== saved[index]; })) throw new Error("Graph link identity changed");
    });
  }

  function workflowDslToLiteGraph(workflow) {
    const nodes = workflow.nodes || [];
    const nodesById = new Map();
    nodes.forEach(function (node, index) {
      // Keep the first source definition and last graph index, as before,
      // while projecting an invalid draft with duplicate IDs for review.
      const existing = nodesById.get(node.id);
      if (existing) existing.graphId = index + 1;
      else nodesById.set(node.id, {node: node, graphId: index + 1});
    });

    const graphNodes = nodes.map(function (node, index) {
      const nodeType = node.type || "step";
      const source = node.metadata && node.metadata.source ? node.metadata.source : {};
      return {
        id: index + 1,
        type: "skill2workflow/" + nodeType,
        pos: nodePosition(index + 1, nodeType),
        size: [260, 110],
        flags: {},
        order: index + 1,
        mode: 0,
        title: node.title || node.id,
        inputs: nodeType === "start" ? [] : [{ name: "in", type: "flow", link: null }],
        outputs: node.type === "decision" ? decisionOutputs(node) : nodeOutputs(Boolean(node.on_success), Boolean(node.on_failure), Boolean(node.on_fallback)),
        properties: {
          workflow_node_id: node.id,
          node_type: nodeType,
          description: node.description || "",
          ...(Object.prototype.hasOwnProperty.call(node, "timeout_ms") ? { timeout_ms: node.timeout_ms } : {}),
          run_status: "not_started",
          source: source,
          requires: cloneOrDefault(node.requires, []),
          produces: cloneOrDefault(node.produces, []),
          guard: cloneOrDefault(node.guard, null),
          action: cloneOrDefault(node.action, null),
          retry: cloneOrDefault(node.retry, null),
          connector: cloneOrDefault(node.connector, null),
          ...(node.type === "decision" ? { branches: deepClone(node.branches), default: node.default } : {}),
          ...(Object.prototype.hasOwnProperty.call(node, "output_schema") ? { output_schema: deepClone(node.output_schema) } : {}),
        },
      };
    });

    const graphLinks = [];
    const incomingCounts = new Array(nodes.length).fill(0);
    const edges = workflow.edges && workflow.edges.length ? workflow.edges : derivedEdges(nodes);
    edges.forEach(function (edge) {
      const source = nodesById.get(edge.from), target = nodesById.get(edge.to);
      if (!source || !target) return;
      const linkId = graphLinks.length + 1;
      const sourceGraphId = source.graphId, targetGraphId = target.graphId;
      const sourceSlot = sourceSlotFor(edge, source.node);
      const targetSlot = incomingCounts[targetGraphId - 1]++;
      graphLinks.push([linkId, sourceGraphId, sourceSlot, targetGraphId, targetSlot, "flow"]);
      attachOutputLink(graphNodes[sourceGraphId - 1], sourceSlot, linkId);
      attachInputLink(graphNodes[targetGraphId - 1], targetSlot, linkId);
    });

    const workflowMeta = workflow.workflow || {};
    return {
      version: GRAPH_VERSION,
      workflow: {
        id: workflowMeta.id || "workflow",
        name: workflowMeta.name || "workflow",
        version: workflowMeta.version || "0.1.0",
        status: workflowMeta.status || "draft",
        description: workflowMeta.description || "",
        entry: workflow.entry || "start",
      },
      last_node_id: graphNodes.length,
      last_link_id: graphLinks.length,
      nodes: graphNodes,
      links: graphLinks,
      groups: [],
      config: {},
      extra: {
        source_schema_version: workflow.schema_version,
        truth_source: "workflow_dsl",
        source_workflow: deepClone(workflow),
      },
    };
  }

  function nodeOutputs(hasSuccess, hasFailure, hasFallback) {
    const outputs = [];
    if (hasSuccess) {
      outputs.push({ name: "success", type: "flow", links: [] });
    }
    if (hasFailure) {
      outputs.push({ name: "failure", type: "flow", links: [] });
    }
    if (hasFallback) {
      outputs.push({ name: "fallback", type: "flow", links: [] });
    }
    return outputs;
  }

  function decisionOutputs(node) {
    return (node.branches || []).map(function (_, index) {
      return { name: "branch_" + index, type: "flow", links: [] };
    }).concat([{ name: "default", type: "flow", links: [] }]);
  }

  function nodePosition(index, nodeType) {
    if (nodeType === "failure") {
      return [260 * Math.max(index - 2, 0) + 80, 260];
    }
    if (nodeType === "end") {
      return [260 * Math.max(index - 1, 0) + 80, 80];
    }
    return [260 * (index - 1) + 80, 80];
  }

  function derivedEdges(nodes) {
    const edges = [];
    nodes.forEach(function (node) {
      if (node.type === "decision") {
        (node.branches || []).forEach(function (branch, index) {
          edges.push({ from: node.id, to: branch.to, label: "branch_" + index });
        });
        edges.push({ from: node.id, to: node.default, label: "default" });
        return;
      }
      if (node.on_success) {
        edges.push({ from: node.id, to: node.on_success, label: "success" });
      }
      if (node.on_failure) {
        edges.push({ from: node.id, to: node.on_failure, label: "failure" });
      }
      if (node.on_fallback) {
        edges.push({ from: node.id, to: node.on_fallback, label: "fallback" });
      }
    });
    return edges;
  }

  function sourceSlotFor(edge, sourceNode) {
    if (sourceNode.type === "decision") {
      return decisionOutputs(sourceNode).findIndex(function (output) { return output.name === edge.label; });
    }
    let label = String(edge.label || "").toLowerCase();
    if (!["success", "failure", "fallback"].includes(label)) {
      label = edge.to === sourceNode.on_fallback ? "fallback"
        : edge.to === sourceNode.on_failure ? "failure" : "success";
    }
    const outputs = nodeOutputs(Boolean(sourceNode.on_success), Boolean(sourceNode.on_failure), Boolean(sourceNode.on_fallback));
    const slot = outputs.findIndex(function (output) { return output.name === label; });
    return slot < 0 ? 0 : slot;
  }

  function attachOutputLink(node, slot, linkId) {
    if (!node || !node.outputs || !node.outputs[slot]) {
      return;
    }
    node.outputs[slot].links = node.outputs[slot].links || [];
    node.outputs[slot].links.push(linkId);
  }

  function attachInputLink(node, slot, linkId) {
    if (!node || !node.inputs) {
      return;
    }
    while (slot >= node.inputs.length) {
      node.inputs.push({ name: "in_" + (slot + 1), type: "flow", link: null });
    }
    node.inputs[slot].link = linkId;
  }

  function validateGraph(options) {
    if (!graph) {
      return [];
    }
    const errors = [];
    const invalidNodeIds = new Set();
    const workflowIds = new Set();

    if (pendingInspectorEdits.size) {
      errors.push(PENDING_EDIT_MESSAGE);
      const selectedPending = pendingInspectorEdits.get(selectedNode);
      if (selectedPending) errors.push(selectedPending.error);
      pendingInspectorEdits.forEach(function (_values, node) { invalidNodeIds.add(node.id); });
    }

    graph._nodes.forEach(function (node) {
      const workflowId = node.properties && node.properties.workflow_node_id;
      if (!workflowId) {
        errors.push("Node " + node.id + " is missing workflow_node_id.");
        invalidNodeIds.add(node.id);
        return;
      }
      if (workflowIds.has(workflowId)) {
        errors.push("Duplicate workflow node id: " + workflowId + ".");
        invalidNodeIds.add(node.id);
      }
      workflowIds.add(workflowId);
    });

    if (currentWorkflowDsl && !(options && options.allowSourceIdentityMismatch)) {
      const mismatches = graphNodeTypeMismatches(currentWorkflowDsl);
      if (mismatches.length) {
        errors.push("Graph node type does not match Workflow DSL. Restore the original type before checking or saving DSL; Save Graph retains the visual draft.");
        mismatches.forEach(function (node) { invalidNodeIds.add(node.id); });
      }
      const connectorMismatches = graphConnectorMismatches(currentWorkflowDsl);
      if (connectorMismatches.length) {
        errors.push("Graph connector identity does not match Workflow DSL. Restore the source connector before checking or saving DSL; Save Graph retains the visual draft.");
        connectorMismatches.forEach(function (node) { invalidNodeIds.add(node.id); });
      }
      const requestMismatches = graphHttpRequestMismatches(currentWorkflowDsl);
      if (requestMismatches.length) {
        errors.push("Graph HTTP request omits fields from the source DSL. Restore the request before checking or saving DSL; Save Graph retains the visual draft.");
        requestMismatches.forEach(function (node) { invalidNodeIds.add(node.id); });
      }
      const metadataIssues = graphHttpMetadataIssues(currentWorkflowDsl);
      if (metadataIssues.length) {
        errors.push(metadataIssues[0].message);
        metadataIssues.forEach(item => invalidNodeIds.add(item.node.id));
      }
      const policyMismatches = graphHttpPolicyMismatches(currentWorkflowDsl);
      if (policyMismatches.length) {
        errors.push("Graph HTTP policy has invalid response_mode or allowed_origins. Save Graph, correct the graph JSON, and reload before saving DSL.");
        policyMismatches.forEach(function (node) { invalidNodeIds.add(node.id); });
      }
    }

    const links = currentLinks();
    links.forEach(function (link) {
      const source = getNodeByGraphId(link.origin_id);
      const target = getNodeByGraphId(link.target_id);
      if (!source || !target) {
        errors.push("Link " + link.id + " references a missing node.");
        if (source) invalidNodeIds.add(source.id);
        if (target) invalidNodeIds.add(target.id);
        return;
      }

      const sourceType = source.properties && source.properties.node_type;
      if (TERMINAL_TYPES.has(sourceType)) {
        errors.push(source.title + " is terminal and cannot have outgoing links.");
        invalidNodeIds.add(source.id);
      }
    });
    const portEdits = missingPortEdits(links);
    const repairable = canReconnectPorts(currentWorkflowDsl, links, portEdits);
    if (els.reconnectPorts) els.reconnectPorts.hidden = !repairable;
    if (!(options && options.allowSourceIdentityMismatch)) {
      const issue = graphWiringIssue(currentWorkflowDsl, links, portEdits);
      if (issue) errors.push(repairable ? "A graph link does not match its ports. Reconnect the missing ports to keep your draft edits." : issue);
    }

    validationErrors = errors;
    applyNodeTheme(invalidNodeIds);
    renderValidation(errors, invalidNodeIds);
    setStatus(errors.length ? "Invalid" : "Valid", errors.length ? "invalid" : "valid");
    if (canvas) {
      canvas.setDirty(true, true);
    }
    renderNodeExecutionNote(selectedNode);
    return errors;
  }

  function currentLinks() {
    if (!graph || !graph.links) {
      return [];
    }
    if (Array.isArray(graph.links)) {
      return graph.links.map(normalizeLink).filter(Boolean);
    }
    return Object.keys(graph.links)
      .map(function (key) {
        return normalizeLink(graph.links[key]);
      })
      .filter(Boolean);
  }

  function normalizeLink(link) {
    if (Array.isArray(link)) {
      return linkFromArray(link);
    }
    if (link && typeof link === "object") {
      return link;
    }
    return null;
  }

  function linkFromArray(link) {
    if (!Array.isArray(link) || link.length < 5) {
      return null;
    }
    return {
      id: link[0],
      origin_id: link[1],
      origin_slot: link[2],
      target_id: link[3],
      target_slot: link[4],
      type: link[5],
    };
  }

  function getNodeByGraphId(id) {
    if (graph.getNodeById) {
      return graph.getNodeById(id);
    }
    return graph._nodes.find(function (node) {
      return node.id === id;
    });
  }

  function connectionAllowed(sourceNode, sourceSlot, targetNode) {
    if (!sourceNode || !targetNode) {
      return true;
    }
    const sourceType = sourceNode.properties && sourceNode.properties.node_type;
    if (TERMINAL_TYPES.has(sourceType)) {
      return false;
    }
    return targetNode.properties?.node_type !== "start";
  }

  function applyNodeTheme(invalidNodeIds) {
    if (!graph) {
      return;
    }
    graph._nodes.forEach(function (node) {
      const nodeType = node.properties && node.properties.node_type ? node.properties.node_type : "step";
      const theme = TYPE_THEME[nodeType] || TYPE_THEME.step;
      if (invalidNodeIds.has(node.id)) {
        node.color = "#b42318";
        node.bgcolor = "#fdeceb";
        node.boxcolor = "#b42318";
      } else {
        node.color = theme.color;
        node.bgcolor = theme.background;
        node.boxcolor = theme.color;
      }
    });
  }

  function renderValidation(errors) {
    setInspectorNote(els.httpValidationHandoff, "");
    if (els.openHttpChecks) els.openHttpChecks.hidden = true;
    retryReviewCopy = null;
    if (els.downloadRetryCopy) els.downloadRetryCopy.hidden = true;
    if (els.reviewPendingEdit) els.reviewPendingEdit.hidden = !pendingInspectorEdits.size;
    if (els.discardPendingEdit) els.discardPendingEdit.hidden = !pendingInspectorEdits.has(selectedNode);
    renderPendingFieldError();
    // This list is a live region: unchanged messages need no DOM mutation
    // or repeat announcement while someone is typing.
    if (renderedValidationErrors && errors.length === renderedValidationErrors.length
        && errors.every((message, i) => message === renderedValidationErrors[i])) return;
    renderedValidationErrors = errors.slice();
    els.validationList.innerHTML = "";
    if (!errors.length) {
      const item = document.createElement("li");
      item.className = "ok";
      item.textContent = "Graph structure is valid.";
      els.validationList.appendChild(item);
      return;
    }
    errors.forEach(function (error) {
      const item = document.createElement("li");
      item.className = "error";
      item.textContent = error;
      els.validationList.appendChild(item);
    });
  }

  function renderSkillCompileReview(review) {
    els.skillReviewList.innerHTML = "";
    els.skillReviewPanel.hidden = !review;
    if (!review) return;

    const summary = document.createElement("li");
    summary.className = "ok";
    summary.textContent = "Compiler inferred " + review.executable_node_count + " process node(s), "
      + review.human_gate_count + " human gate(s), "
      + review.verification_node_count + " verification node(s), and "
      + review.hard_gate_count + " hard-gate declaration(s). Counts and inferred notices reflect compilation, not later edits.";
    els.skillReviewList.appendChild(summary);
    const executionBoundary = document.createElement("li");
    executionBoundary.textContent = "Ordinary steps and text-only verification nodes record progress; they do not perform the described work or check results. Use an explicit connector for executable checks.";
    els.skillReviewList.appendChild(executionBoundary);
    if (review.hard_gate_count > 0) {
      const gateBoundary = document.createElement("li");
      gateBoundary.textContent = "A hard-gate declaration does not pause the run. Add a human gate where approval is needed.";
      els.skillReviewList.appendChild(gateBoundary);
    }
    review.notices.forEach(function (notice) {
      const item = document.createElement("li");
      const inferred = notice.split(":");
      item.textContent = SKILL_COMPILE_REVIEW_NOTICES[notice] || ("Step " + inferred[1] + ": inferred " + inferred[2] + (inferred[3] ? " from “" + inferred[3] + "”" : " (no control term matched)") + ". Review this classification.");
      els.skillReviewList.appendChild(item);
    });
  }

  function refreshHttpDraftNotice(formEdit = false) {
    const notice = els.httpDraftNotice;
    if (replacingDraft || !graph || !Array.isArray(graph._nodes)) return;
    const sources = httpSourceNodes();
    refreshRequestRepairs(requestRepairs(sources, formEdit === true));
    if (els.httpUrlFeedback && els.nodeHttpUrl) {
      const props = selectedNode && selectedNode.properties;
      const connector = props && props.connector;
      const selectedHttp = props && props.node_type === "tool_call"
        && plainObject(connector) && connector.id === "http";
      const value = els.nodeHttpUrl.value;
      const unchanged = httpInspectorSnapshot && httpInspectorSnapshot.node === selectedNode
        && value === httpInspectorSnapshot.values.url;
      const issue = selectedHttp && httpUrlIssue(httpUrlFromField(value, connector.request?.url, unchanged),
        retainedHttpRequest(sources.get(props.workflow_node_id), connector));
      const placeholder = issue === "non_text" ? "Non-text value; enter a URL" : "";
      if (els.nodeHttpUrl.placeholder !== placeholder) els.nodeHttpUrl.placeholder = placeholder;
      if (issue && els.httpUrlFeedback.textContent !== HTTP_URL_HINTS[issue]) els.httpUrlFeedback.textContent = HTTP_URL_HINTS[issue];
      els.httpUrlFeedback.hidden = !issue;
      if (typeof els.nodeHttpUrl.setAttribute === "function") {
        els.nodeHttpUrl.setAttribute("aria-invalid", issue ? "true" : "false");
        if (issue) {
          els.nodeHttpUrl.setAttribute("aria-describedby", "http-url-feedback");
        } else if (typeof els.nodeHttpUrl.removeAttribute === "function") {
          els.nodeHttpUrl.removeAttribute("aria-describedby");
        }
      }
    }
    const missing = missingHttpDraftRequests(sources);
    const inspected = selectedNode && !els.assertionSection.hidden
      && missing.find(item => item.node === selectedNode && item.kind === "http_assert");
    const inspectedLocation = inspected ? httpSourceCorrection(inspected.node) : "";
    renderAssertionUrlFeedback(inspected, inspectedLocation);
    if (!notice) return;
    updateHttpRequestChoices(missing);
    const chosen = chosenHttpNode();
    const next = httpReviewTarget(missing, chosen);
    const pendingUrlReady = missing.some(function ({node, kind}) {
      if (kind !== "http") return false;
      const props = node && node.properties;
      const connector = props && props.connector;
      const pending = pendingInspectorEdits.get(node);
      if (!pending || !pending.httpUrlChanged || !props || props.node_type !== "tool_call"
          || !plainObject(connector) || connector.id !== "http") return false;
      const retained = retainedHttpRequest(sources.get(props.workflow_node_id), connector);
      return (!plainObject(connector.request) || httpUrlIssue(connector.request.url, retained))
        && !httpUrlIssue(editedHttpUrl(pending.nodeHttpUrl), retained);
    });
    if (els.findHttpRequest) {
      els.findHttpRequest.hidden = !missing.length;
      const label = next?.kind === "http_assert" ? "Inspect HTTP assertion" : next && next.issue !== "incomplete"
        ? "Find HTTP request to correct" : "Find missing HTTP request";
      if (els.findHttpRequest.textContent !== label) els.findHttpRequest.textContent = label;
    }
    if (missing.length) {
      httpDraftNoticeWasShown = true;
      const messages = [];
      for (const kind of ["http", "http_assert"]) {
        const affected = missing.filter(item => item.kind === kind);
        if (!affected.length) continue;
        const incomplete = affected.filter(item => item.issue === "incomplete").length;
        const noun = kind === "http" ? "HTTP tool request" : "HTTP assertion";
        for (const [count, reason] of [[incomplete, "an HTTP(S) URL"], [affected.length - incomplete, "a URL correction"]]) {
          if (count) messages.push((count === 1 ? "An " + noun + " needs " : count + " " + noun + "s need ") + reason + ".");
        }
        if (kind === "http") {
          if (incomplete) messages.push("An unconfigured request will fail if reached.");
          messages.push("Configure " + (affected.length === 1 ? "the request" : "these requests")
            + " in the draft; shell commands are not executed.");
        } else {
          messages.push("Assertion endpoints are read-only here; update the Skill or source DSL and reload.");
        }
      }
      if (pendingUrlReady) messages.push("An entered URL is still pending because inspector edits are invalid; correct them before saving.");
      // Counts describe the draft; a chosen node owns its hint and source
      // pointer even while another node's form stays open.
      const preview = chosen && next;
      const target = preview || (missing.length === 1 ? missing[0] : missing.find(item => item.node === selectedNode));
      if (preview) {
        messages.push((preview.kind === "http_assert" ? "Chosen assertion: " : "Chosen HTTP action: ") + HTTP_URL_HINTS[preview.issue]);
      } else {
        const issues = new Set(target ? [target.issue] : missing.map(item => item.issue));
        for (const issue of issues) if (issue !== "incomplete") messages.push(HTTP_URL_HINTS[issue]);
      }
      const location = target && (target === inspected ? inspectedLocation : httpSourceCorrection(target.node));
      if (location) messages.push(location);
      const message = messages.join(" ");
      if (notice.textContent !== message) notice.textContent = message;
      notice.className = "";
      notice.hidden = false;
    } else if (httpDraftNoticeWasShown) {
      const message = "No missing HTTP request URL detected in the current draft. "
        + (pendingInspectorEdits.size ? "Pending invalid edits are not applied; correct them before saving. " : "")
        + "This does not validate the request or execute it.";
      if (notice.textContent !== message) notice.textContent = message;
      notice.className = "ok";
      notice.hidden = false;
    } else {
      notice.hidden = true;
      notice.textContent = "";
    }
  }

  function httpSourceNodes() {
    return new Map(currentWorkflowDsl && Array.isArray(currentWorkflowDsl.nodes)
      ? currentWorkflowDsl.nodes.map(function (node) { return [node.id, node]; }) : []);
  }

  function renderAssertionUrlFeedback(inspected, location) {
    const feedback = els.assertionUrlFeedback, endpoint = els.nodeAssertionUrl;
    if (!feedback || !endpoint) return;
    // Only an unambiguous source binding can tell the author where to edit.
    // A graph by itself may describe the displayed URL, never a source field.
    let message = "";
    if (inspected && location) message = HTTP_URL_HINTS[inspected.issue] + " " + location;
    else if (inspected && !currentWorkflowDsl) message = "Graph preview only. " + HTTP_URL_HINTS[inspected.issue];
    if (feedback.textContent !== message) feedback.textContent = message;
    feedback.hidden = !message;
    const description = message ? "assertion-url-feedback assertion-edit-hint" : "assertion-edit-hint";
    if (endpoint.getAttribute?.("aria-describedby") !== description) endpoint.setAttribute?.("aria-describedby", description);
    const invalid = message ? "true" : "false";
    if (endpoint.getAttribute?.("aria-invalid") !== invalid) endpoint.setAttribute?.("aria-invalid", invalid);
  }

  function retainedHttpRequest(source, visualConnector) {
    // URL edits are writable, but input mappings are retained from the DSL.
    const connector = source ? source.connector : visualConnector;
    return connector && connector.request;
  }

  function missingHttpDraftRequests(sourceNodes = httpSourceNodes()) {
    if (!graph || !Array.isArray(graph._nodes)) return [];
    const missing = [];
    graph._nodes.forEach(function (node, order) {
      const props = node && node.properties;
      const connector = props && props.connector;
      const source = props && sourceNodes.get(props.workflow_node_id);
      const binding = source ? source.connector : connector;
      if (!props || (source ? source.type : props.node_type) !== "tool_call" || !plainObject(binding)) return;
      const kind = binding.id;
      if (kind !== "http" && kind !== "http_assert") return;
      if (kind === "http_assert" && currentWorkflowDsl && !source) return;
      const retained = retainedHttpRequest(source, connector);
      // Assertions are read-only. With a conflicting visual HTTP binding, the
      // source also remains the only evidence of what would actually execute.
      if (kind === "http_assert" || (source && (!graphNodeTypeMatches(source, node) || !graphConnectorMatches(source, node)
          || !graphHttpRequestVisible(source, node) || !graphHttpPolicyValid(source, node)))) {
        const issue = httpUrlIssue(retained?.url, retained);
        if (issue) missing.push({node, order, kind, issue});
        return;
      }
      const pending = pendingInspectorEdits.get(node);
      // Returning to the original empty field can still be pending after a
      // request was configured. Inspect its current value, not snapshot dirtiness.
      const storedUrl = connector.request?.url;
      const issue = (pending && httpUrlIssue(httpUrlFromField(pending.nodeHttpUrl, storedUrl), retained))
          || (node === selectedNode && httpInspectorSnapshot && httpInspectorSnapshot.node === node
              && httpUrlIssue(httpUrlFromField(els.nodeHttpUrl.value, storedUrl,
                els.nodeHttpUrl.value === httpInspectorSnapshot.values.url), retained))
          || httpUrlIssue(storedUrl, retained);
      if (issue) missing.push({node, order, kind, issue});
    });
    return missing;
  }

  function nextHttpReviewItem(items) {
    const position = graph._nodes.indexOf(selectedNode);
    return items.find(item => item.order > position) || items[0];
  }

  function httpReviewTarget(items, chosen) {
    // A stale explicit choice must never silently navigate to a different node.
    if (chosen) return items.find(item => item.node === chosen);
    return items.length ? nextHttpReviewItem(items) : null;
  }

  function chosenHttpNode() {
    const value = els.httpRequestChoice?.value;
    return value ? httpRequestChoices.find(choice => choice.option.value === value)?.node : null;
  }

  function httpRequestOption(value, label) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    return option;
  }

  function updateHttpRequestChoices(missing) {
    const select = els.httpRequestChoice;
    if (!select || !els.httpRequestPicker) return;
    els.httpRequestPicker.hidden = missing.length < 2;
    const choices = missing.length < 2 ? [] : missing.map(({node, issue, kind}) => {
      const id = node.properties.workflow_node_id;
      const title = node.title || id || "Graph node " + node.id;
      const name = id && title !== id ? title + " (" + id + ")" : title;
      return { node, label: name + " — " + (issue === "incomplete" ? "missing URL" : "correct URL")
        + (kind === "http_assert" ? " (read-only)" : "") };
    });
    // Keep the open native picker and its keyboard selection intact on
    // unrelated keystrokes. Transfer a choice by graph object, never by ID.
    if (choices.length === httpRequestChoices.length && choices.every((c, i) =>
      c.node === httpRequestChoices[i].node && c.label === httpRequestChoices[i].label)) return;
    const chosen = chosenHttpNode();
    const previous = new Map(httpRequestChoices.map(choice => [choice.node, choice]));
    for (const choice of choices) {
      const old = previous.get(choice.node);
      if (old) {
        choice.option = old.option;
        if (choice.label !== old.label) choice.option.textContent = choice.label;
        previous.delete(choice.node);
      } else {
        choice.option = httpRequestOption(String(choice.node.id), choice.label);
      }
    }
    if (previous.size === httpRequestChoices.length) {
      select.replaceChildren(httpRequestOption("", "Next affected node"));
    } else {
      for (const old of previous.values()) select.removeChild(old.option);
    }
    // Drop obsolete options before ordering the survivors: fixing the first
    // URL shouldn't detach every option after it. Graph IDs, unlike list
    // positions, stay stable when an earlier option disappears.
    choices.forEach(({option}, i) => {
      const at = select.children[i + 1];
      if (at && at !== option) select.insertBefore(option, at);
      else if (!at) select.appendChild(option);
    });
    httpRequestChoices = choices;
    const retained = chosen && choices.find(choice => choice.node === chosen);
    const value = retained ? retained.option.value : "";
    if (select.value !== value) select.value = value;
  }

  function focusMissingHttpRequest() {
    if (replacingDraft) return;
    const chosen = chosenHttpNode();
    captureLateInspectorEdit();
    const missing = missingHttpDraftRequests();
    const target = httpReviewTarget(missing, chosen);
    if (!target) {
      refreshHttpDraftNotice();
      return;
    }
    if (els.httpRequestChoice) els.httpRequestChoice.value = "";
    const {node, kind} = target;
    selectInspectorNode(node);
    const sourceNode = currentWorkflowDsl && Array.isArray(currentWorkflowDsl.nodes)
      && currentWorkflowDsl.nodes.find(function (item) { return item.id === node.properties.workflow_node_id; });
    const sourceMatches = !sourceNode || (graphNodeTypeMatches(sourceNode, node) && graphConnectorMatches(sourceNode, node));
    let field = els.nodeId;
    if (sourceMatches && kind === "http_assert" && !els.assertionSection.hidden) field = els.nodeAssertionUrl;
    if (sourceMatches && kind === "http" && !els.nodeHttpUrl.disabled && !els.httpSection.hidden) field = els.nodeHttpUrl;
    if (field && typeof field.focus === "function") field.focus();
  }

  function selectInspectorNode(node) {
    if (canvas && typeof canvas.selectNode === "function") canvas.selectNode(node);
    // selectNode updates the pinned vendor's canvas selection but does not
    // invoke onNodeSelected. Render explicitly, restoring any pending fields.
    renderInspector(node);
    if (canvas && canvas.ds && typeof canvas.centerOnNode === "function") {
      if (!Number.isFinite(canvas.ds.scale) || canvas.ds.scale < 1) canvas.ds.scale = 1;
      canvas.centerOnNode(node);
    }
  }

  function reviewPendingEdit() {
    if (replacingDraft || !pendingInspectorEdits.size) return;
    const node = pendingInspectorEdits.has(selectedNode) ? selectedNode : pendingInspectorEdits.keys().next().value;
    if (node !== selectedNode) {
      if (hasUnappliedInspectorFields()) return;
      selectInspectorNode(node);
    } else {
      // Save Graph may have shown only the draft-wide refusal.
      validateGraph();
    }
    const field = els[pendingInspectorEdits.get(node).field];
    if (field && !field.disabled) field.focus();
  }

  function discardPendingEdit() {
    const pending = pendingInspectorEdits.get(selectedNode);
    if (!pending || replacingDraft || !graph._nodes.includes(selectedNode)) return;
    // The graph still holds the last applied form. Do not sync the inputs
    // being discarded (including autofill that hasn't fired an input event).
    pendingInspectorEdits.delete(selectedNode);
    invalidateInspectorReviews();
    renderInspector(selectedNode);
    if (!pendingInspectorEdits.size) validateGraph();
    const field = els[pending.field];
    if (field && !field.disabled) field.focus();
  }

  function renderPendingFieldError() {
    const hint = els.inspectorEditError;
    if (!hint) return;
    const pending = pendingInspectorEdits.get(selectedNode);
    // URL validation already owns its inline message and ARIA state.
    const field = pending && pending.field !== "nodeHttpUrl" ? els[pending.field] : null;
    if (pendingErrorControl && pendingErrorControl !== field) {
      pendingErrorControl.removeAttribute("aria-invalid");
      pendingErrorControl.removeAttribute("aria-errormessage");
      pendingErrorControl = null;
    }
    const label = field && field.closest && field.closest("label");
    if (label) {
      if (label.nextElementSibling !== hint) label.after(hint);
      if (hint.textContent !== pending.error) hint.textContent = pending.error;
      hint.hidden = false;
      field.setAttribute("aria-invalid", "true");
      field.setAttribute("aria-errormessage", hint.id);
      pendingErrorControl = field;
    } else {
      hint.hidden = true;
      hint.textContent = "";
    }
  }

  // Bind navigation to the reviewed graph, not just a reusable DSL node ID.
  // Capturing once per blocked report keeps the individual row actions cheap.
  function requestNavigator() {
    const reviewedGraph = graph;
    let snapshot;
    try { snapshot = compileDraftSnapshot(); } catch (_error) { return null; }
    return function (id, code, mappingIndex) {
      if (graph !== reviewedGraph || replacingDraft || pendingInspectorEdits.size || hasUnappliedInspectorFields()) return false;
      try { if (compileDraftSnapshot() !== snapshot) return false; } catch (_error) { return false; }
      const node = graph._nodes.find(n => n.properties?.workflow_node_id === id);
      const sourceIndex = node ? matchedSourceIndex(node) : -1;
      if (sourceIndex < 0 || node.properties.node_type !== "tool_call") return false;
      const kind = node.properties.connector?.id;
      if (kind !== "http" && kind !== "http_assert") return false;
      const sourceRequest = currentWorkflowDsl.nodes[sourceIndex].connector?.request;
      const config = kind === "http" ? els.nodeHttpConfig : els.nodeAssertionConfig;
      let field, mappingKey;
      switch (code) {
        case "http_request_missing": case "http_url_missing": case "http_url_invalid": case "http_workflow_origin_blocked":
          field = kind === "http" ? els.nodeHttpUrl : els.nodeAssertionUrl; break;
        case "http_request_body_too_large":
          field = kind === "http" ? els.nodeHttpBody : els.nodeAssertionConfig; break;
        case "http_request_metadata_invalid":
          field = config; break;
        case "required_mapping_input_missing": case "http_query_value_invalid":
          mappingKey = "from"; field = config; break;
        case "http_body_parent_invalid":
          if (mappingIndex !== null) mappingKey = "to";
          field = mappingIndex === null && kind === "http" ? els.nodeHttpBody : config; break;
        case "http_url_too_large": case "http_body_too_large": case "http_mapping_invalid":
          field = config; break;
        default: return false;
      }
      if (mappingIndex !== undefined && kind === "http" &&
          !sameJsonField(sourceRequest?.input_mapping, node.properties.connector.request?.input_mapping)) {
        const repair = requestRepairs().find(item => item.node === node && item.kind === "mappings");
        if (!repair) return "source-only";
        selectInspectorNode(node);
        els.restoreRequestFields.focus();
        return "review-mappings";
      }
      if (mappingKey && typeof sourceRequest?.input_mapping?.[mappingIndex]?.[mappingKey] !== "string") return false;
      selectInspectorNode(node);
      const details = field.closest("details");
      if (details) details.open = true;
      field.focus();
      if (mappingKey) selectMappingLiteral(field, mappingIndex, mappingKey);
      return true;
    };
  }

  function selectMappingLiteral(field, index, key) {
    // The inspector renders canonical pretty JSON. Replacing just this
    // string in a detached copy locates it even when other entries repeat it.
    const text = field.value, copy = JSON.parse(text);
    const entry = copy.request.input_mapping[index], literal = JSON.stringify(entry[key]);
    entry[key] = null;
    const changed = JSON.stringify(copy, null, 2);
    let start = 0;
    while (start < text.length && text[start] === changed[start]) start++;
    if (text.slice(start, start + literal.length) === literal &&
        changed === text.slice(0, start) + "null" + text.slice(start + literal.length)) {
      field.setSelectionRange(start, start + literal.length);
    }
  }

  function hasUnappliedInspectorFields(baseline = appliedInspectorFields) {
    return baseline && INSPECTOR_EDIT_FIELDS.some(key => els[key].value !== baseline[key]);
  }

  function invalidateInspectorReviews() {
    if (inputReview) inputReview.invalidate();
    invalidateWorkflowValidation();
    if (invalidateDraftLoadsForEdit()) setStatus("Draft changed", "idle");
  }

  function captureLateInspectorEdit() {
    if (replacingDraft || !selectedNode || !graph._nodes.includes(selectedNode)) return false;
    // Autofill may change the visible controls before an input event arrives.
    // Compare with the pending form too: a late undo can make it valid again.
    if (!hasUnappliedInspectorFields(pendingInspectorEdits.get(selectedNode) || appliedInspectorFields)) return false;
    updateSelectedNode();
    invalidateInspectorReviews();
    return true;
  }

  function connectorRepair(source, node) {
    const binding = source.connector, shown = node.properties.connector;
    const original = binding.request, visual = shown.request;
    const http = binding.id === "http", assertion = binding.id === "http_assert";
    // Omitted fields and mapping conflicts have narrower, explicit repairs.
    // Do not turn a malformed mutable HTTP request into a usable one here.
    if (http && ((original !== undefined && !plainObject(original)) || (visual !== undefined && !plainObject(visual)))) return null;
    if (http && original && source.type === "tool_call") {
      const fields = Object.keys(original).filter(key => !hasRequestField(visual, key));
      if (!visual || fields.length) return {original, fields, kind:"missing"};
    }
    const mappingRepair = () => (http || assertion) && source.type === "tool_call" && plainObject(visual)
      && !sameJsonField(original?.input_mapping, visual.input_mapping) ? {original, kind:"mappings"} : null;

    let expected = binding;
    if (http) {
      if (!graphHttpRequestVisible(source, node) || httpMetadataIssue(source, node) || !graphHttpPolicyValid(source, node)) return mappingRepair();
      // Write back into detached top-level objects. Nested values are only
      // compared here; copying an accepted body or header list can wait until
      // the author explicitly applies the repair.
      expected = Object.assign(Object.create(null), binding);
      if (original) expected.request = Object.assign(Object.create(null), original);
      try { applyConnectorProperties({id:source.id, connector:expected}, shown, value => value); }
      catch (_error) { return mappingRepair(); } // Never replace a connector whose mutable edit failed validation.
    }
    const differences = new Set();
    for (const key of new Set([...Object.keys(expected), ...Object.keys(shown)])) {
      if (Object.prototype.hasOwnProperty.call(expected, key) && Object.prototype.hasOwnProperty.call(shown, key)
          && sameJsonField(expected[key], shown[key])) continue;
      differences.add(key === "assertions" ? "assertion criteria" : key === "credentials" ? "credential bindings"
        : key === "request" ? "request configuration" : "other connector fields");
    }
    if (!differences.size) return null;
    // A matching request already compared its mappings. Only drill down on
    // a differing request, where the narrower repair may be sufficient.
    return (differences.has("request configuration") && mappingRepair())
      || {kind:"connector", expected, fields:[...differences]};
  }

  function requestRepairs(sources = httpSourceNodes(), formEdit = false) {
    if (replacingDraft || !graph || !sources.size) return [];
    const repairs = [];
    for (const [order, node] of graph._nodes.entries()) {
      const id = node.properties && node.properties.workflow_node_id;
      if (typeof id !== "string" || !id) continue;
      const source = sources.get(id);
      if (!source || !plainObject(source.connector) || typeof source.connector.id !== "string" || !source.connector.id
          || !graphNodeTypeMatches(source, node) || !graphConnectorMatches(source, node)) continue;
      // Form edits replace the selected connector. Other nodes need not
      // rescan their declarations on each keystroke. Always reread on
      // import, selection, save, and explicit review/repair.
      let entry = formEdit && connectorComparisons.get(node);
      if (!entry || entry.source !== source || entry.shown !== node.properties.connector) {
        entry = {source, shown:node.properties.connector, repair:connectorRepair(source, node)};
        connectorComparisons.set(node, entry);
      }
      if (entry.repair) repairs.push({...entry.repair, node, order});
    }
    // Do not guess a binding in an incomplete or ambiguous node set.
    return repairs.length && graphNodeSetMatches(currentWorkflowDsl) ? repairs : [];
  }

  function refreshRequestRepairs(repairs) {
    const review = els.reviewRequestOmissions, restore = els.restoreRequestFields, hint = els.requestOmissionsHint;
    if (!review || !restore || !hint) return;
    const selected = repairs.find(item => item.node === selectedNode);
    review.hidden = !repairs.some(item => item.node !== selectedNode);
    if (!review.hidden) review.textContent = {missing:"Review incomplete HTTP request", mappings:"Review HTTP mapping difference",
      connector:"Review connector difference"}[nextHttpReviewItem(repairs).kind];
    hint.hidden = restore.hidden = !selected;
    restore.disabled = !selected || pendingInspectorEdits.has(selectedNode);
    if (!selected) return;
    if (selected.kind === "connector") {
      restore.textContent = "Match graph connector to DSL";
      hint.textContent = "Different in this graph: " + selected.fields.join(", ") + ". "
        + (selected.expected.id === "http_assert" ? "The assertion inspector shows the source DSL. " : "")
        + (restore.disabled ? "Correct this node’s unfinished edits first."
          : "Replace only this graph connector with the configuration Save DSL exports. Save Graph first to keep the graph-only values.");
      return;
    }
    if (selected.kind === "mappings") {
      restore.textContent = hasRequestField(selected.original, "input_mapping") ? "Use DSL mappings in graph" : "Remove graph-only mappings";
      hint.textContent = "The graph and source DSL have different HTTP input mappings. Checks and Save DSL use the source. "
        + (restore.disabled ? "Correct this node’s unfinished edits first." : "Only the graph’s input_mapping field will change.");
      return;
    }
    restore.textContent = "Restore missing fields from DSL";
    const known = ["method", "url", "headers", "body", "timeout_ms", "input_mapping", "response_mode", "allowed_origins"];
    const names = selected.fields.filter(key => known.includes(key));
    const other = selected.fields.length - names.length;
    if (other) names.push(other === 1 ? "1 other field" : other + " other fields");
    hint.textContent = (names.length ? "Missing from this graph: " + names.join(", ") + ". " : "The graph omits the request object. ")
      + (restore.disabled ? "Correct this node’s unfinished edits before restoring." : "Existing draft values will be kept.");
  }

  function reviewRequestRepair() {
    if (replacingDraft) return;
    captureLateInspectorEdit();
    const repairs = requestRepairs();
    if (!repairs.length) return;
    selectInspectorNode(nextHttpReviewItem(repairs).node);
    const target = els.restoreRequestFields.disabled ? els[pendingInspectorEdits.get(selectedNode).field] : els.restoreRequestFields;
    if (typeof target.focus === "function") target.focus();
  }

  function restoreRequestFields() {
    let repair = requestRepairs().find(item => item.node === selectedNode);
    if (!repair || pendingInspectorEdits.has(selectedNode) || !appliedInspectorFields) return;
    const kind = repair.kind;
    // Autofill can leave new text in a control before its input event. Admit
    // those edits first; don't replace them with the restored source values.
    if (hasUnappliedInspectorFields()) {
      updateSelectedNode();
      if (pendingInspectorEdits.has(selectedNode)) return;
      repair = requestRepairs().find(item => item.node === selectedNode);
    }
    // A late edit may already have completed the requested repair. Do not
    // apply a different operation just because it now occupies the same button.
    if (repair && repair.kind === kind && kind === "connector") {
      repair.node.properties.connector = deepClone(repair.expected);
    } else if (repair && repair.kind === kind) {
      const connector = repair.node.properties.connector;
      const request = Object.assign(Object.create(null), connector.request);
      if (kind === "missing") {
        for (const key of repair.fields) request[key] = deepClone(repair.original[key]);
      } else if (hasRequestField(repair.original, "input_mapping")) {
        request.input_mapping = deepClone(repair.original.input_mapping);
      } else {
        delete request.input_mapping;
      }
      connector.request = request;
    }
    if (inputReview) inputReview.invalidate();
    invalidateWorkflowValidation();
    invalidateDraftLoadsForEdit();
    renderInspector(selectedNode);
    validateGraph();
    const focus = !els.restoreRequestFields.hidden ? els.restoreRequestFields
      : selectedNode.properties.connector.id === "http_assert" ? els.nodeAssertionUrl
      : selectedNode.properties.connector.id === "http" ? els.nodeHttpUrl : els.nodeConnectorId;
    if (typeof focus.focus === "function") focus.focus();
  }

  function editedHttpUrl(value) {
    // Keep literal line breaks for validation, including at either end of
    // a paste. Never silently join two lines or trim one off a destination.
    return HTTP_URL_LINE_BREAK.test(value) ? value : value.trim();
  }

  function httpUrlFromField(text, storedUrl, unchanged = false) {
    // A text control displays an imported JSON value as blank. Don't
    // interpret that blank as a deletion or coerce the value to a string.
    if (text === "" && typeof storedUrl !== "string") return storedUrl;
    return unchanged ? text : editedHttpUrl(text);
  }

  function httpUrlIssue(value, request) {
    if (typeof value !== "string") return value == null ? "incomplete" : "non_text";
    if (value.includes("\u0000")) return "incomplete";
    if (HTTP_URL_LINE_BREAK.test(value)) return "line_break";
    // A UTF-16 code unit occupies at most three UTF-8 bytes (four per surrogate pair).
    // Only near-limit strings need an encoding pass during live edits.
    if (value.length > MAX_HTTP_URL_BYTES || (value.length * 3 > MAX_HTTP_URL_BYTES
        && new TextEncoder().encode(value).byteLength > MAX_HTTP_URL_BYTES)) return "url_too_long";
    // Inspect literal components: a browser URL parser would silently encode
    // the very path/query the Python HTTP client will refuse.
    const target = value.split("#", 1)[0];
    const match = /^https?:\/\/([^/?#]+)/i.exec(target);
    if (!match || /\s/.test(match[1])) return "incomplete";
    if (!target.startsWith("http://") && !target.startsWith("https://")) return "scheme_case";
    const authority = match[1];
    const host = authority.slice(authority.lastIndexOf("@") + 1);
    if (!host || host[0] === ":") return "incomplete";
    if (authority.includes("@")) return "userinfo";
    // Only a colon outside an IPv6 literal starts the port. As in the
    // runtime, an empty port selects the default; never rewrite the URL.
    const end = host[0] === "[" ? host.indexOf("]") : -1;
    if (host[0] === "[" && end <= 1) return "incomplete";
    const colon = host.indexOf(":", end + 1);
    if (colon !== -1) {
      const port = host.slice(colon + 1);
      if (port && !/^[0-9]+$/.test(port)) return "port_syntax";
      if (Number(port) > 65535) return "port_range";
    }
    const suffix = target.slice(match[0].length);
    const query = suffix.indexOf("?");
    const unescaped = /[^\x21-\x7e]/;
    if (unescaped.test(query < 0 ? suffix : suffix.slice(0, query))) return "path_encoding";
    // A query mapping rebuilds the query, even without an optional input.
    // A body mapping never changes how the URL is sent.
    if (query >= 0) {
      const queryText = suffix.slice(query + 1);
      if (queryText.includes("\t")) return "query_tab";
      if (unescaped.test(queryText) && !(request && Array.isArray(request.input_mapping)
          && request.input_mapping.some(m => m && typeof m.to === "string" && /^\/query\/[^/]+$/.test(m.to)))) {
        return "query_encoding";
      }
    }
    return null;
  }

  function requestUrlCorrection(request) {
    const issue = httpUrlIssue(request.url, request);
    // Not every invalid target has a known cause; unusual port spellings
    // in particular depend on the installed Python version.
    return issue && issue !== "incomplete" && issue !== "port_syntax" ? HTTP_URL_HINTS[issue] : null;
  }

  function matchedSourceIndex(node) {
    const id = node.properties && node.properties.workflow_node_id;
    const nodes = currentWorkflowDsl && currentWorkflowDsl.nodes;
    if (!Array.isArray(nodes) || typeof id !== "string" || !id) return -1;
    const index = nodes.findIndex(item => item && item.id === id);
    if (index < 0 || nodes.some((item, i) => i !== index && item && item.id === id)
        || graph._nodes.some(item => item !== node && item && item.properties && item.properties.workflow_node_id === id)) return -1;
    return graphNodeTypeMatches(nodes[index], node) && graphConnectorMatches(nodes[index], node) ? index : -1;
  }

  function httpSourceCorrection(node) {
    const index = matchedSourceIndex(node);
    if (index < 0) return "";
    const source = currentWorkflowDsl.nodes[index];
    const field = plainObject(source.connector.request) ? "request/url" : "request";
    const origin = source.metadata && source.metadata.source;
    const line = origin && origin.kind === "ordered_step" && Number.isSafeInteger(origin.line)
      && origin.line >= 1 && origin.line <= MAX_SKILL_INPUT_BYTES ? " (recorded Skill line " + origin.line + ")" : "";
    return "Source field: /nodes/" + index + "/connector/" + field + line + ".";
  }

  function nodeExecutionMessage(node, source) {
    if (!node) return "";
    if (!currentWorkflowDsl || !Array.isArray(currentWorkflowDsl.nodes)) {
      return "Execution behavior requires the source Workflow DSL. Load the DSL to review this node.";
    }
    if (!source) return "Execution behavior cannot be determined: this node does not match the source Workflow DSL. Load matching DSL to review it.";
    const props = node.properties || {};
    const type = source.type || "step";
    const connector = plainObject(props.connector) ? props.connector : null;
    let message;
    switch (type) {
      case "start": message = "Starts control flow; it does not perform business work."; break;
      case "step":
      case "instruction": message = "Records progress only. The instruction text is not executed."; break;
      case "verification": message = "Records progress only; it does not check business results. Use an explicit executable check, such as an HTTP assertion."; break;
      case "human_gate": message = "Pauses a run for an explicit approve or reject decision."; break;
      case "end": message = "Marks the run complete. Completion alone does not prove the described business work was done."; break;
      case "failure": message = "Marks the run as failed when this node is reached."; break;
      case "tool_call":
        if (!connector) return "Execution behavior cannot be determined without a connector binding. Review the source Workflow DSL.";
        if (connector.id === "http") {
          message = "Attempts an HTTP request during execution, not the shell/code instruction text. No request is made here.";
        } else if (connector.id === "http_assert") {
          const request = source.connector.request;
          const issue = httpUrlIssue(request?.url, request);
          message = !issue ? "Checks the declared JSON assertions against an HTTP response during execution. No request is made here."
            : (issue === "incomplete" ? "The HTTP assertion needs an HTTP(S) URL before it can check a response." : HTTP_URL_HINTS[issue])
              + " Update the Skill or source DSL and reload.";
        } else if (connector.id === "manual") {
          message = "The built-in manual connector requires a human gate; this tool-call binding cannot execute. Review the source DSL.";
        } else {
          message = "Requires an explicitly registered connector. This editor does not verify its availability or effects.";
        }
        break;
      default: return "This node type is not supported by the editor. Review its execution behavior in the source DSL and runtime.";
    }
    if (connector && type !== "tool_call" && (type !== "human_gate" || connector.id !== "manual")) {
      message += " Connector metadata on this node type is not dispatched.";
    }
    return message;
  }

  function renderNodeExecutionNote(node) {
    if (!node || replacingDraft || !graph || !Array.isArray(graph._nodes) || !graph._nodes.includes(node)) node = null;
    const index = node ? matchedSourceIndex(node) : -1;
    const source = index < 0 ? null : currentWorkflowDsl.nodes[index];
    setInspectorNote(els.nodeExecutionNote, nodeExecutionMessage(node, source));
    setInspectorNote(els.retryPreview, httpRetryMessage(node, source));
  }

  function setInspectorNote(element, message) {
    if (!element) return;
    if (element.textContent !== message) element.textContent = message;
    element.hidden = !message;
  }

  function httpRetryMessage(node, source) {
    const props = node?.properties, id = props?.connector?.id;
    if (props?.node_type !== "tool_call" || (id !== "http" && id !== "http_assert")) return "";
    if (!source) return "Load the matching Workflow DSL to preview this request’s retries.";
    if (pendingInspectorEdits.has(node)) return "Finish or discard this node’s unfinished edits to preview retries.";
    if (!graphHttpRequestVisible(source, node) || !graphHttpPolicyValid(source, node) || httpMetadataIssue(source, node)) {
      return "Resolve the graph’s HTTP request differences before previewing retries.";
    }

    // Project just these fields through the same allowlist as Save DSL. Do
    // not promote dormant legacy values, mutate the source, or clone a request.
    const projected = {id:source.id, type:source.type, retry:plainObject(source.retry)
      ? {max_attempts:source.retry.max_attempts, backoff_ms:source.retry.backoff_ms} : source.retry};
    const invalid = "Check this node’s retry settings and the workflow defaults before relying on a retry limit.";
    try { applyRetryProperties(projected, props.retry, props.declare_retry === true); }
    catch (_error) { return invalid; }
    const policies = currentWorkflowDsl.policies, defaults = policies?.default_retry;
    if ((policies != null && !plainObject(policies)) || (defaults != null && !plainObject(defaults))
        || (projected.retry != null && !plainObject(projected.retry))) return invalid;
    const setting = key => {
      const local = projected.retry?.[key], fallback = defaults?.[key];
      return {value:local ?? fallback ?? 0, origin:local != null ? "node override" : fallback != null ? "workflow default" : "runtime default"};
    };
    const count = setting("max_attempts"), delay = setting("backoff_ms");
    if (!Number.isInteger(count.value) || count.value < 0 || !Number.isInteger(delay.value)
        || delay.value < 0 || delay.value > 60000) return invalid;
    if (count.value === 0) return "At most 1 attempt per visit; no retries (" + count.origin + ")."
      + (delay.origin === "runtime default" ? "" : " Delay: " + delay.value + " ms (" + delay.origin + "; unused).");
    return "Limit per visit: 1 initial attempt + up to " + count.value + (count.value === 1 ? " retry" : " retries")
      + " (" + count.origin + "). Delay before each retry: " + delay.value + " ms (" + delay.origin + "). "
      + (id === "http_assert" ? "A failed assertion can repeat the GET and its checks." : "A retry may send the HTTP request again.");
  }

  function renderHttpAssertionReview(node, connector) {
    els.assertionSection.hidden = !node || !connector || connector.id !== "http_assert";
    els.nodeAssertionMethod.textContent = "";
    els.nodeAssertionUrl.value = "";
    els.nodeAssertionRules.replaceChildren();
    els.nodeAssertionSuccess.textContent = "";
    els.nodeAssertionFailure.textContent = "";
    els.nodeAssertionConfig.value = "";
    if (els.assertionSection.hidden) {
      return;
    }
    const request = connector.request && typeof connector.request === "object" ? connector.request : {};
    els.nodeAssertionMethod.textContent = request.method === undefined ? "GET"
      : typeof request.method === "string" && request.method ? request.method : "Invalid method";
    els.nodeAssertionUrl.value = request.url == null || request.url === "" ? "Not declared"
      : typeof request.url === "string" ? request.url : "URL is not text";
    els.nodeAssertionConfig.value = JSON.stringify(connector, null, 2);
    const assertions = Array.isArray(connector.assertions) ? connector.assertions : [];
    if (!assertions.length) {
      const item = document.createElement("li");
      item.textContent = "No assertions declared. Review the source before running.";
      els.nodeAssertionRules.appendChild(item);
    }
    assertions.forEach(function (check) {
      const item = document.createElement("li");
      if (!check || typeof check.path !== "string" || !Object.prototype.hasOwnProperty.call(check, "equals")) {
        item.textContent = "Invalid assertion. Review the source before running.";
      } else {
        item.textContent = (check.path === "" ? "Response root" : check.path) + " equals " + JSON.stringify(check.equals);
      }
      els.nodeAssertionRules.appendChild(item);
    });
    const sourceNodes = currentWorkflowDsl && Array.isArray(currentWorkflowDsl.nodes) ? currentWorkflowDsl.nodes : [];
    const sourceNode = sourceNodes.find(function (item) {
      return item && item.id === (node.properties || {}).workflow_node_id;
    });
    function destination(key) {
      if (!sourceNode) {
        return "Source DSL unavailable";
      }
      const id = sourceNode[key];
      if (typeof id !== "string" || !id) {
        return "Not declared in source DSL";
      }
      const target = sourceNodes.find(function (item) { return item && item.id === id; });
      const title = target && typeof target.title === "string" && target.title.trim() ? target.title : id;
      return target ? title + " (" + id + ")" : id + " (missing node)";
    }
    els.nodeAssertionSuccess.textContent = destination("on_success");
    els.nodeAssertionFailure.textContent = destination("on_failure");
  }

  function inspectorSourceNode(props) {
    const nodes = currentWorkflowDsl && currentWorkflowDsl.nodes;
    return Array.isArray(nodes) && nodes.find(function (n) { return n && n.id === props.workflow_node_id; });
  }

  function retryInspectorState(props, node = inspectorSourceNode(props)) {
    const source = node && plainObject(node.retry) ? node.retry : null;
    const first = Boolean(node && node.retry == null && node.type === "tool_call" && props.node_type === node.type);
    // With no source policy, unmarked graph values were historically ignored.
    // A first edit starts from the actual DSL, never those dormant values.
    const visual = node && !source && !(first && props.declare_retry === true) ? null : props.retry;
    return { source, visual, first, editable: plainObject(visual) || (visual == null && Boolean(source || first)) };
  }

  function retryInspectorValue(retry, source, key) {
    // An omitted graph field means "keep the source", not "use the default".
    return retry && retry[key] !== undefined ? retry[key] : source && source[key];
  }

  function integerFieldText(value) {
    if (value == null) return "";
    if (typeof value === "number" || (typeof value === "string" && value && !/[\r\n]/.test(value))) return String(value);
    // A native textbox would display [1] as "1", [] as blank, or "1\n2"
    // as "12". Keep invalid graph values distinct from both numbers and clears.
    return "Invalid numeric value";
  }

  // The same first declarations as CLI write-back. An unrecognized kind can
  // still edit text it already owns, but is never assigned a new action field.
  function canonicalActionTextKey(kind) {
    if (kind === "human_approval") return "prompt";
    return ["tool_call", "verification", "agent_instruction"].includes(kind) ? "instruction" : null;
  }

  function actionTextKey(action) {
    if (!action) return null;
    const canonical = canonicalActionTextKey(action.kind);
    if (canonical) return canonical;
    const owns = key => Object.prototype.hasOwnProperty.call(action, key);
    // Pick by declaration, not by content: clearing one control must not
    // swap the two keys when a pending form is restored on re-selection.
    if (owns("prompt")) return "prompt";
    return owns("instruction") ? "instruction" : null;
  }

  function inspectorValues() {
    return Object.fromEntries(INSPECTOR_EDIT_FIELDS.map(key => [key, els[key].value]));
  }

  function renderInspector(node) {
    if (node !== selectedNode) captureLateInspectorEdit();
    selectedNode = node;
    const hasNode = Boolean(node);
    const props = hasNode ? node.properties || {} : {};
    const action = plainObject(props.action) ? props.action : null;
    const sourceNode = hasNode && inspectorSourceNode(props);
    const retryState = retryInspectorState(props, sourceNode);
    const connector = props.connector && typeof props.connector === "object" ? props.connector : null;
    const request = connector && connector.request && typeof connector.request === "object" ? connector.request : {};
    els.nodeHeading.textContent = hasNode ? node.title : "No selection";
    els.nodeId.value = hasNode ? props.workflow_node_id || "" : "";
    els.nodeType.value = hasNode ? props.node_type || "" : "";
    els.nodeStatus.value = hasNode ? props.run_status || "" : "";
    els.nodeOverlay.value = hasNode ? JSON.stringify(props.run_overlay || {}, null, 2) : "";
    const actionKey = actionTextKey(action);
    const alternate = actionKey === "prompt" ? "instruction" : "prompt";
    const otherKey = actionKey && Object.prototype.hasOwnProperty.call(action, alternate) ? alternate : null;
    const actionLabel = key => key === "instruction" ? "Action instruction"
      : key === "prompt" ? (action.kind === "human_approval" ? "Approval prompt" : "Action prompt") : "Action";
    els.nodeActionLabel.textContent = actionLabel(actionKey);
    els.nodeActionOtherLabel.textContent = actionLabel(otherKey);
    els.nodeActionOtherField.hidden = !otherKey;
    els.nodeActionOther.disabled = !otherKey;
    const text = {nodeTitle: node?.title, nodeDescription: props.description,
      nodeAction: actionKey ? action[actionKey] : undefined, nodeActionOther: otherKey ? action[otherKey] : undefined};
    // Native controls normalize newlines. Keep the literal and the displayed
    // value separate so editing a different field cannot rewrite authored text.
    inspectorTextSnapshot = {actionKey, otherKey, text, displayed: {}};
    for (const [key, literal] of Object.entries(text)) {
      els[key].value = literal ?? "";
      inspectorTextSnapshot.displayed[key] = els[key].value;
    }
    els.nodeTimeout.value = integerFieldText(props.timeout_ms);
    const count = retryInspectorValue(retryState.visual, retryState.source, "max_attempts");
    const delay = retryInspectorValue(retryState.visual, retryState.source, "backoff_ms");
    els.nodeRetryMax.value = integerFieldText(count);
    els.nodeRetryBackoff.value = integerFieldText(delay);
    els.nodeConnectorId.value = connector ? connector.id || "" : "";
    els.nodeConnectorKind.value = connector ? connector.kind || "" : "";
    els.nodeHttpMethod.value = typeof request.method === "string" ? request.method : "";
    els.nodeHttpMethod.placeholder = request.method !== undefined && typeof request.method !== "string"
      ? "Non-text value; see configuration" : "GET (default)";
    els.nodeHttpUrl.value = typeof request.url === "string" ? request.url : "";
    els.nodeHttpHeaders.value = request.headers === undefined ? "" : stringifyJsonInput(request.headers);
    els.nodeHttpBody.value = request.body === undefined ? "" : stringifyJsonInput(request.body);
    els.nodeHttpTimeout.value = request.timeout_ms !== undefined ? request.timeout_ms : "";
    if (els.nodeHttpConfig) {
      els.nodeHttpConfig.value = connector && connector.id === "http" ? JSON.stringify(connector, null, 2) : "";
      if (typeof els.nodeHttpConfig.setSelectionRange === "function") els.nodeHttpConfig.setSelectionRange(0, 0);
      els.nodeHttpConfig.scrollTop = 0;
    }
    els.nodeSource.value = hasNode ? JSON.stringify(props.source || {}, null, 2) : "";
    if (els.decisionSection && els.nodeDecision) {
      els.decisionSection.hidden = props.node_type !== "decision";
      els.nodeDecision.value = props.node_type === "decision" ? JSON.stringify({branches: props.branches, default: props.default}, null, 2) : "";
    }
    renderHttpAssertionReview(node, currentWorkflowDsl ? sourceNode && sourceNode.connector : connector);
    els.connectorSection.hidden = !connector;
    els.httpSection.hidden = !connector || connector.id !== "http";
    els.nodeTitle.disabled = !hasNode;
    els.nodeDescription.disabled = !hasNode;
    els.nodeTimeout.disabled = !hasNode;
    els.nodeAction.disabled = !actionKey;
    els.nodeRetryMax.disabled = !retryState.editable;
    els.nodeRetryBackoff.disabled = !retryState.editable;
    if (els.retryHint) els.retryHint.hidden = !retryState.editable;
    els.nodeHttpMethod.disabled = !hasNode || !connector || connector.id !== "http";
    els.nodeHttpUrl.disabled = !hasNode || !connector || connector.id !== "http";
    els.nodeHttpHeaders.disabled = !hasNode || !connector || connector.id !== "http";
    els.nodeHttpBody.disabled = !hasNode || !connector || connector.id !== "http";
    els.nodeHttpTimeout.disabled = !hasNode || !connector || connector.id !== "http";
    httpInspectorSnapshot = connector && connector.id === "http" ? {
      node: node,
      hasRequest: Object.prototype.hasOwnProperty.call(connector, "request"),
      request: connector.request === undefined ? undefined : deepClone(connector.request),
      values: httpInspectorValues(),
    } : null;
    appliedInspectorFields = hasNode ? inspectorValues() : null;
    const pending = pendingInspectorEdits.get(node);
    if (pending) {
      INSPECTOR_EDIT_FIELDS.forEach(function (key) { els[key].value = pending[key]; });
    }
    if (pendingInspectorEdits.size && !replacingDraft) validateGraph();
    renderNodeExecutionNote(node);
    refreshHttpDraftNotice();
  }

  function httpInspectorValues() {
    return {
      method: els.nodeHttpMethod.value, url: els.nodeHttpUrl.value,
      headers: els.nodeHttpHeaders.value, body: els.nodeHttpBody.value,
      timeout_ms: els.nodeHttpTimeout.value,
    };
  }

  function updateSelectedNode() {
    if (!selectedNode) {
      return;
    }
    const syncResult = syncInspectorToSelectedNode();
    if (!syncResult.ok) {
      rememberInvalidInspectorEdits(syncResult);
      renderValidation([syncResult.error]);
      setStatus("Invalid input", "invalid");
      return;
    }
    pendingInspectorEdits.delete(selectedNode);
    selectedNode.setDirtyCanvas(true, true);
    els.nodeHeading.textContent = selectedNode.title;
    validateGraph();
    refreshHttpDraftNotice(true);
  }

  function rememberInvalidInspectorEdits({field, error}) {
    if (!selectedNode) return;
    const pending = inspectorValues();
    pending.httpUrlChanged = Boolean(httpInspectorSnapshot && httpInspectorSnapshot.node === selectedNode
      && els.nodeHttpUrl.value !== httpInspectorSnapshot.values.url);
    pending.error = error;
    pending.field = field;
    pendingInspectorEdits.set(selectedNode, pending);
    renderNodeExecutionNote(selectedNode);
    if (inputReview) inputReview.invalidate();
    invalidateWorkflowValidation();
    invalidateDraftLoadsForEdit();
    refreshHttpDraftNotice(true);
  }

  function syncInspectorToSelectedNode() {
    if (!selectedNode || !selectedNode.properties) {
      return { ok: true };
    }
    const original = selectedNode.properties;
    // Stage every mutable inspector field so a later validation error cannot
    // leave an earlier field applied to the graph.
    const props = Object.assign(Object.create(null), original);
    ["action", "retry", "connector"].forEach(function (key) {
      const value = original[key];
      if (value && typeof value === "object") {
        props[key] = Array.isArray(value) ? value.slice() : Object.assign(Object.create(null), value);
      }
    });
    const result = syncInspectorProperties(props);
    if (!result.ok) return result;
    // Commit text only after the whole form passed validation, including on
    // export before an input event. An untouched control is not a graph edit.
    const writeText = (field, target, key) => {
      const shown = els[field].value;
      if (shown === appliedInspectorFields[field]) return;
      if (shown !== inspectorTextSnapshot.displayed[field]) target[key] = shown;
      else if (inspectorTextSnapshot.text[field] === undefined) delete target[key];
      else target[key] = inspectorTextSnapshot.text[field];
    };
    writeText("nodeTitle", selectedNode, "title");
    writeText("nodeDescription", original, "description");
    if (props.action && inspectorTextSnapshot.actionKey) writeText("nodeAction", props.action, inspectorTextSnapshot.actionKey);
    if (props.action && inspectorTextSnapshot.otherKey) writeText("nodeActionOther", props.action, inspectorTextSnapshot.otherKey);
    ["action", "retry", "declare_retry", "connector", "timeout_ms"].forEach(function (key) {
      if (Object.prototype.hasOwnProperty.call(props, key)) original[key] = props[key];
    });
    appliedInspectorFields = inspectorValues();
    if (els.nodeHttpConfig && original.connector && original.connector.id === "http") {
      els.nodeHttpConfig.value = JSON.stringify(original.connector, null, 2);
      if (typeof els.nodeHttpConfig.setSelectionRange === "function") els.nodeHttpConfig.setSelectionRange(0, 0);
      els.nodeHttpConfig.scrollTop = 0;
    }
    return result;
  }

  function syncInspectorProperties(props) {
    if (els.nodeTimeout.value !== "") {
      const text = String(els.nodeTimeout.value);
      const nodeTimeout = graphInteger(text === integerFieldText(props.timeout_ms) ? props.timeout_ms : text);
      if (nodeTimeout === null || nodeTimeout > 86400000) {
        return { ok: false, field: "nodeTimeout", error: "Node timeout must be an integer between 0 and 86400000 ms." };
      }
      props.timeout_ms = nodeTimeout;
    } else if (Object.prototype.hasOwnProperty.call(props, "timeout_ms")) {
      props.timeout_ms = null;
    }
    const retryError = syncRetryInputs(props);
    if (retryError) return retryError;
    const connector = props.connector;
    if (!connector || typeof connector !== "object" || connector.id !== "http") {
      return { ok: true };
    }
    const snapshot = httpInspectorSnapshot;
    if (!snapshot || snapshot.node !== selectedNode) {
      return { ok: false, field: "nodeId", error: "Select the HTTP node again before editing its request." };
    }
    const values = httpInspectorValues();
    const changed = Object.keys(values).filter(function (key) { return values[key] !== snapshot.values[key]; });
    if (!changed.length) {
      if (snapshot.hasRequest) {
        connector.request = snapshot.request === undefined ? undefined : deepClone(snapshot.request);
      } else {
        delete connector.request;
      }
      return { ok: true };
    }
    const request = snapshot.request && typeof snapshot.request === "object" && !Array.isArray(snapshot.request)
      ? deepClone(snapshot.request) : {};
    for (const key of changed) {
      const value = key === "url" ? editedHttpUrl(values[key]) : values[key].trim();
      if (key === "method") {
        if (!value || value.length > 32 || !/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(value)) {
          return { ok: false, field: "nodeHttpMethod", error: "Method must be an HTTP token (1-32 characters). Use GET for the default method." };
        }
        request.method = value;
      } else if (key === "url") {
        if (HTTP_URL_LINE_BREAK.test(value)) return { ok: false, field: "nodeHttpUrl", error: HTTP_URL_HINTS.line_break };
        request.url = value;
      } else if (key === "timeout_ms") {
        const timeout = exactIntegerInput(values[key]);
        if (timeout === null) {
          return { ok: false, field: "nodeHttpTimeout", error: "HTTP timeout must be a non-negative integer no greater than 9007199254740991. Enter 0 for the runtime default." };
        }
        request.timeout_ms = timeout;
      } else {
        const parsed = parseJsonInput(value, key === "headers" ? "Headers JSON" : "Body JSON");
        const field = key === "headers" ? "nodeHttpHeaders" : "nodeHttpBody";
        if (!parsed.ok) return { ok: false, field, error: parsed.error };
        if (!parsed.hasValue) {
          return { ok: false, field, error: key === "headers"
            ? "Headers JSON is empty. Enter {} to clear literal headers."
            : "Body JSON is empty. Enter null to send no body." };
        }
        if (key === "headers" && (!parsed.value || typeof parsed.value !== "object" || Array.isArray(parsed.value))) {
          return { ok: false, field, error: "Headers JSON must be an object." };
        }
        request[key] = parsed.value;
      }
    }
    if (typeof request.url !== "string" || !/^https?:\/\/[^/?#\s]+/.test(request.url)) {
      const issue = httpUrlIssue(request.url, request);
      const error = issue === "scheme_case" || issue === "non_text"
        ? HTTP_URL_HINTS[issue] : "Set an HTTP(S) URL to configure this request.";
      return { ok: false, field: "nodeHttpUrl", error };
    }
    connector.request = request;
    return { ok: true };
  }

  function syncRetryInputs(props) {
    const state = retryInspectorState(props);
    if (!state.editable) return;
    const retry = state.visual || Object.create(null);
    for (const [key, input] of [["max_attempts", els.nodeRetryMax], ["backoff_ms", els.nodeRetryBackoff]]) {
      const previous = retryInspectorValue(retry, state.source, key);
      const text = String(input.value);
      const unchanged = text === integerFieldText(previous);
      if (unchanged && previous == null) continue;
      if (text === "" && !unchanged) {
        retry[key] = null;
        continue;
      }
      // Validate untouched graph values in their original type, not their textbox
      // rendering (e.g. [1] also displays as "1"). Preserve existing large counts.
      const value = unchanged && Number.isInteger(previous) && previous >= 0 ? previous
        : graphInteger(unchanged ? previous : text);
      if (key === "max_attempts" && value === null) {
        return { ok: false, field: "nodeRetryMax", error: "Retry attempts must be a non-negative integer no greater than 9007199254740991." };
      }
      if (key === "backoff_ms" && (value === null || value > 60000)) {
        return { ok: false, field: "nodeRetryBackoff", error: "Retry backoff must be an integer between 0 and 60000 ms." };
      }
      if (!unchanged) retry[key] = value;
    }
    if (Object.keys(retry).length) {
      props.retry = retry;
      if (state.first) props.declare_retry = true;
    }
  }

  function exactIntegerInput(value) {
    const text = String(value);
    if (text.length > 256) return null;
    const match = /^(-?)(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:[eE]([+-]?\d+))?$/.exec(text);
    if (!match) return null;
    const fraction = match[3] === undefined ? (match[4] || "") : match[3];
    let digits = ((match[2] || "") + fraction).replace(/^0+/, "");
    if (!digits) return 0;
    if (match[1]) return null;
    const exponent = match[5] === undefined ? 0 : Number(match[5]);
    if (!Number.isSafeInteger(exponent)) return null;
    const scale = exponent - fraction.length;
    if (scale < 0) {
      const cut = -scale;
      if (cut >= digits.length || /[1-9]/.test(digits.slice(-cut))) return null;
      digits = digits.slice(0, -cut);
    } else if (scale > 0) {
      if (digits.length + scale > 16) return null;
      digits += "0".repeat(scale);
    }
    const maximum = "9007199254740991";
    if (digits.length > maximum.length || (digits.length === maximum.length && digits > maximum)) return null;
    return Number(digits);
  }

  function assertSafeParsedNumbers(value) {
    const pending = [value];
    while (pending.length) {
      const item = pending.pop();
      if (typeof item === "number") {
        if (!Number.isFinite(item) || (Number.isInteger(item) && !Number.isSafeInteger(item))) {
          throw new DraftPrecisionError();
        }
      } else if (item && typeof item === "object") {
        Object.keys(item).forEach(function (key) { pending.push(item[key]); });
      }
    }
  }

  // Compare decimal values without converting their significant digits to a
  // Number. Also retain the JSON spelling's integer/float distinction, which
  // affects consumers such as Python's JSON decoder.
  function jsonNumberSignature(token) {
    const match = /^(-?)(0|[1-9]\d*)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/.exec(token);
    if (!match) return null;
    const fraction = match[3] || "";
    const digits = (match[2] + fraction).replace(/^0+/, "");
    const isFloat = /[.eE]/.test(token);
    if (!digits) return (isFloat ? "f:" : "i:") + "0";
    const exponent = Number(match[4] || "0");
    if (!Number.isSafeInteger(exponent)) return null;
    let end = digits.length;
    while (digits[end - 1] === "0") end -= 1;
    const trimmed = digits.slice(0, end);
    const scale = exponent - fraction.length + digits.length - end;
    if (!Number.isSafeInteger(scale)) return null;
    return (isFloat ? "f:" : "i:") + match[1] + trimmed + "e" + scale;
  }

  function parseDraftJson(text) {
    let precisionLost = false;
    const parsed = parseUniqueJson(text, function (token) {
      const value = Number(token);
      const signature = jsonNumberSignature(token);
      if (!Number.isFinite(value) || signature === null || signature !== jsonNumberSignature(JSON.stringify(value))) {
        precisionLost = true;
      }
    });
    if (precisionLost) throw new DraftPrecisionError();
    return parsed;
  }

  function parseJsonInput(text, label) {
    const trimmed = String(text || "").trim();
    if (!trimmed) {
      return { ok: true, hasValue: false };
    }
    try {
      return { ok: true, hasValue: true, value: parseDraftJson(trimmed) };
    } catch (error) {
      if (error instanceof DraftPrecisionError) {
        return { ok: false, error: PRECISION_WARNING };
      }
      if (error instanceof DraftDuplicateKeyError) {
        return { ok: false, error: label + " repeats a field name. Keep one declaration per field." };
      }
      return { ok: false, error: label + " must be valid JSON." };
    }
  }

  function stringifyJsonInput(value) {
    return JSON.stringify(value, null, 2);
  }

  function saveGraph() {
    if (captureLateInspectorEdit() && pendingInspectorEdits.has(selectedNode)) {
      setStatus("Invalid DSL", "invalid");
      return;
    }
    let sourceWorkflow = null;
    try {
      if (currentWorkflowDsl) {
        sourceWorkflow = workflowDslFromGraph({ allowNodeSetMismatch: true, rememberInvalid: true });
      } else {
        const syncResult = syncInspectorToSelectedNode();
        if (!syncResult.ok) {
          rememberInvalidInspectorEdits(syncResult);
          throw new Error(syncResult.error);
        }
      }
    } catch (error) {
      renderValidation([error.message]);
      setStatus("Invalid DSL", "invalid");
      return;
    }
    if (validateGraph({ allowSourceIdentityMismatch: true }).length) {
      return;
    }
    const serialized = graph.serialize();
    serialized.nodes.forEach(function (node) {
      const liveNode = getNodeByGraphId(node.id);
      // LiteGraph omits type-default titles; write-back requires actual text.
      if (liveNode) node.title = liveNode.title;
    });
    const graphJson = Object.assign({}, serialized, {
      version: GRAPH_VERSION,
      workflow: currentWorkflow,
      extra: Object.assign(
        Object.create(null),
        serialized.extra || {},
        { truth_source: "workflow_dsl" },
        sourceWorkflow ? { source_workflow: sourceWorkflow } : {}
      ),
    });
    downloadJson(graphJson, (currentWorkflow.name || "workflow") + ".litegraph.json");
    markGraphDraftReference(false);
    const wiringIssue = graphWiringIssue(sourceWorkflow, currentLinks());
    if (sourceWorkflow && !graphNodeSetMatches(sourceWorkflow)) {
      renderValidation(["Graph saved for recovery. Restore the original nodes before write-back or saving DSL."]);
      setStatus("Graph saved (node mismatch)", "idle");
    } else if (sourceWorkflow && graphNodeTypeMismatches(sourceWorkflow).length) {
      renderValidation(["Graph saved for recovery. Restore the original node types before write-back or saving DSL."]);
      setStatus("Graph saved (type mismatch)", "idle");
    } else if (sourceWorkflow && graphConnectorMismatches(sourceWorkflow).length) {
      renderValidation(["Graph saved for recovery. Restore the source connector identity before checking or saving DSL."]);
      setStatus("Graph saved (connector mismatch)", "idle");
    } else if (sourceWorkflow && graphHttpRequestMismatches(sourceWorkflow).length) {
      renderValidation(["Graph saved for recovery. Restore the source HTTP request before checking or saving DSL."]);
      setStatus("Graph saved (HTTP request mismatch)", "idle");
    } else if (sourceWorkflow && graphHttpMetadataIssues(sourceWorkflow).length) {
      renderValidation(["Graph saved for recovery. Correct the HTTP request field type before saving DSL."]);
      setStatus("Graph saved (HTTP field type)", "idle");
    } else if (sourceWorkflow && graphHttpPolicyMismatches(sourceWorkflow).length) {
      renderValidation(["Graph saved for recovery. Correct response_mode or allowed_origins in the graph JSON and reload before saving DSL."]);
      setStatus("Graph saved (HTTP policy invalid)", "idle");
    } else if (wiringIssue === PORT_MISMATCH) {
      renderValidation(["Graph saved for recovery. Reconnect the link to its ports before saving DSL."]);
      setStatus("Graph saved (wiring mismatch)", "idle");
    } else if (wiringIssue === BRANCH_MISMATCH) {
      renderValidation(["Graph saved for recovery. Restore the original links before write-back or saving DSL."]);
      setStatus("Graph saved (topology mismatch)", "idle");
    } else {
      const repairs = sourceWorkflow ? requestRepairs() : [];
      refreshRequestRepairs(repairs);
      if (repairs.some(item => item.kind === "mappings")) {
        renderValidation(["Graph saved with different HTTP input mappings than the embedded DSL. Review the affected node before sharing both downloads."]);
        setStatus("Graph saved (mapping difference)", "idle");
      } else if (sourceWorkflow && exportedConnectorsDiffer(graphJson, sourceWorkflow)) {
        renderValidation(["Graph saved for recovery. Its connector configuration differs from the embedded DSL. "
          + (repairs.some(item => item.kind === "connector") ? "Review the difference before sharing both downloads."
            : "No connector repair is available here. Reopen the intended source DSL and save a matching graph.")]);
        setStatus("Graph saved (connector difference)", "idle");
      } else {
        const copy = sourceWorkflow && graphWithoutUnusedRetries(graphJson, sourceWorkflow);
        if (copy) {
          renderValidation(["Recovery graph saved. Some retry fields in it are not used: those nodes inherit the workflow defaults. "
            + "Download a separate copy without the unused fields. Your draft and DSL stay unchanged."]);
          retryReviewCopy = copy;
          els.downloadRetryCopy.hidden = false;
          setStatus("Graph saved (unused retry fields)", "idle");
        } else {
          setStatus("Graph saved", "valid");
        }
      }
    }
  }

  function exportedConnectorsDiffer(graphJson, workflow) {
    // Compare the actual handoff, even when no automatic repair is available.
    const byId = new Map(workflow.nodes.map(node => [node.id, node.connector ?? null]));
    return graphJson.nodes.some(({properties}) =>
      !sameJsonField(properties.connector ?? null, byId.get(properties.workflow_node_id)));
  }

  function graphWithoutUnusedRetries(graphJson, workflow) {
    // The embedded DSL already includes all active edits. Only remove named
    // overrides when the entire saved node policy is absent or null.
    const inheriting = new Set(workflow.nodes.filter(n => n.retry == null).map(n => n.id));
    let copy = null;
    graphJson.nodes.forEach(({properties}, i) => {
      if (!inheriting.has(properties.workflow_node_id) || !plainObject(properties.retry)) return;
      for (const field of ["max_attempts", "backoff_ms"]) {
        if (properties.retry[field] == null) continue;
        // Snapshot this download, including layout, without editing the live graph.
        if (!copy) copy = deepClone(graphJson);
        delete copy.nodes[i].properties.retry[field];
      }
    });
    return copy;
  }

  function exportHttpDraft() {
    const workflow = workflowFromEditor(true);
    if (!workflow) return;
    downloadJson(workflow, (currentWorkflow.name || "workflow") + ".draft.json");
    setStatus("Recovery draft exported", "idle");
  }

  async function saveWorkflow() {
    const workflow = workflowFromEditor();
    if (!workflow) return;
    const operation = beginWorkflowValidation();
    const validation = await requestWorkflowValidation(workflow, operation);
    if (!ownsWorkflowValidation(operation)) return;
    if (validation === false) return;
    downloadJson(workflow, (currentWorkflow.name || "workflow") + ".workflow.json");
    renderDslHandoff(workflow, true, Boolean(validation));
  }

  async function validateCurrentWorkflow() {
    const workflow = workflowFromEditor();
    if (!workflow) return;
    const operation = beginWorkflowValidation();
    const validation = await requestWorkflowValidation(workflow, operation);
    if (!ownsWorkflowValidation(operation)) return;
    if (validation === false) return;
    renderDslHandoff(workflow, false, Boolean(validation));
  }

  function renderDslHandoff(workflow, saved, compilerChecked) {
    // Use exactly the DSL whose check (and optional download) just completed.
    // Structural validation is independent of the user's input/preflight.
    renderValidation(compilerChecked ? [] : [saved
      ? "DSL saved after local checks only. Run skill2workflow validate FILE --format json on the downloaded DSL before publishing."
      : "Full compiler validation is unavailable. Start skill2workflow ui, or save the DSL and run skill2workflow validate FILE --format json."]);
    let label = compilerChecked ? (saved ? "DSL saved" : "Workflow valid") : (saved ? "DSL saved (local checks)" : "Local checks only");
    let state = compilerChecked ? "valid" : "idle";
    const requests = workflow.nodes.filter(node => node.type === "tool_call" && ["http", "http_assert"].includes(node.connector?.id));
    if (requests.length) {
      const needsUrl = requests.some(({connector}) => httpUrlIssue(connector.request?.url, connector.request));
      const guidance = compilerChecked
        ? "DSL validation does not check HTTP readiness. Open HTTP checks to review request configuration, mappings and test input."
        : "For HTTP readiness, run skill2workflow preflight FILE --http-request-checks --format text on the saved DSL. Add --input INPUT_JSON for non-secret test input.";
      setInspectorNote(els.httpValidationHandoff, (needsUrl ? "An HTTP URL in this draft needs review. " : "") + guidance);
      if (els.openHttpChecks) els.openHttpChecks.hidden = !compilerChecked;
      if (compilerChecked && needsUrl) {
        label = (saved ? "DSL saved" : "DSL valid") + " (review HTTP URL)";
        state = "idle";
      }
    }
    setStatus(label, state);
  }

  function workflowFromEditor(preserveHttpDraft = false) {
    captureLateInspectorEdit();
    const graphErrors = validateGraph();
    if (graphErrors.length) return null;
    if (!currentWorkflowDsl) {
      renderValidation(["Load Workflow DSL or a LiteGraph JSON with embedded source workflow before saving DSL."]);
      setStatus("No source DSL", "invalid");
      return null;
    }
    let workflow;
    try {
      workflow = workflowDslFromGraph({ rememberInvalid: true });
    } catch (error) {
      renderValidation([error.message]);
      setStatus("Invalid DSL", "invalid");
      return null;
    }
    const workflowErrors = validateWorkflowDsl(workflow, preserveHttpDraft);
    if (workflowErrors.length) {
      renderValidation(workflowErrors);
      setStatus("Invalid DSL", "invalid");
      return null;
    }
    return workflow;
  }

  function invalidateWorkflowValidation() {
    workflowValidationRevision++;
    if (workflowValidationController) workflowValidationController.abort();
    workflowValidationController = null;
  }

  function beginWorkflowValidation() {
    invalidateWorkflowValidation();
    const operation = { revision: workflowValidationRevision, snapshot: compileDraftSnapshot() };
    workflowValidationController = new AbortController();
    operation.controller = workflowValidationController;
    operation.signal = workflowValidationController.signal;
    setStatus("Validating DSL", "idle");
    return operation;
  }

  function ownsWorkflowValidation(operation) {
    if (operation.revision !== workflowValidationRevision) return false;
    if (captureLateInspectorEdit()) {
      if (!pendingInspectorEdits.size) setStatus("Draft changed; validate again", "idle");
      return false;
    }
    if (compileDraftSnapshot() !== operation.snapshot || pendingInspectorEdits.size) {
      invalidateWorkflowValidation();
      setStatus("Draft changed; validate again", "idle");
      return false;
    }
    return true;
  }

  async function requestWorkflowValidation(workflow, operation) {
    let deadline;
    try {
      deadline = localRequestDeadline(operation.controller);
      const response = await deadline.wait(window.skill2workflowEditorHelper.post(WORKFLOW_VALIDATION_URL, {
        signal: operation.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ workflow: workflow }),
      }));
      if (!ownsWorkflowValidation(operation)) return false;
      if (!response) return null;
      if (helperRouteUnsupported(response.status)) {
        if (response.body) cancelResponseStream(response.body);
        return null;
      }
      if (!response.ok) {
        throw new Error("local Workflow DSL validation is unavailable");
      }
      const validation = parseWorkflowValidationResponse(JSON.parse(await deadline.wait(
        readBoundedUtf8Response(response, MAX_WORKFLOW_VALIDATION_RESPONSE_BYTES, operation.signal))), workflow);
      if (!ownsWorkflowValidation(operation)) return false;
      if (!validation.valid) {
        renderWorkflowValidationErrors(validation);
        return false;
      }
      return validation;
    } catch (_error) {
      if (!ownsWorkflowValidation(operation)) return false;
      renderValidation([deadline && deadline.timedOut
        ? "Workflow DSL validation timed out. No DSL was saved by this attempt; retry with skill2workflow ui or use the CLI validate command."
        : "Could not validate Workflow DSL. Retry with skill2workflow ui or use the CLI validate command."]);
      setStatus("DSL validation failed", "invalid");
      return false;
    } finally {
      if (deadline) deadline.close();
      if (operation.revision === workflowValidationRevision) workflowValidationController = null;
    }
  }

  function parseWorkflowValidationResponse(payload, workflow) {
    if (!plainObject(payload)
      || Object.keys(payload).length !== 5
      || payload.schema_version !== WORKFLOW_VALIDATION_SCHEMA_VERSION
      || typeof payload.valid !== "boolean"
      || !Number.isSafeInteger(payload.error_count)
      || payload.error_count < 0
      || payload.error_count > MAX_WORKFLOW_VALIDATION_ERROR_COUNT
      || !Array.isArray(payload.errors)
      || payload.errors.length > MAX_WORKFLOW_VALIDATION_ERRORS
      || typeof payload.truncated !== "boolean") {
      throw new Error("local Workflow DSL validation returned an invalid response");
    }
    if (payload.valid !== (payload.error_count === 0)
      || payload.errors.length > payload.error_count
      || payload.truncated !== (payload.error_count > payload.errors.length)) {
      throw new Error("local Workflow DSL validation returned an invalid response");
    }
    payload.errors.forEach(function (error) {
      const errorKeys = plainObject(error) ? Object.keys(error) : [];
      if (!plainObject(error)
        || !errorKeys.includes("code")
        || errorKeys.length > 2
        || errorKeys.some(function (key) { return key !== "code" && key !== "node_index"; })
        || typeof error.code !== "string"
        || !/^[a-z0-9_]{1,64}$/.test(error.code)
        || (Object.prototype.hasOwnProperty.call(error, "node_index")
          && (!Number.isSafeInteger(error.node_index)
            || error.node_index < 0
            || error.node_index > MAX_WORKFLOW_VALIDATION_NODE_INDEX
            || !Array.isArray(workflow.nodes)
            || error.node_index >= workflow.nodes.length))) {
        throw new Error("local Workflow DSL validation returned an invalid response");
      }
    });
    return payload;
  }

  function renderWorkflowValidationErrors(validation) {
    const errors = validation.errors.map(function (error) {
      const location = Object.prototype.hasOwnProperty.call(error, "node_index")
        ? " node " + (error.node_index + 1)
        : "";
      const message = KNOWN_WORKFLOW_VALIDATION_CODES.has(error.code)
        ? error.code.replace(/_/g, " ")
        : "unrecognized validation issue; use CLI validate for details";
      return "Workflow DSL" + location + ": " + message + ".";
    });
    if (validation.truncated) {
      errors.push("Workflow DSL: additional validation errors were omitted from this bounded response.");
    }
    renderValidation(errors);
    setStatus("Invalid DSL", "invalid");
  }

  function graphNodeSetMatches(workflow) {
    const sourceIds = new Set(workflow.nodes.map(function (node) { return node.id; }));
    const graphIds = new Set(graph._nodes.map(function (node) {
      return node.properties && node.properties.workflow_node_id;
    }));
    return sourceIds.size === workflow.nodes.length && graphIds.size === graph._nodes.length
      && sourceIds.size === graphIds.size
      && Array.from(sourceIds).every(function (id) { return graphIds.has(id); });
  }

  function graphNodeTypeMatches(source, node) {
    const expected = source.type || "step";
    return typeof expected === "string" && node.type === "skill2workflow/" + expected
      && node.properties && node.properties.node_type === expected;
  }

  function graphNodeTypeMismatches(workflow) {
    const sourceNodes = new Map(workflow.nodes.map(function (node) { return [node.id, node]; }));
    return graph._nodes.filter(function (node) {
      const id = node.properties && node.properties.workflow_node_id;
      const source = sourceNodes.get(id);
      return source && !graphNodeTypeMatches(source, node);
    });
  }

  function graphConnectorMatches(source, node) {
    const original = source.connector;
    const visual = node.properties && node.properties.connector;
    if (original == null && visual == null) return true;
    if (!plainObject(original) || !plainObject(visual)) return false;
    return original.id === visual.id && original.kind === visual.kind;
  }

  function graphConnectorMismatches(workflow) {
    const sourceNodes = new Map(workflow.nodes.map(function (node) { return [node.id, node]; }));
    return graph._nodes.filter(function (node) {
      const id = node.properties && node.properties.workflow_node_id;
      const source = sourceNodes.get(id);
      return source && !graphConnectorMatches(source, node);
    });
  }

  function graphHttpRequestVisible(source, node) {
    if (!graphConnectorMatches(source, node) || !plainObject(source.connector) || source.connector.id !== "http") return true;
    const original = source.connector.request;
    if (!plainObject(original)) return true;
    const visual = node.properties.connector.request;
    if (!plainObject(visual)) return false;
    return Object.keys(original).every(key => hasRequestField(visual, key));
  }

  function hasRequestField(request, key) {
    return request && Object.prototype.hasOwnProperty.call(request, key) && request[key] !== undefined;
  }

  function sameJsonField(left, right) {
    const pairs = [[left, right]];
    while (pairs.length) {
      const [a, b] = pairs.pop();
      if (Object.is(a, b)) continue;
      if (!a || !b || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
      const keys = Object.keys(a);
      if (keys.length !== Object.keys(b).length) return false;
      for (const key of keys) {
        if (!Object.prototype.hasOwnProperty.call(b, key)) return false;
        pairs.push([a[key], b[key]]);
      }
    }
    return true;
  }

  function httpMetadataIssue(source, node) {
    if (!graphConnectorMatches(source, node) || !plainObject(source.connector) || source.connector.id !== "http") return "";
    return httpMetadataFieldError(source.connector.request, node.properties.connector.request);
  }

  function httpMetadataFieldError(original, visual) {
    if (!plainObject(visual)) return "";
    for (const key of ["method", "url", "headers"]) {
      if (!hasRequestField(visual, key)) continue;
      if (key === "headers" ? plainObject(visual[key]) : typeof visual[key] === "string") continue;
      if (plainObject(original) && hasRequestField(original, key) && sameJsonField(original[key], visual[key])) continue;
      const expected = key === "headers" ? "an object" : "a string";
      return "HTTP connector.request." + key + " must be " + expected + " when changed. Save Graph retains the visual draft.";
    }
    return "";
  }

  function graphHttpMetadataIssues(workflow) {
    const sources = new Map(workflow.nodes.map(node => [node.id, node]));
    const issues = [];
    for (const node of graph._nodes) {
      const source = node.properties && sources.get(node.properties.workflow_node_id);
      const message = source && httpMetadataIssue(source, node);
      if (message) issues.push({node, message});
    }
    return issues;
  }

  function graphHttpRequestMismatches(workflow) {
    const sourceNodes = new Map(workflow.nodes.map(function (node) { return [node.id, node]; }));
    return graph._nodes.filter(function (node) {
      const id = node.properties && node.properties.workflow_node_id;
      const source = sourceNodes.get(id);
      return source && !graphHttpRequestVisible(source, node);
    });
  }

  function graphHttpPolicyValid(source, node) {
    if (!graphConnectorMatches(source, node) || !plainObject(source.connector) || source.connector.id !== "http") return true;
    const request = node.properties.connector.request;
    if (!plainObject(request)) return true;
    return (!Object.prototype.hasOwnProperty.call(request, "response_mode")
        || request.response_mode === "full" || request.response_mode === "metadata")
      && (!Object.prototype.hasOwnProperty.call(request, "allowed_origins") || Array.isArray(request.allowed_origins));
  }

  function graphHttpPolicyMismatches(workflow) {
    const sourceNodes = new Map(workflow.nodes.map(function (node) { return [node.id, node]; }));
    return graph._nodes.filter(function (node) {
      const id = node.properties && node.properties.workflow_node_id;
      const source = sourceNodes.get(id);
      return source && !graphHttpPolicyValid(source, node);
    });
  }

  function workflowDslFromGraph(options) {
    if (pendingInspectorEdits.size) {
      throw new Error(PENDING_EDIT_MESSAGE);
    }
    if ((!options || !options.allowNodeSetMismatch) && graphNodeTypeMismatches(currentWorkflowDsl).length) {
      throw new Error("Graph node type does not match Workflow DSL. Restore the original type before checking or saving DSL; Save Graph retains the visual draft.");
    }
    if ((!options || !options.allowNodeSetMismatch) && graphConnectorMismatches(currentWorkflowDsl).length) {
      throw new Error("Graph connector identity does not match Workflow DSL. Restore the source connector before checking or saving DSL; Save Graph retains the visual draft.");
    }
    if ((!options || !options.allowNodeSetMismatch) && graphHttpRequestMismatches(currentWorkflowDsl).length) {
      throw new Error("Graph HTTP request omits fields from the source DSL. Restore the request before checking or saving DSL; Save Graph retains the visual draft.");
    }
    if ((!options || !options.allowNodeSetMismatch) && graphHttpPolicyMismatches(currentWorkflowDsl).length) {
      throw new Error("Graph HTTP policy has invalid response_mode or allowed_origins. Save Graph, correct the graph JSON, and reload before saving DSL.");
    }
    const syncResult = syncInspectorToSelectedNode();
    if (!syncResult.ok) {
      if (options && options.rememberInvalid) rememberInvalidInspectorEdits(syncResult);
      throw new Error(syncResult.error);
    }
    const workflow = deepClone(currentWorkflowDsl);
    const graphNodeByWorkflowId = new Map();
    graph._nodes.forEach(function (node) {
      if (node.properties && node.properties.workflow_node_id) {
        graphNodeByWorkflowId.set(node.properties.workflow_node_id, node);
      }
    });
    if ((!options || !options.allowNodeSetMismatch) && !graphNodeSetMatches(workflow)) {
      throw new Error("Graph node set does not match Workflow DSL. Restore the original nodes before checking or saving DSL; Save Graph retains the visual draft.");
    }
    workflow.nodes.forEach(function (node) {
      const graphNode = graphNodeByWorkflowId.get(node.id);
      if (!graphNode || !graphNodeTypeMatches(node, graphNode) || !graphConnectorMatches(node, graphNode)
          || !graphHttpRequestVisible(node, graphNode) || !graphHttpPolicyValid(node, graphNode)) {
        return;
      }
      const issue = httpMetadataIssue(node, graphNode);
      if (issue) {
        if (options && options.allowNodeSetMismatch) return;
        throw new Error(issue);
      }
      node.title = graphNode.title || node.title;
      const description = graphNode.properties && graphNode.properties.description ? graphNode.properties.description : "";
      if (description || Object.prototype.hasOwnProperty.call(node, "description")) {
        node.description = description;
      }
      applyAuthoringProperties(node, graphNode.properties || {});
    });
    return workflow;
  }

  function applyAuthoringProperties(node, props) {
    applyNodeTimeoutProperties(node, props.timeout_ms);
    applyActionProperties(node, props.action);
    applyRetryProperties(node, props.retry, props.declare_retry === true);
    applyConnectorProperties(node, props.connector);
  }

  function applyNodeTimeoutProperties(node, graphTimeout) {
    if (graphTimeout === undefined) {
      return;
    }
    if (graphTimeout === null) {
      delete node.timeout_ms;
      return;
    }
    const timeout = graphInteger(graphTimeout);
    if (timeout === null || timeout > 86400000) {
      throw new Error(node.id + " timeout_ms must be an integer between 0 and 86400000.");
    }
    node.timeout_ms = timeout;
  }

  function applyActionProperties(node, graphAction) {
    if (!node.action || !graphAction) {
      return;
    }
    if (graphAction.kind !== node.action.kind) {
      throw new Error(node.id + " action kind cannot be changed.");
    }
    for (const key of ["prompt", "instruction"]) {
      if (!Object.prototype.hasOwnProperty.call(graphAction, key)) continue;
      if (Object.prototype.hasOwnProperty.call(node.action, key)) {
        if (!sameJsonField(node.action[key], graphAction[key])) node.action[key] = String(graphAction[key] || "");
      } else if (key === canonicalActionTextKey(node.action.kind)) {
        if (typeof graphAction[key] !== "string") throw new Error("A new action " + key + " must be text. Edit the field before saving DSL.");
        node.action[key] = graphAction[key];
      }
    }
  }

  function applyRetryProperties(node, graphRetry, declare) {
    const creating = node.retry == null;
    if (graphRetry == null || (creating && (!declare || node.type !== "tool_call"))) return;
    const retry = creating ? {} : node.retry;
    if (!plainObject(retry) || !plainObject(graphRetry)) throw new Error(node.id + " retry must remain an object.");
    if (graphRetry.max_attempts === null) {
      if (retry.max_attempts != null) delete retry.max_attempts;
    } else if (graphRetry.max_attempts !== undefined
        && !(Number.isInteger(retry.max_attempts) && retry.max_attempts >= 0
             && graphRetry.max_attempts === retry.max_attempts)) {
      const maxAttempts = graphInteger(graphRetry.max_attempts);
      if (maxAttempts === null) {
        throw new Error(node.id + " retry.max_attempts must be a non-negative integer.");
      }
      retry.max_attempts = maxAttempts;
    }
    if (graphRetry.backoff_ms === null) {
      if (retry.backoff_ms != null) delete retry.backoff_ms;
    } else if (graphRetry.backoff_ms !== undefined) {
      const backoffMs = graphInteger(graphRetry.backoff_ms);
      if (backoffMs === null || backoffMs > 60000) {
        throw new Error(node.id + " retry.backoff_ms must be an integer between 0 and 60000.");
      }
      retry.backoff_ms = backoffMs;
    }
    if (creating && Object.keys(retry).length) node.retry = retry;
  }

  function applyConnectorProperties(node, graphConnector, copyValue = deepClone) {
    if (!node.connector || !graphConnector) {
      return;
    }
    if (graphConnector.id !== node.connector.id || graphConnector.kind !== node.connector.kind) {
      throw new Error(node.id + " connector identity cannot be changed.");
    }
    if (node.connector.id !== "http" || !graphConnector.request) {
      return;
    }
    node.connector.request = node.connector.request && typeof node.connector.request === "object"
      ? node.connector.request
      : {};
    const request = graphConnector.request;
    // httpMetadataIssue admitted these edits. Leave unchanged legacy values
    // at the source rather than turning an array or null into executable text.
    if (typeof request.method === "string") node.connector.request.method = request.method;
    if (typeof request.url === "string") node.connector.request.url = request.url;
    if (plainObject(request.headers)) node.connector.request.headers = copyValue(request.headers);
    if (request.body !== undefined) node.connector.request.body = copyValue(request.body);
    if (request.timeout_ms !== undefined && !unchangedHttpTimeout(node.connector.request.timeout_ms, request.timeout_ms)) {
      const timeout = graphInteger(request.timeout_ms);
      if (timeout === null) {
        throw new Error(node.id + " connector.request.timeout_ms must be a non-negative integer.");
      }
      node.connector.request.timeout_ms = timeout;
    }
    if (Object.prototype.hasOwnProperty.call(request, "response_mode")) {
      if (request.response_mode !== "full" && request.response_mode !== "metadata") {
        throw new Error("HTTP connector request.response_mode must be full or metadata.");
      }
      node.connector.request.response_mode = request.response_mode;
    }
    if (Object.prototype.hasOwnProperty.call(request, "allowed_origins")) {
      if (!Array.isArray(request.allowed_origins)) {
        throw new Error("HTTP connector request.allowed_origins must be a list.");
      }
      node.connector.request.allowed_origins = copyValue(request.allowed_origins);
    }
  }

  function unchangedHttpTimeout(previous, value) {
    return (previous === null || ["boolean", "string", "number"].includes(typeof previous))
      && Object.is(previous, value);
  }

  function graphInteger(value) {
    return typeof value === "number" || typeof value === "string" ? exactIntegerInput(value) : null;
  }

  function validateWorkflowDsl(workflow, preserveHttpDraft = false) {
    const errors = [];
    if (!workflow || !Array.isArray(workflow.nodes) || !Array.isArray(workflow.edges)) {
      return ["Workflow DSL must contain nodes and edges arrays."];
    }
    const nodeIds = workflow.nodes.map(function (node) {
      return node.id;
    });
    const nodeIdSet = new Set(nodeIds);
    if (nodeIdSet.size !== nodeIds.length) {
      errors.push("Workflow node ids must be unique.");
    }
    if (!nodeIdSet.has(workflow.entry)) {
      errors.push("Workflow entry must reference an existing node.");
    }
    if (!workflow.nodes.some(function (node) { return node.type === "end"; })) {
      errors.push("Workflow must contain at least one end node.");
    }
    if (!sameBranchCounts(workflowBranchCounts(workflow), graphBranchCounts(currentLinks()))) {
      errors.push("Graph topology does not match Workflow DSL.");
    }
    const sourceNodes = new Map(currentWorkflowDsl && Array.isArray(currentWorkflowDsl.nodes)
      ? currentWorkflowDsl.nodes.map(node => [node.id, node]) : []);
    workflow.nodes.forEach(function (node) {
      if (node.timeout_ms !== undefined) {
        const nodeTimeout = node.timeout_ms;
        if (!Number.isInteger(nodeTimeout) || nodeTimeout < 0 || nodeTimeout > 86400000) {
          errors.push(node.id + " timeout_ms must be an integer between 0 and 86400000.");
        }
      }
      if (TERMINAL_TYPES.has(node.type)) {
        if (node.on_success || node.on_failure) {
          errors.push(node.id + " is terminal and must not define transitions.");
        }
        return;
      }
      if (node.type === "decision") {
        if (workflow.schema_version !== "0.2.0" || !Array.isArray(node.branches) || !node.branches.length
            || !nodeIdSet.has(node.default) || node.on_success || node.on_failure || node.on_fallback || node.connector) {
          errors.push(node.id + " requires DSL 0.2 branches and a default destination.");
        }
        (Array.isArray(node.branches) ? node.branches : []).forEach(function (branch) {
          if (!plainObject(branch) || !plainObject(branch.when) || !nodeIdSet.has(branch.to)) {
            errors.push(node.id + " has an invalid decision branch.");
          }
        });
        return;
      }
      if (!node.on_success) {
        errors.push(node.id + " must define on_success.");
      }
      if (node.type === "human_gate" && !node.on_failure) {
        errors.push(node.id + " human_gate must define on_failure.");
      }
      if (node.type === "tool_call" && (!node.connector || !node.connector.id)) {
        errors.push(node.id + " tool_call must define connector.id.");
      }
      if (node.retry && node.retry.max_attempts != null) {
        const maxAttempts = node.retry.max_attempts;
        if (!Number.isInteger(maxAttempts) || maxAttempts < 0) {
          errors.push(node.id + " retry.max_attempts must be a non-negative integer.");
        }
      }
      if (node.retry && node.retry.backoff_ms != null) {
        const backoffMs = node.retry.backoff_ms;
        if (!Number.isInteger(backoffMs) || backoffMs < 0 || backoffMs > 60000) {
          errors.push(node.id + " retry.backoff_ms must be an integer between 0 and 60000.");
        }
      }
      if (node.connector && node.connector.id === "http" && node.connector.request) {
        const source = sourceNodes.get(node.id);
        const request = source && source.connector && source.connector.id === "http" && source.connector.request;
        const issue = httpMetadataFieldError(preserveHttpDraft ? request : undefined, node.connector.request);
        if (issue) errors.push(issue);
        if (node.connector.request.timeout_ms !== undefined) {
          const timeout = node.connector.request.timeout_ms;
          if ((!Number.isSafeInteger(timeout) || timeout < 0)
              && !(preserveHttpDraft && request && unchangedHttpTimeout(request.timeout_ms, timeout))) {
            errors.push(node.id + " connector.request.timeout_ms must be a non-negative integer.");
          }
        }
      }
      ["on_success", "on_failure"].forEach(function (key) {
        if (node[key] && !nodeIdSet.has(node[key])) {
          errors.push(node.id + "." + key + " references missing node " + node[key] + ".");
        }
      });
    });
    workflow.edges.forEach(function (edge) {
      if (!nodeIdSet.has(edge.from)) {
        errors.push(edge.id + ".from references missing node " + edge.from + ".");
      }
      if (!nodeIdSet.has(edge.to)) {
        errors.push(edge.id + ".to references missing node " + edge.to + ".");
      }
    });
    return errors;
  }

  function countBranch(counts, source, target, kind) {
    const key = JSON.stringify([source, target, kind]);
    counts.set(key, (counts.get(key) || 0) + 1);
  }

  function workflowBranchCounts(workflow, deriveWhenEmpty) {
    const edges = deriveWhenEmpty && (!Array.isArray(workflow.edges) || !workflow.edges.length)
      ? derivedEdges(workflow.nodes) : workflow.edges;
    const nodeById = new Map(workflow.nodes.map(function (node) { return [node.id, node]; }));
    const counts = new Map();
    for (const edge of edges) {
      const source = nodeById.get(edge.from) || {};
      const outputs = source.type === "decision" ? decisionOutputs(source) : nodeOutputs(Boolean(source.on_success), Boolean(source.on_failure), Boolean(source.on_fallback));
      const output = outputs[sourceSlotFor(edge, source)];
      countBranch(counts, edge.from, edge.to, output ? output.name : "success");
    }
    return counts;
  }

  function graphBranchCounts(links) {
    const graphNodeById = new Map();
    graph._nodes.forEach(function (node) {
      graphNodeById.set(node.id, node);
    });
    const counts = new Map();
    links.forEach(function (link) {
      const source = graphNodeById.get(link.origin_id);
      const target = graphNodeById.get(link.target_id);
      if (!source || !target || !source.properties || !target.properties) {
        return;
      }
      const output = source.outputs && source.outputs[link.origin_slot];
      const kind = flowLabel(output && output.name);
      countBranch(counts, source.properties.workflow_node_id, target.properties.workflow_node_id, kind);
    });
    return counts;
  }

  function flowLabel(label) {
    label = String(label || "").toLowerCase();
    return ["failure", "fallback", "default"].includes(label) || /^branch_[0-9]+$/.test(label) ? label : "success";
  }

  function sameBranchCounts(left, right) {
    if (left.size !== right.size) {
      return false;
    }
    for (const [branch, count] of left) {
      if (right.get(branch) !== count) {
        return false;
      }
    }
    return true;
  }

  function graphWiringIssue(workflow, links, edits = missingPortEdits(links)) {
    if (!edits || edits.length) return PORT_MISMATCH;
    if (workflow && Array.isArray(workflow.edges) && workflow.edges.every(plainObject)
        && graphNodeSetMatches(workflow)
        && !sameBranchCounts(workflowBranchCounts(workflow, true), graphBranchCounts(links))) return BRANCH_MISMATCH;
    return "";
  }

  function validBranchPort(node, port, slot) {
    if (node?.type === "skill2workflow/decision") {
      const branches = node.properties?.branches;
      if (Array.isArray(branches)) return port.name === (slot === branches.length ? "default" : "branch_" + slot)
        && slot <= branches.length;
      return port.name === "default" || port.name === "branch_" + slot;
    }
    return ["success", "failure", "fallback"].includes(port.name);
  }

  function missingPortEdits(links) {
    // The graph carries each wire three times: a row, a source output and a
    // target input. [] means they agree, null means guessing/overwriting
    // would be required. A nonempty plan has not changed any live port.
    const rows = new Map(links.map(link => [link.id, link]));
    if (rows.size !== links.length) return null;
    const origins = new Set(), targets = new Set();
    for (const node of graph._nodes) {
      const outputs = node.outputs ?? [], inputs = node.inputs ?? [];
      if (!Array.isArray(outputs) || !Array.isArray(inputs)) return null;
      for (const [slot, port] of outputs.entries()) {
        if (!plainObject(port) || !Array.isArray(port.links ?? [])) return null;
        for (const id of port.links ?? []) {
          const row = rows.get(id);
          if (!row || origins.has(id) || row.origin_id !== node.id || row.origin_slot !== slot
              || !validBranchPort(node, port, slot)) return null;
          origins.add(id);
        }
      }
      for (const [slot, port] of inputs.entries()) {
        if (!plainObject(port)) return null;
        const id = port.link;
        if (id == null) continue;
        const row = rows.get(id);
        if (!row || targets.has(id) || row.target_id !== node.id || row.target_slot !== slot) return null;
        targets.add(id);
      }
    }
    if (origins.size === rows.size && targets.size === rows.size) return [];

    const nodes = new Map(graph._nodes.map(node => [node.id, node]));
    const occupied = new Set(), outputLists = new Map(), edits = [];
    for (const row of links) {
      if (!Number.isInteger(row.origin_slot) || !Number.isInteger(row.target_slot)
          || row.origin_slot < 0 || row.target_slot < 0) return null;
      const output = nodes.get(row.origin_id)?.outputs?.[row.origin_slot];
      const input = nodes.get(row.target_id)?.inputs?.[row.target_slot];
      if (!output || !input || !validBranchPort(nodes.get(row.origin_id), output, row.origin_slot) || occupied.has(input)) return null;
      occupied.add(input);
      if (!origins.has(row.id)) {
        if (!outputLists.has(output)) outputLists.set(output, (output.links ?? []).slice());
        outputLists.get(output).push(row.id);
      }
      if (!targets.has(row.id)) edits.push({ port: input, key: "link", value: row.id });
    }
    for (const [port, value] of outputLists) edits.push({ port, key: "links", value });
    return edits;
  }

  function canReconnectPorts(workflow, links, edits) {
    if (!edits || !edits.length || !workflow || !Array.isArray(workflow.edges) || !workflow.edges.every(plainObject)
        || !graphNodeSetMatches(workflow) || graphNodeTypeMismatches(workflow).length || graphConnectorMismatches(workflow).length
        || links.length !== Object.keys(graph.links || {}).length) return false;
    // Check declared transitions as well as edge counts: a malformed source
    // must not authorize attaching a wire to a different execution branch.
    const sources = new Map(workflow.nodes.map(node => [node.id, node]));
    const nodes = new Map(graph._nodes.map(node => [node.id, node])), seen = new Set(), counts = new Map();
    if (new Set(graph._nodes.map(node => String(node.id))).size !== graph._nodes.length) return false;
    for (const row of links) {
      if (!(Number.isFinite(row.id) || (typeof row.id === "string" && row.id.length)) || seen.has(String(row.id))) return false;
      seen.add(String(row.id));
      const from = nodes.get(row.origin_id), to = nodes.get(row.target_id);
      const source = sources.get(from.properties.workflow_node_id);
      const output = from.outputs[row.origin_slot], input = to.inputs[row.target_slot];
      if (row.type !== "flow" || output.type !== "flow" || input.type !== "flow") return false;
      const branch = output.name;
      let destination = source["on_" + branch];
      if (source.type === "decision") {
        if (!Array.isArray(source.branches)) return false;
        const slot = row.origin_slot;
        const declared = decisionOutputs(source)[slot];
        if (!declared || branch !== declared.name) return false;
        destination = branch === "default" ? source.default : source.branches[slot]?.to;
      }
      if (TERMINAL_TYPES.has(source.type) || destination !== to.properties.workflow_node_id) return false;
      countBranch(counts, source.id, to.properties.workflow_node_id, branch);
    }
    return sameBranchCounts(workflowBranchCounts(workflow), counts);
  }

  function reconnectMissingPorts() {
    if (replacingDraft || !graph || !els.reconnectPorts || els.reconnectPorts.hidden) return;
    const links = currentLinks(), edits = missingPortEdits(links);
    if (!canReconnectPorts(currentWorkflowDsl, links, edits)) {
      validateGraph();
      return;
    }
    for (const {port, key, value} of edits) port[key] = value;
    if (inputReview) inputReview.invalidate();
    invalidateWorkflowValidation();
    invalidateDraftLoadsForEdit();
    const remaining = validateGraph();
    if (!remaining.length) setStatus("Ports reconnected", "idle");
    if (typeof els.validationList.focus === "function") els.validationList.focus();
  }

  function plainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function downloadJson(value, filename) {
    const blob = new Blob([JSON.stringify(value, null, 2)], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    link.click();
    URL.revokeObjectURL(link.href);
  }

  function deepClone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function cloneOrDefault(value, fallback) {
    if (value === undefined || value === null) {
      return fallback;
    }
    return deepClone(value);
  }

  function fitGraph() {
    if (!graph || !canvas || !graph._nodes.length || !canvas.ds) {
      return;
    }
    const bounds = graph._nodes.reduce(
      function (acc, node) {
        const pos = node.pos || [0, 0];
        const size = node.size || [260, 110];
        acc.minX = Math.min(acc.minX, pos[0]);
        acc.minY = Math.min(acc.minY, pos[1]);
        acc.maxX = Math.max(acc.maxX, pos[0] + size[0]);
        acc.maxY = Math.max(acc.maxY, pos[1] + size[1]);
        return acc;
      },
      { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity }
    );
    const width = els.canvas.clientWidth || 800;
    const height = els.canvas.clientHeight || 500;
    const graphWidth = Math.max(bounds.maxX - bounds.minX, 1);
    const graphHeight = Math.max(bounds.maxY - bounds.minY, 1);
    const scale = Math.min(1.2, Math.max(0.35, Math.min((width - 80) / graphWidth, (height - 80) / graphHeight)));
    canvas.ds.scale = scale;
    canvas.ds.offset = [40 - bounds.minX * scale, 40 - bounds.minY * scale];
    canvas.setDirty(true, true);
  }

  function resizeCanvas() {
    if (!els.canvas || !els.canvas.parentElement) {
      return;
    }
    const rect = els.canvas.parentElement.getBoundingClientRect();
    els.canvas.width = Math.max(1, Math.floor(rect.width));
    els.canvas.height = Math.max(1, Math.floor(rect.height));
    if (canvas && canvas.resize) {
      canvas.resize();
      canvas.setDirty(true, true);
    }
  }

  function setStatus(text, state) {
    els.status.textContent = text;
    els.status.className = "status-pill";
    if (state === "valid") {
      els.status.classList.add("status-valid");
    } else if (state === "invalid") {
      els.status.classList.add("status-invalid");
    } else {
      els.status.classList.add("status-idle");
    }
  }

  function titleForType(type) {
    return type
      .split("_")
      .map(function (part) {
        return part.charAt(0).toUpperCase() + part.slice(1);
      })
      .join(" ");
  }

  function defaultWorkflow() {
    return {
      schema_version: "0.1.0",
      workflow: {
        id: "workflow_embedded_approval",
        name: "embedded-approval",
        description: "Embedded approval example.",
        version: "0.1.0",
        status: "draft",
      },
      entry: "start",
      nodes: [
        { id: "start", type: "start", title: "Start", description: "Workflow entry point.", on_success: "draft" },
        {
          id: "draft",
          type: "step",
          title: "Draft workflow",
          description: "Create the workflow draft.",
          on_success: "review",
          on_failure: "failure",
        },
        {
          id: "review",
          type: "human_gate",
          title: "Ask user for approval",
          description: "Pause until the user approves the draft.",
          on_success: "publish",
          on_failure: "failure",
        },
        {
          id: "publish",
          type: "step",
          title: "Publish workflow",
          description: "Publish after approval.",
          on_success: "end",
          on_failure: "failure",
        },
        { id: "failure", type: "failure", title: "Failure", description: "Terminal failure node." },
        { id: "end", type: "end", title: "End", description: "Workflow completed." },
      ],
      edges: [
        { id: "edge_start_draft", from: "start", to: "draft", label: "next" },
        { id: "edge_draft_review", from: "draft", to: "review", label: "next" },
        { id: "edge_review_publish", from: "review", to: "publish", label: "next" },
        { id: "edge_publish_end", from: "publish", to: "end", label: "next" },
        { id: "edge_draft_failure", from: "draft", to: "failure", label: "failure" },
        { id: "edge_review_failure", from: "review", to: "failure", label: "failure" },
        { id: "edge_publish_failure", from: "publish", to: "failure", label: "failure" },
      ],
    };
  }
})();
