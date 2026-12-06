import { a as e, c as t, i as n, l as r, n as i, o as a, r as o, s, t as c, u as l } from "./vendor.js";
// src/topology.ts
var u = {
	next: "on_success",
	failure: "on_failure",
	fallback: "on_fallback"
};
function d(e) {
	if (e.type === "end" || e.type === "failure") return [];
	let t = (e.branches || []).map((t, n) => [`${e.type === "parallel" ? "parallel" : "branch"}_${n}`, typeof t == "string" ? t : t.to]);
	if (e.type === "decision") return [...t, ["default", e.default || ""]];
	let n = [["next", e.on_success || ""]];
	return e.type !== "start" && n.push(["failure", e.on_failure || ""]), (e.type === "tool_call" || e.on_fallback) && n.push(["fallback", e.on_fallback || ""]), e.type === "parallel" && n.push(...t), e.type === "for_each" && n.push(["body", e.body || ""]), n;
}
function f(e, t, n) {
	let r = e.label?.toLowerCase(), i = r === "success" ? "next" : r === "next" && n !== "0.3.0" ? void 0 : r;
	for (let [e] of t) if (e === i) return e;
	for (let n = t.length - 1; n >= 0; n--) if (t[n][1] === e.to) return t[n][0];
	return t[0]?.[0] || "next";
}
function p(e, t) {
	let n = t;
	for (let r = 2; e.has(n); r++) n = `${t}_${r}`;
	return n;
}
function m(e, t) {
	let n = p(new Set(e.nodes.map((e) => e.id)), t), r = {
		id: n,
		type: t,
		title: t.replaceAll("_", " ")
	};
	return t === "decision" && Object.assign(r, {
		branches: [{
			when: {
				path: "/input/approved",
				equals: !0
			},
			to: ""
		}],
		default: ""
	}), t === "parallel" && (r.branches = ["", ""]), t === "for_each" && Object.assign(r, {
		items: "/input/items",
		body: "",
		max_concurrency: 2,
		max_items: 32
	}), t === "wait_signal" && (r.signal = "continue"), t === "timer" && (r.delay_ms = 1e3), [{
		...e,
		nodes: [...e.nodes, r]
	}, n];
}
function h(e, t) {
	let n = e.nodes.find((e) => e.id === t.id);
	if (!n) throw Error("Choose a node in this workflow.");
	let r = e.nodes.map((e) => e === n ? t : e), i = d(n), a = d(t);
	if (i.length === a.length && i.every(([e, t], n) => a[n][0] === e && a[n][1] === t)) return {
		...e,
		nodes: r
	};
	let o = i.filter(([, e]) => e), s = new Map(a), c = [], l = /* @__PURE__ */ new Set(), u = new Set(e.edges.map((e) => e.id));
	for (let t of e.edges) {
		if (t.from !== n.id) {
			c.push(t);
			continue;
		}
		let r = f(t, o, e.schema_version), i = s.get(r);
		i && (l.add(r), c.push({
			...t,
			to: i
		}));
	}
	for (let [e, n] of s) if (n && !l.has(e)) {
		let r = p(u, `edge_${t.id}_${e}`);
		u.add(r), c.push({
			id: r,
			from: t.id,
			to: n,
			label: e,
			condition: null
		});
	}
	return {
		...e,
		nodes: r,
		edges: c
	};
}
function g(e, t, n) {
	if (/^(?:branch|parallel)_/.test(t) && (e.type === "decision" || e.type === "parallel")) {
		let r = Number(t.split("_")[1]);
		return {
			...e,
			branches: e.branches.map((e, t) => t === r ? typeof e == "string" ? n : {
				...e,
				to: n
			} : e)
		};
	}
	let r = t === "body" ? "body" : t === "default" ? "default" : u[t];
	if (!r) throw Error("Choose a valid output port.");
	let i = { ...e };
	return n ? i[r] = n : delete i[r], i;
}
function _(e, t, n, r) {
	let i = e.nodes.find((e) => e.id === t);
	if (!i || !d(i).some((e) => e[0] === n) || r && !e.nodes.some((e) => e.id === r)) throw Error("The selected connection no longer exists.");
	return h(e, g(i, n, r));
}
function v(e, t) {
	return {
		...e,
		entry: e.entry === t ? "" : e.entry,
		nodes: e.nodes.filter((e) => e.id !== t).map((e) => {
			let n = e;
			for (let [r, i] of d(e)) i === t && (n = g(n, r, ""));
			return n;
		}),
		edges: e.edges.filter((e) => e.from !== t && e.to !== t)
	};
}
// src/graph.tsx
var y = 196, b = 68, x = /* @__PURE__ */ new WeakMap();
function S({ workflow: t, selected: a, onSelect: l, onWire: u, active: f }) {
	let p = n(() => {
		let e = x.get(t.edges);
		if (e && e.ids.length === t.nodes.length && e.ids.every((e, n) => t.nodes[n].id === e)) return e.diagram;
		let n = new o({ multigraph: !0 });
		n.setGraph({
			rankdir: "LR",
			ranksep: 64,
			nodesep: 32,
			marginx: 32,
			marginy: 32
		});
		let r = t.nodes.map((e) => e.id);
		for (let e of r) n.setNode("n:" + e, {
			width: y,
			height: b
		});
		return t.edges.forEach((e, t) => {
			n.hasNode("n:" + e.from) && n.hasNode("n:" + e.to) && n.setEdge("n:" + e.from, "n:" + e.to, {}, String(t));
		}), i(n), x.set(t.edges, {
			ids: r,
			diagram: n
		}), n;
	}, [t.nodes, t.edges]), m = n(() => p.edges().map((e) => /* @__PURE__ */ c("polyline", {
		"marker-end": "url(#flow-arrow)",
		points: p.edge(e).points.map((e) => e.x + "," + e.y).join(" ")
	}, e.name)), [p]), h = e(null), g = p.graph(), [_, v] = s(1), S = e(null), C = g.width || 160, w = g.height || 120;
	function T() {
		let e = S.current;
		e && v(Math.min(1, e.clientWidth / C, Math.max(220, e.clientHeight) / w));
	}
	return /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("div", {
		class: "studio-zoom",
		role: "group",
		"aria-label": "Canvas zoom",
		children: [
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom out",
				onClick: () => v((e) => Math.max(.1, e / 1.25)),
				children: "−"
			}),
			/* @__PURE__ */ c("output", { children: [Math.round(_ * 100), "%"] }),
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom in",
				onClick: () => v((e) => Math.min(3, e * 1.25)),
				children: "+"
			}),
			/* @__PURE__ */ c("button", {
				onClick: T,
				children: "Fit graph"
			})
		]
	}), /* @__PURE__ */ c("div", {
		ref: S,
		class: "studio-graph",
		"aria-label": "Workflow topology",
		children: /* @__PURE__ */ c("svg", {
			viewBox: `0 0 ${C} ${w}`,
			width: C * _,
			height: w * _,
			role: "group",
			"aria-label": "Workflow nodes and connections",
			onPointerUp: () => {
				h.current = null;
			},
			onPointerCancel: () => {
				h.current = null;
			},
			children: [
				/* @__PURE__ */ c("defs", { children: /* @__PURE__ */ c("marker", {
					id: "flow-arrow",
					viewBox: "0 0 8 8",
					refX: "7",
					refY: "4",
					markerWidth: "7",
					markerHeight: "7",
					orient: "auto",
					children: /* @__PURE__ */ c("path", {
						d: "M0,0 L8,4 L0,8",
						fill: "#7995a8"
					})
				}) }),
				m,
				t.nodes.map((e) => {
					let t = p.node("n:" + e.id), n = u ? d(e) : [];
					return /* @__PURE__ */ c("g", {
						transform: `translate(${t.x - y / 2} ${t.y - b / 2})`,
						role: "button",
						tabIndex: 0,
						"aria-label": e.title + " (" + e.type + ")",
						"aria-pressed": a === e.id,
						class: "studio-node" + (a === e.id ? " selected" : "") + (f === e.id ? " running" : ""),
						onClick: () => l(e.id),
						onKeyDown: (t) => {
							(t.key === "Enter" || t.key === " ") && (t.preventDefault(), l(e.id));
						},
						onPointerUp: () => {
							h.current && u?.(h.current.id, h.current.port, e.id), h.current = null;
						},
						children: [
							/* @__PURE__ */ c("title", { children: [
								e.title,
								" · ",
								e.id
							] }),
							/* @__PURE__ */ c("rect", {
								width: y,
								height: b,
								rx: "9"
							}),
							/* @__PURE__ */ c("text", {
								x: "14",
								y: "24",
								class: "kind",
								children: e.type.replaceAll("_", " ")
							}),
							/* @__PURE__ */ c("text", {
								x: "14",
								y: "48",
								children: e.title.length > 22 ? e.title.slice(0, 21) + "…" : e.title
							}),
							u && n.map(([t], r) => /* @__PURE__ */ c("circle", {
								cx: y,
								cy: (r + 1) * b / (n.length + 1),
								r: "6",
								class: "port",
								onPointerDown: (n) => {
									n.preventDefault(), n.stopPropagation(), n.currentTarget.hasPointerCapture(n.pointerId) && n.currentTarget.releasePointerCapture(n.pointerId), h.current = {
										id: e.id,
										port: t
									};
								},
								children: /* @__PURE__ */ c("title", { children: "Drag " + t + " to a node" })
							}, t))
						]
					}, e.id);
				})
			]
		})
	})] });
}
// src/client.ts
async function C(e, t, n) {
	return O(e, t === void 0 ? void 0 : JSON.stringify(t), n);
}
function w(e, t = "Trigger input") {
	let n = window.skill2workflowEditorJson.parseUniqueJson(e, (e) => {
		if (!Number.isFinite(Number(e))) throw Error("Input numbers must be finite.");
	}, !0);
	if (!n || typeof n != "object" || Array.isArray(n)) throw Error(t + " must be a JSON object.");
	return e;
}
function T(e, t, n, r) {
	return E(e, t, "input", n, r);
}
function E(e, t, n, r, i) {
	let a = JSON.stringify(t).slice(0, -1);
	return O(e, a + (a === "{" ? "" : ",") + JSON.stringify(n) + ":" + w(r, n === "form" ? "Approval form" : "Trigger input") + "}", i);
}
var D = class extends Error {
	status;
	constructor(e) {
		super(`Request failed (HTTP ${e}).`), this.status = e;
	}
};
async function O(e, t, n) {
	let r = await fetch(e, {
		method: t === void 0 ? "GET" : "POST",
		cache: "no-store",
		credentials: "same-origin",
		redirect: "error",
		signal: n,
		...t === void 0 ? {} : {
			headers: { "Content-Type": "application/json" },
			body: t
		}
	});
	if (!r.ok) {
		if (e === "/api/v1/skill-compiles" && r.status === 400) {
			let e = (await r.json().catch(() => ({}))).diagnostic;
			if (e?.schema_version === "skill2workflow-skill-compile-diagnostic-0.6.0" && typeof e.code == "string" && /^[a-z_]{1,50}$/.test(e.code) && (e.line === null || Number.isSafeInteger(e.line) && e.line > 0 && e.line <= 2097153)) throw Error(e.code.replaceAll("_", " ") + (e.line ? " on line " + e.line : "") + ".");
		}
		throw new D(r.status);
	}
	return r.json();
}
function k(e, t) {
	let n = URL.createObjectURL(new Blob([JSON.stringify(t, null, 2) + "\n"], { type: "application/json" })), r = document.createElement("a");
	r.href = n, r.download = e, r.click(), setTimeout(() => URL.revokeObjectURL(n), 1e3);
}
function A(e) {
	return e instanceof Error ? e.message : "Request failed.";
}
// src/events.ts
function j(e, t, n) {
	let r = "", i = "", a = [];
	for (let t of e.split("\n")) t.startsWith("event:") ? r = t.slice(6).trim() : t.startsWith("id:") ? i = t.slice(3).trim() : t.startsWith("data:") && a.push(t.slice(5).trimStart());
	if (r !== "run_event") return null;
	let o = JSON.parse(a.join("\n"));
	if (o.run_id !== t || !Number.isSafeInteger(o.sequence) || String(o.sequence) !== i || !o.event || typeof o.event.type != "string") throw Error("Invalid run event.");
	if (o.sequence <= n) return null;
	if (o.sequence !== n + 1) throw Error("Run event sequence skipped. Refresh the run.");
	return o;
}
async function M(e, t, n, r) {
	for (; !n.aborted;) {
		let i;
		try {
			i = await fetch("/api/v1/runs/" + encodeURIComponent(e) + "/events/stream", {
				signal: n,
				redirect: "error",
				credentials: "same-origin",
				cache: "no-store",
				headers: {
					"Last-Event-ID": String(t),
					Accept: "text/event-stream"
				}
			});
		} catch {
			if (n.aborted) return;
		}
		if (i) {
			if (!i.ok || !i.headers.get("content-type")?.startsWith("text/event-stream") || !i.body) throw Error("Run stream unavailable. Refresh the run.");
			let a = i.body.pipeThrough(new TextDecoderStream()).getReader(), o = "";
			try {
				for (; !n.aborted;) {
					let n;
					try {
						n = await a.read();
					} catch {
						break;
					}
					if (n.done) break;
					o += n.value, o = o.replaceAll("\r\n", "\n");
					for (let n = o.indexOf("\n\n"); n !== -1; n = o.indexOf("\n\n")) {
						if (n > 131072) throw Error("Run event exceeds the display limit.");
						let i = j(o.slice(0, n), e, t);
						if (o = o.slice(n + 2), i && (t = i.sequence, !r({
							...i.event,
							sequence: t
						}))) return;
					}
					if (o.length > 131072) throw Error("Run event exceeds the display limit.");
				}
			} finally {
				await a.cancel().catch(() => {}), a.releaseLock();
			}
		}
		n.aborted || await new Promise((e) => setTimeout(e, 1e3));
	}
}
// src/select.tsx
function N({ options: e, placeholder: t, change: n, ...r }) {
	return /* @__PURE__ */ c("select", {
		...r,
		onChange: (e) => n(e.currentTarget.value),
		children: [t !== void 0 && /* @__PURE__ */ c("option", {
			value: "",
			children: t
		}), e.map((e) => {
			let [t, n] = typeof e == "string" ? [e, e] : e;
			return /* @__PURE__ */ c("option", {
				value: t,
				children: n
			}, t);
		})]
	});
}
// src/documents.tsx
var { examples: P, nodeTypes: F } = {
	examples: [
		"approval-flow",
		"customer-service-escalation",
		"http-action-flow",
		"http-connector",
		"http-operation-retry",
		"operations-analysis",
		"risk-review",
		"risk-routing",
		"sales-follow-up",
		"two-stage-http"
	],
	nodeTypes: {
		"0.1.0": [
			"start",
			"step",
			"human_gate",
			"tool_call",
			"verification",
			"instruction",
			"failure",
			"end"
		],
		"0.2.0": [
			"start",
			"step",
			"human_gate",
			"tool_call",
			"verification",
			"instruction",
			"decision",
			"failure",
			"end"
		],
		"0.3.0": [
			"decision",
			"end",
			"failure",
			"for_each",
			"human_gate",
			"instruction",
			"parallel",
			"start",
			"step",
			"sub_workflow",
			"timer",
			"tool_call",
			"verification",
			"wait_signal"
		]
	}
};
function I({ label: e, accept: t = ".json", disabled: n, open: r }) {
	return /* @__PURE__ */ c("label", {
		class: "studio-file",
		children: [e, /* @__PURE__ */ c("input", {
			type: "file",
			accept: t,
			disabled: n,
			onChange: (e) => {
				let t = e.currentTarget.files?.[0];
				e.currentTarget.value = "", t && r(t);
			}
		})]
	});
}
async function L(e, t, n) {
	if (e.size > t * 1024 * 1024) throw Error(`Choose a ${n} of at most ${t} MiB.`);
	return new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
}
function R(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function z(e) {
	return typeof e == "object" && !!e && !Array.isArray(e);
}
function B(e) {
	if (!z(e) || !z(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !Array.isArray(e.nodes) || !Array.isArray(e.edges) || e.nodes.some((e) => !z(e) || typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" || e.branches != null && (!Array.isArray(e.branches) || e.branches.some((t) => e.type === "parallel" ? typeof t != "string" : !z(t) || typeof t.to != "string"))) || e.edges.some((e) => !z(e) || typeof e.from != "string" || typeof e.to != "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function ee(e, t) {
	if (!P.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return B(R(await n.text()));
}
function te({ workflow: n, dirty: r, disabled: i, onLoad: a, onSave: o }) {
	let [l, u] = s(P[0]), [d, f] = s(!1), [p, m] = s(""), [h, g] = s(null), _ = e({
		workflow: n,
		dirty: r
	});
	_.current = {
		workflow: n,
		dirty: r
	};
	let v = e(!0);
	t(() => (v.current = !0, () => {
		v.current = !1;
	}), []);
	async function y(e) {
		let t = n;
		f(!0), m(""), g(null);
		try {
			let n, r = "", i = !1;
			if (!e) n = await ee(l);
			else {
				let t = await L(e, 8, "document");
				if (/\.md$/i.test(e.name)) {
					let e = await C("/api/v1/skill-compiles", {
						skill_markdown: t,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					n = B(e.workflow), e.review.ordered_step_count || (r = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = R(t);
					if (z(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						n = B((await C("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (t) {
						if (!(t instanceof D) || t.status !== 400 || !z(e.extra)) throw t;
						n = B(e.extra.source_workflow), r = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", i = !0;
					}
					else n = B(e);
				}
			}
			if (!v.current) return;
			_.current.dirty || _.current.workflow !== t || r ? g({
				draft: n,
				recover: i,
				reason: r || "The current draft has unsaved edits."
			}) : a(n);
		} catch (e) {
			m(A(e));
		} finally {
			f(!1);
		}
	}
	async function b(e = !1) {
		if (!n) return;
		let t = n;
		if (e) {
			f(!0);
			try {
				t = (await C("/api/v1/graph-exports", { workflow: n })).graph;
			} catch (e) {
				m(A(e));
				return;
			} finally {
				f(!1);
			}
		}
		k(n.workflow.id + (e ? ".litegraph.json" : ".workflow.json"), t), e || o();
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-docs",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(N, {
						"aria-label": "Workflow example",
						value: l,
						disabled: d || i,
						options: P,
						change: u
					}),
					/* @__PURE__ */ c("button", {
						disabled: d || i,
						onClick: () => y(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(I, {
						label: "Open DSL or SKILL.md",
						accept: ".json,.md",
						disabled: d || i,
						open: y
					}),
					/* @__PURE__ */ c("button", {
						disabled: !n || i || d,
						onClick: () => b(),
						children: "Save DSL"
					}),
					/* @__PURE__ */ c("button", {
						disabled: !n || i || d,
						onClick: () => b(!0),
						children: "Save graph"
					})
				]
			}),
			p && /* @__PURE__ */ c("p", {
				role: "alert",
				children: p
			}),
			h && /* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c("span", { children: h.reason }),
					/* @__PURE__ */ c("button", {
						onClick: () => {
							a(h.draft), g(null);
						},
						disabled: i,
						children: h.recover ? "Open embedded DSL" : "Replace draft"
					}),
					/* @__PURE__ */ c("button", {
						onClick: () => g(null),
						children: "Keep current draft"
					})
				]
			})
		]
	});
}
// src/use-reads.ts
function V(e, t, n) {
	a(() => {
		let e = new AbortController(), { signal: r } = e, i = n(r, (e, n) => {
			e.then((e) => {
				if (!r.aborted) return n(e);
			}).catch((e) => {
				r.aborted || t(A(e));
			});
		});
		return () => {
			e.abort(), i?.();
		};
	}, e);
}
// src/approval.tsx
function ne({ runId: e, sequence: t, votesRecorded: n, node: r, onDecided: i }) {
	let a = r.form_schema, [o, l] = s(Object.create(null)), [u, d] = s(!1), [f, p] = s(""), [m, h] = s(null), [g, _] = s(!1), [v, y] = s(null), [b, x] = s(null), S = r.quorum;
	V([
		e,
		t,
		n,
		!!S
	], p, (n, r) => {
		S && r(C(`/api/v1/runs/${encodeURIComponent(e)}/approval-votes/${t}`, void 0, n), (n) => {
			if (n.run_id !== e || n.waiting_event_sequence !== t) throw Error("Unexpected vote receipt.");
			x(n);
		});
	});
	function w(e) {
		let t = [];
		for (let [n, r] of Object.entries(a?.properties || {})) if (!Object.hasOwn(o, n) || o[n] === "" && r.type !== "string") {
			if (e && a?.required?.includes(n)) throw Error("Complete the required field " + n + ".");
		} else {
			let e = r.type === "string" ? JSON.stringify(o[n]) : o[n];
			t.push(JSON.stringify(n) + ":" + e);
		}
		return "{" + t.join(",") + "}";
	}
	async function T(n) {
		if (!(u || m || g)) {
			p(""), d(!0);
			try {
				let r = "/api/v1/runs/" + encodeURIComponent(e) + "/resume?wait_ms=3000", o = {
					approved: n,
					expected_waiting_sequence: t
				}, s = a ? E(r, o, "form", v ?? w(!0)) : C(r, o);
				_(!0);
				let c = await s;
				if (c.run_id !== e) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
				if ("job_id" in c) h(c);
				else if (c.approved === n) i();
				else throw Error("Decision unconfirmed. Refresh the run before retrying.");
			} catch (e) {
				e instanceof D && [400, 422].includes(e.status) && _(!1), p(A(e));
			} finally {
				d(!1);
			}
		}
	}
	async function O() {
		if (m && !u) {
			d(!0);
			try {
				let t = await C("/api/v1/jobs/" + encodeURIComponent(m.job_id));
				if (t.job_id !== m.job_id || t.run_id !== e) throw Error("Unexpected job receipt.");
				t.status === "succeeded" ? i() : (h(t), t.error && p(t.error.message));
			} catch (e) {
				p(A(e));
			} finally {
				d(!1);
			}
		}
	}
	let k = S && /* @__PURE__ */ c("p", { children: [
		n,
		" of ",
		S.required,
		" approvals recorded."
	] });
	if (S && (!b || b.recorded_approved !== null || !S.approvers.includes(b.actor_id))) {
		let e = b ? b.recorded_approved === null ? "This gate is assigned to other approvers." : b.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded." : "Checking your vote…";
		return /* @__PURE__ */ c("section", {
			class: "studio-approval",
			children: [
				/* @__PURE__ */ c("h3", { children: r.title }),
				k,
				f ? /* @__PURE__ */ c("p", {
					role: "alert",
					children: [
						f,
						" ",
						/* @__PURE__ */ c("button", {
							onClick: i,
							children: "Refresh run"
						})
					]
				}) : /* @__PURE__ */ c("p", { children: e })
			]
		});
	}
	return /* @__PURE__ */ c("form", {
		class: "studio-approval",
		onSubmit: (e) => {
			e.preventDefault(), T(e.submitter?.value !== "reject");
		},
		children: [
			/* @__PURE__ */ c("h3", { children: r.title }),
			k,
			a && v === null && /* @__PURE__ */ c("button", {
				type: "button",
				disabled: u || g,
				onClick: () => y(w(!1)),
				children: "Edit form as JSON"
			}),
			v !== null && /* @__PURE__ */ c("label", { children: ["Approval form JSON", /* @__PURE__ */ c("textarea", {
				value: v,
				disabled: u || g,
				onInput: (e) => y(e.currentTarget.value)
			})] }),
			v === null && Object.entries(a?.properties || {}).map(([e, t]) => {
				let n = t.type === "boolean" ? ["true", "false"] : t.enum?.map((e) => typeof e == "string" ? e : JSON.stringify(e)), r = {
					"aria-label": t.title || e,
					value: Object.hasOwn(o, e) ? o[e] : "",
					required: t.type !== "string" && a?.required?.includes(e),
					disabled: u || g || !!m
				}, i = (t) => l({
					...o,
					[e]: t
				});
				return /* @__PURE__ */ c("label", { children: [t.title || e, n ? /* @__PURE__ */ c(N, {
					...r,
					placeholder: "Choose",
					options: n,
					change: i
				}) : ["object", "array"].includes(t.type || "") ? /* @__PURE__ */ c("textarea", {
					...r,
					onInput: (e) => i(e.currentTarget.value)
				}) : ["integer", "number"].includes(t.type || "") ? /* @__PURE__ */ c("input", {
					...r,
					type: "number",
					step: t.type === "integer" ? "1" : "any",
					onInput: (e) => i(e.currentTarget.value)
				}) : /* @__PURE__ */ c("input", {
					...r,
					type: "text",
					onInput: (e) => i(e.currentTarget.value)
				})] }, e);
			}),
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [/* @__PURE__ */ c("button", {
					disabled: u || g || !!m,
					type: "submit",
					value: "approve",
					children: "Approve"
				}), /* @__PURE__ */ c("button", {
					disabled: u || g || !!m,
					type: "submit",
					value: "reject",
					children: "Reject"
				})]
			}),
			m && /* @__PURE__ */ c("p", { children: [
				m.status,
				" · ",
				m.job_id,
				" ",
				/* @__PURE__ */ c("button", {
					type: "button",
					disabled: u,
					onClick: O,
					children: "Check decision"
				})
			] }),
			f && /* @__PURE__ */ c("p", {
				role: "alert",
				children: [
					f,
					" ",
					g && /* @__PURE__ */ c("button", {
						type: "button",
						onClick: i,
						children: "Review current run"
					})
				]
			})
		]
	});
}
// src/record-index.ts
function H(e, t) {
	let n = e[t];
	return Array.isArray(n) ? n.join(", ") : String(n ?? "");
}
function U(e, t) {
	let n = e.map((e, n) => {
		let r = t.map((t) => H(e, t));
		return {
			row: e,
			key: n,
			values: r,
			search: r.map((e) => e.toLowerCase())
		};
	}), r = [...n[0]?.search ?? []];
	for (let { search: e } of n) for (let t = 0; t < r.length; t++) {
		let n = r[t];
		if (n && !e[t].startsWith(n)) {
			let i = 0;
			for (; i < n.length && n[i] === e[t][i];) i++;
			r[t] = n.slice(0, i);
		}
	}
	let i = [], a = "", o = n;
	return (e) => {
		if (e === a) return o;
		if (!e || r.some((t) => t.includes(e))) o = n;
		else {
			let t = e.startsWith(a) ? o : n, r = t.filter((t) => t.search.some((t) => t.includes(e)));
			o = r.length === t.length ? t : r.length ? r : i;
		}
		return a = e, o;
	};
}
// src/records.tsx
var W = [
	"run_id",
	"workflow_id",
	"status",
	"current_node"
], G = [
	"workflow_id",
	"version",
	"status"
], K = [
	"type",
	"workflow_id",
	"run_id",
	"timestamp"
];
function q({ views: e, value: t, change: n }) {
	return /* @__PURE__ */ c(r, { children: Object.keys(e).map((r) => /* @__PURE__ */ c("button", {
		"aria-pressed": r === t,
		onClick: () => n(r),
		children: e[r].title ?? r
	}, r)) });
}
function J({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function Y({ label: e, change: t }) {
	let n = (e) => t(e.trim().toLowerCase());
	return /* @__PURE__ */ c("input", {
		type: "search",
		"aria-label": e,
		placeholder: e,
		onCompositionEnd: (e) => n(e.currentTarget.value),
		onInput: (e) => {
			e.isComposing || n(e.currentTarget.value);
		}
	});
}
function X(t, r) {
	let i = n(() => U(t, r), [t, r]), a = e(""), [, o] = s(0), c = i(a.current);
	function l(e) {
		let t = i(a.current);
		a.current = e, i(e) !== t && o((e) => e + 1);
	}
	return {
		entries: c,
		change: l
	};
}
function re({ entries: t, columns: r, choose: i }) {
	let a = e(i);
	return a.current = i, n(() => /* @__PURE__ */ c("table", { children: [/* @__PURE__ */ c("thead", { children: /* @__PURE__ */ c("tr", { children: r.map((e) => /* @__PURE__ */ c("th", { children: e.replaceAll("_", " ") }, e)) }) }), /* @__PURE__ */ c("tbody", { children: t.map(({ row: e, key: t, values: n }) => /* @__PURE__ */ c("tr", { children: n.map((t, n) => /* @__PURE__ */ c("td", { children: n ? t : /* @__PURE__ */ c("button", {
		onClick: () => a.current(e),
		children: t || "Details"
	}) }, r[n])) }, t)) })] }), [t, r]);
}
// src/operator.tsx
var Z = {
	versions: {
		path: "/api/v1/workflows",
		field: "versions",
		columns: [...G, "aliases"]
	},
	schedules: {
		path: "/api/v1/recurring-schedules",
		field: "schedules",
		columns: [
			"schedule_id",
			"workflow_id",
			"status",
			"interval_seconds",
			"cron",
			"timezone",
			"next_run_at"
		]
	},
	runs: {
		path: "/api/v1/runs?max_items=100",
		field: "runs",
		columns: W
	},
	audit: {
		path: "/api/v1/audit-events?max_items=100",
		field: "events",
		columns: K
	},
	readiness: {
		path: "/api/v1/operational-readiness",
		field: "",
		columns: []
	}
}, ie = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function ae({ path: e, title: t }) {
	let [n, r] = s("Checking…");
	return V([e], r, (t, n) => {
		n(C(e, void 0, t), (e) => r(e.status));
	}), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var oe = [];
function Q(n, r) {
	let [i, a] = s(null), o = i?.path === n ? i : null, [c, l] = s(!1), [u, d] = s(""), f = e(null);
	t(() => () => f.current?.abort(), []);
	async function p(e, t) {
		f.current?.abort();
		let n = new AbortController();
		f.current = n, l(!0), d("");
		try {
			let r = await e(n.signal);
			n.signal.aborted || t(r);
		} catch (e) {
			n.signal.aborted || d(A(e));
		} finally {
			n.signal.aborted || l(!1);
		}
	}
	function m(e = "") {
		let t = e ? (n.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(e) : "";
		return p((e) => C(n + t, void 0, e), (t) => {
			let i = r ? t[r] : [];
			if (!Array.isArray(i)) throw Error("Unexpected service projection.");
			a((r) => ({
				path: n,
				page: t,
				rows: e && r?.path === n ? [...r.rows, ...i] : i
			}));
		});
	}
	function h() {
		a(null), m();
	}
	return {
		page: o?.page,
		rows: o?.rows ?? oe,
		busy: c,
		error: u,
		setError: d,
		run: p,
		load: m,
		reset: h
	};
}
function se({ openRun: e, role: n }) {
	let [r, i] = s("versions"), [a, o] = s(null), [l, u] = s(0), d = Z[r], { page: f, rows: p, busy: m, error: h, setError: g, load: _, reset: v } = Q(d.path, d.field), { entries: y, change: b } = X(p, d.columns);
	t(() => {
		o(null), v();
	}, [r, l]);
	function x(t) {
		r === "runs" ? e(H(t, "run_id")) : o(t);
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(q, {
						views: Z,
						value: r,
						change: i
					}),
					/* @__PURE__ */ c("button", {
						disabled: m,
						onClick: () => u((e) => e + 1),
						children: "Reload"
					}),
					/* @__PURE__ */ c("button", {
						onClick: async () => {
							try {
								k("skill2workflow-support-bundle.json", await C("/api/v1/support-bundle"));
							} catch (e) {
								g(A(e));
							}
						},
						children: "Download support bundle"
					})
				]
			}),
			/* @__PURE__ */ c(Y, {
				label: "Filter service records",
				change: b
			}),
			h && /* @__PURE__ */ c("p", {
				role: "alert",
				children: h
			}),
			f?.window && /* @__PURE__ */ c("p", { children: [
				p.length,
				" loaded of ",
				f.window.total,
				f.window.truncated || f.window.has_more ? " · bounded window" : ""
			] }),
			r === "readiness" ? /* @__PURE__ */ c("div", { children: [
				/* @__PURE__ */ c(ae, {
					path: "/healthz",
					title: "Service health"
				}),
				/* @__PURE__ */ c(ae, {
					path: "/readyz",
					title: "Service readiness"
				}),
				f && /* @__PURE__ */ c(J, { data: f })
			] }, l) : /* @__PURE__ */ c(re, {
				entries: y,
				columns: Z[r].columns,
				choose: x
			}),
			f?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => _(f.window.next_cursor),
				children: "Load older records"
			}),
			f && a && r === "versions" && /* @__PURE__ */ c(ce, {
				role: n,
				row: a,
				complete: !f?.window?.truncated && !f?.window?.has_more,
				versions: p,
				openRun: e,
				refresh: () => u((e) => e + 1)
			}, H(a, "workflow_id") + ":" + H(a, "version")),
			f && a && r === "schedules" && /* @__PURE__ */ c(le, {
				mayReview: n === "admin",
				schedule: H(a, "schedule_id")
			}, H(a, "schedule_id")),
			f && a && r === "audit" && /* @__PURE__ */ c(J, { data: a })
		]
	});
}
function ce({ role: n, row: i, versions: a, complete: o, openRun: l, refresh: u }) {
	let d = H(i, "workflow_id"), f = H(i, "version"), p = encodeURIComponent(d) + "/" + encodeURIComponent(f), [m, h] = s("{}"), [g, _] = s(""), [v, y] = s(""), [b, x] = s(null), [S, w] = s(!1), [E, D] = s(""), [O, k] = s(!1), j = e(new AbortController()), [M, P] = s(""), F = e(crypto.randomUUID()), [I, L] = s("");
	t(() => () => j.current.abort(), []);
	async function R(e) {
		if (!O) {
			k(!0), y(""), D("");
			try {
				let t, n = (e, t) => C(e, t, j.current.signal);
				if (e === "explain" && (t = await n("/api/v1/workflow-explanations/" + p)), e === "compare" && (t = await n("/api/v1/workflow-diffs/" + p + "/" + encodeURIComponent(g))), e === "check" && (t = await T("/api/v1/workflow-preflights/" + p, {}, m, j.current.signal), j.current.signal.aborted || w(t.ready === !0)), e === "trigger" && (t = await T("/api/v1/triggers/" + p + "?wait_ms=3000", {
					source: "live-ui",
					idempotency_key: F.current
				}, m, j.current.signal), j.current.signal.aborted || (typeof t.job_id == "string" ? L(t.job_id) : typeof t.run_id == "string" && P(t.run_id), w(!1))), e === "job") {
					if (t = await n("/api/v1/jobs/" + encodeURIComponent(I)), t.job_id !== I || t.operation !== "trigger") throw Error("Unexpected trigger job.");
					!j.current.signal.aborted && t.status === "succeeded" && (P(String(t.run_id)), L(""));
				}
				if (e === "promote" || e === "deprecate") {
					let t = a.find((e) => e.workflow_id === d && Array.isArray(e.aliases) && e.aliases.includes("production"));
					if (e === "promote" && !t && !o) throw Error("Refresh a complete registry before changing the production alias.");
					await n("/api/v1/workflow-" + (e === "promote" ? "promotions" : "deprecations"), {
						workflow_id: d,
						version: f,
						...e === "promote" ? {
							alias: "production",
							expected_current_version: t?.version || ""
						} : {
							expected_checksum: i.checksum,
							expected_aliases: i.aliases
						}
					}), j.current.signal.aborted || u();
				}
				j.current.signal.aborted || x(t);
			} catch (e) {
				j.current.signal.aborted || y(A(e));
			} finally {
				j.current.signal.aborted || k(!1);
			}
		}
	}
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: [
				d,
				" · ",
				f
			] }),
			/* @__PURE__ */ c("fieldset", {
				disabled: O,
				children: [
					/* @__PURE__ */ c("button", {
						onClick: () => R("explain"),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c("label", { children: ["Compare to", /* @__PURE__ */ c(N, {
						value: g,
						change: _,
						placeholder: "Select version",
						options: a.filter((e) => e.workflow_id === d && e.version !== f).map((e) => H(e, "version"))
					})] }),
					/* @__PURE__ */ c("button", {
						disabled: !g,
						onClick: () => R("compare"),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c("label", { children: ["Trigger input JSON", /* @__PURE__ */ c("textarea", {
						value: m,
						onInput: (e) => {
							h(e.currentTarget.value), w(!1), D(""), P(""), L(""), x(null), F.current = crypto.randomUUID();
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => R("check"),
						children: "Check trigger input"
					}),
					(n === "admin" || n === "operator") && /* @__PURE__ */ c("button", {
						disabled: !S,
						onClick: () => D("trigger"),
						children: "Start run"
					}),
					I && /* @__PURE__ */ c("button", {
						onClick: () => R("job"),
						children: "Check trigger job"
					}),
					M && /* @__PURE__ */ c("button", {
						onClick: () => l(M),
						children: "Review started run"
					}),
					n === "admin" && i.status === "published" && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("button", {
						onClick: () => D("promote"),
						children: "Promote to production"
					}), /* @__PURE__ */ c("button", {
						onClick: () => D("deprecate"),
						children: "Deprecate version"
					})] }),
					E && /* @__PURE__ */ c("div", {
						role: "group",
						children: [
							/* @__PURE__ */ c("p", { children: [
								E,
								" · ",
								d,
								"@",
								f
							] }),
							/* @__PURE__ */ c("button", {
								onClick: () => R(E),
								children: ["Confirm ", E]
							}),
							/* @__PURE__ */ c("button", {
								onClick: () => D(""),
								children: "Keep existing state"
							})
						]
					})
				]
			}),
			v && /* @__PURE__ */ c("p", {
				role: "alert",
				children: v
			}),
			b != null && /* @__PURE__ */ c(J, { data: b })
		]
	});
}
function le({ schedule: e, mayReview: t }) {
	let [i, a] = s(null), [o, l] = s("no_conclusion"), [u, d] = s(!1), { page: f, rows: p, busy: m, error: h, load: g, run: _ } = Q("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function v() {
		i && (d(!1), _((e) => C("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(H(i, "dispatch_id")) + "/review", {
			expected_completed_at: i.completed_at,
			outcome: o
		}, e), () => {
			a(null), g();
		}));
	}
	let y = n(() => U(p, ie)(""), [p]);
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: e }),
			/* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(),
				children: "Load dispatch evidence"
			}),
			f && /* @__PURE__ */ c(re, {
				entries: y,
				columns: ie,
				choose: (e) => {
					a(e), d(!1);
				}
			}),
			f?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(f.window.next_cursor),
				children: "Load older dispatches"
			}),
			i && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c(J, { data: i }), t && i.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: m,
				children: [
					/* @__PURE__ */ c("label", { children: ["Review outcome", /* @__PURE__ */ c(N, {
						value: o,
						options: [
							"no_conclusion",
							"effect_confirmed",
							"effect_not_observed"
						],
						change: (e) => {
							l(e), d(!1);
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => d(!0),
						children: "Record review"
					}),
					u && /* @__PURE__ */ c("button", {
						onClick: v,
						children: ["Confirm review for ", H(i, "dispatch_id")]
					})
				]
			})] }),
			h && /* @__PURE__ */ c("p", {
				role: "alert",
				children: h
			})
		]
	});
}
// src/snapshot.tsx
var $ = {
	runs: {
		title: "Runs",
		columns: W
	},
	workflows: {
		title: "Registry",
		columns: G
	},
	audit_events: {
		title: "Audit",
		columns: K
	},
	connectors: {
		title: "Connectors",
		columns: [
			"id",
			"name",
			"kind",
			"status"
		]
	},
	version_comparisons: {
		title: "Version changes",
		columns: [
			"workflow_id",
			"versions",
			"from_status",
			"to_status",
			"node_count_delta",
			"edge_count_delta"
		]
	}
}, ue = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, de = Object.keys(ue);
function fe(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !t.summary || typeof t.summary != "object" || de.some((e) => {
		let n = t.summary[e];
		return typeof n != "number" || !Number.isSafeInteger(n) || n < 0;
	}) || !t.operator_insights || Object.keys($).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function pe({ snapshot: e, openRun: r }) {
	let [i, a] = s("runs"), [o, l] = s(null);
	t(() => l(null), [e, i]);
	let { columns: u } = $[i], d = e[i], f = e.window?.[i], { entries: p, change: m } = X(d, u), h = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: de.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: ue[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c(q, {
				views: $,
				value: i,
				change: a
			}), /* @__PURE__ */ c(Y, {
				label: "Filter records",
				change: m
			})]
		}),
		/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Summary and operator insights" }), /* @__PURE__ */ c("pre", {
			class: "studio-json",
			children: h
		})] }),
		f && /* @__PURE__ */ c("p", { children: [
			f.returned,
			" shown of ",
			f.total
		] }),
		/* @__PURE__ */ c("div", {
			class: "studio-table",
			children: /* @__PURE__ */ c(re, {
				entries: p,
				columns: u,
				choose: (e) => i === "runs" && r ? r(H(e, "run_id")) : l(e)
			})
		}),
		o && /* @__PURE__ */ c(J, { data: o })
	] });
}
// src/monitor.tsx
function me({ role: t }) {
	let [r, i] = s(null), [a, o] = s(null), [l, u] = s(null), [d, f] = s(""), [p, m] = s(null), [h, g] = s([]), [_, v] = s(0), [y, b] = s(""), [x, w] = s("live"), [T, E] = s(!1), D = x === "live", [O, k] = s(null), j = e(0), P = x === "file" ? O : l;
	V([_, x], b, (e, t) => {
		x !== "file" && (b(""), t(C(D ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e), (e) => u(fe(e))));
	}), V([
		d,
		_,
		D
	], b, (e, t) => {
		if (m(null), i(null), o(null), g([]), !d || !D) return;
		let n = 0;
		function r() {
			let t = ++n;
			C("/api/v1/runs/" + encodeURIComponent(d) + "/approval", void 0, e).then((r) => {
				if (r.run_id !== d) throw Error("Approval belongs to another run.");
				!e.aborted && t === n && o(r.gate);
			}).catch((r) => {
				!e.aborted && t === n && b(A(r));
			});
		}
		t(C("/runs/" + encodeURIComponent(d), void 0, e), async (n) => {
			m(n), g(n.events), n.run.status === "waiting" && r();
			let { workflow_id: a, workflow_version: o } = n.run;
			t(C("/api/v1/workflow-definitions/" + encodeURIComponent(a) + "/" + encodeURIComponent(o), void 0, e), i), [
				"completed",
				"failed",
				"cancelled",
				"interrupted"
			].includes(n.run.status) || await M(d, n.events.at(-1)?.sequence || 0, e, (t) => !e.aborted && (g((e) => [...e.slice(-99), t]), t.type === "gate_vote_recorded" && r(), ![
				"run_completed",
				"run_failed",
				"run_cancelled",
				"run_interrupted",
				"human_gate_waiting",
				"human_gate_resumed"
			].includes(t.type) || (v((e) => e + 1), !1)));
		});
	});
	function F(e) {
		j.current++, w(e), u(null), f(""), E(!1), b("");
	}
	async function R(e) {
		F("file"), k(null);
		let t = j.current;
		try {
			let n = await L(e, 8, "snapshot");
			t === j.current && k(fe(JSON.parse(n)));
		} catch (e) {
			t === j.current && b(A(e));
		}
	}
	let z = n(() => P && /* @__PURE__ */ c(pe, {
		snapshot: P,
		openRun: D ? f : void 0
	}), [P, D]), B = h.at(-1)?.node_id, ee = n(() => r && /* @__PURE__ */ c(S, {
		workflow: r,
		selected: "",
		onSelect: () => {},
		active: B
	}), [r, B]);
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c(N, {
					"aria-label": "Snapshot source",
					value: x,
					change: F,
					options: [
						["live", "Live service"],
						["sample", "Example snapshot"],
						["file", "Local file"]
					]
				}),
				x === "file" ? /* @__PURE__ */ c(I, {
					label: "Open snapshot",
					open: R
				}) : /* @__PURE__ */ c("button", {
					onClick: () => v((e) => e + 1),
					children: "Refresh"
				}),
				D && /* @__PURE__ */ c("button", {
					onClick: () => {
						f(""), E(!T);
					},
					children: T ? "View snapshot" : "Operator tools"
				})
			] }),
			y && /* @__PURE__ */ c("p", {
				role: "alert",
				children: y
			}),
			D && T ? /* @__PURE__ */ c(se, {
				role: t,
				openRun: (e) => {
					E(!1), f(e);
				}
			}) : z,
			D && p?.run.run_id === d && p && /* @__PURE__ */ c("article", { children: [
				/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: p.run.run_id }), /* @__PURE__ */ c("span", { children: p.run.status })] }),
				p.run.status === "waiting" && a && t !== "admin" && t !== "approver" && /* @__PURE__ */ c("p", { children: [a.node.title, " · Waiting for approval"] }),
				p.run.status === "waiting" && a && (t === "admin" || t === "approver") && /* @__PURE__ */ c(ne, {
					runId: d,
					node: a.node,
					votesRecorded: a.votes_recorded,
					sequence: a.expected_waiting_sequence,
					onDecided: () => v((e) => e + 1)
				}, d + ":" + a.node.id + ":" + a.expected_waiting_sequence),
				(t === "admin" || t === "operator") && [
					"waiting",
					"running",
					"created"
				].includes(p.run.status) && /* @__PURE__ */ c(he, {
					id: d,
					onReview: () => v((e) => e + 1)
				}, d + ":" + _),
				ee,
				/* @__PURE__ */ c("ol", { children: h.map((e) => /* @__PURE__ */ c("li", { children: [
					e.type,
					" · ",
					e.node_id || p.run.workflow_id
				] }, e.sequence)) })
			] })
		]
	});
}
function he({ id: n, onReview: i }) {
	let [a, o] = s(!1), [l, u] = s(!1), [d, f] = s(""), p = e(new AbortController());
	t(() => () => p.current.abort(), []);
	async function m() {
		if (!l) {
			u(!0);
			try {
				let e = await C("/runs/" + encodeURIComponent(n) + "/cancel", {}, p.current.signal);
				if (e.run_id !== n || !e.status) throw Error("Cancellation unconfirmed.");
				p.current.signal.aborted || i();
			} catch (e) {
				p.current.signal.aborted || f(A(e));
			}
		}
	}
	return /* @__PURE__ */ c("section", { children: [a ? /* @__PURE__ */ c(r, { children: [
		/* @__PURE__ */ c("p", { children: [
			"Request cancellation of ",
			n,
			"?"
		] }),
		/* @__PURE__ */ c("button", {
			disabled: l,
			onClick: m,
			children: "Confirm cancellation"
		}),
		/* @__PURE__ */ c("button", {
			disabled: l,
			onClick: () => o(!1),
			children: "Keep running"
		})
	] }) : /* @__PURE__ */ c("button", {
		onClick: () => o(!0),
		children: "Cancel run"
	}), d && /* @__PURE__ */ c("p", {
		role: "alert",
		children: [
			d,
			" ",
			/* @__PURE__ */ c("button", {
				onClick: i,
				children: "Refresh run"
			})
		]
	})] });
}
// src/source.tsx
function ge({ value: e, draft: t, change: i, apply: a, report: o, source: s, busy: l }) {
	let u = n(() => JSON.stringify(e, null, 2), [e]), d = t === null || l;
	return /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("textarea", {
		"aria-label": s ? "Workflow DSL source" : "Node JSON",
		spellcheck: !s && void 0,
		disabled: l,
		value: t ?? u,
		onInput: (e) => {
			i(e.currentTarget.value), o("");
		}
	}), /* @__PURE__ */ c("div", {
		class: "studio-viewbar",
		children: [/* @__PURE__ */ c("button", {
			disabled: d,
			onClick: () => {
				try {
					a(R(t)), i(null);
				} catch (e) {
					o(A(e));
				}
			},
			children: s ? "Apply source" : "Apply"
		}), /* @__PURE__ */ c("button", {
			disabled: d,
			onClick: () => {
				i(null), o("");
			},
			children: s ? "Discard source edits" : "Discard"
		})]
	})] });
}
// src/workspace.tsx
function _e() {
	let [i, a] = s(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [o, l] = s(null), [u, f] = s(""), [p, g] = s("step"), [y, b] = s(!1), [x, w] = s(null), [E, D] = s(""), [O, k] = s(""), [j, M] = s(null), [P, R] = s(null), [z, ne] = s(!1), [H, U] = s("{}"), [W, G] = s(null), [K, q] = s(null), J = i === "Control plane" || P !== null;
	V([J], () => q(null), (e, t) => {
		J && t(C("/api/v1/workspace-access", void 0, e), (e) => q(e.role));
	});
	let Y = e(0), [X, re] = s("0.1.0"), Z = o?.nodes.find((e) => e.id === u), ie = n(() => o?.nodes.map((e) => [e.id, e.title + " · " + e.id]) ?? [], [o?.nodes]), ae = i !== "Control plane";
	V([ae, o], k, (e, t) => {
		if (!ae || o) return;
		let n = Y.current;
		t(ee("approval-flow", e), (e) => {
			Y.current === n && (l(e), f(e.entry));
		});
	});
	function oe(e) {
		Q(e), b(!1), f(e.entry), w(null), U("{}");
	}
	function Q(e) {
		Y.current++, l(e), b(!0), R(null), M(null), D(""), G(null), k("");
	}
	function se(e) {
		z || i === e || (x === null ? (a(e), k(""), D("")) : k("Apply or discard the pending edits first."));
	}
	t(() => {
		let e = (e) => {
			(y || x !== null) && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [y, x]), V([i, o], k, (e, t) => {
		if (i !== "Topology" || !o) return;
		let n = setTimeout(() => {
			t(C("/api/v1/workflow-validations", { workflow: o }, e), M);
		}, 240);
		return () => clearTimeout(n);
	});
	async function ce(e) {
		if (!o || z || x !== null) return;
		let t = Y.current;
		ne(!0), k(""), D("");
		try {
			if (e === "preview") {
				let e = await T("/api/v1/draft-input-preflights", {
					workflow: o,
					...X === "0.1.0" ? {} : { report_version: X }
				}, H);
				t === Y.current && G(e);
			} else if (e === "review") {
				if (!(await C("/api/v1/workflow-release-preflights", { workflow: o })).document_valid) throw Error("Release preflight rejected this draft.");
				let e = await C("/api/v1/workflow-release-target-reviews", { workflow: o });
				if (t === Y.current) {
					if (e.workflow?.id !== o.workflow.id || e.workflow.version !== o.workflow.version || !e.publication_ready || !/^[a-f0-9]{64}$/.test(e.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
					R(e);
				}
			} else if (P && t === Y.current) {
				R(null);
				let e = await C("/api/v1/workflow-releases", {
					workflow: o,
					expected_candidate_checksum: P.candidate_checksum
				});
				if (e.status !== "published" || e.checksum !== P.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
				D("Published " + o.workflow.id + "@" + o.workflow.version);
			}
		} catch (e) {
			t === Y.current && k(A(e));
		} finally {
			ne(!1);
		}
	}
	function le(e) {
		x === null ? f(e) : k("Apply or discard the pending node configuration.");
	}
	function $(e, t, n) {
		if (o && x === null && !z) try {
			Q(_(o, e, t, n));
		} catch (e) {
			k(A(e));
		}
	}
	function ue(e) {
		let t = e;
		if (!t || t.id !== Z?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		Q(h(o, t));
	}
	let de = {
		draft: x,
		change: w,
		report: k,
		busy: z
	};
	return /* @__PURE__ */ c(r, { children: [
		/* @__PURE__ */ c("nav", {
			class: "studio-nav",
			"aria-label": "Workflow workspace",
			children: [
				"Topology",
				"Source",
				"Control plane"
			].map((e) => /* @__PURE__ */ c("button", {
				disabled: z,
				"aria-current": i === e ? "page" : void 0,
				onClick: () => se(e),
				children: e
			}, e))
		}),
		O && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: O
		}),
		i === "Control plane" && /* @__PURE__ */ c(me, { role: K }),
		i === "Source" && o && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(ge, {
				...de,
				source: !0,
				value: o,
				apply: (e) => Q(B(e))
			})]
		}),
		i === "Topology" && /* @__PURE__ */ c(te, {
			workflow: o,
			dirty: y,
			disabled: z || x !== null,
			onLoad: oe,
			onSave: () => b(!1)
		}),
		i === "Topology" && o && /* @__PURE__ */ c("main", {
			class: "studio",
			children: [/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h1", { children: o.workflow.name || o.workflow.id }),
				/* @__PURE__ */ c("span", { children: o.workflow.version }),
				/* @__PURE__ */ c("output", {
					"aria-live": "polite",
					children: j ? j.valid ? "Valid DSL" : j.errors.length + " validation issues" : "Checking…"
				})
			] }), /* @__PURE__ */ c("div", {
				class: "studio-workspace",
				children: [/* @__PURE__ */ c("section", {
					class: "studio-canvas",
					children: [
						/* @__PURE__ */ c("div", {
							class: "studio-viewbar",
							children: [
								/* @__PURE__ */ c("label", { children: ["DSL version", /* @__PURE__ */ c(N, {
									value: o.schema_version,
									disabled: z || x !== null,
									options: Object.keys(F),
									change: (e) => {
										Q({
											...o,
											schema_version: e
										}), g("step");
									}
								})] }),
								/* @__PURE__ */ c(N, {
									"aria-label": "New node type",
									value: p,
									change: g,
									options: F[o.schema_version] ?? []
								}),
								/* @__PURE__ */ c("button", {
									disabled: z || x !== null,
									onClick: () => {
										if (o.nodes.length >= 1e3) {
											k("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = m(o, p);
										Q(e), f(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c("label", { children: [
									"Entry",
									" ",
									/* @__PURE__ */ c(N, {
										value: o.entry,
										disabled: z || x !== null,
										placeholder: "Select entry",
										options: o.nodes.map((e) => [e.id, e.title]),
										change: (e) => Q({
											...o,
											entry: e
										})
									})
								] })
							]
						}),
						/* @__PURE__ */ c(S, {
							workflow: o,
							selected: u,
							onSelect: le,
							onWire: $
						}),
						j && !j.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: j.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						Z && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: Z.title }), /* @__PURE__ */ c("code", { children: Z.type })] }),
							/* @__PURE__ */ c("label", { children: ["Title", /* @__PURE__ */ c("input", {
								disabled: z || x !== null,
								value: Z.title,
								onInput: (e) => Q(h(o, {
									...Z,
									title: e.currentTarget.value
								}))
							})] }),
							d(Z).map(([e, t]) => /* @__PURE__ */ c("label", { children: [e, /* @__PURE__ */ c(N, {
								"aria-label": e + " target",
								value: t,
								disabled: z || x !== null,
								placeholder: "Disconnected",
								options: ie,
								change: (t) => $(Z.id, e, t)
							})] }, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(ge, {
								...de,
								value: Z,
								apply: ue
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: z || x !== null,
								onClick: () => {
									Q(v(o, Z.id)), f("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(o.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c("label", { children: ["Check scope", /* @__PURE__ */ c(N, {
								value: X,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									re(e), G(null);
								}
							})] }),
							/* @__PURE__ */ c("label", { children: ["Test input", /* @__PURE__ */ c("textarea", {
								value: H,
								onInput: (e) => {
									U(e.currentTarget.value), G(null);
								}
							})] }),
							/* @__PURE__ */ c(I, {
								label: "Open input JSON",
								disabled: z,
								open: async (e) => {
									let t = Y.current;
									try {
										let n = await L(e, 1, "JSON input");
										t === Y.current && (U(n), G(null));
									} catch (e) {
										t === Y.current && k(A(e));
									}
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: z || !j?.valid || x !== null,
								onClick: () => ce("preview"),
								children: "Check input"
							}),
							W != null && /* @__PURE__ */ c("pre", { children: JSON.stringify(W, null, 2) })
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							P ? /* @__PURE__ */ c(r, { children: [
								/* @__PURE__ */ c("p", { children: [
									P.workflow.id,
									"@",
									P.workflow.version,
									" ·",
									" ",
									P.target.state
								] }),
								/* @__PURE__ */ c("code", { children: P.candidate_checksum }),
								K === "admin" && /* @__PURE__ */ c("button", {
									disabled: z,
									onClick: () => ce("publish"),
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: z || x !== null || !j?.valid,
								onClick: () => ce("review"),
								children: "Review publication"
							}),
							/* @__PURE__ */ c("output", { children: E })
						] })
					]
				})]
			})]
		})
	] });
}
var ve = document.getElementById("workflow-workspace");
ve && l(/* @__PURE__ */ c(_e, {}), ve);
