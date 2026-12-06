(function () {
  const loopback = new Set(["127.0.0.1", "localhost", "[::1]"]);
  const paths = new Set(["/api/v1/skill-compiles", "/api/v1/workflow-validations", "/api/v1/draft-input-preflights"]);

  // A static preview serves the same JS as the installed editor. Never use a
  // private document to find out which server is listening (even on localhost).
  async function post(path, {body, headers, signal}) {
    if (!paths.has(path)) throw new Error("Unknown editor helper");
    const {protocol, hostname} = window.location;
    if (!["http:", "https:"].includes(protocol) || !loopback.has(hostname)) return null;
    const options = {mode: "same-origin", credentials: "omit", cache: "no-store",
      referrerPolicy: "no-referrer", redirect: "error", signal};
    const page = await fetch("/web/index.html", {...options, method: "HEAD"});
    if (signal?.aborted) throw new Error("Editor check cancelled");
    if ([404, 405, 501].includes(page.status)) return null;
    if (page.status !== 200) throw new Error("Editor helper discovery unavailable");
    if (page.headers.get("X-Skill2workflow-Editor-Helpers") !== "local-v1") return null;
    return fetch(path, {...options, method: "POST", headers, body});
  }
  window.skill2workflowEditorHelper = {post};
})();
