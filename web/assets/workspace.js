import { a as e, c as t, i as n, l as r, n as i, o as a, r as o, s, t as c, u as l } from "./vendor.js";
// src/client.ts
async function u(e, t, n) {
	return _(e, t === void 0 ? void 0 : JSON.stringify(t), n);
}
function d(e, t) {
	return !!e && e.id === t.id && e.version === t.version;
}
async function f(e, t, n, r) {
	let i = await u("/api/v1/jobs/" + encodeURIComponent(e), void 0, n);
	if (i.job_id !== e || i.operation !== t || r !== void 0 && i.run_id !== r) throw Error(t === "trigger" ? "Unexpected trigger job." : "Unexpected job receipt.");
	return i;
}
function p(e, t = "Trigger input") {
	let n = window.skill2workflowEditorJson.parseUniqueJson(e, (e) => {
		if (!Number.isFinite(Number(e))) throw Error("Input numbers must be finite.");
	}, !0);
	if (!n || typeof n != "object" || Array.isArray(n)) throw Error(t + " must be a JSON object.");
	return e;
}
function m(e, t, n, r) {
	return h(e, t, "input", n, r);
}
function h(e, t, n, r, i) {
	let a = JSON.stringify(t).slice(0, -1);
	return _(e, a + (a === "{" ? "" : ",") + JSON.stringify(n) + ":" + p(r, n === "form" ? "Approval form" : "Trigger input") + "}", i);
}
var g = class extends Error {
	status;
	constructor(e) {
		super(`Request failed (HTTP ${e}).`), this.status = e;
	}
};
async function _(e, t, n) {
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
		throw new g(r.status);
	}
	return r.json();
}
function v(e, t) {
	let n = URL.createObjectURL(new Blob([JSON.stringify(t, null, 2) + "\n"], { type: "application/json" })), r = document.createElement("a");
	r.href = n, r.download = e, r.click(), setTimeout(() => URL.revokeObjectURL(n), 1e3);
}
function y(e) {
	return e instanceof Error ? e.message : "Request failed.";
}
// src/use-action.ts
function b() {
	let [t, n] = s(!1), [r, i] = s(""), o = e(null);
	a(() => () => o.current?.abort(), []);
	function c() {
		o.current?.abort(), o.current = null, n(!1), i("");
	}
	async function l(e, t = (e) => i(y(e))) {
		if (o.current) return;
		let r = new AbortController();
		o.current = r, n(!0);
		try {
			await e(r.signal);
		} catch (e) {
			r.signal.aborted || t(e);
		} finally {
			r.signal.aborted || (o.current = null, n(!1));
		}
	}
	function u(e, t, n) {
		return l(async (n) => {
			let r = await e(n);
			n.aborted || t(r);
		}, n);
	}
	return {
		busy: t,
		error: r,
		setError: i,
		perform: l,
		read: u,
		clear: c
	};
}
// src/topology.ts
var x = {
	next: "on_success",
	failure: "on_failure",
	fallback: "on_fallback"
};
function S(e) {
	if (e.type === "end" || e.type === "failure") return [];
	let t = (e.branches || []).map((t, n) => [`${e.type === "parallel" ? "parallel" : "branch"}_${n}`, typeof t == "string" ? t : t.to]);
	if (e.type === "decision") return [...t, ["default", e.default || ""]];
	let n = [["next", e.on_success || ""]];
	return e.type !== "start" && n.push(["failure", e.on_failure || ""]), (e.type === "tool_call" || e.on_fallback) && n.push(["fallback", e.on_fallback || ""]), e.type === "parallel" && n.push(...t), e.type === "for_each" && n.push(["body", e.body || ""]), n;
}
function C(e, t, n) {
	let r = e.label?.toLowerCase(), i = r === "success" ? "next" : r === "next" && n !== "0.3.0" ? void 0 : r;
	for (let [e] of t) if (e === i) return e;
	for (let n = t.length - 1; n >= 0; n--) if (t[n][1] === e.to) return t[n][0];
	return t[0]?.[0] || "next";
}
function w(e, t) {
	let n = t;
	for (let r = 2; e.has(n); r++) n = `${t}_${r}`;
	return n;
}
function T(e, t) {
	let n = w(new Set(e.nodes.map((e) => e.id)), t), r = {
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
function E(e, t) {
	let n = e.nodes.find((e) => e.id === t.id);
	if (!n) throw Error("Choose a node in this workflow.");
	let r = e.nodes.map((e) => e === n ? t : e), i = S(n), a = S(t);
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
		let r = C(t, o, e.schema_version), i = s.get(r);
		i && (l.add(r), c.push({
			...t,
			to: i
		}));
	}
	for (let [e, n] of s) if (n && !l.has(e)) {
		let r = w(u, `edge_${t.id}_${e}`);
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
function D(e, t, n) {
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
	let r = t === "body" ? "body" : t === "default" ? "default" : x[t];
	if (!r) throw Error("Choose a valid output port.");
	let i = { ...e };
	return n ? i[r] = n : delete i[r], i;
}
function O(e, t, n, r) {
	let i = e.nodes.find((e) => e.id === t);
	if (!i || !S(i).some((e) => e[0] === n) || r && !e.nodes.some((e) => e.id === r)) throw Error("The selected connection no longer exists.");
	return E(e, D(i, n, r));
}
function k(e, t) {
	return {
		...e,
		entry: e.entry === t ? "" : e.entry,
		nodes: e.nodes.filter((e) => e.id !== t).map((e) => {
			let n = e;
			for (let [r, i] of S(e)) i === t && (n = D(n, r, ""));
			return n;
		}),
		edges: e.edges.filter((e) => e.from !== t && e.to !== t)
	};
}
// src/graph.tsx
var A = 196, j = 68, M = /* @__PURE__ */ new WeakMap();
function N({ workflow: t, selected: a, onSelect: l, onWire: u, active: d }) {
	let f = n(() => {
		let e = M.get(t.edges);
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
			width: A,
			height: j
		});
		return t.edges.forEach((e, t) => {
			n.hasNode("n:" + e.from) && n.hasNode("n:" + e.to) && n.setEdge("n:" + e.from, "n:" + e.to, {}, String(t));
		}), i(n), M.set(t.edges, {
			ids: r,
			diagram: n
		}), n;
	}, [t.nodes, t.edges]), p = n(() => f.edges().map((e) => /* @__PURE__ */ c("polyline", {
		"marker-end": "url(#flow-arrow)",
		points: f.edge(e).points.map((e) => e.x + "," + e.y).join(" ")
	}, e.name)), [f]), m = e(null), h = f.graph(), [g, _] = s(1), v = e(null), y = h.width || 160, b = h.height || 120;
	function x() {
		let e = v.current;
		e && _(Math.min(1, e.clientWidth / y, Math.max(220, e.clientHeight) / b));
	}
	return /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("div", {
		class: "studio-zoom",
		role: "group",
		"aria-label": "Canvas zoom",
		children: [
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom out",
				onClick: () => _((e) => Math.max(.1, e / 1.25)),
				children: "−"
			}),
			/* @__PURE__ */ c("output", { children: [Math.round(g * 100), "%"] }),
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom in",
				onClick: () => _((e) => Math.min(3, e * 1.25)),
				children: "+"
			}),
			/* @__PURE__ */ c("button", {
				onClick: x,
				children: "Fit graph"
			})
		]
	}), /* @__PURE__ */ c("div", {
		ref: v,
		class: "studio-graph",
		"aria-label": "Workflow topology",
		children: /* @__PURE__ */ c("svg", {
			viewBox: `0 0 ${y} ${b}`,
			width: y * g,
			height: b * g,
			role: "group",
			"aria-label": "Workflow nodes and connections",
			onPointerUp: () => {
				m.current = null;
			},
			onPointerCancel: () => {
				m.current = null;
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
				p,
				t.nodes.map((e) => {
					let t = f.node("n:" + e.id), n = u ? S(e) : [];
					return /* @__PURE__ */ c("g", {
						transform: `translate(${t.x - A / 2} ${t.y - j / 2})`,
						role: "button",
						tabindex: 0,
						"aria-label": e.title + " (" + e.type + ")",
						"aria-pressed": a === e.id,
						class: "studio-node" + (a === e.id ? " selected" : "") + (d === e.id ? " running" : ""),
						onClick: () => l(e.id),
						onKeyDown: (t) => {
							(t.key === "Enter" || t.key === " ") && (t.preventDefault(), l(e.id));
						},
						onPointerUp: () => {
							m.current && u?.(m.current.id, m.current.port, e.id), m.current = null;
						},
						children: [
							/* @__PURE__ */ c("title", { children: [
								e.title,
								" · ",
								e.id
							] }),
							/* @__PURE__ */ c("rect", {
								width: A,
								height: j,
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
								cx: A,
								cy: (r + 1) * j / (n.length + 1),
								r: "6",
								class: "port",
								onPointerDown: (n) => {
									n.preventDefault(), n.stopPropagation(), n.currentTarget.hasPointerCapture(n.pointerId) && n.currentTarget.releasePointerCapture(n.pointerId), m.current = {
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
// src/feedback.tsx
function P({ error: e, review: t, label: n = "Refresh run" }) {
	return e ? /* @__PURE__ */ c("p", {
		role: "alert",
		children: [e, t && /* @__PURE__ */ c(r, { children: [" ", /* @__PURE__ */ c("button", {
			type: "button",
			onClick: t,
			children: n
		})] })]
	}) : null;
}
// src/events.ts
function F(e, t, n) {
	let r = "", i = "", a = [];
	for (let t of e.split("\n")) t.startsWith("event:") ? r = t.slice(6).trim() : t.startsWith("id:") ? i = t.slice(3).trim() : t.startsWith("data:") && a.push(t.slice(5).trimStart());
	if (r !== "run_event") return null;
	let o = JSON.parse(a.join("\n"));
	if (o.run_id !== t || !Number.isSafeInteger(o.sequence) || String(o.sequence) !== i || !o.event || typeof o.event.type != "string") throw Error("Invalid run event.");
	if (o.sequence <= n) return null;
	if (o.sequence !== n + 1) throw Error("Run event sequence skipped. Refresh the run.");
	return o;
}
async function I(e, t, n, r) {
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
						let i = F(o.slice(0, n), e, t);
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
function L({ label: e, options: t, placeholder: n, change: r, ...i }) {
	let a = /* @__PURE__ */ c("select", {
		...i,
		onChange: r && ((e) => r(e.currentTarget.value)),
		children: [n !== void 0 && /* @__PURE__ */ c("option", {
			value: "",
			children: n
		}), t.map((e) => {
			let [t, n] = typeof e == "string" ? [e, e] : e;
			return /* @__PURE__ */ c("option", {
				value: t,
				children: n
			}, t);
		})]
	});
	return e === void 0 ? a : /* @__PURE__ */ c("label", { children: [e, a] });
}
function ee({ label: e, value: t, change: n, disabled: r, multiline: i }) {
	return /* @__PURE__ */ c("label", { children: [e, c(i ? "textarea" : "input", {
		value: t,
		disabled: r,
		onInput: (e) => n(e.currentTarget.value)
	})] });
}
// src/documents.tsx
var { examples: R, nodeTypes: te } = {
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
function ne({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
async function re(e, t, n) {
	if (e.size > t * 1024 * 1024) throw Error(`Choose a ${n} of at most ${t} MiB.`);
	return new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
}
function z(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function B(e) {
	return typeof e == "object" && !!e && !Array.isArray(e);
}
function V(e) {
	if (!B(e) || !B(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !Array.isArray(e.nodes) || !Array.isArray(e.edges) || e.nodes.some((e) => !B(e) || typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" || e.branches != null && (!Array.isArray(e.branches) || e.branches.some((t) => e.type === "parallel" ? typeof t != "string" : !B(t) || typeof t.to != "string"))) || e.edges.some((e) => !B(e) || typeof e.from != "string" || typeof e.to != "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function ie(e, t) {
	if (!R.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return V(z(await n.text()));
}
function ae({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: a }) {
	let [o, l] = s(R[0]), { busy: d, error: f, setError: p, perform: m } = b(), [h, _] = s(null), y = e({
		workflow: t,
		dirty: n
	});
	y.current = {
		workflow: t,
		dirty: n
	};
	function x(e) {
		return m(async (n) => {
			let r = t;
			p(""), _(null);
			let a, s = "", c = !1;
			if (!e) a = await ie(o);
			else {
				let t = await re(e, 8, "document");
				if (/\.md$/i.test(e.name)) {
					let e = await u("/api/v1/skill-compiles", {
						skill_markdown: t,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					a = V(e.workflow), e.review.ordered_step_count || (s = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = z(t);
					if (B(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						a = V((await u("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (t) {
						if (!(t instanceof g) || t.status !== 400 || !B(e.extra)) throw t;
						a = V(e.extra.source_workflow), s = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", c = !0;
					}
					else a = V(e);
				}
			}
			n.aborted || (y.current.dirty || y.current.workflow !== r || s ? _({
				draft: a,
				recover: c,
				reason: s || "The current draft has unsaved edits."
			}) : i(a));
		});
	}
	function S(e = !1) {
		if (t) {
			if (e) return m(async () => {
				let e = await u("/api/v1/graph-exports", { workflow: t });
				v(t.workflow.id + ".litegraph.json", e.graph);
			});
			v(t.workflow.id + ".workflow.json", t), a();
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-docs",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(L, {
						"aria-label": "Workflow example",
						value: o,
						disabled: d || r,
						options: R,
						change: l
					}),
					/* @__PURE__ */ c("button", {
						disabled: d || r,
						onClick: () => x(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(ne, {
						label: "Open DSL or SKILL.md",
						accept: ".json,.md",
						disabled: d || r,
						open: x
					}),
					/* @__PURE__ */ c("button", {
						disabled: !t || r || d,
						onClick: () => S(),
						children: "Save DSL"
					}),
					/* @__PURE__ */ c("button", {
						disabled: !t || r || d,
						onClick: () => S(!0),
						children: "Save graph"
					})
				]
			}),
			/* @__PURE__ */ c(P, { error: f }),
			h && /* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c("span", { children: h.reason }),
					/* @__PURE__ */ c("button", {
						onClick: () => {
							i(h.draft), _(null);
						},
						disabled: r,
						children: h.recover ? "Open embedded DSL" : "Replace draft"
					}),
					/* @__PURE__ */ c("button", {
						onClick: () => _(null),
						children: "Keep current draft"
					})
				]
			})
		]
	});
}
// src/use-reads.ts
function H(e, t, n) {
	a(() => {
		let e = new AbortController(), { signal: r } = e, i = n(r, (e, n) => {
			e.then((e) => {
				if (!r.aborted) return n(e);
			}).catch((e) => {
				r.aborted || t(y(e));
			});
		});
		return () => {
			e.abort(), i?.();
		};
	}, e);
}
// src/approval.tsx
function oe({ runId: t, sequence: n, votesRecorded: r, node: i, onDecided: a }) {
	let o = i.form_schema, l = e(/* @__PURE__ */ new Map()), { busy: d, error: p, setError: m, perform: _, read: v } = b(), [x, S] = s(null), [C, w] = s(!1), [T, E] = s(null), [D, O] = s(null), k = i.quorum;
	H([
		t,
		n,
		r,
		!!k
	], m, (e, r) => {
		k && r(u(`/api/v1/runs/${encodeURIComponent(t)}/approval-votes/${n}`, void 0, e), (e) => {
			if (e.run_id !== t || e.waiting_event_sequence !== n) throw Error("Unexpected vote receipt.");
			O(e);
		});
	});
	function A(e) {
		if (T !== null) return l.current.get(null) ?? T;
		let t = [];
		for (let [n, r] of Object.entries(o?.properties || {})) {
			let i = l.current.get(n);
			if (i === void 0 || i === "" && r.type !== "string") {
				if (e && o?.required?.includes(n)) throw Error("Complete the required field " + n + ".");
			} else {
				let e = r.type === "string" ? JSON.stringify(i) : i;
				t.push(JSON.stringify(n) + ":" + e);
			}
		}
		return "{" + t.join(",") + "}";
	}
	function j(e) {
		if (!(x || C)) return _(async () => {
			m("");
			let r = "/api/v1/runs/" + encodeURIComponent(t) + "/resume?wait_ms=3000", i = {
				approved: e,
				expected_waiting_sequence: n
			}, s = o ? h(r, i, "form", A(!0)) : u(r, i);
			w(!0);
			let c = await s;
			if (c.run_id !== t) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
			if ("job_id" in c) S(c);
			else if (c.approved === e) a();
			else throw Error("Decision unconfirmed. Refresh the run before retrying.");
		}, (e) => {
			e instanceof g && [400, 422].includes(e.status) && w(!1), m(y(e));
		});
	}
	function M() {
		if (x) return v((e) => f(x.job_id, "resume", e, t), (e) => {
			e.status === "succeeded" ? a() : (S(e), e.error && m(e.error.message));
		});
	}
	let N = k && /* @__PURE__ */ c("p", { children: [
		r,
		" of ",
		k.required,
		" approvals recorded."
	] });
	if (k && (!D || D.recorded_approved !== null || !k.approvers.includes(D.actor_id))) {
		let e = D ? D.recorded_approved === null ? "This gate is assigned to other approvers." : D.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded." : "Checking your vote…";
		return /* @__PURE__ */ c("section", {
			class: "studio-approval",
			children: [
				/* @__PURE__ */ c("h3", { children: i.title }),
				N,
				p ? /* @__PURE__ */ c(P, {
					error: p,
					review: a
				}) : /* @__PURE__ */ c("p", { children: e })
			]
		});
	}
	function F(e) {
		let t = e.target;
		l.current.set(t.dataset.approvalField ?? null, t.value);
	}
	let I = d || C || !!x;
	return /* @__PURE__ */ c("form", {
		class: "studio-approval",
		onInput: F,
		onChange: F,
		onSubmit: (e) => {
			e.preventDefault(), j(e.submitter?.value !== "reject");
		},
		children: [
			/* @__PURE__ */ c("h3", { children: i.title }),
			N,
			o && T === null && /* @__PURE__ */ c("button", {
				type: "button",
				disabled: I,
				onClick: () => E(A(!1)),
				children: "Edit form as JSON"
			}),
			T !== null && /* @__PURE__ */ c("label", { children: ["Approval form JSON", /* @__PURE__ */ c("textarea", {
				defaultValue: l.current.get(null) ?? T,
				disabled: I
			})] }),
			T === null && Object.entries(o?.properties || {}).map(([e, t]) => {
				let n = t.type === "boolean" ? ["true", "false"] : t.enum?.map((e) => typeof e == "string" ? e : JSON.stringify(e)), r = {
					"aria-label": t.title || e,
					"data-approval-field": e,
					defaultValue: l.current.get(e) ?? "",
					required: t.type !== "string" && o?.required?.includes(e),
					disabled: I
				}, i = t.type === "integer" || t.type === "number";
				return /* @__PURE__ */ c("label", { children: [t.title || e, n ? /* @__PURE__ */ c(L, {
					...r,
					placeholder: "Choose",
					options: n
				}) : t.type === "object" || t.type === "array" ? /* @__PURE__ */ c("textarea", { ...r }) : i ? /* @__PURE__ */ c("input", {
					...r,
					type: "number",
					step: t.type === "integer" ? "1" : "any"
				}) : /* @__PURE__ */ c("input", {
					...r,
					type: "text"
				})] }, e);
			}),
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: ["Approve", "Reject"].map((e) => /* @__PURE__ */ c("button", {
					disabled: I,
					type: "submit",
					value: e.toLowerCase(),
					children: e
				}, e))
			}),
			x && /* @__PURE__ */ c("p", { children: [
				x.status,
				" · ",
				x.job_id,
				" ",
				/* @__PURE__ */ c("button", {
					type: "button",
					disabled: d,
					onClick: M,
					children: "Check decision"
				})
			] }),
			/* @__PURE__ */ c(P, {
				error: p,
				review: C ? a : void 0,
				label: "Review current run"
			})
		]
	});
}
// src/record-index.ts
function U(e, t) {
	let n = e[t];
	return Array.isArray(n) ? n.join(", ") : String(n ?? "");
}
function W(e, t) {
	let n = e.map((e, n) => {
		let r = t.map((t) => U(e, t));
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
var G = [
	"run_id",
	"workflow_id",
	"status",
	"current_node"
], K = [
	"workflow_id",
	"version",
	"status"
], q = [
	"type",
	"workflow_id",
	"run_id",
	"timestamp"
];
function J({ views: e, value: t, change: n }) {
	return /* @__PURE__ */ c(r, { children: Object.keys(e).map((r) => /* @__PURE__ */ c("button", {
		"aria-pressed": r === t,
		onClick: () => n(r),
		children: e[r].title ?? r
	}, r)) });
}
function Y({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function se({ label: e, change: t }) {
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
function ce(t, r) {
	let i = n(() => W(t, r), [t, r]), a = e(""), [, o] = s(0), c = i(a.current);
	function l(e) {
		let t = i(a.current);
		a.current = e, i(e) !== t && o((e) => e + 1);
	}
	return {
		entries: c,
		change: l
	};
}
function X({ entries: t, columns: r, choose: i }) {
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
		columns: [...K, "aliases"]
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
		columns: G
	},
	audit: {
		path: "/api/v1/audit-events?max_items=100",
		field: "events",
		columns: q
	},
	readiness: {
		path: "/api/v1/operational-readiness",
		field: "",
		columns: []
	}
}, le = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function ue({ path: e, title: t }) {
	let [n, r] = s("Checking…");
	return H([e], r, (t, n) => {
		n(u(e, void 0, t), (e) => r(e.status));
	}), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var Q = [];
function de(e, t) {
	let [n, r] = s(null), i = n?.path === e ? n : null, { busy: a, error: o, setError: c, clear: l, read: d } = b();
	function f(e, t) {
		return l(), d(e, t);
	}
	function p(n = "") {
		let i = n ? (e.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(n) : "";
		return f((t) => u(e + i, void 0, t), (i) => {
			let a = t ? i[t] : [];
			if (!Array.isArray(a)) throw Error("Unexpected service projection.");
			r((t) => ({
				path: e,
				page: i,
				rows: n && t?.path === e ? [...t.rows, ...a] : a
			}));
		});
	}
	function m() {
		r(null), p();
	}
	let h = i?.page.window?.next_cursor;
	return {
		page: i?.page,
		rows: i?.rows ?? Q,
		busy: a,
		error: o,
		setError: c,
		run: f,
		load: p,
		reset: m,
		older: h ? () => p(h) : void 0
	};
}
function fe({ openRun: e, role: n }) {
	let [r, i] = s("versions"), [a, o] = s(null), [l, d] = s(0), f = Z[r], { page: p, rows: m, busy: h, error: g, setError: _, older: b, reset: x } = de(f.path, f.field), S = p?.window, C = S?.truncated || S?.has_more, { entries: w, change: T } = ce(m, f.columns);
	t(() => {
		o(null), x();
	}, [r, l]);
	function E(t) {
		r === "runs" ? e(U(t, "run_id")) : o(t);
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(J, {
						views: Z,
						value: r,
						change: i
					}),
					/* @__PURE__ */ c("button", {
						disabled: h,
						onClick: () => d((e) => e + 1),
						children: "Reload"
					}),
					/* @__PURE__ */ c("button", {
						onClick: async () => {
							try {
								v("skill2workflow-support-bundle.json", await u("/api/v1/support-bundle"));
							} catch (e) {
								_(y(e));
							}
						},
						children: "Download support bundle"
					})
				]
			}),
			/* @__PURE__ */ c(se, {
				label: "Filter service records",
				change: T
			}),
			/* @__PURE__ */ c(P, { error: g }),
			S && /* @__PURE__ */ c("p", { children: [
				m.length,
				" loaded of ",
				S.total,
				C && " · bounded window"
			] }),
			r === "readiness" ? /* @__PURE__ */ c("div", { children: [
				/* @__PURE__ */ c(ue, {
					path: "/healthz",
					title: "Service health"
				}),
				/* @__PURE__ */ c(ue, {
					path: "/readyz",
					title: "Service readiness"
				}),
				p && /* @__PURE__ */ c(Y, { data: p })
			] }, l) : /* @__PURE__ */ c(X, {
				entries: w,
				columns: Z[r].columns,
				choose: E
			}),
			b && /* @__PURE__ */ c("button", {
				disabled: h,
				onClick: b,
				children: "Load older records"
			}),
			p && a && r === "versions" && /* @__PURE__ */ c(pe, {
				role: n,
				row: a,
				complete: !C,
				versions: m,
				openRun: e,
				refresh: () => d((e) => e + 1)
			}, U(a, "workflow_id") + ":" + U(a, "version")),
			p && a && r === "schedules" && /* @__PURE__ */ c(me, {
				mayReview: n === "admin",
				schedule: U(a, "schedule_id")
			}, U(a, "schedule_id")),
			p && a && r === "audit" && /* @__PURE__ */ c(Y, { data: a })
		]
	});
}
function pe({ role: t, row: n, versions: i, complete: a, openRun: o, refresh: l }) {
	let d = U(n, "workflow_id"), p = U(n, "version"), h = encodeURIComponent(d) + "/" + encodeURIComponent(p), [g, _] = s("{}"), [v, y] = s(""), [x, S] = s(null), { busy: C, error: w, setError: T, read: E } = b(), [D, O] = s(!1), [k, A] = s(""), [j, M] = s(""), N = e(crypto.randomUUID()), [F, I] = s("");
	function R(e, t) {
		return T(""), A(""), E(e, (e) => {
			S(e), t?.(e);
		});
	}
	function te(e) {
		return R((t) => u(e, void 0, t));
	}
	function ne() {
		return R((e) => m("/api/v1/workflow-preflights/" + h, {}, g, e), (e) => O(e.ready === !0));
	}
	function re() {
		return R((e) => f(F, "trigger", e), (e) => {
			e.status === "succeeded" && (M(String(e.run_id)), I(""));
		});
	}
	function z(e) {
		return e === "trigger" ? R((e) => m("/api/v1/triggers/" + h + "?wait_ms=3000", {
			source: "live-ui",
			idempotency_key: N.current
		}, g, e), (e) => {
			typeof e.job_id == "string" ? I(e.job_id) : typeof e.run_id == "string" && M(e.run_id), O(!1);
		}) : (T(""), A(""), E((t) => {
			if (e === "deprecate") return u("/api/v1/workflow-deprecations", {
				workflow_id: d,
				version: p,
				expected_checksum: n.checksum,
				expected_aliases: n.aliases
			}, t);
			let r = i.find((e) => e.workflow_id === d && Array.isArray(e.aliases) && e.aliases.includes("production"));
			if (!r && !a) throw Error("Refresh a complete registry before changing the production alias.");
			return u("/api/v1/workflow-promotions", {
				workflow_id: d,
				version: p,
				alias: "production",
				expected_current_version: r?.version || ""
			}, t);
		}, () => {
			S(null), l();
		}));
	}
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: [
				d,
				" · ",
				p
			] }),
			/* @__PURE__ */ c("fieldset", {
				disabled: C,
				children: [
					/* @__PURE__ */ c("button", {
						onClick: () => te("/api/v1/workflow-explanations/" + h),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c(L, {
						label: "Compare to",
						value: v,
						change: y,
						placeholder: "Select version",
						options: i.filter((e) => e.workflow_id === d && e.version !== p).map((e) => U(e, "version"))
					}),
					/* @__PURE__ */ c("button", {
						disabled: !v,
						onClick: () => te("/api/v1/workflow-diffs/" + h + "/" + encodeURIComponent(v)),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c(ee, {
						label: "Trigger input JSON",
						value: g,
						multiline: !0,
						change: (e) => {
							_(e), O(!1), A(""), M(""), I(""), S(null), N.current = crypto.randomUUID();
						}
					}),
					/* @__PURE__ */ c("button", {
						onClick: ne,
						children: "Check trigger input"
					}),
					(t === "admin" || t === "operator") && /* @__PURE__ */ c("button", {
						disabled: !D,
						onClick: () => A("trigger"),
						children: "Start run"
					}),
					F && /* @__PURE__ */ c("button", {
						onClick: re,
						children: "Check trigger job"
					}),
					j && /* @__PURE__ */ c("button", {
						onClick: () => o(j),
						children: "Review started run"
					}),
					t === "admin" && n.status === "published" && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("button", {
						onClick: () => A("promote"),
						children: "Promote to production"
					}), /* @__PURE__ */ c("button", {
						onClick: () => A("deprecate"),
						children: "Deprecate version"
					})] }),
					k && /* @__PURE__ */ c("div", {
						role: "group",
						children: [
							/* @__PURE__ */ c("p", { children: [
								k,
								" · ",
								d,
								"@",
								p
							] }),
							/* @__PURE__ */ c("button", {
								onClick: () => z(k),
								children: ["Confirm ", k]
							}),
							/* @__PURE__ */ c("button", {
								onClick: () => A(""),
								children: "Keep existing state"
							})
						]
					})
				]
			}),
			/* @__PURE__ */ c(P, { error: w }),
			x != null && /* @__PURE__ */ c(Y, { data: x })
		]
	});
}
function me({ schedule: e, mayReview: t }) {
	let [i, a] = s(null), [o, l] = s("no_conclusion"), [d, f] = s(!1), { page: p, rows: m, busy: h, error: g, load: _, older: v, run: y } = de("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function b() {
		i && (f(!1), y((e) => u("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(U(i, "dispatch_id")) + "/review", {
			expected_completed_at: i.completed_at,
			outcome: o
		}, e), () => {
			a(null), _();
		}));
	}
	let x = n(() => W(m, le)(""), [m]);
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: e }),
			/* @__PURE__ */ c("button", {
				disabled: h,
				onClick: () => _(),
				children: "Load dispatch evidence"
			}),
			p && /* @__PURE__ */ c(X, {
				entries: x,
				columns: le,
				choose: (e) => {
					a(e), f(!1);
				}
			}),
			v && /* @__PURE__ */ c("button", {
				disabled: h,
				onClick: v,
				children: "Load older dispatches"
			}),
			i && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c(Y, { data: i }), t && i.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: h,
				children: [
					/* @__PURE__ */ c(L, {
						label: "Review outcome",
						value: o,
						options: [
							"no_conclusion",
							"effect_confirmed",
							"effect_not_observed"
						],
						change: (e) => {
							l(e), f(!1);
						}
					}),
					/* @__PURE__ */ c("button", {
						onClick: () => f(!0),
						children: "Record review"
					}),
					d && /* @__PURE__ */ c("button", {
						onClick: b,
						children: ["Confirm review for ", U(i, "dispatch_id")]
					})
				]
			})] }),
			/* @__PURE__ */ c(P, { error: g })
		]
	});
}
// src/snapshot.tsx
var $ = {
	runs: {
		title: "Runs",
		columns: G
	},
	workflows: {
		title: "Registry",
		columns: K
	},
	audit_events: {
		title: "Audit",
		columns: q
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
}, he = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, ge = Object.keys(he);
function _e(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !t.summary || typeof t.summary != "object" || ge.some((e) => {
		let n = t.summary[e];
		return typeof n != "number" || !Number.isSafeInteger(n) || n < 0;
	}) || !t.operator_insights || Object.keys($).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function ve({ snapshot: e, openRun: r }) {
	let [i, a] = s("runs"), [o, l] = s(null);
	t(() => l(null), [e, i]);
	let { columns: u } = $[i], d = e[i], f = e.window?.[i], { entries: p, change: m } = ce(d, u), h = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: ge.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: he[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c(J, {
				views: $,
				value: i,
				change: a
			}), /* @__PURE__ */ c(se, {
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
			children: /* @__PURE__ */ c(X, {
				entries: p,
				columns: u,
				choose: (e) => i === "runs" && r ? r(U(e, "run_id")) : l(e)
			})
		}),
		o && /* @__PURE__ */ c(Y, { data: o })
	] });
}
// src/monitor.tsx
function ye({ role: e }) {
	let [t, n] = s(null), [r, i] = s(""), [a, o] = s(0), { error: l, setError: d, clear: f, read: p } = b(), [m, h] = s("live"), [g, _] = s(!1), v = m === "live", [y, x] = s(null), S = m === "file" ? y : t;
	H([a, m], d, (e, t) => {
		m !== "file" && (d(""), t(u(v ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e), (e) => n(_e(e))));
	});
	function C(e) {
		f(), h(e), n(null), i(""), _(!1);
	}
	function w(e) {
		C("file"), x(null), p(() => re(e, 8, "snapshot"), (e) => x(_e(JSON.parse(e))));
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c(L, {
					"aria-label": "Snapshot source",
					value: m,
					change: C,
					options: [
						["live", "Live service"],
						["sample", "Example snapshot"],
						["file", "Local file"]
					]
				}),
				m === "file" ? /* @__PURE__ */ c(ne, {
					label: "Open snapshot",
					open: w
				}) : /* @__PURE__ */ c("button", {
					onClick: () => o((e) => e + 1),
					children: "Refresh"
				}),
				v && /* @__PURE__ */ c("button", {
					onClick: () => {
						i(""), _(!g);
					},
					children: g ? "View snapshot" : "Operator tools"
				})
			] }),
			/* @__PURE__ */ c(P, { error: l }),
			v && g ? /* @__PURE__ */ c(fe, {
				role: e,
				openRun: (e) => {
					_(!1), i(e);
				}
			}) : S && /* @__PURE__ */ c(ve, {
				snapshot: S,
				openRun: v ? i : void 0
			}),
			v && r && /* @__PURE__ */ c(xe, {
				id: r,
				role: e,
				refresh: a,
				reload: () => o((e) => e + 1),
				fail: d
			}, r)
		]
	});
}
var be = /* @__PURE__ */ new Set([
	"run_completed",
	"run_failed",
	"run_cancelled",
	"run_interrupted",
	"human_gate_waiting",
	"human_gate_resumed"
]);
function xe({ id: e, role: t, refresh: r, reload: i, fail: a }) {
	let [o, l] = s(null), [f, p] = s(null), [m, h] = s(null), [g, _] = s(0), [v, y] = s(null), b = o?.run, x = o?.refresh === r, S = x && b?.status === "waiting";
	H([r], a, (t, n) => {
		h(null), n(u("/runs/" + encodeURIComponent(e), void 0, t).catch((e) => {
			throw t.aborted || l(null), e;
		}), async (n) => {
			if (n.run.run_id !== e) throw l(null), Error("Run detail belongs to another run.");
			l({
				run: n.run,
				events: n.events,
				refresh: r
			}), n.run.status === "waiting" && _((e) => e + 1), [
				"completed",
				"failed",
				"cancelled",
				"interrupted"
			].includes(n.run.status) || await I(e, n.events.at(-1)?.sequence || 0, t, (e) => !t.aborted && (l((t) => t && {
				...t,
				events: [...t.events.slice(-99), e]
			}), e.type === "gate_vote_recorded" && _((e) => e + 1), !be.has(e.type) || (i(), !1)));
		});
	}), H([S, g], a, (t, n) => {
		S && n(u("/api/v1/runs/" + encodeURIComponent(e) + "/approval", void 0, t), (t) => {
			if (t.run_id !== e) throw Error("Approval belongs to another run.");
			h(t.gate);
		});
	}), H([
		b?.workflow_id,
		b?.workflow_version,
		x
	], a, (e, t) => {
		if (!x || !b) return;
		let n = {
			id: b.workflow_id,
			version: b.workflow_version
		};
		d(f?.workflow, n) || t(u("/api/v1/workflow-definitions/" + encodeURIComponent(n.id) + "/" + encodeURIComponent(n.version), void 0, e), (e) => {
			if (!d(e.workflow, n)) throw Error("Topology belongs to another workflow version.");
			p(e);
		});
	});
	let C = typeof v == "string" ? v : v?.node_id, w = o?.events, T = n(() => {
		if (w) {
			for (let e = w.length - 1; e >= 0; e--) if (w[e].node_id) return w[e].node_id;
		}
		return b?.current_node;
	}, [w, b?.current_node]), E = v === null ? T : void 0, D = n(() => f && /* @__PURE__ */ c(N, {
		workflow: f,
		selected: C ?? "",
		onSelect: y,
		active: E
	}), [
		f,
		C,
		E
	]);
	if (!b || !w) return null;
	let O = t === "admin" || t === "approver", k = (e) => e.sequence + " · " + e.type + " · " + (e.node_id || b.workflow_id), A = typeof v == "string" ? w.filter((e) => e.node_id === v) : w;
	return /* @__PURE__ */ c("article", { children: [
		/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: e }), /* @__PURE__ */ c("span", { children: b.status })] }),
		S && m && (O ? /* @__PURE__ */ c(oe, {
			runId: e,
			node: m.node,
			votesRecorded: m.votes_recorded,
			sequence: m.expected_waiting_sequence,
			onDecided: i
		}, m.node.id + ":" + m.expected_waiting_sequence) : /* @__PURE__ */ c("p", { children: [m.node.title, " · Waiting for approval"] })),
		x && (t === "admin" || t === "operator") && [
			"waiting",
			"running",
			"created"
		].includes(b.status) && /* @__PURE__ */ c(Se, {
			id: e,
			onReview: i
		}, r),
		D,
		v !== null && /* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c("output", {
				"aria-label": "Replay position",
				children: typeof v == "string" ? "Events for " + v : k(v)
			}), /* @__PURE__ */ c("button", {
				onClick: () => y(null),
				children: "Follow latest event"
			})]
		}),
		!A.length && typeof v == "string" && /* @__PURE__ */ c("p", { children: "No events for this node in the current window." }),
		/* @__PURE__ */ c("ol", {
			"aria-label": "Run event history",
			children: A.map((e) => /* @__PURE__ */ c("li", { children: /* @__PURE__ */ c("button", {
				"aria-pressed": typeof v == "object" && v?.sequence === e.sequence,
				onClick: () => y(e),
				children: k(e)
			}) }, e.sequence))
		})
	] });
}
function Se({ id: e, onReview: t }) {
	let [n, i] = s(!1), [a, o] = s(!1), { error: l, perform: d } = b();
	function f() {
		if (!a) return d(async (n) => {
			o(!0);
			let r = await u("/runs/" + encodeURIComponent(e) + "/cancel", {}, n);
			if (r.run_id !== e || !r.status) throw Error("Cancellation unconfirmed.");
			n.aborted || t();
		});
	}
	return /* @__PURE__ */ c("section", { children: [n ? /* @__PURE__ */ c(r, { children: [
		/* @__PURE__ */ c("p", { children: [
			"Request cancellation of ",
			e,
			"?"
		] }),
		/* @__PURE__ */ c("button", {
			disabled: a,
			onClick: f,
			children: "Confirm cancellation"
		}),
		/* @__PURE__ */ c("button", {
			disabled: a,
			onClick: () => i(!1),
			children: "Keep running"
		})
	] }) : /* @__PURE__ */ c("button", {
		onClick: () => i(!0),
		children: "Cancel run"
	}), /* @__PURE__ */ c(P, {
		error: l,
		review: t
	})] });
}
// src/source.tsx
function Ce({ value: e, draft: t, change: i, apply: a, report: o, source: s, busy: l }) {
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
					a(z(t)), i(null);
				} catch (e) {
					o(y(e));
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
function we() {
	let [i, a] = s(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [o, l] = s(null), [f, p] = s(""), [h, g] = s("step"), [_, v] = s(!1), [x, C] = s(null), [w, D] = s(""), { busy: A, error: j, setError: M, perform: P, read: F } = b(), [I, R] = s(null), [z, B] = s(null), [oe, U] = s("{}"), [W, G] = s(null), K = b(), q = b(), J = A || K.busy, [Y, se] = s(null), ce = i === "Control plane" || z !== null;
	H([ce], () => se(null), (e, t) => {
		ce && t(u("/api/v1/workspace-access", void 0, e), (e) => se(e.role));
	});
	let X = e(0);
	function Z() {
		K.clear(), G(null);
	}
	let [le, ue] = s("0.1.0"), Q = o?.nodes.find((e) => e.id === f), de = n(() => o?.nodes.map((e) => [e.id, e.title]) ?? [], [o?.nodes]), fe = n(() => de.map(([e, t]) => [e, t + " · " + e]), [de]), pe = i !== "Control plane";
	H([pe, o], M, (e, t) => {
		if (!pe || o) return;
		let n = X.current;
		t(ie("approval-flow", e), (e) => {
			X.current === n && (l(e), p(e.entry));
		});
	});
	function me(e) {
		$(e), v(!1), p(e.entry), C(null), U("{}");
	}
	function $(e) {
		X.current++, q.clear(), l(e), v(!0), B(null), R(null), D(""), Z(), M("");
	}
	function he(e) {
		J || i === e || (x === null ? (a(e), M(""), D("")) : M("Apply or discard the pending edits first."));
	}
	t(() => {
		let e = (e) => {
			(_ || x !== null) && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [_, x]), H([i, o], M, (e, t) => {
		if (i !== "Topology" || !o) return;
		let n = setTimeout(() => {
			t(u("/api/v1/workflow-validations", { workflow: o }, e), R);
		}, 240);
		return () => clearTimeout(n);
	});
	function ge(e) {
		q.clear(), U(e), Z();
	}
	function _e() {
		o && x === null && !A && (D(""), M(""), K.read((e) => m("/api/v1/draft-input-preflights", {
			workflow: o,
			...le === "0.1.0" ? {} : { report_version: le }
		}, oe, e), (e) => G({ report: e }), (e) => G({ error: y(e) })));
	}
	function ve() {
		if (!o || x !== null) return;
		let e = X.current;
		M(""), D("");
		let t = (t) => {
			e === X.current && M(y(t));
		};
		return z ? P(async () => {
			B(null);
			let e = await u("/api/v1/workflow-releases", {
				workflow: o,
				expected_candidate_checksum: z.candidate_checksum
			});
			if (e.status !== "published" || e.checksum !== z.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
			D("Published " + o.workflow.id + "@" + o.workflow.version);
		}, t) : F((e) => u("/api/v1/workflow-release-target-reviews", { workflow: o }, e), (t) => {
			if (e === X.current) {
				if (!d(t.workflow, o.workflow) || t.publication_ready !== !0 || !["new", "idempotent"].includes(t.target?.state) || typeof t.candidate_checksum != "string" || !/^[a-f0-9]{64}$/.test(t.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
				B(t);
			}
		}, t);
	}
	function be(e) {
		x === null ? p(e) : M("Apply or discard the pending node configuration.");
	}
	function xe(e, t, n) {
		if (o && x === null && !J) try {
			$(O(o, e, t, n));
		} catch (e) {
			M(y(e));
		}
	}
	function Se(e) {
		let t = e;
		if (!t || t.id !== Q?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		$(E(o, t));
	}
	let we = {
		draft: x,
		change: C,
		report: M,
		busy: J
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
				disabled: J,
				"aria-current": i === e ? "page" : void 0,
				onClick: () => he(e),
				children: e
			}, e))
		}),
		j && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: j
		}),
		i === "Control plane" && /* @__PURE__ */ c(ye, { role: Y }),
		i === "Source" && o && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(Ce, {
				...we,
				source: !0,
				value: o,
				apply: (e) => $(V(e))
			})]
		}),
		i === "Topology" && /* @__PURE__ */ c(ae, {
			workflow: o,
			dirty: _,
			disabled: J || x !== null,
			onLoad: me,
			onSave: () => v(!1)
		}),
		i === "Topology" && o && /* @__PURE__ */ c("main", {
			class: "studio",
			children: [/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h1", { children: o.workflow.name || o.workflow.id }),
				/* @__PURE__ */ c("span", { children: o.workflow.version }),
				/* @__PURE__ */ c("output", {
					"aria-live": "polite",
					children: I ? I.valid ? "Valid DSL" : I.errors.length + " validation issues" : "Checking…"
				})
			] }), /* @__PURE__ */ c("div", {
				class: "studio-workspace",
				children: [/* @__PURE__ */ c("section", {
					class: "studio-canvas",
					children: [
						/* @__PURE__ */ c("div", {
							class: "studio-viewbar",
							children: [
								/* @__PURE__ */ c(L, {
									label: "DSL version",
									value: o.schema_version,
									disabled: J || x !== null,
									options: Object.keys(te),
									change: (e) => {
										$({
											...o,
											schema_version: e
										}), g("step");
									}
								}),
								/* @__PURE__ */ c(L, {
									"aria-label": "New node type",
									value: h,
									change: g,
									options: te[o.schema_version] ?? []
								}),
								/* @__PURE__ */ c("button", {
									disabled: J || x !== null,
									onClick: () => {
										if (o.nodes.length >= 1e3) {
											M("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = T(o, h);
										$(e), p(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c(L, {
									label: "Entry",
									value: o.entry,
									disabled: J || x !== null,
									placeholder: "Select entry",
									options: de,
									change: (e) => $({
										...o,
										entry: e
									})
								})
							]
						}),
						/* @__PURE__ */ c(N, {
							workflow: o,
							selected: f,
							onSelect: be,
							onWire: xe
						}),
						I && !I.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: I.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						Q && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: Q.title }), /* @__PURE__ */ c("code", { children: Q.type })] }),
							/* @__PURE__ */ c(ee, {
								label: "Title",
								value: Q.title,
								disabled: J || x !== null,
								change: (e) => $(E(o, {
									...Q,
									title: e
								}))
							}),
							S(Q).map(([e, t]) => /* @__PURE__ */ c(L, {
								label: e,
								"aria-label": e + " target",
								value: t,
								disabled: J || x !== null,
								placeholder: "Disconnected",
								options: fe,
								change: (t) => xe(Q.id, e, t)
							}, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(Ce, {
								...we,
								value: Q,
								apply: Se
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: J || x !== null,
								onClick: () => {
									$(k(o, Q.id)), p("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(o.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c(L, {
								label: "Check scope",
								value: le,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									ue(e), Z();
								}
							}),
							/* @__PURE__ */ c(ee, {
								label: "Test input",
								value: oe,
								change: ge,
								multiline: !0
							}),
							/* @__PURE__ */ c(ne, {
								label: "Open input JSON",
								disabled: J,
								open: (e) => {
									q.clear(), q.read(() => re(e, 1, "JSON input"), ge, (e) => M(y(e)));
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: J || !I?.valid || x !== null,
								onClick: _e,
								children: "Check input"
							}),
							W && ("error" in W ? /* @__PURE__ */ c("p", {
								class: "studio-alert",
								role: "alert",
								children: W.error
							}) : /* @__PURE__ */ c("pre", { children: JSON.stringify(W.report, null, 2) }))
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							z ? /* @__PURE__ */ c(r, { children: [
								/* @__PURE__ */ c("p", { children: [
									z.workflow.id,
									"@",
									z.workflow.version,
									" ·",
									" ",
									z.target.state
								] }),
								/* @__PURE__ */ c("code", { children: z.candidate_checksum }),
								Y === "admin" && /* @__PURE__ */ c("button", {
									disabled: J,
									onClick: ve,
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: J || x !== null || !I?.valid,
								onClick: ve,
								children: "Review publication"
							}),
							/* @__PURE__ */ c("output", { children: w })
						] })
					]
				})]
			})]
		})
	] });
}
var Te = document.getElementById("workflow-workspace");
Te && l(/* @__PURE__ */ c(we, {}), Te);
