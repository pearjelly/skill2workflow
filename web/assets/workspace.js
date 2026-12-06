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
function F({ workflow: t, selected: a, onSelect: l, onWire: u, active: d }) {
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
					let t = f.node("n:" + e.id), n = u ? C(e) : [];
					return /* @__PURE__ */ c("g", {
						transform: `translate(${t.x - M / 2} ${t.y - N / 2})`,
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
							u && n.map(([t], r) => /* @__PURE__ */ c("circle", {
								cx: M,
								cy: (r + 1) * N / (n.length + 1),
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
async function ee(e, t, n, r) {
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
function z({ label: e, options: t, placeholder: n, change: r, ...i }) {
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
function te({ label: e, value: t, change: n, disabled: r, multiline: i }) {
	return /* @__PURE__ */ c("label", { children: [e, c(i ? "textarea" : "input", {
		value: t,
		disabled: r,
		onInput: (e) => n(e.currentTarget.value)
	})] });
}
// src/documents.tsx
var { examples: B, nodeTypes: ne } = {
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
function V({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
function H(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function U(e) {
	return typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" ? !1 : e.branches == null ? !0 : e.type === "parallel" ? Array.isArray(e.branches) && e.branches.every((e) => typeof e == "string") : d(e.branches, (e) => typeof e.to == "string");
}
function W(e) {
	if (!u(e) || !u(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !d(e.nodes, U) || !d(e.edges, (e) => typeof e.from == "string" && typeof e.to == "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function ie(e, t) {
	if (!B.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return W(H(await n.text()));
}
async function ae(e, t) {
	let n = await re(e, 8, "document");
	if (/\.md$/i.test(e.name)) {
		let e = await f("/api/v1/skill-compiles", {
			skill_markdown: n,
			diagnostics: !0,
			diagnostic_version: "0.6.0"
		}, t);
		return {
			draft: W(e.workflow),
			reason: e.review.ordered_step_count ? void 0 : "This Skill has no ordered steps. The compiler created a descriptive fallback step."
		};
	}
	let r = H(n);
	if (!u(r) || r.version !== "skill2workflow-litegraph-0.1.0") return { draft: W(r) };
	try {
		return { draft: W((await f("/api/v1/graph-imports", { graph: r }, t)).workflow) };
	} catch (e) {
		if (!(e instanceof v) || e.status !== 400 || !u(r.extra)) throw e;
		return {
			draft: W(r.extra.source_workflow),
			recover: !0,
			reason: "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits."
		};
	}
}
function oe({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: a }) {
	let [o, l] = s(B[0]), { busy: u, error: d, setError: p, perform: m, read: h } = S(), [g, _] = s(null), v = e({
		workflow: t,
		dirty: n
	});
	v.current = {
		workflow: t,
		dirty: n
	};
	function y(e) {
		return h(async (t) => (p(""), _(null), e ? ae(e, t) : { draft: await ie(o, t) }), (e) => {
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
					/* @__PURE__ */ c(V, {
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
function se(e, t, n) {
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
function G(e, t, n, r) {
	se([e, r], n, (n, r) => {
		e !== null && r(f(e, void 0, n), t);
	});
}
// src/approval.tsx
function ce({ runId: t, sequence: n, votesRecorded: r, node: i, onDecided: a }) {
	let o = i.form_schema, l = e(/* @__PURE__ */ new Map()), { busy: u, error: d, setError: p, perform: h, read: g } = S(), [y, b] = s(null), [C, w] = s(!1), [T, E] = s(null), [D, O] = s(null), k = i.quorum;
	G(k ? `/api/v1/runs/${encodeURIComponent(t)}/approval-votes/${n}` : null, (e) => {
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
function K(e, t) {
	let n = e[t];
	return Array.isArray(n) ? n.join(", ") : String(n ?? "");
}
function q(e, t, n = !0) {
	let r = e.map((e, n) => ({
		row: e,
		key: n,
		values: t.map((t) => K(e, t))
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
var J = [
	"run_id",
	"workflow_id",
	"status",
	"current_node"
], Y = [
	"workflow_id",
	"version",
	"status"
], le = [
	"type",
	"workflow_id",
	"run_id",
	"timestamp"
];
function ue(e, t, n, r) {
	let [i, o] = s(t), [l, u] = s(null);
	a(() => u(null), [i, n]);
	let d = Object.keys(e).map((t) => /* @__PURE__ */ c("button", {
		"aria-pressed": t === i,
		onClick: () => o(t),
		children: e[t].title ?? t
	}, t));
	function f(e) {
		i === "runs" && r ? r(K(e, "run_id")) : u(e);
	}
	return {
		view: i,
		tabs: d,
		selected: l,
		choose: f
	};
}
function X({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function Z({ rows: t, columns: i, choose: a, filter: o, toolbar: l, scroll: u, children: d }) {
	let f = n(() => q(t, i, !!o), [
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
function de(t) {
	let n = e(t), [, r] = s(0);
	function i(e, t = !1) {
		if (e === n.current) return;
		let i = e === null != (n.current === null);
		n.current = e, (t || i) && r((e) => e + 1);
	}
	return [n, i];
}
function fe({ value: e, draft: t, change: i, apply: a, report: o, source: s, busy: l }) {
	let u = n(() => JSON.stringify(e, null, 2), [e]), d = t.current === null || l;
	function f() {
		try {
			a(H(t.current)), i(null);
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
var pe = {
	versions: {
		path: "/api/v1/workflows",
		field: "versions",
		columns: [...Y, "aliases"]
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
		columns: J
	},
	audit: {
		path: "/api/v1/audit-events?max_items=100",
		field: "events",
		columns: le
	},
	readiness: {
		path: "/api/v1/operational-readiness",
		field: "",
		columns: []
	}
}, me = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function Q({ path: e, title: t }) {
	let [n, r] = s("Checking…");
	return G(e, (e) => r(e.status), r), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var he = [];
function ge(e, t) {
	let [n, r] = s(null), i = n?.path === e ? n : null, { busy: a, error: o, setError: c, clear: l, read: u } = S();
	function d(e, t) {
		return l(), u(e, t);
	}
	function p(n = "") {
		let i = n ? (e.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(n) : "";
		return d((t) => f(e + i, void 0, t), (i) => {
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
		rows: i?.rows ?? he,
		busy: a,
		error: o,
		setError: c,
		run: d,
		load: p,
		reset: m,
		older: h ? () => p(h) : void 0
	};
}
function _e({ openRun: e, role: n }) {
	let [r, i] = s(0), { view: a, tabs: o, selected: l, choose: u } = ue(pe, "versions", r, e), d = pe[a], { page: p, rows: m, busy: h, error: g, setError: _, older: v, reset: y } = ge(d.path, d.field), S = p?.window, C = S?.truncated || S?.has_more;
	t(y, [a, r]);
	function w() {
		i((e) => e + 1);
	}
	async function T() {
		try {
			b("skill2workflow-support-bundle.json", await f("/api/v1/support-bundle"));
		} catch (e) {
			_(x(e));
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [o, /* @__PURE__ */ c(L, { actions: [[
					"Reload",
					w,
					h
				], ["Download support bundle", T]] })]
			}),
			/* @__PURE__ */ c(Z, {
				rows: m,
				columns: d.columns,
				choose: u,
				filter: "Filter service records",
				children: [
					/* @__PURE__ */ c(I, { error: g }),
					S && /* @__PURE__ */ c("p", { children: [
						m.length,
						" loaded of ",
						S.total,
						C && " · bounded window"
					] }),
					a === "readiness" && /* @__PURE__ */ c("div", { children: [
						/* @__PURE__ */ c(Q, {
							path: "/healthz",
							title: "Service health"
						}),
						/* @__PURE__ */ c(Q, {
							path: "/readyz",
							title: "Service readiness"
						}),
						p && /* @__PURE__ */ c(X, { data: p })
					] }, r)
				]
			}),
			v && /* @__PURE__ */ c("button", {
				disabled: h,
				onClick: v,
				children: "Load older records"
			}),
			p && l && a === "versions" && /* @__PURE__ */ c(ve, {
				role: n,
				row: l,
				complete: !C,
				versions: m,
				openRun: e,
				refresh: w
			}, K(l, "workflow_id") + ":" + K(l, "version")),
			p && l && a === "schedules" && /* @__PURE__ */ c($, {
				mayReview: n === "admin",
				schedule: K(l, "schedule_id")
			}, K(l, "schedule_id")),
			p && l && a === "audit" && /* @__PURE__ */ c(X, { data: l })
		]
	});
}
function ve({ role: t, row: n, versions: r, complete: i, openRun: a, refresh: o }) {
	let l = K(n, "workflow_id"), u = K(n, "version"), d = encodeURIComponent(l) + "/" + encodeURIComponent(u), [p, h] = de("{}"), [_, v] = s(""), [y, b] = s(null), { busy: x, error: C, setError: w, read: T } = S(), [E, D] = s(!1), [O, k] = s(""), [A, j] = s(""), M = e(void 0), [N, P] = s("");
	function F(e, t) {
		return w(""), k(""), T(e, (e) => {
			b(e), t?.(e);
		});
	}
	function R(e) {
		return F((t) => f(e, void 0, t));
	}
	function ee() {
		return F((e) => g("/api/v1/workflow-preflights/" + d, {}, p.current, e), (e) => D(e.ready === !0));
	}
	function B() {
		return F((e) => m(N, "trigger", e), (e) => {
			e.status === "succeeded" && (j(String(e.run_id)), P(""));
		});
	}
	function ne(e) {
		return e === "trigger" ? F((e) => g("/api/v1/triggers/" + d + "?wait_ms=3000", {
			source: "live-ui",
			idempotency_key: M.current ??= crypto.randomUUID()
		}, p.current, e), (e) => {
			typeof e.job_id == "string" ? P(e.job_id) : typeof e.run_id == "string" && j(e.run_id), D(!1);
		}) : (w(""), k(""), T((t) => {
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
		}, () => {
			b(null), o();
		}));
	}
	let V = t === "admin" && n.status === "published";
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
						onClick: () => R("/api/v1/workflow-explanations/" + d),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c(z, {
						label: "Compare to",
						value: _,
						change: v,
						placeholder: "Select version",
						options: r.filter((e) => e.workflow_id === l && e.version !== u).map((e) => K(e, "version"))
					}),
					/* @__PURE__ */ c("button", {
						disabled: !_,
						onClick: () => R("/api/v1/workflow-diffs/" + d + "/" + encodeURIComponent(_)),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c(te, {
						label: "Trigger input JSON",
						value: p.current,
						multiline: !0,
						change: (e) => {
							h(e), D(!1), k(""), j(""), P(""), b(null), M.current = void 0;
						}
					}),
					/* @__PURE__ */ c(L, { actions: [
						["Check trigger input", ee],
						(t === "admin" || t === "operator") && [
							"Start run",
							() => k("trigger"),
							!E
						],
						!!N && ["Check trigger job", B],
						!!A && ["Review started run", () => a(A)],
						V && ["Promote to production", () => k("promote")],
						V && ["Deprecate version", () => k("deprecate")]
					] }),
					O && /* @__PURE__ */ c("div", {
						role: "group",
						children: [/* @__PURE__ */ c("p", { children: [
							O,
							" · ",
							l,
							"@",
							u
						] }), /* @__PURE__ */ c(L, { actions: [["Confirm " + O, () => ne(O)], ["Keep existing state", () => k("")]] })]
					})
				]
			}),
			/* @__PURE__ */ c(I, { error: C }),
			y != null && /* @__PURE__ */ c(X, { data: y })
		]
	});
}
function $({ schedule: e, mayReview: t }) {
	let [n, i] = s(null), [a, o] = s("no_conclusion"), [l, u] = s(!1), { page: d, rows: p, busy: m, error: h, load: g, older: _, run: v } = ge("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function y() {
		n && (u(!1), v((e) => f("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(K(n, "dispatch_id")) + "/review", {
			expected_completed_at: n.completed_at,
			outcome: a
		}, e), () => {
			i(null), g();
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
			d && /* @__PURE__ */ c(Z, {
				rows: p,
				columns: me,
				choose: (e) => {
					i(e), u(!1);
				}
			}),
			_ && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: _,
				children: "Load older dispatches"
			}),
			n && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c(X, { data: n }), t && n.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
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
						onClick: y,
						children: ["Confirm review for ", K(n, "dispatch_id")]
					})
				]
			})] }),
			/* @__PURE__ */ c(I, { error: h })
		]
	});
}
// src/snapshot.tsx
var ye = {
	runs: {
		title: "Runs",
		columns: J
	},
	workflows: {
		title: "Registry",
		columns: Y
	},
	audit_events: {
		title: "Audit",
		columns: le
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
}, be = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, xe = Object.keys(be);
function Se(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e, n = t.summary;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !u(n) || !xe.every((e) => {
		let t = n[e];
		return typeof t == "number" && Number.isSafeInteger(t) && t >= 0;
	}) || !t.operator_insights || !Object.keys(ye).every((e) => d(t[e]))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function Ce({ snapshot: e, openRun: t }) {
	let { view: r, tabs: i, selected: a, choose: o } = ue(ye, "runs", e, t), { columns: s } = ye[r], l = e[r], u = e.window?.[r], d = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: xe.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: be[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c(Z, {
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
		a && /* @__PURE__ */ c(X, { data: a })
	] });
}
// src/monitor.tsx
function we({ role: e }) {
	let [t, n] = s(null), [r, i] = s("snapshot"), a = (e) => i({ run: e }), [o, l] = s(0), { error: u, setError: d, clear: f, read: p } = S(), [m, h] = s("live"), g = m === "live", [_, v] = s(null), y = m === "file" ? _ : t;
	G(m === "file" ? null : g ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", (e) => n(Se(e)), d, o);
	function b() {
		d(""), l((e) => e + 1);
	}
	function x(e) {
		f(), h(e), n(null), i("snapshot");
	}
	function C(e) {
		x("file"), v(null), p(() => re(e, 8, "snapshot"), (e) => v(Se(JSON.parse(e))));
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
				m === "file" ? /* @__PURE__ */ c(V, {
					label: "Open snapshot",
					open: C
				}) : /* @__PURE__ */ c("button", {
					onClick: b,
					children: "Refresh"
				}),
				g && /* @__PURE__ */ c("button", {
					onClick: () => i(r === "operator" ? "snapshot" : "operator"),
					children: r === "operator" ? "View snapshot" : "Operator tools"
				})
			] }),
			/* @__PURE__ */ c(I, { error: u }),
			g && r === "operator" ? /* @__PURE__ */ c(_e, {
				role: e,
				openRun: a
			}) : y && /* @__PURE__ */ c(Ce, {
				snapshot: y,
				openRun: g ? a : void 0
			}),
			g && typeof r == "object" && r.run && /* @__PURE__ */ c(Ee, {
				id: r.run,
				role: e,
				refresh: o,
				reload: b,
				fail: d
			}, r.run)
		]
	});
}
var Te = /* @__PURE__ */ new Set([
	"run_completed",
	"run_failed",
	"run_cancelled",
	"run_interrupted",
	"human_gate_waiting",
	"human_gate_resumed"
]);
function Ee({ id: e, role: t, refresh: r, reload: i, fail: a }) {
	let [o, l] = s(null), [u, d] = s(null), [m, h] = s(null), [g, _] = s(0), [v, y] = s(null), b = o?.run, x = o?.refresh === r, S = x && b?.status === "waiting";
	se([r], a, (t, n) => {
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
			].includes(n.run.status) || await ee(e, n.events.at(-1)?.sequence || 0, t, (e) => !t.aborted && (l((t) => t && {
				...t,
				events: [...t.events.slice(-99), e]
			}), e.type === "gate_vote_recorded" && _((e) => e + 1), !Te.has(e.type) || (i(), !1)));
		});
	}), G(S ? "/api/v1/runs/" + encodeURIComponent(e) + "/approval" : null, (t) => {
		if (t.run_id !== e) throw Error("Approval belongs to another run.");
		h(t.gate);
	}, a, g);
	let C = x && b ? {
		id: b.workflow_id,
		version: b.workflow_version
	} : null;
	G(C && !p(u?.workflow, C) ? "/api/v1/workflow-definitions/" + encodeURIComponent(C.id) + "/" + encodeURIComponent(C.version) : null, (e) => {
		if (!C || !p(e.workflow, C)) throw Error("Topology belongs to another workflow version.");
		d(e);
	}, a);
	let w = typeof v == "string" ? v : v?.node_id, T = o?.events, E = n(() => {
		if (T) {
			for (let e = T.length - 1; e >= 0; e--) if (T[e].node_id) return T[e].node_id;
		}
		return b?.current_node;
	}, [T, b?.current_node]), D = v === null ? E : void 0, O = n(() => u && /* @__PURE__ */ c(F, {
		workflow: u,
		selected: w ?? "",
		onSelect: y,
		active: D
	}), [
		u,
		w,
		D
	]);
	if (!b || !T) return null;
	let k = t === "admin" || t === "approver", A = (e) => e.sequence + " · " + e.type + " · " + (e.node_id || b.workflow_id), j = typeof v == "string" ? T.filter((e) => e.node_id === v) : T;
	return /* @__PURE__ */ c("article", { children: [
		/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: e }), /* @__PURE__ */ c("span", { children: b.status })] }),
		S && m && (k ? /* @__PURE__ */ c(ce, {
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
		].includes(b.status) && /* @__PURE__ */ c(De, {
			id: e,
			onReview: i
		}, r),
		O,
		v !== null && /* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c("output", {
				"aria-label": "Replay position",
				children: typeof v == "string" ? "Events for " + v : A(v)
			}), /* @__PURE__ */ c("button", {
				onClick: () => y(null),
				children: "Follow latest event"
			})]
		}),
		!j.length && typeof v == "string" && /* @__PURE__ */ c("p", { children: "No events for this node in the current window." }),
		/* @__PURE__ */ c("ol", {
			"aria-label": "Run event history",
			children: j.map((e) => /* @__PURE__ */ c("li", { children: /* @__PURE__ */ c("button", {
				"aria-pressed": typeof v == "object" && v?.sequence === e.sequence,
				onClick: () => y(e),
				children: A(e)
			}) }, e.sequence))
		})
	] });
}
function De({ id: e, onReview: t }) {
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
function Oe() {
	let [i, a] = s(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [o, l] = s(null), [u, d] = s(""), [m, h] = s("step"), [_, v] = s(!1), [y, b] = de(null), [C, T] = s(""), { busy: E, error: k, setError: M, perform: N, read: P } = S(), [I, L] = s(null), [R, ee] = s(null), [B, H] = de("{}"), [U, ae] = s(null), ce = S(), K = S(), q = E || ce.busy, J = q || y.current !== null, Y = _ || y.current !== null, [le, ue] = s(null);
	G(i === "Control plane" || R !== null ? "/api/v1/workspace-access" : null, (e) => ue(e.role), () => ue(null));
	let X = e(0);
	function Z() {
		ce.clear(), ae(null);
	}
	let [pe, me] = s("0.1.0"), Q = o?.nodes.find((e) => e.id === u), he = n(() => o?.nodes.map((e) => [e.id, e.title]) ?? [], [o?.nodes]), ge = n(() => he.map(([e, t]) => [e, t + " · " + e]), [he]), _e = i !== "Control plane";
	se([_e, o], M, (e, t) => {
		if (!_e || o) return;
		let n = X.current;
		t(ie("approval-flow", e), (e) => {
			X.current === n && (l(e), d(e.entry));
		});
	});
	function ve(e) {
		$(e), v(!1), d(e.entry), b(null), H("{}", !0);
	}
	function $(e) {
		X.current++, K.clear(), l(e), v(!0), ee(null), L(null), T(""), Z(), M("");
	}
	function ye(e) {
		q || i === e || (y.current === null ? (a(e), M(""), T("")) : M("Apply or discard the pending edits first."));
	}
	t(() => {
		let e = (e) => {
			Y && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [Y]), se([i, o], M, (e, t) => {
		if (i !== "Topology" || !o) return;
		let n = setTimeout(() => {
			t(f("/api/v1/workflow-validations", { workflow: o }, e), L);
		}, 240);
		return () => clearTimeout(n);
	});
	function be(e, t = !1) {
		K.clear(), H(e, t), Z();
	}
	function xe() {
		o && y.current === null && !E && (T(""), M(""), ce.read((e) => g("/api/v1/draft-input-preflights", {
			workflow: o,
			...pe === "0.1.0" ? {} : { report_version: pe }
		}, B.current, e), (e) => ae({ report: e }), (e) => ae({ error: x(e) })));
	}
	function Se() {
		if (!o || y.current !== null) return;
		let e = X.current;
		M(""), T("");
		let t = (t) => {
			e === X.current && M(x(t));
		};
		return R ? N(async () => {
			ee(null);
			let e = await f("/api/v1/workflow-releases", {
				workflow: o,
				expected_candidate_checksum: R.candidate_checksum
			});
			if (e.status !== "published" || e.checksum !== R.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
			T("Published " + o.workflow.id + "@" + o.workflow.version);
		}, t) : P((e) => f("/api/v1/workflow-release-target-reviews", { workflow: o }, e), (t) => {
			if (e === X.current) {
				if (!p(t.workflow, o.workflow) || t.publication_ready !== !0 || !["new", "idempotent"].includes(t.target?.state) || typeof t.candidate_checksum != "string" || !/^[a-f0-9]{64}$/.test(t.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
				ee(t);
			}
		}, t);
	}
	function Ce(e) {
		y.current === null ? d(e) : M("Apply or discard the pending node configuration.");
	}
	function Te(e, t, n) {
		if (o && !J) try {
			$(A(o, e, t, n));
		} catch (e) {
			M(x(e));
		}
	}
	function Ee(e) {
		let t = e;
		if (!t || t.id !== Q?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		$(O(o, t));
	}
	let De = {
		draft: y,
		change: b,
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
				onClick: () => ye(e),
				children: e
			}, e))
		}),
		k && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: k
		}),
		i === "Control plane" && /* @__PURE__ */ c(we, { role: le }),
		i === "Source" && o && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(fe, {
				...De,
				source: !0,
				value: o,
				apply: (e) => $(W(e))
			})]
		}),
		i === "Topology" && /* @__PURE__ */ c(oe, {
			workflow: o,
			dirty: Y,
			disabled: J,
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
								/* @__PURE__ */ c(z, {
									label: "DSL version",
									value: o.schema_version,
									disabled: J,
									options: Object.keys(ne),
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
									options: ne[o.schema_version] ?? []
								}),
								/* @__PURE__ */ c("button", {
									disabled: J,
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
									disabled: J,
									placeholder: "Select entry",
									options: he,
									change: (e) => $({
										...o,
										entry: e
									})
								})
							]
						}),
						/* @__PURE__ */ c(F, {
							workflow: o,
							selected: u,
							onSelect: Ce,
							onWire: Te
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
							/* @__PURE__ */ c(te, {
								label: "Title",
								value: Q.title,
								disabled: J,
								change: (e) => $(O(o, {
									...Q,
									title: e
								}))
							}),
							w(Q).map(([e, t]) => /* @__PURE__ */ c(z, {
								label: e,
								"aria-label": e + " target",
								value: t,
								disabled: J,
								placeholder: "Disconnected",
								options: ge,
								change: (t) => Te(Q.id, e, t)
							}, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(fe, {
								...De,
								value: Q,
								apply: Ee
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: J,
								onClick: () => {
									$(j(o, Q.id)), d("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(o.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c(z, {
								label: "Check scope",
								value: pe,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									me(e), Z();
								}
							}),
							/* @__PURE__ */ c(te, {
								label: "Test input",
								value: B.current,
								change: be,
								multiline: !0
							}),
							/* @__PURE__ */ c(V, {
								label: "Open input JSON",
								disabled: q,
								open: (e) => {
									K.clear(), K.read(() => re(e, 1, "JSON input"), (e) => be(e, !0), (e) => M(x(e)));
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: J || !I?.valid,
								onClick: xe,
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
								le === "admin" && /* @__PURE__ */ c("button", {
									disabled: q,
									onClick: Se,
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: J || !I?.valid,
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
var ke = document.getElementById("workflow-workspace");
ke && l(/* @__PURE__ */ c(Oe, {}), ke);
