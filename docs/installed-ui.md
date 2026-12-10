# Installed workspace

Start the workspace from the Python environment containing the installed wheel.

```sh
skill2workflow ui --port 4173
```

Open **http://127.0.0.1:4173/web/**. The wheel includes the Preact application,
Dagre layout engine, stylesheets, license notices and example workflows.
Compilation, validation, preflight and graph conversion run in the local Python
process. A browser and the installed Python environment are sufficient for this
mode.

## Author a workflow

1. Choose **Load example** or **Open DSL or SKILL.md**. The file picker accepts
   a Workflow DSL document, an exported LiteGraph document or a Markdown Skill.
   An import that would replace an edited workflow requires **Replace draft**.
   For rejected graph edits, **Open embedded DSL** recovers the saved source
   and **Keep current draft** leaves the current work open.
2. In **Topology**, select a node to edit its title, transitions or JSON
   configuration. Connect a node's output port to a destination or choose the
   destination with the keyboard. Add and remove nodes on the canvas. The DSL
   version selector enables the node types available to that version. **Source**
   edits the whole workflow, including conditions, HTTP configuration and forms.
3. The validation result identifies the affected node where available. Use
   **Check scope** to choose input validation, HTTP mapping checks or request
   readiness, then **Check input**. The preflight evaluates the supplied data
   locally without dispatching a connector.
4. **Save DSL** downloads the current workflow. **Save graph** exports the DSL
   with its editable visual projection. Use the CLI to verify a downloaded pair.

```sh
skill2workflow write-back edited.workflow.json edited.litegraph.json --check-export edited.workflow.json
```

For a review restricted to compatible parameter edits, pass the pre-edit workflow
as the first argument. A topology edit creates a new Workflow DSL revision.

## Review a running service

```sh
skill2workflow ui --host 127.0.0.1 --port 4173 \
  --service-url http://127.0.0.1:8080 --auth-token-file /path/to/secrets/ingress.token
```

The loopback gateway reads the owner-only credential file for each request.
It forwards the workspace’s named service resources with their original paths,
request bytes, HTTP status codes and JSON responses. **Review publication** verifies the
current draft against the immutable target. **Publish this version** submits
the reviewed candidate checksum. Changing the draft clears the review.

**Control plane** offers live, example and local-file snapshot sources. Inspect
runs, registry, audit events, connectors, version comparisons and operator
insights. Open a live run for its published topology and stored event timeline.
The timeline reconnects using the last received event sequence. Waiting human
gates show their form and recorded votes against the required quorum. Opening a
parent run also shows the active gate inside its parallel branch or subworkflow.
Approvals bind to the parent run’s displayed waiting sequence. **Cancel run** requests cooperative cancellation
after confirmation. Operator tools expose version review, promotion, deprecation,
staged triggers, dispatch review and paginated run and audit records. The readiness
view checks service health and readiness without sending credentials to those probes.

The historical `/web/control.html` address opens the same Control plane view.
CI exercises the installed wheel with Chromium, checks four downloaded DSL and graph pairs (original, corrected, rewired and recovered),
and repacks the edited workflow as a verified Bundle. A second Chromium journey submits
a nested approval form through two separately authenticated workspaces and verifies
the parent reaches completion. To run this check locally, use
the wheel-installed Python with `scripts/editor_http_browser_smoke.py --bundle-handoff
--playwright-cli /absolute/path/to/web/node_modules/.bin/playwright-cli`.
For installed offline qualification and contributor build commands, see the
[command reference](reference.md#offline-workspace-and-python-client).

### Fixed static asset boundary

`skill2workflow ui` is not a general directory server. GET and HEAD admit only
the fixed packaged editor/control assets, bundled license notices and non-sensitive
example JSON. `/` and `/web` redirect to `/web/` so relative assets keep working.
The browser revalidates the bundled Preact and Dagre code with a content ETag.
The service can return HTTP 304 for that module after the application changes.
Directory listings, source/development metadata, arbitrary files under `web/` or
`examples/`, and neighboring state or token files are not served. A custom
workflow or snapshot must be selected through the existing file picker, not
placed beside the server and fetched by URL.

Static reads pin directory descriptors below the discovered asset root and
refuse symlink components, non-regular files and assets over 8 MiB. The reader
requires no-follow and descriptor-relative OS file primitives (qualified on
Linux and macOS); unavailable primitives fail closed. Assets and fixed, value-free
404 refusals are `no-store` and `nosniff`; HEAD has the same admission rules and
metadata but no body. HEAD never forwards a live API request. The inventory is
locked to the release data-member allowlist, not discovered from directory
contents. This protects file selection, not a compromised installation or a
trusted public asset deliberately rewritten by someone who can modify it.

This boundary applies to the product's `ui` command. A generic `python -m
http.server` preview remains a general file server; run it only over public
content and do not place private artifacts in its served directory.
