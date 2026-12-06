import { a as e, c as t, i as n, l as r, n as i, o as a, r as o, s, t as c, u as l } from "./vendor.js";
// src/json-records.ts
function u(e) {
	return typeof e == "object" && !!e && !Array.isArray(e);
}
function d(e, t) {
	return Array.isArray(e) && e.every((e) => u(e) && (!t || t(e)));
}
// src/client.ts
async function f(e, t, n) {
	return y(e, t === void 0 ? void 0 : JSON.stringify(t), n);
}
function p(e, t) {
	return !!e && e.id === t.id && e.version === t.version;
}
async function m(e, t, n, r) {
	let i = await f("/api/v1/jobs/" + encodeURIComponent(e), void 0, n);
	if (i.job_id !== e || i.operation !== t || r !== void 0 && i.run_id !== r) throw Error(t === "trigger" ? "Unexpected trigger job." : "Unexpected job receipt.");
	return i;
}
function h(e, t = "Trigger input") {
	if (!u(window.skill2workflowEditorJson.parseUniqueJson(e, (e) => {
		if (!Number.isFinite(Number(e))) throw Error("Input numbers must be finite.");
	}, !0))) throw Error(t + " must be a JSON object.");
	return e;
}
function g(e, t, n, r) {
	return _(e, t, "input", n, r);
}
function _(e, t, n, r, i) {
	let a = JSON.stringify(t).slice(0, -1);
	return y(e, a + (a === "{" ? "" : ",") + JSON.stringify(n) + ":" + h(r, n === "form" ? "Approval form" : "Trigger input") + "}", i);
}
var v = class extends Error {
	status;
	constructor(e) {
		super(`Request failed (HTTP ${e}).`), this.status = e;
	}
};
async function y(e, t, n) {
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
		throw new v(r.status);
	}
	return r.json();
}
function b(e, t) {
	let n = URL.createObjectURL(new Blob([JSON.stringify(t, null, 2) + "\n"], { type: "application/json" })), r = document.createElement("a");
	r.href = n, r.download = e, r.click(), setTimeout(() => URL.revokeObjectURL(n), 1e3);
}
function x(e) {
	return e instanceof Error ? e.message : "Request failed.";
}
// src/use-action.ts
function S() {
	let [t, n] = s(!1), [r, i] = s(""), o = e(null);
	a(() => () => o.current?.abort(), []);
	function c() {
		o.current?.abort(), o.current = null, n(!1), i("");
	}
	async function l(e, t = (e) => i(x(e))) {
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
function C(e) {
	if (e.type === "end" || e.type === "failure") return [];
	let t = (t, n) => [
		t,
		e[n] || "",
		n
	], n = (e.branches || []).map((t, n) => [
		(e.type === "parallel" ? "parallel_" : "branch_") + n,
		typeof t == "string" ? t : t.to,
		n
	]);
	if (e.type === "decision") return [...n, t("default", "default")];
	let r = [t("next", "on_success")];
	return e.type !== "start" && r.push(t("failure", "on_failure")), (e.type === "tool_call" || e.on_fallback) && r.push(t("fallback", "on_fallback")), e.type === "parallel" && r.push(...n), e.type === "for_each" && r.push(t("body", "body")), r;
}
function w(e) {
	return C(e).map(([e, t]) => [e, t]);
}
function T(e, t) {
	let n = new Map(e.filter(([, e]) => e)), r = new Map(Array.from(n, ([e, t]) => [t, e])), i = n.keys().next().value || "next";
	return (e) => {
		let a = e.label?.toLowerCase(), o = a === "success" ? "next" : a === "next" && t !== "0.3.0" ? void 0 : a;
		return o && n.has(o) ? o : r.get(e.to) ?? i;
	};
}
function E(e, t) {
	let n = t;
	for (let r = 2; e.has(n); r++) n = `${t}_${r}`;
	return n;
}
function D(e, t) {
	let n = E(new Set(e.nodes.map((e) => e.id)), t), r = {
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
function O(e, t) {
	let n = e.nodes.find((e) => e.id === t.id);
	if (!n) throw Error("Choose a node in this workflow.");
	let r = e.nodes.map((e) => e === n ? t : e), i = w(n), a = w(t);
	if (i.length === a.length && i.every(([e, t], n) => a[n][0] === e && a[n][1] === t)) return {
		...e,
		nodes: r
	};
	let o = T(i, e.schema_version), s = new Map(a), c = [], l = /* @__PURE__ */ new Set(), u = new Set(e.edges.map((e) => e.id));
	for (let t of e.edges) {
		if (t.from !== n.id) {
			c.push(t);
			continue;
		}
		let e = o(t), r = s.get(e);
		r && (l.add(e), c.push({
			...t,
			to: r
		}));
	}
	for (let [e, n] of s) if (n && !l.has(e)) {
		let r = E(u, `edge_${t.id}_${e}`);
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
function k(e, t) {
	let n = e;
	for (let [r, i, a] of C(e)) {
		let o = t(r, i);
		if (o !== void 0) {
			if (n === e && (n = { ...e }), typeof a == "number") {
				n.branches === e.branches && (n.branches = e.branches.slice());
				let t = e.branches[a];
				n.branches[a] = typeof t == "string" ? o : {
					...t,
					to: o
				};
			} else o ? n[a] = o : delete n[a];
		}
	}
	return n;
}
function A(e, t, n, r) {
	let i = e.nodes.find((e) => e.id === t), a = i && k(i, (e) => e === n ? r : void 0);
	if (!a || a === i || r && !e.nodes.some((e) => e.id === r)) throw Error("The selected connection no longer exists.");
	return O(e, a);
}
function j(e, t) {
	return {
		...e,
		entry: e.entry === t ? "" : e.entry,
		nodes: e.nodes.filter((e) => e.id !== t).map((e) => k(e, (e, n) => n === t ? "" : void 0)),
		edges: e.edges.filter((e) => e.from !== t && e.to !== t)
	};
}
// src/graph.tsx
var M = 196, N = 68, P = /* @__PURE__ */ new WeakMap();
function F(e) {
	return e instanceof Element ? e.closest("[data-node]")?.getAttribute("data-node") : null;
}
function ee({ workflow: t, selected: a, onSelect: l, onWire: u, active: d }) {
	let f = n(() => {
		let e = P.get(t.edges);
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
			width: M,
			height: N
		});
		return t.edges.forEach((e, t) => {
			n.hasNode("n:" + e.from) && n.hasNode("n:" + e.to) && n.setEdge("n:" + e.from, "n:" + e.to, {}, String(t));
		}), i(n), P.set(t.edges, {
			ids: r,
			diagram: n
		}), n;
	}, [t.nodes, t.edges]), p = n(() => f.edges().map((e) => /* @__PURE__ */ c("polyline", {
		"marker-end": "url(#flow-arrow)",
		points: f.edge(e).points.map((e) => e.x + "," + e.y).join(" ")
	}, e.name)), [f]), m = !!u, h = n(() => /* @__PURE__ */ c(r, { children: t.nodes.map((e) => {
		let t = f.node("n:" + e.id), n = m ? C(e) : [];
		return /* @__PURE__ */ c("g", {
			"data-node": e.id,
			transform: `translate(${t.x - M / 2} ${t.y - N / 2})`,
			role: "button",
			tabindex: 0,
			"aria-label": e.title + " (" + e.type + ")",
			"aria-pressed": a === e.id,
			class: "studio-node" + (a === e.id ? " selected" : "") + (d === e.id ? " running" : ""),
			children: [
				/* @__PURE__ */ c("title", { children: [
					e.title,
					" · ",
					e.id
				] }),
				/* @__PURE__ */ c("rect", {
					width: M,
					height: N,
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
				n.map(([e], t) => /* @__PURE__ */ c("circle", {
					cx: M,
					cy: (t + 1) * N / (n.length + 1),
					r: "6",
					class: "port",
					"data-port": e,
					children: /* @__PURE__ */ c("title", { children: "Drag " + e + " to a node" })
				}, e))
			]
		}, e.id);
	}) }), [
		t.nodes,
		f,
		m,
		a,
		d
	]), g = e(null), _ = f.graph(), [v, y] = s(1), b = e(null), x = _.width || 160, S = _.height || 120;
	function w() {
		let e = b.current;
		e && y(Math.min(1, e.clientWidth / x, Math.max(220, e.clientHeight) / S));
	}
	return /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("div", {
		class: "studio-zoom",
		role: "group",
		"aria-label": "Canvas zoom",
		children: [
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom out",
				onClick: () => y((e) => Math.max(.1, e / 1.25)),
				children: "−"
			}),
			/* @__PURE__ */ c("output", { children: [Math.round(v * 100), "%"] }),
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom in",
				onClick: () => y((e) => Math.min(3, e * 1.25)),
				children: "+"
			}),
			/* @__PURE__ */ c("button", {
				onClick: w,
				children: "Fit graph"
			})
		]
	}), /* @__PURE__ */ c("div", {
		ref: b,
		class: "studio-graph",
		"aria-label": "Workflow topology",
		children: /* @__PURE__ */ c("svg", {
			viewBox: `0 0 ${x} ${S}`,
			width: x * v,
			height: S * v,
			role: "group",
			"aria-label": "Workflow nodes and connections",
			onClick: (e) => {
				let t = F(e.target);
				t != null && l(t);
			},
			onKeyDown: (e) => {
				let t = F(e.target);
				t != null && (e.key === "Enter" || e.key === " ") && (e.preventDefault(), l(t));
			},
			onPointerDown: (e) => {
				let t = e.target instanceof Element ? e.target.closest("circle[data-port]") : null, n = F(t);
				t && n != null && (e.preventDefault(), e.stopPropagation(), t.hasPointerCapture(e.pointerId) && t.releasePointerCapture(e.pointerId), g.current = {
					id: n,
					port: t.getAttribute("data-port")
				});
			},
			onPointerUp: (e) => {
				let t = F(e.target);
				g.current && t != null && u?.(g.current.id, g.current.port, t), g.current = null;
			},
			onPointerCancel: () => {
				g.current = null;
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
				h
			]
		})
	})] });
}
// src/feedback.tsx
function I({ error: e, review: t, label: n = "Refresh run" }) {
	return e ? /* @__PURE__ */ c("p", {
		role: "alert",
		children: [e, t && /* @__PURE__ */ c(r, { children: [" ", /* @__PURE__ */ c("button", {
			type: "button",
			onClick: t,
			children: n
		})] })]
	}) : null;
}
function L({ actions: e, disabled: t }) {
	return /* @__PURE__ */ c(r, { children: e.map((e, n) => {
		if (!e) return null;
		let [r, i, a = t] = e;
		return /* @__PURE__ */ c("button", {
			disabled: a,
			onClick: i,
			children: r
		}, n);
	}) });
}
// src/events.ts
function R(e, t, n) {
	let r = "", i = "", a = [];
	for (let t of e.split("\n")) t.startsWith("event:") ? r = t.slice(6).trim() : t.startsWith("id:") ? i = t.slice(3).trim() : t.startsWith("data:") && a.push(t.slice(5).trimStart());
	if (r !== "run_event") return null;
	let o = JSON.parse(a.join("\n"));
	if (o.run_id !== t || !Number.isSafeInteger(o.sequence) || String(o.sequence) !== i || !o.event || typeof o.event.type != "string") throw Error("Invalid run event.");
	if (o.sequence <= n) return null;
	if (o.sequence !== n + 1) throw Error("Run event sequence skipped. Refresh the run.");
	return o;
}
async function te(e, t, n, r) {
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
						let i = R(o.slice(0, n), e, t);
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
function z({ label: e, options: t, placeholder: r, change: i, ...a }) {
	let o = n(() => t.map((e) => {
		let [t, n] = typeof e == "string" ? [e, e] : e;
		return /* @__PURE__ */ c("option", {
			value: t,
			children: n
		}, t);
	}), [t]), s = /* @__PURE__ */ c("select", {
		...a,
		onChange: i && ((e) => i(e.currentTarget.value)),
		children: [r !== void 0 && /* @__PURE__ */ c("option", {
			value: "",
			children: r
		}), o]
	});
	return e === void 0 ? s : /* @__PURE__ */ c("label", { children: [e, s] });
}
function ne({ label: e, value: t, change: n, disabled: r, multiline: i }) {
	return /* @__PURE__ */ c("label", { children: [e, c(i ? "textarea" : "input", {
		value: t,
		disabled: r,
		onInput: (e) => n(e.currentTarget.value)
	})] });
}
// src/documents.tsx
var { examples: B, nodeTypes: re } = {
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
function ie({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
async function ae(e, t, n) {
	if (e.size > t * 1024 * 1024) throw Error(`Choose a ${n} of at most ${t} MiB.`);
	return new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
}
function V(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function oe(e) {
	return typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" ? !1 : e.branches == null ? !0 : e.type === "parallel" ? Array.isArray(e.branches) && e.branches.every((e) => typeof e == "string") : d(e.branches, (e) => typeof e.to == "string");
}
function H(e) {
	if (!u(e) || !u(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !d(e.nodes, oe) || !d(e.edges, (e) => typeof e.from == "string" && typeof e.to == "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function se(e, t) {
	if (!B.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return H(V(await n.text()));
}
async function ce(e, t) {
	let n = await ae(e, 8, "document");
	if (/\.md$/i.test(e.name)) {
		let e = await f("/api/v1/skill-compiles", {
			skill_markdown: n,
			diagnostics: !0,
			diagnostic_version: "0.6.0"
		}, t);
		return {
			draft: H(e.workflow),
			reason: e.review.ordered_step_count ? void 0 : "This Skill has no ordered steps. The compiler created a descriptive fallback step."
		};
	}
	let r = V(n);
	if (!u(r) || r.version !== "skill2workflow-litegraph-0.1.0") return { draft: H(r) };
	try {
		return { draft: H((await f("/api/v1/graph-imports", { graph: r }, t)).workflow) };
	} catch (e) {
		if (!(e instanceof v) || e.status !== 400 || !u(r.extra)) throw e;
		return {
			draft: H(r.extra.source_workflow),
			recover: !0,
			reason: "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits."
		};
	}
}
function le({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: a }) {
	let [o, l] = s(B[0]), { busy: u, error: d, setError: p, perform: m, read: h } = S(), [g, _] = s(null), v = e({
		workflow: t,
		dirty: n
	});
	v.current = {
		workflow: t,
		dirty: n
	};
	function y(e) {
		return h(async (t) => (p(""), _(null), e ? ce(e, t) : { draft: await se(o, t) }), (e) => {
			v.current.dirty || v.current.workflow !== t || e.reason ? _({
				...e,
				reason: e.reason || "The current draft has unsaved edits."
			}) : i(e.draft);
		});
	}
	function x(e = !1) {
		if (t) {
			if (e) return m(async () => {
				let e = await f("/api/v1/graph-exports", { workflow: t });
				b(t.workflow.id + ".litegraph.json", e.graph);
			});
			b(t.workflow.id + ".workflow.json", t), a();
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-docs",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(z, {
						"aria-label": "Workflow example",
						value: o,
						disabled: u || r,
						options: B,
						change: l
					}),
					/* @__PURE__ */ c("button", {
						disabled: u || r,
						onClick: () => y(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(ie, {
						label: "Open DSL or SKILL.md",
						accept: ".json,.md",
						disabled: u || r,
						open: y
					}),
					/* @__PURE__ */ c(L, {
						disabled: !t || r || u,
						actions: [["Save DSL", () => x()], ["Save graph", () => x(!0)]]
					})
				]
			}),
			/* @__PURE__ */ c(I, { error: d }),
			g && /* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [/* @__PURE__ */ c("span", { children: g.reason }), /* @__PURE__ */ c(L, { actions: [[
					g.recover ? "Open embedded DSL" : "Replace draft",
					() => {
						i(g.draft), _(null);
					},
					r
				], ["Keep current draft", () => _(null)]] })]
			})
		]
	});
}
// src/use-reads.ts
function ue(e, t, n) {
	a(() => {
		let e = new AbortController(), { signal: r } = e, i = n(r, (e, n) => {
			e.then((e) => {
				if (!r.aborted) return n(e);
			}).catch((e) => {
				r.aborted || t(x(e));
			});
		});
		return () => {
			e.abort(), i?.();
		};
	}, e);
}
function U(e, t, n, r) {
	ue([e, r], n, (n, r) => {
		e !== null && r(f(e, void 0, n), t);
	});
}
// src/approval.tsx
function W({ runId: t, sequence: n, votesRecorded: r, node: i, onDecided: a }) {
	let o = i.form_schema, l = e(/* @__PURE__ */ new Map()), { busy: u, error: d, setError: p, perform: h, read: g } = S(), [y, b] = s(null), [C, w] = s(!1), [T, E] = s(null), [D, O] = s(null), k = i.quorum;
	U(k ? `/api/v1/runs/${encodeURIComponent(t)}/approval-votes/${n}` : null, (e) => {
		if (e.run_id !== t || e.waiting_event_sequence !== n) throw Error("Unexpected vote receipt.");
		O(e);
	}, p, r);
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
		if (!(y || C)) return h(async () => {
			p("");
			let r = "/api/v1/runs/" + encodeURIComponent(t) + "/resume?wait_ms=3000", i = {
				approved: e,
				expected_waiting_sequence: n
			}, s = o ? _(r, i, "form", A(!0)) : f(r, i);
			w(!0);
			let c = await s;
			if (c.run_id !== t) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
			if ("job_id" in c) b(c);
			else if (c.approved === e) a();
			else throw Error("Decision unconfirmed. Refresh the run before retrying.");
		}, (e) => {
			e instanceof v && [400, 422].includes(e.status) && w(!1), p(x(e));
		});
	}
	function M() {
		if (y) return g((e) => m(y.job_id, "resume", e, t), (e) => {
			e.status === "succeeded" ? a() : (b(e), e.error && p(e.error.message));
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
				d ? /* @__PURE__ */ c(I, {
					error: d,
					review: a
				}) : /* @__PURE__ */ c("p", { children: e })
			]
		});
	}
	function P(e) {
		let t = e.target;
		l.current.set(t.dataset.approvalField ?? null, t.value);
	}
	let F = u || C || !!y;
	return /* @__PURE__ */ c("form", {
		class: "studio-approval",
		onInput: P,
		onChange: P,
		onSubmit: (e) => {
			e.preventDefault(), j(e.submitter?.value !== "reject");
		},
		children: [
			/* @__PURE__ */ c("h3", { children: i.title }),
			N,
			o && T === null && /* @__PURE__ */ c("button", {
				type: "button",
				disabled: F,
				onClick: () => E(A(!1)),
				children: "Edit form as JSON"
			}),
			T !== null && /* @__PURE__ */ c("label", { children: ["Approval form JSON", /* @__PURE__ */ c("textarea", {
				defaultValue: l.current.get(null) ?? T,
				disabled: F
			})] }),
			T === null && Object.entries(o?.properties || {}).map(([e, t]) => {
				let n = t.type === "boolean" ? ["true", "false"] : t.enum?.map((e) => typeof e == "string" ? e : JSON.stringify(e)), r = {
					"aria-label": t.title || e,
					"data-approval-field": e,
					defaultValue: l.current.get(e) ?? "",
					required: t.type !== "string" && o?.required?.includes(e),
					disabled: F
				}, i = t.type === "integer" || t.type === "number";
				return /* @__PURE__ */ c("label", { children: [t.title || e, n ? /* @__PURE__ */ c(z, {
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
					disabled: F,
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
					disabled: u,
					onClick: M,
					children: "Check decision"
				})
			] }),
			/* @__PURE__ */ c(I, {
				error: d,
				review: C ? a : void 0,
				label: "Review current run"
			})
		]
	});
}
// src/record-index.ts
function G(e, t) {
	let n = e[t];
	return Array.isArray(n) ? n.join(", ") : String(n ?? "");
}
function K(e, t, n = !0) {
	let r = e.map((e, n) => ({
		row: e,
		key: n,
		values: t.map((t) => G(e, t))
	}));
	if (!n) return () => r;
	let i = r.map((e) => e.values.map((e) => e.toLowerCase())), a = [...i[0] ?? []];
	for (let e of i) for (let t = 0; t < a.length; t++) {
		let n = a[t];
		if (n && !e[t].startsWith(n)) {
			let r = 0;
			for (; r < n.length && n[r] === e[t][r];) r++;
			a[t] = n.slice(0, r);
		}
	}
	let o = [], s = "", c = r;
	return (e) => {
		if (e === s) return c;
		if (!e || a.some((t) => t.includes(e))) c = r;
		else {
			let t = e.startsWith(s) ? c : r, n = t.filter((t) => i[t.key].some((t) => t.includes(e)));
			c = n.length === t.length ? t : n.length ? n : o;
		}
		return s = e, c;
	};
}
// src/records.tsx
var q = [
	"run_id",
	"workflow_id",
	"status",
	"current_node"
], de = [
	"workflow_id",
	"version",
	"status"
], fe = [
	"type",
	"workflow_id",
	"run_id",
	"timestamp"
];
function J(e, t, n, r) {
	let [i, o] = s(t), [l, u] = s(null);
	a(() => u(null), [i, n]);
	let d = Object.keys(e).map((t) => /* @__PURE__ */ c("button", {
		"aria-pressed": t === i,
		onClick: () => o(t),
		children: e[t].title ?? t
	}, t));
	function f(e) {
		i === "runs" && r ? r(G(e, "run_id")) : u(e);
	}
	return {
		view: i,
		tabs: d,
		selected: l,
		choose: f
	};
}
function Y({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function X({ rows: t, columns: i, choose: a, filter: o, toolbar: l, scroll: u, children: d }) {
	let f = n(() => K(t, i, !!o), [
		t,
		i,
		o
	]), p = e(""), [, m] = s(0), h = f(p.current);
	function g(e) {
		let t = f(p.current);
		p.current = e.trim().toLowerCase(), f(p.current) !== t && m((e) => e + 1);
	}
	let _ = o && /* @__PURE__ */ c("input", {
		type: "search",
		"aria-label": o,
		placeholder: o,
		onCompositionEnd: (e) => g(e.currentTarget.value),
		onInput: (e) => {
			e.isComposing || g(e.currentTarget.value);
		}
	}), v = e(a);
	v.current = a;
	let y = n(() => i.length > 0 && /* @__PURE__ */ c("table", { children: [/* @__PURE__ */ c("thead", { children: /* @__PURE__ */ c("tr", { children: i.map((e) => /* @__PURE__ */ c("th", { children: e.replaceAll("_", " ") }, e)) }) }), /* @__PURE__ */ c("tbody", { children: h.map(({ row: e, key: t, values: n }) => /* @__PURE__ */ c("tr", { children: n.map((t, n) => /* @__PURE__ */ c("td", { children: n ? t : /* @__PURE__ */ c("button", {
		onClick: () => v.current(e),
		children: t || "Details"
	}) }, i[n])) }, t)) })] }), [h, i]);
	return /* @__PURE__ */ c(r, { children: [
		l ? /* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [l, _]
		}) : _,
		d,
		u ? /* @__PURE__ */ c("div", {
			class: "studio-table",
			children: y
		}) : y
	] });
}
// src/source.tsx
function pe(t) {
	let n = e(t), [, r] = s(0);
	function i(e, t = !1) {
		if (e === n.current) return;
		let i = e === null != (n.current === null);
		n.current = e, (t || i) && r((e) => e + 1);
	}
	return [n, i];
}
function me({ value: e, draft: t, change: i, apply: a, report: o, source: s, busy: l }) {
	let u = n(() => JSON.stringify(e, null, 2), [e]), d = t.current === null || l;
	function f() {
		try {
			a(V(t.current)), i(null);
		} catch (e) {
			o(x(e));
		}
	}
	return /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("textarea", {
		"aria-label": s ? "Workflow DSL source" : "Node JSON",
		spellcheck: !s && void 0,
		disabled: l,
		value: t.current ?? u,
		onInput: (e) => {
			i(e.currentTarget.value), o("");
		}
	}), /* @__PURE__ */ c("div", {
		class: "studio-viewbar",
		children: /* @__PURE__ */ c(L, {
			disabled: d,
			actions: [[s ? "Apply source" : "Apply", f], [s ? "Discard source edits" : "Discard", () => {
				i(null), o("");
			}]]
		})
	})] });
}
// src/operator.tsx
var he = {
	versions: {
		path: "/api/v1/workflows",
		field: "versions",
		columns: [...de, "aliases"]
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
		columns: q
	},
	audit: {
		path: "/api/v1/audit-events?max_items=100",
		field: "events",
		columns: fe
	},
	readiness: {
		path: "/api/v1/operational-readiness",
		field: "",
		columns: []
	}
}, Z = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function Q({ path: e, title: t }) {
	let [n, r] = s("Checking…");
	return U(e, (e) => r(e.status), r), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var ge = [];
function _e(e, t, n) {
	let [r, i] = s(null), o = r?.path === e ? r.page : void 0, c = t && o ? o[t] : ge, { busy: l, error: u, setError: d, clear: p, read: m } = S();
	function h(n = "") {
		let r = n ? (e.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(n) : "";
		return m((t) => f(e + r, void 0, t), (r) => {
			if (t) {
				let e = r[t];
				if (!Array.isArray(e)) throw Error("Unexpected service projection.");
				n && (r[t] = [...c, ...e]);
			}
			i({
				path: e,
				page: r
			});
		});
	}
	function g() {
		p(), i(null), h();
	}
	a(() => {
		n !== void 0 && g();
	}, [e, n]);
	let _ = o?.window?.next_cursor;
	return {
		page: o,
		rows: c,
		busy: l,
		error: u,
		setError: d,
		read: m,
		load: h,
		reset: g,
		older: _ ? () => h(_) : void 0
	};
}
function ve({ openRun: e, role: t, refresh: n, reload: r }) {
	let { view: i, tabs: a, selected: o, choose: s } = J(he, "versions", n, e), l = he[i], { page: u, rows: d, busy: p, error: m, setError: h, older: g } = _e(l.path, l.field, n), _ = u?.window, v = _?.truncated || _?.has_more;
	async function y() {
		try {
			b("skill2workflow-support-bundle.json", await f("/api/v1/support-bundle"));
		} catch (e) {
			h(x(e));
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [a, /* @__PURE__ */ c(L, { actions: [[
					"Reload",
					r,
					p
				], ["Download support bundle", y]] })]
			}),
			/* @__PURE__ */ c(X, {
				rows: d,
				columns: l.columns,
				choose: s,
				filter: "Filter service records",
				children: [
					/* @__PURE__ */ c(I, { error: m }),
					_ && /* @__PURE__ */ c("p", { children: [
						d.length,
						" loaded of ",
						_.total,
						v && " · bounded window"
					] }),
					i === "readiness" && /* @__PURE__ */ c("div", { children: [
						/* @__PURE__ */ c(Q, {
							path: "/healthz",
							title: "Service health"
						}),
						/* @__PURE__ */ c(Q, {
							path: "/readyz",
							title: "Service readiness"
						}),
						u && /* @__PURE__ */ c(Y, { data: u })
					] }, n)
				]
			}),
			g && /* @__PURE__ */ c("button", {
				disabled: p,
				onClick: g,
				children: "Load older records"
			}),
			u && o && i === "versions" && /* @__PURE__ */ c($, {
				role: t,
				row: o,
				complete: !v,
				versions: d,
				openRun: e,
				refresh: r
			}, G(o, "workflow_id") + ":" + G(o, "version")),
			u && o && i === "schedules" && /* @__PURE__ */ c(ye, {
				mayReview: t === "admin",
				schedule: G(o, "schedule_id")
			}, G(o, "schedule_id")),
			u && o && i === "audit" && /* @__PURE__ */ c(Y, { data: o })
		]
	});
}
function $({ role: t, row: n, versions: r, complete: i, openRun: a, refresh: o }) {
	let l = G(n, "workflow_id"), u = G(n, "version"), d = encodeURIComponent(l) + "/" + encodeURIComponent(u), [p, h] = pe("{}"), [_, v] = s(""), [y, b] = s(null), { busy: x, error: C, setError: w, read: T } = S(), [E, D] = s(!1), [O, k] = s(""), [A, j] = s(""), M = e(void 0), [N, P] = s("");
	function F(e, t) {
		return w(""), k(""), T(e, (e) => {
			b(e), t?.(e);
		});
	}
	function ee(e) {
		return F((t) => f(e, void 0, t));
	}
	function R() {
		return F((e) => g("/api/v1/workflow-preflights/" + d, {}, p.current, e), (e) => D(e.ready === !0));
	}
	function te() {
		return F((e) => m(N, "trigger", e), (e) => {
			e.status === "succeeded" && (j(String(e.run_id)), P(""));
		});
	}
	function B(e) {
		return e === "trigger" ? F((e) => g("/api/v1/triggers/" + d + "?wait_ms=3000", {
			source: "live-ui",
			idempotency_key: M.current ??= crypto.randomUUID()
		}, p.current, e), (e) => {
			typeof e.job_id == "string" ? P(e.job_id) : typeof e.run_id == "string" && j(e.run_id), D(!1);
		}) : F((t) => {
			if (e === "deprecate") return f("/api/v1/workflow-deprecations", {
				workflow_id: l,
				version: u,
				expected_checksum: n.checksum,
				expected_aliases: n.aliases
			}, t);
			let a = r.find((e) => e.workflow_id === l && Array.isArray(e.aliases) && e.aliases.includes("production"));
			if (!a && !i) throw Error("Refresh a complete registry before changing the production alias.");
			return f("/api/v1/workflow-promotions", {
				workflow_id: l,
				version: u,
				alias: "production",
				expected_current_version: a?.version || ""
			}, t);
		}, o);
	}
	let re = t === "admin" && n.status === "published";
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: [
				l,
				" · ",
				u
			] }),
			/* @__PURE__ */ c("fieldset", {
				disabled: x,
				children: [
					/* @__PURE__ */ c("button", {
						onClick: () => ee("/api/v1/workflow-explanations/" + d),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c(z, {
						label: "Compare to",
						value: _,
						change: v,
						placeholder: "Select version",
						options: r.filter((e) => e.workflow_id === l && e.version !== u).map((e) => G(e, "version"))
					}),
					/* @__PURE__ */ c("button", {
						disabled: !_,
						onClick: () => ee("/api/v1/workflow-diffs/" + d + "/" + encodeURIComponent(_)),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c(ne, {
						label: "Trigger input JSON",
						value: p.current,
						multiline: !0,
						change: (e) => {
							h(e), D(!1), k(""), j(""), P(""), b(null), M.current = void 0;
						}
					}),
					/* @__PURE__ */ c(L, { actions: [
						["Check trigger input", R],
						(t === "admin" || t === "operator") && [
							"Start run",
							() => k("trigger"),
							!E
						],
						!!N && ["Check trigger job", te],
						!!A && ["Review started run", () => a(A)],
						re && ["Promote to production", () => k("promote")],
						re && ["Deprecate version", () => k("deprecate")]
					] }),
					O && /* @__PURE__ */ c("div", {
						role: "group",
						children: [/* @__PURE__ */ c("p", { children: [
							O,
							" · ",
							l,
							"@",
							u
						] }), /* @__PURE__ */ c(L, { actions: [["Confirm " + O, () => B(O)], ["Keep existing state", () => k("")]] })]
					})
				]
			}),
			/* @__PURE__ */ c(I, { error: C }),
			y != null && /* @__PURE__ */ c(Y, { data: y })
		]
	});
}
function ye({ schedule: e, mayReview: t }) {
	let [n, i] = s(null), [a, o] = s("no_conclusion"), [l, u] = s(!1), { page: d, rows: p, busy: m, error: h, load: g, older: _, read: v, reset: y } = _e("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function b() {
		n && (u(!1), v((e) => f("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(G(n, "dispatch_id")) + "/review", {
			expected_completed_at: n.completed_at,
			outcome: a
		}, e), () => {
			i(null), y();
		}));
	}
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: e }),
			/* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(),
				children: "Load dispatch evidence"
			}),
			d && /* @__PURE__ */ c(X, {
				rows: p,
				columns: Z,
				choose: (e) => {
					i(e), u(!1);
				}
			}),
			_ && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: _,
				children: "Load older dispatches"
			}),
			n && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c(Y, { data: n }), t && n.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: m,
				children: [
					/* @__PURE__ */ c(z, {
						label: "Review outcome",
						value: a,
						options: [
							"no_conclusion",
							"effect_confirmed",
							"effect_not_observed"
						],
						change: (e) => {
							o(e), u(!1);
						}
					}),
					/* @__PURE__ */ c("button", {
						onClick: () => u(!0),
						children: "Record review"
					}),
					l && /* @__PURE__ */ c("button", {
						onClick: b,
						children: ["Confirm review for ", G(n, "dispatch_id")]
					})
				]
			})] }),
			/* @__PURE__ */ c(I, { error: h })
		]
	});
}
// src/snapshot.tsx
var be = {
	runs: {
		title: "Runs",
		columns: q
	},
	workflows: {
		title: "Registry",
		columns: de
	},
	audit_events: {
		title: "Audit",
		columns: fe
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
}, xe = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, Se = Object.keys(xe);
function Ce(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e, n = t.summary;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !u(n) || !Se.every((e) => {
		let t = n[e];
		return typeof t == "number" && Number.isSafeInteger(t) && t >= 0;
	}) || !t.operator_insights || !Object.keys(be).every((e) => d(t[e]))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function we({ snapshot: e, openRun: t }) {
	let { view: r, tabs: i, selected: a, choose: o } = J(be, "runs", e, t), { columns: s } = be[r], l = e[r], u = e.window?.[r], d = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: Se.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: xe[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c(X, {
			rows: l,
			columns: s,
			filter: "Filter records",
			scroll: !0,
			toolbar: i,
			choose: o,
			children: [/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Summary and operator insights" }), /* @__PURE__ */ c("pre", {
				class: "studio-json",
				children: d
			})] }), u && /* @__PURE__ */ c("p", { children: [
				u.returned,
				" shown of ",
				u.total
			] })]
		}),
		a && /* @__PURE__ */ c(Y, { data: a })
	] });
}
// src/monitor.tsx
function Te({ role: e }) {
	let [t, n] = s(null), [r, i] = s("snapshot"), a = (e) => i({ run: e }), [o, l] = s(0), { error: u, setError: d, clear: f, read: p } = S(), [m, h] = s("live"), g = m === "live", [_, v] = s(null), y = m === "file" ? _ : t?.snapshot;
	U(m !== "file" && r !== "operator" && t?.revision !== o ? g ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json" : null, (e) => n({
		snapshot: Ce(e),
		revision: o
	}), d, o);
	function b() {
		d(""), l((e) => e + 1);
	}
	function x(e) {
		f(), h(e), n(null), i("snapshot");
	}
	function C(e) {
		x("file"), v(null), p(() => ae(e, 8, "snapshot"), (e) => v(Ce(JSON.parse(e))));
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c(z, {
					"aria-label": "Snapshot source",
					value: m,
					change: x,
					options: [
						["live", "Live service"],
						["sample", "Example snapshot"],
						["file", "Local file"]
					]
				}),
				m === "file" ? /* @__PURE__ */ c(ie, {
					label: "Open snapshot",
					open: C
				}) : /* @__PURE__ */ c("button", {
					onClick: b,
					children: "Refresh"
				}),
				g && /* @__PURE__ */ c("button", {
					onClick: () => {
						d(""), i(r === "operator" ? "snapshot" : "operator");
					},
					children: r === "operator" ? "View snapshot" : "Operator tools"
				})
			] }),
			/* @__PURE__ */ c(I, { error: u }),
			g && r === "operator" ? /* @__PURE__ */ c(ve, {
				role: e,
				openRun: a,
				refresh: o,
				reload: b
			}) : y && /* @__PURE__ */ c(we, {
				snapshot: y,
				openRun: g ? a : void 0
			}),
			g && typeof r == "object" && r.run && /* @__PURE__ */ c(De, {
				id: r.run,
				role: e,
				refresh: o,
				reload: b,
				fail: d
			}, r.run)
		]
	});
}
var Ee = /* @__PURE__ */ new Set([
	"run_completed",
	"run_failed",
	"run_cancelled",
	"run_interrupted",
	"human_gate_waiting",
	"human_gate_resumed"
]);
function De({ id: e, role: t, refresh: r, reload: i, fail: a }) {
	let [o, l] = s(null), [u, d] = s(null), [m, h] = s(null), [g, _] = s(0), [v, y] = s(null), b = o?.run, x = o?.refresh === r, S = x && b?.status === "waiting";
	ue([r], a, (t, n) => {
		h(null), n(f("/runs/" + encodeURIComponent(e), void 0, t).catch((e) => {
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
			].includes(n.run.status) || await te(e, n.events.at(-1)?.sequence || 0, t, (e) => !t.aborted && (l((t) => t && {
				...t,
				events: [...t.events.slice(-99), e]
			}), e.type === "gate_vote_recorded" && _((e) => e + 1), !Ee.has(e.type) || (i(), !1)));
		});
	}), U(S ? "/api/v1/runs/" + encodeURIComponent(e) + "/approval" : null, (t) => {
		if (t.run_id !== e) throw Error("Approval belongs to another run.");
		h(t.gate);
	}, a, g);
	let C = x && b ? {
		id: b.workflow_id,
		version: b.workflow_version
	} : null;
	U(C && !p(u?.workflow, C) ? "/api/v1/workflow-definitions/" + encodeURIComponent(C.id) + "/" + encodeURIComponent(C.version) : null, (e) => {
		if (!C || !p(e.workflow, C)) throw Error("Topology belongs to another workflow version.");
		d(e);
	}, a);
	let w = typeof v == "string" ? v : v?.node_id, T = o?.events, E = n(() => {
		if (T) {
			for (let e = T.length - 1; e >= 0; e--) if (T[e].node_id) return T[e].node_id;
		}
		return b?.current_node;
	}, [T, b?.current_node]), D = v === null ? E : void 0;
	if (!b || !T) return null;
	let O = t === "admin" || t === "approver", k = (e) => e.sequence + " · " + e.type + " · " + (e.node_id || b.workflow_id), A = typeof v == "string" ? T.filter((e) => e.node_id === v) : T;
	return /* @__PURE__ */ c("article", { children: [
		/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: e }), /* @__PURE__ */ c("span", { children: b.status })] }),
		S && m && (O ? /* @__PURE__ */ c(W, {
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
		].includes(b.status) && /* @__PURE__ */ c(Oe, {
			id: e,
			onReview: i
		}, r),
		u && /* @__PURE__ */ c(ee, {
			workflow: u,
			selected: w ?? "",
			onSelect: y,
			active: D
		}),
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
function Oe({ id: e, onReview: t }) {
	let [n, i] = s(!1), [a, o] = s(!1), { error: l, read: u } = S();
	function d() {
		if (!a) return u((t) => (o(!0), f("/runs/" + encodeURIComponent(e) + "/cancel", {}, t)), (n) => {
			if (n.run_id !== e || !n.status) throw Error("Cancellation unconfirmed.");
			t();
		});
	}
	return /* @__PURE__ */ c("section", { children: [n ? /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c("p", { children: [
		"Request cancellation of ",
		e,
		"?"
	] }), /* @__PURE__ */ c(L, {
		disabled: a,
		actions: [["Confirm cancellation", d], ["Keep running", () => i(!1)]]
	})] }) : /* @__PURE__ */ c("button", {
		onClick: () => i(!0),
		children: "Cancel run"
	}), /* @__PURE__ */ c(I, {
		error: l,
		review: t
	})] });
}
// src/workspace.tsx
function ke() {
	let [i, a] = s(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [o, l] = s(null), [u, d] = s(""), [m, h] = s("step"), [_, v] = s(!1), [y, b] = pe(null), [C, T] = s(""), { busy: E, error: k, setError: M, perform: N, read: P } = S(), [F, I] = s(null), [L, R] = s(null), [te, B] = pe("{}"), [V, oe] = s(null), ce = S(), W = S(), G = E || ce.busy, K = G || y.current !== null, q = _ || y.current !== null, [de, fe] = s(null);
	U(i === "Control plane" || L !== null ? "/api/v1/workspace-access" : null, (e) => fe(e.role), () => fe(null));
	let J = e(0);
	function Y() {
		ce.clear(), oe(null);
	}
	let [X, he] = s("0.1.0"), Z = o?.nodes.find((e) => e.id === u), Q = n(() => o?.nodes.map((e) => [e.id, e.title]) ?? [], [o?.nodes]), ge = n(() => Q.map(([e, t]) => [e, t + " · " + e]), [Q]), _e = i !== "Control plane";
	ue([_e, o], M, (e, t) => {
		if (!_e || o) return;
		let n = J.current;
		t(se("approval-flow", e), (e) => {
			J.current === n && (l(e), d(e.entry));
		});
	});
	function ve(e) {
		$(e), v(!1), d(e.entry), b(null), B("{}", !0);
	}
	function $(e) {
		J.current++, W.clear(), l(e), v(!0), R(null), I(null), T(""), Y(), M("");
	}
	function ye(e) {
		G || i === e || (y.current === null ? (a(e), M(""), T("")) : M("Apply or discard the pending edits first."));
	}
	t(() => {
		let e = (e) => {
			q && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [q]), ue([i, o], M, (e, t) => {
		if (i !== "Topology" || !o || F) return;
		let n = setTimeout(() => {
			t(f("/api/v1/workflow-validations", { workflow: o }, e), I);
		}, 240);
		return () => clearTimeout(n);
	});
	function be(e, t = !1) {
		W.clear(), B(e, t), Y();
	}
	function xe() {
		o && y.current === null && !E && (T(""), M(""), ce.read((e) => g("/api/v1/draft-input-preflights", {
			workflow: o,
			...X === "0.1.0" ? {} : { report_version: X }
		}, te.current, e), (e) => oe({ report: e }), (e) => oe({ error: x(e) })));
	}
	function Se() {
		if (!o || y.current !== null) return;
		let e = J.current;
		M(""), T("");
		let t = (t) => {
			e === J.current && M(x(t));
		};
		return L ? N(async () => {
			R(null);
			let e = await f("/api/v1/workflow-releases", {
				workflow: o,
				expected_candidate_checksum: L.candidate_checksum
			});
			if (e.status !== "published" || e.checksum !== L.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
			T("Published " + o.workflow.id + "@" + o.workflow.version);
		}, t) : P((e) => f("/api/v1/workflow-release-target-reviews", { workflow: o }, e), (t) => {
			if (e === J.current) {
				if (!p(t.workflow, o.workflow) || t.publication_ready !== !0 || !["new", "idempotent"].includes(t.target?.state) || typeof t.candidate_checksum != "string" || !/^[a-f0-9]{64}$/.test(t.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
				R(t);
			}
		}, t);
	}
	function Ce(e) {
		y.current === null ? d(e) : M("Apply or discard the pending node configuration.");
	}
	function we(e, t, n) {
		if (o && !K) try {
			$(A(o, e, t, n));
		} catch (e) {
			M(x(e));
		}
	}
	function Ee(e) {
		let t = e;
		if (!t || t.id !== Z?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		$(O(o, t));
	}
	let De = {
		draft: y,
		change: b,
		report: M,
		busy: G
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
				disabled: G,
				"aria-current": i === e ? "page" : void 0,
				onClick: () => ye(e),
				children: e
			}, e))
		}),
		k && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: k
		}),
		i === "Control plane" && /* @__PURE__ */ c(Te, { role: de }),
		i === "Source" && o && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(me, {
				...De,
				source: !0,
				value: o,
				apply: (e) => $(H(e))
			})]
		}),
		i === "Topology" && /* @__PURE__ */ c(le, {
			workflow: o,
			dirty: q,
			disabled: K,
			onLoad: ve,
			onSave: () => v(!1)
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
								/* @__PURE__ */ c(z, {
									label: "DSL version",
									value: o.schema_version,
									disabled: K,
									options: Object.keys(re),
									change: (e) => {
										$({
											...o,
											schema_version: e
										}), h("step");
									}
								}),
								/* @__PURE__ */ c(z, {
									"aria-label": "New node type",
									value: m,
									change: h,
									options: re[o.schema_version] ?? []
								}),
								/* @__PURE__ */ c("button", {
									disabled: K,
									onClick: () => {
										if (o.nodes.length >= 1e3) {
											M("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = D(o, m);
										$(e), d(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c(z, {
									label: "Entry",
									value: o.entry,
									disabled: K,
									placeholder: "Select entry",
									options: Q,
									change: (e) => $({
										...o,
										entry: e
									})
								})
							]
						}),
						/* @__PURE__ */ c(ee, {
							workflow: o,
							selected: u,
							onSelect: Ce,
							onWire: we
						}),
						F && !F.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: F.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						Z && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: Z.title }), /* @__PURE__ */ c("code", { children: Z.type })] }),
							/* @__PURE__ */ c(ne, {
								label: "Title",
								value: Z.title,
								disabled: K,
								change: (e) => $(O(o, {
									...Z,
									title: e
								}))
							}),
							w(Z).map(([e, t]) => /* @__PURE__ */ c(z, {
								label: e,
								"aria-label": e + " target",
								value: t,
								disabled: K,
								placeholder: "Disconnected",
								options: ge,
								change: (t) => we(Z.id, e, t)
							}, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(me, {
								...De,
								value: Z,
								apply: Ee
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: K,
								onClick: () => {
									$(j(o, Z.id)), d("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(o.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c(z, {
								label: "Check scope",
								value: X,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									he(e), Y();
								}
							}),
							/* @__PURE__ */ c(ne, {
								label: "Test input",
								value: te.current,
								change: be,
								multiline: !0
							}),
							/* @__PURE__ */ c(ie, {
								label: "Open input JSON",
								disabled: G,
								open: (e) => {
									W.clear(), W.read(() => ae(e, 1, "JSON input"), (e) => be(e, !0), (e) => M(x(e)));
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: K || !F?.valid,
								onClick: xe,
								children: "Check input"
							}),
							V && ("error" in V ? /* @__PURE__ */ c("p", {
								class: "studio-alert",
								role: "alert",
								children: V.error
							}) : /* @__PURE__ */ c("pre", { children: JSON.stringify(V.report, null, 2) }))
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							L ? /* @__PURE__ */ c(r, { children: [
								/* @__PURE__ */ c("p", { children: [
									L.workflow.id,
									"@",
									L.workflow.version,
									" ·",
									" ",
									L.target.state
								] }),
								/* @__PURE__ */ c("code", { children: L.candidate_checksum }),
								de === "admin" && /* @__PURE__ */ c("button", {
									disabled: G,
									onClick: Se,
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: K || !F?.valid,
								onClick: Se,
								children: "Review publication"
							}),
							/* @__PURE__ */ c("output", { children: C })
						] })
					]
				})]
			})]
		})
	] });
}
var Ae = document.getElementById("workflow-workspace");
Ae && l(/* @__PURE__ */ c(ke, {}), Ae);
