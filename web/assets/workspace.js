import { a as e, c as t, i as n, l as r, n as i, o as a, r as o, s, t as c, u as l } from "./vendor.js";
// src/client.ts
async function u(e, t, n) {
	return h(e, t === void 0 ? void 0 : JSON.stringify(t), n);
}
function d(e, t = "Trigger input") {
	let n = window.skill2workflowEditorJson.parseUniqueJson(e, (e) => {
		if (!Number.isFinite(Number(e))) throw Error("Input numbers must be finite.");
	}, !0);
	if (!n || typeof n != "object" || Array.isArray(n)) throw Error(t + " must be a JSON object.");
	return e;
}
function f(e, t, n, r) {
	return p(e, t, "input", n, r);
}
function p(e, t, n, r, i) {
	let a = JSON.stringify(t).slice(0, -1);
	return h(e, a + (a === "{" ? "" : ",") + JSON.stringify(n) + ":" + d(r, n === "form" ? "Approval form" : "Trigger input") + "}", i);
}
var m = class extends Error {
	status;
	constructor(e) {
		super(`Request failed (HTTP ${e}).`), this.status = e;
	}
};
async function h(e, t, n) {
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
		throw new m(r.status);
	}
	return r.json();
}
function g(e, t) {
	let n = URL.createObjectURL(new Blob([JSON.stringify(t, null, 2) + "\n"], { type: "application/json" })), r = document.createElement("a");
	r.href = n, r.download = e, r.click(), setTimeout(() => URL.revokeObjectURL(n), 1e3);
}
function _(e) {
	return e instanceof Error ? e.message : "Request failed.";
}
// src/use-action.ts
function v() {
	let [t, n] = s(!1), [r, i] = s(""), o = e(null);
	a(() => () => o.current?.abort(), []);
	function c() {
		o.current?.abort(), o.current = null, n(!1), i("");
	}
	async function l(e, t = (e) => i(_(e))) {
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
var y = {
	next: "on_success",
	failure: "on_failure",
	fallback: "on_fallback"
};
function b(e) {
	if (e.type === "end" || e.type === "failure") return [];
	let t = (e.branches || []).map((t, n) => [`${e.type === "parallel" ? "parallel" : "branch"}_${n}`, typeof t == "string" ? t : t.to]);
	if (e.type === "decision") return [...t, ["default", e.default || ""]];
	let n = [["next", e.on_success || ""]];
	return e.type !== "start" && n.push(["failure", e.on_failure || ""]), (e.type === "tool_call" || e.on_fallback) && n.push(["fallback", e.on_fallback || ""]), e.type === "parallel" && n.push(...t), e.type === "for_each" && n.push(["body", e.body || ""]), n;
}
function x(e, t, n) {
	let r = e.label?.toLowerCase(), i = r === "success" ? "next" : r === "next" && n !== "0.3.0" ? void 0 : r;
	for (let [e] of t) if (e === i) return e;
	for (let n = t.length - 1; n >= 0; n--) if (t[n][1] === e.to) return t[n][0];
	return t[0]?.[0] || "next";
}
function S(e, t) {
	let n = t;
	for (let r = 2; e.has(n); r++) n = `${t}_${r}`;
	return n;
}
function C(e, t) {
	let n = S(new Set(e.nodes.map((e) => e.id)), t), r = {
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
function w(e, t) {
	let n = e.nodes.find((e) => e.id === t.id);
	if (!n) throw Error("Choose a node in this workflow.");
	let r = e.nodes.map((e) => e === n ? t : e), i = b(n), a = b(t);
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
		let r = x(t, o, e.schema_version), i = s.get(r);
		i && (l.add(r), c.push({
			...t,
			to: i
		}));
	}
	for (let [e, n] of s) if (n && !l.has(e)) {
		let r = S(u, `edge_${t.id}_${e}`);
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
function T(e, t, n) {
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
	let r = t === "body" ? "body" : t === "default" ? "default" : y[t];
	if (!r) throw Error("Choose a valid output port.");
	let i = { ...e };
	return n ? i[r] = n : delete i[r], i;
}
function E(e, t, n, r) {
	let i = e.nodes.find((e) => e.id === t);
	if (!i || !b(i).some((e) => e[0] === n) || r && !e.nodes.some((e) => e.id === r)) throw Error("The selected connection no longer exists.");
	return w(e, T(i, n, r));
}
function D(e, t) {
	return {
		...e,
		entry: e.entry === t ? "" : e.entry,
		nodes: e.nodes.filter((e) => e.id !== t).map((e) => {
			let n = e;
			for (let [r, i] of b(e)) i === t && (n = T(n, r, ""));
			return n;
		}),
		edges: e.edges.filter((e) => e.from !== t && e.to !== t)
	};
}
// src/graph.tsx
var O = 196, k = 68, A = /* @__PURE__ */ new WeakMap();
function j({ workflow: t, selected: a, onSelect: l, onWire: u, active: d }) {
	let f = n(() => {
		let e = A.get(t.edges);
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
			width: O,
			height: k
		});
		return t.edges.forEach((e, t) => {
			n.hasNode("n:" + e.from) && n.hasNode("n:" + e.to) && n.setEdge("n:" + e.from, "n:" + e.to, {}, String(t));
		}), i(n), A.set(t.edges, {
			ids: r,
			diagram: n
		}), n;
	}, [t.nodes, t.edges]), p = n(() => f.edges().map((e) => /* @__PURE__ */ c("polyline", {
		"marker-end": "url(#flow-arrow)",
		points: f.edge(e).points.map((e) => e.x + "," + e.y).join(" ")
	}, e.name)), [f]), m = e(null), h = f.graph(), [g, _] = s(1), v = e(null), y = h.width || 160, x = h.height || 120;
	function S() {
		let e = v.current;
		e && _(Math.min(1, e.clientWidth / y, Math.max(220, e.clientHeight) / x));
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
				onClick: S,
				children: "Fit graph"
			})
		]
	}), /* @__PURE__ */ c("div", {
		ref: v,
		class: "studio-graph",
		"aria-label": "Workflow topology",
		children: /* @__PURE__ */ c("svg", {
			viewBox: `0 0 ${y} ${x}`,
			width: y * g,
			height: x * g,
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
					let t = f.node("n:" + e.id), n = u ? b(e) : [];
					return /* @__PURE__ */ c("g", {
						transform: `translate(${t.x - O / 2} ${t.y - k / 2})`,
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
								width: O,
								height: k,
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
								cx: O,
								cy: (r + 1) * k / (n.length + 1),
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
// src/events.ts
function M(e, t, n) {
	let r = "", i = "", a = [];
	for (let t of e.split("\n")) t.startsWith("event:") ? r = t.slice(6).trim() : t.startsWith("id:") ? i = t.slice(3).trim() : t.startsWith("data:") && a.push(t.slice(5).trimStart());
	if (r !== "run_event") return null;
	let o = JSON.parse(a.join("\n"));
	if (o.run_id !== t || !Number.isSafeInteger(o.sequence) || String(o.sequence) !== i || !o.event || typeof o.event.type != "string") throw Error("Invalid run event.");
	if (o.sequence <= n) return null;
	if (o.sequence !== n + 1) throw Error("Run event sequence skipped. Refresh the run.");
	return o;
}
async function N(e, t, n, r) {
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
						let i = M(o.slice(0, n), e, t);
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
function P({ options: e, placeholder: t, change: n, ...r }) {
	return /* @__PURE__ */ c("select", {
		...r,
		onChange: n && ((e) => n(e.currentTarget.value)),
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
var { examples: F, nodeTypes: I } = {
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
function ee({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
async function te(e, t, n) {
	if (e.size > t * 1024 * 1024) throw Error(`Choose a ${n} of at most ${t} MiB.`);
	return new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
}
function L(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function R(e) {
	return typeof e == "object" && !!e && !Array.isArray(e);
}
function z(e) {
	if (!R(e) || !R(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !Array.isArray(e.nodes) || !Array.isArray(e.edges) || e.nodes.some((e) => !R(e) || typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" || e.branches != null && (!Array.isArray(e.branches) || e.branches.some((t) => e.type === "parallel" ? typeof t != "string" : !R(t) || typeof t.to != "string"))) || e.edges.some((e) => !R(e) || typeof e.from != "string" || typeof e.to != "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function ne(e, t) {
	if (!F.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return z(L(await n.text()));
}
function re({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: a }) {
	let [o, l] = s(F[0]), { busy: d, error: f, setError: p, perform: h } = v(), [_, y] = s(null), b = e({
		workflow: t,
		dirty: n
	});
	b.current = {
		workflow: t,
		dirty: n
	};
	function x(e) {
		return h(async (n) => {
			let r = t;
			p(""), y(null);
			let a, s = "", c = !1;
			if (!e) a = await ne(o);
			else {
				let t = await te(e, 8, "document");
				if (/\.md$/i.test(e.name)) {
					let e = await u("/api/v1/skill-compiles", {
						skill_markdown: t,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					a = z(e.workflow), e.review.ordered_step_count || (s = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = L(t);
					if (R(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						a = z((await u("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (t) {
						if (!(t instanceof m) || t.status !== 400 || !R(e.extra)) throw t;
						a = z(e.extra.source_workflow), s = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", c = !0;
					}
					else a = z(e);
				}
			}
			n.aborted || (b.current.dirty || b.current.workflow !== r || s ? y({
				draft: a,
				recover: c,
				reason: s || "The current draft has unsaved edits."
			}) : i(a));
		});
	}
	function S(e = !1) {
		if (t) {
			if (e) return h(async () => {
				let e = await u("/api/v1/graph-exports", { workflow: t });
				g(t.workflow.id + ".litegraph.json", e.graph);
			});
			g(t.workflow.id + ".workflow.json", t), a();
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-docs",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(P, {
						"aria-label": "Workflow example",
						value: o,
						disabled: d || r,
						options: F,
						change: l
					}),
					/* @__PURE__ */ c("button", {
						disabled: d || r,
						onClick: () => x(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(ee, {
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
			f && /* @__PURE__ */ c("p", {
				role: "alert",
				children: f
			}),
			_ && /* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c("span", { children: _.reason }),
					/* @__PURE__ */ c("button", {
						onClick: () => {
							i(_.draft), y(null);
						},
						disabled: r,
						children: _.recover ? "Open embedded DSL" : "Replace draft"
					}),
					/* @__PURE__ */ c("button", {
						onClick: () => y(null),
						children: "Keep current draft"
					})
				]
			})
		]
	});
}
// src/use-reads.ts
function B(e, t, n) {
	a(() => {
		let e = new AbortController(), { signal: r } = e, i = n(r, (e, n) => {
			e.then((e) => {
				if (!r.aborted) return n(e);
			}).catch((e) => {
				r.aborted || t(_(e));
			});
		});
		return () => {
			e.abort(), i?.();
		};
	}, e);
}
// src/approval.tsx
function V({ runId: t, sequence: n, votesRecorded: r, node: i, onDecided: a }) {
	let o = i.form_schema, l = e(/* @__PURE__ */ new Map()), { busy: d, error: f, setError: h, perform: g } = v(), [y, b] = s(null), [x, S] = s(!1), [C, w] = s(null), [T, E] = s(null), D = i.quorum;
	B([
		t,
		n,
		r,
		!!D
	], h, (e, r) => {
		D && r(u(`/api/v1/runs/${encodeURIComponent(t)}/approval-votes/${n}`, void 0, e), (e) => {
			if (e.run_id !== t || e.waiting_event_sequence !== n) throw Error("Unexpected vote receipt.");
			E(e);
		});
	});
	function O(e) {
		if (C !== null) return l.current.get(null) ?? C;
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
	function k(e) {
		if (!(y || x)) return g(async () => {
			h("");
			let r = "/api/v1/runs/" + encodeURIComponent(t) + "/resume?wait_ms=3000", i = {
				approved: e,
				expected_waiting_sequence: n
			}, s = o ? p(r, i, "form", O(!0)) : u(r, i);
			S(!0);
			let c = await s;
			if (c.run_id !== t) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
			if ("job_id" in c) b(c);
			else if (c.approved === e) a();
			else throw Error("Decision unconfirmed. Refresh the run before retrying.");
		}, (e) => {
			e instanceof m && [400, 422].includes(e.status) && S(!1), h(_(e));
		});
	}
	function A() {
		if (y) return g(async () => {
			let e = await u("/api/v1/jobs/" + encodeURIComponent(y.job_id));
			if (e.job_id !== y.job_id || e.run_id !== t) throw Error("Unexpected job receipt.");
			e.status === "succeeded" ? a() : (b(e), e.error && h(e.error.message));
		});
	}
	let j = D && /* @__PURE__ */ c("p", { children: [
		r,
		" of ",
		D.required,
		" approvals recorded."
	] });
	if (D && (!T || T.recorded_approved !== null || !D.approvers.includes(T.actor_id))) {
		let e = T ? T.recorded_approved === null ? "This gate is assigned to other approvers." : T.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded." : "Checking your vote…";
		return /* @__PURE__ */ c("section", {
			class: "studio-approval",
			children: [
				/* @__PURE__ */ c("h3", { children: i.title }),
				j,
				f ? /* @__PURE__ */ c("p", {
					role: "alert",
					children: [
						f,
						" ",
						/* @__PURE__ */ c("button", {
							onClick: a,
							children: "Refresh run"
						})
					]
				}) : /* @__PURE__ */ c("p", { children: e })
			]
		});
	}
	function M(e) {
		let t = e.target;
		l.current.set(t.dataset.approvalField ?? null, t.value);
	}
	let N = d || x || !!y;
	return /* @__PURE__ */ c("form", {
		class: "studio-approval",
		onInput: M,
		onChange: M,
		onSubmit: (e) => {
			e.preventDefault(), k(e.submitter?.value !== "reject");
		},
		children: [
			/* @__PURE__ */ c("h3", { children: i.title }),
			j,
			o && C === null && /* @__PURE__ */ c("button", {
				type: "button",
				disabled: N,
				onClick: () => w(O(!1)),
				children: "Edit form as JSON"
			}),
			C !== null && /* @__PURE__ */ c("label", { children: ["Approval form JSON", /* @__PURE__ */ c("textarea", {
				defaultValue: l.current.get(null) ?? C,
				disabled: N
			})] }),
			C === null && Object.entries(o?.properties || {}).map(([e, t]) => {
				let n = t.type === "boolean" ? ["true", "false"] : t.enum?.map((e) => typeof e == "string" ? e : JSON.stringify(e)), r = {
					"aria-label": t.title || e,
					"data-approval-field": e,
					defaultValue: l.current.get(e) ?? "",
					required: t.type !== "string" && o?.required?.includes(e),
					disabled: N
				}, i = t.type === "integer" || t.type === "number";
				return /* @__PURE__ */ c("label", { children: [t.title || e, n ? /* @__PURE__ */ c(P, {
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
					disabled: N,
					type: "submit",
					value: e.toLowerCase(),
					children: e
				}, e))
			}),
			y && /* @__PURE__ */ c("p", { children: [
				y.status,
				" · ",
				y.job_id,
				" ",
				/* @__PURE__ */ c("button", {
					type: "button",
					disabled: d,
					onClick: A,
					children: "Check decision"
				})
			] }),
			f && /* @__PURE__ */ c("p", {
				role: "alert",
				children: [
					f,
					" ",
					x && /* @__PURE__ */ c("button", {
						type: "button",
						onClick: a,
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
function ie(e, t) {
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
var U = [
	"run_id",
	"workflow_id",
	"status",
	"current_node"
], W = [
	"workflow_id",
	"version",
	"status"
], G = [
	"type",
	"workflow_id",
	"run_id",
	"timestamp"
];
function K({ views: e, value: t, change: n }) {
	return /* @__PURE__ */ c(r, { children: Object.keys(e).map((r) => /* @__PURE__ */ c("button", {
		"aria-pressed": r === t,
		onClick: () => n(r),
		children: e[r].title ?? r
	}, r)) });
}
function q({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function ae({ label: e, change: t }) {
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
function oe(t, r) {
	let i = n(() => ie(t, r), [t, r]), a = e(""), [, o] = s(0), c = i(a.current);
	function l(e) {
		let t = i(a.current);
		a.current = e, i(e) !== t && o((e) => e + 1);
	}
	return {
		entries: c,
		change: l
	};
}
function J({ entries: t, columns: r, choose: i }) {
	let a = e(i);
	return a.current = i, n(() => /* @__PURE__ */ c("table", { children: [/* @__PURE__ */ c("thead", { children: /* @__PURE__ */ c("tr", { children: r.map((e) => /* @__PURE__ */ c("th", { children: e.replaceAll("_", " ") }, e)) }) }), /* @__PURE__ */ c("tbody", { children: t.map(({ row: e, key: t, values: n }) => /* @__PURE__ */ c("tr", { children: n.map((t, n) => /* @__PURE__ */ c("td", { children: n ? t : /* @__PURE__ */ c("button", {
		onClick: () => a.current(e),
		children: t || "Details"
	}) }, r[n])) }, t)) })] }), [t, r]);
}
// src/operator.tsx
var Y = {
	versions: {
		path: "/api/v1/workflows",
		field: "versions",
		columns: [...W, "aliases"]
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
		columns: U
	},
	audit: {
		path: "/api/v1/audit-events?max_items=100",
		field: "events",
		columns: G
	},
	readiness: {
		path: "/api/v1/operational-readiness",
		field: "",
		columns: []
	}
}, X = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function Z({ path: e, title: t }) {
	let [n, r] = s("Checking…");
	return B([e], r, (t, n) => {
		n(u(e, void 0, t), (e) => r(e.status));
	}), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var se = [];
function Q(e, t) {
	let [n, r] = s(null), i = n?.path === e ? n : null, { busy: a, error: o, setError: c, clear: l, read: d } = v();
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
	return {
		page: i?.page,
		rows: i?.rows ?? se,
		busy: a,
		error: o,
		setError: c,
		run: f,
		load: p,
		reset: m
	};
}
function ce({ openRun: e, role: n }) {
	let [r, i] = s("versions"), [a, o] = s(null), [l, d] = s(0), f = Y[r], { page: p, rows: m, busy: h, error: v, setError: y, load: b, reset: x } = Q(f.path, f.field), { entries: S, change: C } = oe(m, f.columns);
	t(() => {
		o(null), x();
	}, [r, l]);
	function w(t) {
		r === "runs" ? e(H(t, "run_id")) : o(t);
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(K, {
						views: Y,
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
								g("skill2workflow-support-bundle.json", await u("/api/v1/support-bundle"));
							} catch (e) {
								y(_(e));
							}
						},
						children: "Download support bundle"
					})
				]
			}),
			/* @__PURE__ */ c(ae, {
				label: "Filter service records",
				change: C
			}),
			v && /* @__PURE__ */ c("p", {
				role: "alert",
				children: v
			}),
			p?.window && /* @__PURE__ */ c("p", { children: [
				m.length,
				" loaded of ",
				p.window.total,
				p.window.truncated || p.window.has_more ? " · bounded window" : ""
			] }),
			r === "readiness" ? /* @__PURE__ */ c("div", { children: [
				/* @__PURE__ */ c(Z, {
					path: "/healthz",
					title: "Service health"
				}),
				/* @__PURE__ */ c(Z, {
					path: "/readyz",
					title: "Service readiness"
				}),
				p && /* @__PURE__ */ c(q, { data: p })
			] }, l) : /* @__PURE__ */ c(J, {
				entries: S,
				columns: Y[r].columns,
				choose: w
			}),
			p?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: h,
				onClick: () => b(p.window.next_cursor),
				children: "Load older records"
			}),
			p && a && r === "versions" && /* @__PURE__ */ c(le, {
				role: n,
				row: a,
				complete: !p?.window?.truncated && !p?.window?.has_more,
				versions: m,
				openRun: e,
				refresh: () => d((e) => e + 1)
			}, H(a, "workflow_id") + ":" + H(a, "version")),
			p && a && r === "schedules" && /* @__PURE__ */ c(ue, {
				mayReview: n === "admin",
				schedule: H(a, "schedule_id")
			}, H(a, "schedule_id")),
			p && a && r === "audit" && /* @__PURE__ */ c(q, { data: a })
		]
	});
}
function le({ role: t, row: n, versions: i, complete: a, openRun: o, refresh: l }) {
	let d = H(n, "workflow_id"), p = H(n, "version"), m = encodeURIComponent(d) + "/" + encodeURIComponent(p), [h, g] = s("{}"), [_, y] = s(""), [b, x] = s(null), { busy: S, error: C, setError: w, perform: T } = v(), [E, D] = s(!1), [O, k] = s(""), [A, j] = s(""), M = e(crypto.randomUUID()), [N, F] = s("");
	function I(e) {
		return T(async (t) => {
			w(""), k("");
			let r, o = (e, n) => u(e, n, t);
			if (e === "explain" && (r = await o("/api/v1/workflow-explanations/" + m)), e === "compare" && (r = await o("/api/v1/workflow-diffs/" + m + "/" + encodeURIComponent(_))), e === "check" && (r = await f("/api/v1/workflow-preflights/" + m, {}, h, t), t.aborted || D(r.ready === !0)), e === "trigger" && (r = await f("/api/v1/triggers/" + m + "?wait_ms=3000", {
				source: "live-ui",
				idempotency_key: M.current
			}, h, t), t.aborted || (typeof r.job_id == "string" ? F(r.job_id) : typeof r.run_id == "string" && j(r.run_id), D(!1))), e === "job") {
				if (r = await o("/api/v1/jobs/" + encodeURIComponent(N)), r.job_id !== N || r.operation !== "trigger") throw Error("Unexpected trigger job.");
				!t.aborted && r.status === "succeeded" && (j(String(r.run_id)), F(""));
			}
			if (e === "promote" || e === "deprecate") {
				let r = i.find((e) => e.workflow_id === d && Array.isArray(e.aliases) && e.aliases.includes("production"));
				if (e === "promote" && !r && !a) throw Error("Refresh a complete registry before changing the production alias.");
				await o("/api/v1/workflow-" + (e === "promote" ? "promotions" : "deprecations"), {
					workflow_id: d,
					version: p,
					...e === "promote" ? {
						alias: "production",
						expected_current_version: r?.version || ""
					} : {
						expected_checksum: n.checksum,
						expected_aliases: n.aliases
					}
				}), t.aborted || l();
			}
			t.aborted || x(r);
		});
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
				disabled: S,
				children: [
					/* @__PURE__ */ c("button", {
						onClick: () => I("explain"),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c("label", { children: ["Compare to", /* @__PURE__ */ c(P, {
						value: _,
						change: y,
						placeholder: "Select version",
						options: i.filter((e) => e.workflow_id === d && e.version !== p).map((e) => H(e, "version"))
					})] }),
					/* @__PURE__ */ c("button", {
						disabled: !_,
						onClick: () => I("compare"),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c("label", { children: ["Trigger input JSON", /* @__PURE__ */ c("textarea", {
						value: h,
						onInput: (e) => {
							g(e.currentTarget.value), D(!1), k(""), j(""), F(""), x(null), M.current = crypto.randomUUID();
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => I("check"),
						children: "Check trigger input"
					}),
					(t === "admin" || t === "operator") && /* @__PURE__ */ c("button", {
						disabled: !E,
						onClick: () => k("trigger"),
						children: "Start run"
					}),
					N && /* @__PURE__ */ c("button", {
						onClick: () => I("job"),
						children: "Check trigger job"
					}),
					A && /* @__PURE__ */ c("button", {
						onClick: () => o(A),
						children: "Review started run"
					}),
					t === "admin" && n.status === "published" && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("button", {
						onClick: () => k("promote"),
						children: "Promote to production"
					}), /* @__PURE__ */ c("button", {
						onClick: () => k("deprecate"),
						children: "Deprecate version"
					})] }),
					O && /* @__PURE__ */ c("div", {
						role: "group",
						children: [
							/* @__PURE__ */ c("p", { children: [
								O,
								" · ",
								d,
								"@",
								p
							] }),
							/* @__PURE__ */ c("button", {
								onClick: () => I(O),
								children: ["Confirm ", O]
							}),
							/* @__PURE__ */ c("button", {
								onClick: () => k(""),
								children: "Keep existing state"
							})
						]
					})
				]
			}),
			C && /* @__PURE__ */ c("p", {
				role: "alert",
				children: C
			}),
			b != null && /* @__PURE__ */ c(q, { data: b })
		]
	});
}
function ue({ schedule: e, mayReview: t }) {
	let [i, a] = s(null), [o, l] = s("no_conclusion"), [d, f] = s(!1), { page: p, rows: m, busy: h, error: g, load: _, run: v } = Q("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function y() {
		i && (f(!1), v((e) => u("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(H(i, "dispatch_id")) + "/review", {
			expected_completed_at: i.completed_at,
			outcome: o
		}, e), () => {
			a(null), _();
		}));
	}
	let b = n(() => ie(m, X)(""), [m]);
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: e }),
			/* @__PURE__ */ c("button", {
				disabled: h,
				onClick: () => _(),
				children: "Load dispatch evidence"
			}),
			p && /* @__PURE__ */ c(J, {
				entries: b,
				columns: X,
				choose: (e) => {
					a(e), f(!1);
				}
			}),
			p?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: h,
				onClick: () => _(p.window.next_cursor),
				children: "Load older dispatches"
			}),
			i && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c(q, { data: i }), t && i.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: h,
				children: [
					/* @__PURE__ */ c("label", { children: ["Review outcome", /* @__PURE__ */ c(P, {
						value: o,
						options: [
							"no_conclusion",
							"effect_confirmed",
							"effect_not_observed"
						],
						change: (e) => {
							l(e), f(!1);
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => f(!0),
						children: "Record review"
					}),
					d && /* @__PURE__ */ c("button", {
						onClick: y,
						children: ["Confirm review for ", H(i, "dispatch_id")]
					})
				]
			})] }),
			g && /* @__PURE__ */ c("p", {
				role: "alert",
				children: g
			})
		]
	});
}
// src/snapshot.tsx
var $ = {
	runs: {
		title: "Runs",
		columns: U
	},
	workflows: {
		title: "Registry",
		columns: W
	},
	audit_events: {
		title: "Audit",
		columns: G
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
}, de = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, fe = Object.keys(de);
function pe(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !t.summary || typeof t.summary != "object" || fe.some((e) => {
		let n = t.summary[e];
		return typeof n != "number" || !Number.isSafeInteger(n) || n < 0;
	}) || !t.operator_insights || Object.keys($).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function me({ snapshot: e, openRun: r }) {
	let [i, a] = s("runs"), [o, l] = s(null);
	t(() => l(null), [e, i]);
	let { columns: u } = $[i], d = e[i], f = e.window?.[i], { entries: p, change: m } = oe(d, u), h = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: fe.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: de[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c(K, {
				views: $,
				value: i,
				change: a
			}), /* @__PURE__ */ c(ae, {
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
			children: /* @__PURE__ */ c(J, {
				entries: p,
				columns: u,
				choose: (e) => i === "runs" && r ? r(H(e, "run_id")) : l(e)
			})
		}),
		o && /* @__PURE__ */ c(q, { data: o })
	] });
}
// src/monitor.tsx
function he({ role: e }) {
	let [t, n] = s(null), [r, i] = s(""), [a, o] = s(0), { error: l, setError: d, clear: f, read: p } = v(), [m, h] = s("live"), [g, _] = s(!1), y = m === "live", [b, x] = s(null), S = m === "file" ? b : t;
	B([a, m], d, (e, t) => {
		m !== "file" && (d(""), t(u(y ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e), (e) => n(pe(e))));
	});
	function C(e) {
		f(), h(e), n(null), i(""), _(!1);
	}
	function w(e) {
		C("file"), x(null), p(() => te(e, 8, "snapshot"), (e) => x(pe(JSON.parse(e))));
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c(P, {
					"aria-label": "Snapshot source",
					value: m,
					change: C,
					options: [
						["live", "Live service"],
						["sample", "Example snapshot"],
						["file", "Local file"]
					]
				}),
				m === "file" ? /* @__PURE__ */ c(ee, {
					label: "Open snapshot",
					open: w
				}) : /* @__PURE__ */ c("button", {
					onClick: () => o((e) => e + 1),
					children: "Refresh"
				}),
				y && /* @__PURE__ */ c("button", {
					onClick: () => {
						i(""), _(!g);
					},
					children: g ? "View snapshot" : "Operator tools"
				})
			] }),
			l && /* @__PURE__ */ c("p", {
				role: "alert",
				children: l
			}),
			y && g ? /* @__PURE__ */ c(ce, {
				role: e,
				openRun: (e) => {
					_(!1), i(e);
				}
			}) : S && /* @__PURE__ */ c(me, {
				snapshot: S,
				openRun: y ? i : void 0
			}),
			y && r && /* @__PURE__ */ c(_e, {
				id: r,
				role: e,
				refresh: a,
				reload: () => o((e) => e + 1),
				fail: d
			}, r)
		]
	});
}
var ge = /* @__PURE__ */ new Set([
	"run_completed",
	"run_failed",
	"run_cancelled",
	"run_interrupted",
	"human_gate_waiting",
	"human_gate_resumed"
]);
function _e({ id: e, role: t, refresh: r, reload: i, fail: a }) {
	let [o, l] = s(null), [d, f] = s(null), [p, m] = s(null), [h, g] = s(0), [_, v] = s(null), y = o?.run, b = o?.refresh === r, x = b && y?.status === "waiting";
	B([r], a, (t, n) => {
		m(null), n(u("/runs/" + encodeURIComponent(e), void 0, t).catch((e) => {
			throw t.aborted || l(null), e;
		}), async (n) => {
			if (n.run.run_id !== e) throw l(null), Error("Run detail belongs to another run.");
			l({
				run: n.run,
				events: n.events,
				refresh: r
			}), n.run.status === "waiting" && g((e) => e + 1), [
				"completed",
				"failed",
				"cancelled",
				"interrupted"
			].includes(n.run.status) || await N(e, n.events.at(-1)?.sequence || 0, t, (e) => !t.aborted && (l((t) => t && {
				...t,
				events: [...t.events.slice(-99), e]
			}), e.type === "gate_vote_recorded" && g((e) => e + 1), !ge.has(e.type) || (i(), !1)));
		});
	}), B([x, h], a, (t, n) => {
		x && n(u("/api/v1/runs/" + encodeURIComponent(e) + "/approval", void 0, t), (t) => {
			if (t.run_id !== e) throw Error("Approval belongs to another run.");
			m(t.gate);
		});
	}), B([
		y?.workflow_id,
		y?.workflow_version,
		b
	], a, (e, t) => {
		b && y && (d?.workflow.id !== y.workflow_id || d.workflow.version !== y.workflow_version) && t(u("/api/v1/workflow-definitions/" + encodeURIComponent(y.workflow_id) + "/" + encodeURIComponent(y.workflow_version), void 0, e), (e) => {
			if (e.workflow.id !== y.workflow_id || e.workflow.version !== y.workflow_version) throw Error("Topology belongs to another workflow version.");
			f(e);
		});
	});
	let S = typeof _ == "string" ? _ : _?.node_id, C = o?.events, w = n(() => {
		if (C) {
			for (let e = C.length - 1; e >= 0; e--) if (C[e].node_id) return C[e].node_id;
		}
		return y?.current_node;
	}, [C, y?.current_node]), T = _ === null ? w : void 0, E = n(() => d && /* @__PURE__ */ c(j, {
		workflow: d,
		selected: S ?? "",
		onSelect: v,
		active: T
	}), [
		d,
		S,
		T
	]);
	if (!y || !C) return null;
	let D = t === "admin" || t === "approver", O = (e) => e.sequence + " · " + e.type + " · " + (e.node_id || y.workflow_id), k = typeof _ == "string" ? C.filter((e) => e.node_id === _) : C;
	return /* @__PURE__ */ c("article", { children: [
		/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: e }), /* @__PURE__ */ c("span", { children: y.status })] }),
		x && p && (D ? /* @__PURE__ */ c(V, {
			runId: e,
			node: p.node,
			votesRecorded: p.votes_recorded,
			sequence: p.expected_waiting_sequence,
			onDecided: i
		}, p.node.id + ":" + p.expected_waiting_sequence) : /* @__PURE__ */ c("p", { children: [p.node.title, " · Waiting for approval"] })),
		b && (t === "admin" || t === "operator") && [
			"waiting",
			"running",
			"created"
		].includes(y.status) && /* @__PURE__ */ c(ve, {
			id: e,
			onReview: i
		}, r),
		E,
		_ !== null && /* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c("output", {
				"aria-label": "Replay position",
				children: typeof _ == "string" ? "Events for " + _ : O(_)
			}), /* @__PURE__ */ c("button", {
				onClick: () => v(null),
				children: "Follow latest event"
			})]
		}),
		!k.length && typeof _ == "string" && /* @__PURE__ */ c("p", { children: "No events for this node in the current window." }),
		/* @__PURE__ */ c("ol", {
			"aria-label": "Run event history",
			children: k.map((e) => /* @__PURE__ */ c("li", { children: /* @__PURE__ */ c("button", {
				"aria-pressed": typeof _ == "object" && _?.sequence === e.sequence,
				onClick: () => v(e),
				children: O(e)
			}) }, e.sequence))
		})
	] });
}
function ve({ id: e, onReview: t }) {
	let [n, i] = s(!1), [a, o] = s(!1), { error: l, perform: d } = v();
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
	}), l && /* @__PURE__ */ c("p", {
		role: "alert",
		children: [
			l,
			" ",
			/* @__PURE__ */ c("button", {
				onClick: t,
				children: "Refresh run"
			})
		]
	})] });
}
// src/source.tsx
function ye({ value: e, draft: t, change: i, apply: a, report: o, source: s, busy: l }) {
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
					a(L(t)), i(null);
				} catch (e) {
					o(_(e));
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
function be() {
	let [i, a] = s(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [o, l] = s(null), [d, p] = s(""), [m, h] = s("step"), [g, y] = s(!1), [x, S] = s(null), [T, O] = s(""), { busy: k, error: A, setError: M, perform: N } = v(), [F, L] = s(null), [R, V] = s(null), [H, ie] = s("{}"), [U, W] = s(null), G = v(), K = v(), q = k || G.busy, [ae, oe] = s(null), J = i === "Control plane" || R !== null;
	B([J], () => oe(null), (e, t) => {
		J && t(u("/api/v1/workspace-access", void 0, e), (e) => oe(e.role));
	});
	let Y = e(0);
	function X() {
		G.clear(), W(null);
	}
	let [Z, se] = s("0.1.0"), Q = o?.nodes.find((e) => e.id === d), ce = n(() => o?.nodes.map((e) => [e.id, e.title + " · " + e.id]) ?? [], [o?.nodes]), le = i !== "Control plane";
	B([le, o], M, (e, t) => {
		if (!le || o) return;
		let n = Y.current;
		t(ne("approval-flow", e), (e) => {
			Y.current === n && (l(e), p(e.entry));
		});
	});
	function ue(e) {
		$(e), y(!1), p(e.entry), S(null), ie("{}");
	}
	function $(e) {
		Y.current++, K.clear(), l(e), y(!0), V(null), L(null), O(""), X(), M("");
	}
	function de(e) {
		q || i === e || (x === null ? (a(e), M(""), O("")) : M("Apply or discard the pending edits first."));
	}
	t(() => {
		let e = (e) => {
			(g || x !== null) && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [g, x]), B([i, o], M, (e, t) => {
		if (i !== "Topology" || !o) return;
		let n = setTimeout(() => {
			t(u("/api/v1/workflow-validations", { workflow: o }, e), L);
		}, 240);
		return () => clearTimeout(n);
	});
	function fe(e) {
		K.clear(), ie(e), X();
	}
	function pe() {
		o && x === null && !k && (O(""), M(""), G.read((e) => f("/api/v1/draft-input-preflights", {
			workflow: o,
			...Z === "0.1.0" ? {} : { report_version: Z }
		}, H, e), (e) => W({ report: e }), (e) => W({ error: _(e) })));
	}
	function me(e) {
		if (!o || x !== null) return;
		let t = Y.current;
		return N(async () => {
			if (M(""), O(""), e === "review") {
				if (!(await u("/api/v1/workflow-release-preflights", { workflow: o })).document_valid) throw Error("Release preflight rejected this draft.");
				let e = await u("/api/v1/workflow-release-target-reviews", { workflow: o });
				if (t === Y.current) {
					if (e.workflow?.id !== o.workflow.id || e.workflow.version !== o.workflow.version || !e.publication_ready || !/^[a-f0-9]{64}$/.test(e.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
					V(e);
				}
			} else if (R && t === Y.current) {
				V(null);
				let e = await u("/api/v1/workflow-releases", {
					workflow: o,
					expected_candidate_checksum: R.candidate_checksum
				});
				if (e.status !== "published" || e.checksum !== R.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
				O("Published " + o.workflow.id + "@" + o.workflow.version);
			}
		}, (e) => {
			t === Y.current && M(_(e));
		});
	}
	function ge(e) {
		x === null ? p(e) : M("Apply or discard the pending node configuration.");
	}
	function _e(e, t, n) {
		if (o && x === null && !q) try {
			$(E(o, e, t, n));
		} catch (e) {
			M(_(e));
		}
	}
	function ve(e) {
		let t = e;
		if (!t || t.id !== Q?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		$(w(o, t));
	}
	let be = {
		draft: x,
		change: S,
		report: M,
		busy: q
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
				disabled: q,
				"aria-current": i === e ? "page" : void 0,
				onClick: () => de(e),
				children: e
			}, e))
		}),
		A && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: A
		}),
		i === "Control plane" && /* @__PURE__ */ c(he, { role: ae }),
		i === "Source" && o && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(ye, {
				...be,
				source: !0,
				value: o,
				apply: (e) => $(z(e))
			})]
		}),
		i === "Topology" && /* @__PURE__ */ c(re, {
			workflow: o,
			dirty: g,
			disabled: q || x !== null,
			onLoad: ue,
			onSave: () => y(!1)
		}),
		i === "Topology" && o && /* @__PURE__ */ c("main", {
			class: "studio",
			children: [/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h1", { children: o.workflow.name || o.workflow.id }),
				/* @__PURE__ */ c("span", { children: o.workflow.version }),
				/* @__PURE__ */ c("output", {
					"aria-live": "polite",
					children: F ? F.valid ? "Valid DSL" : F.errors.length + " validation issues" : "Checking…"
				})
			] }), /* @__PURE__ */ c("div", {
				class: "studio-workspace",
				children: [/* @__PURE__ */ c("section", {
					class: "studio-canvas",
					children: [
						/* @__PURE__ */ c("div", {
							class: "studio-viewbar",
							children: [
								/* @__PURE__ */ c("label", { children: ["DSL version", /* @__PURE__ */ c(P, {
									value: o.schema_version,
									disabled: q || x !== null,
									options: Object.keys(I),
									change: (e) => {
										$({
											...o,
											schema_version: e
										}), h("step");
									}
								})] }),
								/* @__PURE__ */ c(P, {
									"aria-label": "New node type",
									value: m,
									change: h,
									options: I[o.schema_version] ?? []
								}),
								/* @__PURE__ */ c("button", {
									disabled: q || x !== null,
									onClick: () => {
										if (o.nodes.length >= 1e3) {
											M("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = C(o, m);
										$(e), p(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c("label", { children: [
									"Entry",
									" ",
									/* @__PURE__ */ c(P, {
										value: o.entry,
										disabled: q || x !== null,
										placeholder: "Select entry",
										options: o.nodes.map((e) => [e.id, e.title]),
										change: (e) => $({
											...o,
											entry: e
										})
									})
								] })
							]
						}),
						/* @__PURE__ */ c(j, {
							workflow: o,
							selected: d,
							onSelect: ge,
							onWire: _e
						}),
						F && !F.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: F.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						Q && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: Q.title }), /* @__PURE__ */ c("code", { children: Q.type })] }),
							/* @__PURE__ */ c("label", { children: ["Title", /* @__PURE__ */ c("input", {
								disabled: q || x !== null,
								value: Q.title,
								onInput: (e) => $(w(o, {
									...Q,
									title: e.currentTarget.value
								}))
							})] }),
							b(Q).map(([e, t]) => /* @__PURE__ */ c("label", { children: [e, /* @__PURE__ */ c(P, {
								"aria-label": e + " target",
								value: t,
								disabled: q || x !== null,
								placeholder: "Disconnected",
								options: ce,
								change: (t) => _e(Q.id, e, t)
							})] }, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(ye, {
								...be,
								value: Q,
								apply: ve
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: q || x !== null,
								onClick: () => {
									$(D(o, Q.id)), p("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(o.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c("label", { children: ["Check scope", /* @__PURE__ */ c(P, {
								value: Z,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									se(e), X();
								}
							})] }),
							/* @__PURE__ */ c("label", { children: ["Test input", /* @__PURE__ */ c("textarea", {
								value: H,
								onInput: (e) => fe(e.currentTarget.value)
							})] }),
							/* @__PURE__ */ c(ee, {
								label: "Open input JSON",
								disabled: q,
								open: (e) => {
									K.clear(), K.read(() => te(e, 1, "JSON input"), fe, (e) => M(_(e)));
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: q || !F?.valid || x !== null,
								onClick: pe,
								children: "Check input"
							}),
							U && ("error" in U ? /* @__PURE__ */ c("p", {
								class: "studio-alert",
								role: "alert",
								children: U.error
							}) : /* @__PURE__ */ c("pre", { children: JSON.stringify(U.report, null, 2) }))
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							R ? /* @__PURE__ */ c(r, { children: [
								/* @__PURE__ */ c("p", { children: [
									R.workflow.id,
									"@",
									R.workflow.version,
									" ·",
									" ",
									R.target.state
								] }),
								/* @__PURE__ */ c("code", { children: R.candidate_checksum }),
								ae === "admin" && /* @__PURE__ */ c("button", {
									disabled: q,
									onClick: () => me("publish"),
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: q || x !== null || !F?.valid,
								onClick: () => me("review"),
								children: "Review publication"
							}),
							/* @__PURE__ */ c("output", { children: T })
						] })
					]
				})]
			})]
		})
	] });
}
var xe = document.getElementById("workflow-workspace");
xe && l(/* @__PURE__ */ c(be, {}), xe);
