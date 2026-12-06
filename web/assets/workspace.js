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
	let [t, n] = s(!1), [r, i] = s(""), o = e(!1), [c] = s(() => new AbortController()), { signal: l } = c;
	a(() => () => c.abort(), [c]);
	async function u(e, t = (e) => i(_(e))) {
		if (!o.current) {
			o.current = !0, n(!0);
			try {
				await e();
			} catch (e) {
				l.aborted || t(e);
			} finally {
				o.current = !1, l.aborted || n(!1);
			}
		}
	}
	return {
		busy: t,
		error: r,
		setError: i,
		perform: u,
		signal: l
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
function L({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
async function ee(e, t, n) {
	if (e.size > t * 1024 * 1024) throw Error(`Choose a ${n} of at most ${t} MiB.`);
	return new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
}
function te(e) {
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
	return z(te(await n.text()));
}
function re({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: a }) {
	let [o, l] = s(F[0]), { busy: d, error: f, setError: p, perform: h, signal: _ } = v(), [y, b] = s(null), x = e({
		workflow: t,
		dirty: n
	});
	x.current = {
		workflow: t,
		dirty: n
	};
	function S(e) {
		return h(async () => {
			let n = t;
			p(""), b(null);
			let r, a = "", s = !1;
			if (!e) r = await ne(o);
			else {
				let t = await ee(e, 8, "document");
				if (/\.md$/i.test(e.name)) {
					let e = await u("/api/v1/skill-compiles", {
						skill_markdown: t,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					r = z(e.workflow), e.review.ordered_step_count || (a = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = te(t);
					if (R(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						r = z((await u("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (t) {
						if (!(t instanceof m) || t.status !== 400 || !R(e.extra)) throw t;
						r = z(e.extra.source_workflow), a = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", s = !0;
					}
					else r = z(e);
				}
			}
			_.aborted || (x.current.dirty || x.current.workflow !== n || a ? b({
				draft: r,
				recover: s,
				reason: a || "The current draft has unsaved edits."
			}) : i(r));
		});
	}
	function C(e = !1) {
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
						onClick: () => S(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(L, {
						label: "Open DSL or SKILL.md",
						accept: ".json,.md",
						disabled: d || r,
						open: S
					}),
					/* @__PURE__ */ c("button", {
						disabled: !t || r || d,
						onClick: () => C(),
						children: "Save DSL"
					}),
					/* @__PURE__ */ c("button", {
						disabled: !t || r || d,
						onClick: () => C(!0),
						children: "Save graph"
					})
				]
			}),
			f && /* @__PURE__ */ c("p", {
				role: "alert",
				children: f
			}),
			y && /* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c("span", { children: y.reason }),
					/* @__PURE__ */ c("button", {
						onClick: () => {
							i(y.draft), b(null);
						},
						disabled: r,
						children: y.recover ? "Open embedded DSL" : "Replace draft"
					}),
					/* @__PURE__ */ c("button", {
						onClick: () => b(null),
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
], ae = [
	"type",
	"workflow_id",
	"run_id",
	"timestamp"
];
function G({ views: e, value: t, change: n }) {
	return /* @__PURE__ */ c(r, { children: Object.keys(e).map((r) => /* @__PURE__ */ c("button", {
		"aria-pressed": r === t,
		onClick: () => n(r),
		children: e[r].title ?? r
	}, r)) });
}
function K({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function q({ label: e, change: t }) {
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
		columns: ae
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
function ce(n, r) {
	let [i, a] = s(null), o = i?.path === n ? i : null, [c, l] = s(!1), [d, f] = s(""), p = e(null);
	t(() => () => p.current?.abort(), []);
	async function m(e, t) {
		p.current?.abort();
		let n = new AbortController();
		p.current = n, l(!0), f("");
		try {
			let r = await e(n.signal);
			n.signal.aborted || t(r);
		} catch (e) {
			n.signal.aborted || f(_(e));
		} finally {
			n.signal.aborted || l(!1);
		}
	}
	function h(e = "") {
		let t = e ? (n.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(e) : "";
		return m((e) => u(n + t, void 0, e), (t) => {
			let i = r ? t[r] : [];
			if (!Array.isArray(i)) throw Error("Unexpected service projection.");
			a((r) => ({
				path: n,
				page: t,
				rows: e && r?.path === n ? [...r.rows, ...i] : i
			}));
		});
	}
	function g() {
		a(null), h();
	}
	return {
		page: o?.page,
		rows: o?.rows ?? se,
		busy: c,
		error: d,
		setError: f,
		run: m,
		load: h,
		reset: g
	};
}
function Q({ openRun: e, role: n }) {
	let [r, i] = s("versions"), [a, o] = s(null), [l, d] = s(0), f = Y[r], { page: p, rows: m, busy: h, error: v, setError: y, load: b, reset: x } = ce(f.path, f.field), { entries: S, change: C } = oe(m, f.columns);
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
					/* @__PURE__ */ c(G, {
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
			/* @__PURE__ */ c(q, {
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
				p && /* @__PURE__ */ c(K, { data: p })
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
			p && a && r === "audit" && /* @__PURE__ */ c(K, { data: a })
		]
	});
}
function le({ role: t, row: n, versions: i, complete: a, openRun: o, refresh: l }) {
	let d = H(n, "workflow_id"), p = H(n, "version"), m = encodeURIComponent(d) + "/" + encodeURIComponent(p), [h, g] = s("{}"), [_, y] = s(""), [b, x] = s(null), { busy: S, error: C, setError: w, perform: T, signal: E } = v(), [D, O] = s(!1), [k, A] = s(""), [j, M] = s(""), N = e(crypto.randomUUID()), [F, I] = s("");
	function L(e) {
		return T(async () => {
			w(""), A("");
			let t, r = (e, t) => u(e, t, E);
			if (e === "explain" && (t = await r("/api/v1/workflow-explanations/" + m)), e === "compare" && (t = await r("/api/v1/workflow-diffs/" + m + "/" + encodeURIComponent(_))), e === "check" && (t = await f("/api/v1/workflow-preflights/" + m, {}, h, E), E.aborted || O(t.ready === !0)), e === "trigger" && (t = await f("/api/v1/triggers/" + m + "?wait_ms=3000", {
				source: "live-ui",
				idempotency_key: N.current
			}, h, E), E.aborted || (typeof t.job_id == "string" ? I(t.job_id) : typeof t.run_id == "string" && M(t.run_id), O(!1))), e === "job") {
				if (t = await r("/api/v1/jobs/" + encodeURIComponent(F)), t.job_id !== F || t.operation !== "trigger") throw Error("Unexpected trigger job.");
				!E.aborted && t.status === "succeeded" && (M(String(t.run_id)), I(""));
			}
			if (e === "promote" || e === "deprecate") {
				let t = i.find((e) => e.workflow_id === d && Array.isArray(e.aliases) && e.aliases.includes("production"));
				if (e === "promote" && !t && !a) throw Error("Refresh a complete registry before changing the production alias.");
				await r("/api/v1/workflow-" + (e === "promote" ? "promotions" : "deprecations"), {
					workflow_id: d,
					version: p,
					...e === "promote" ? {
						alias: "production",
						expected_current_version: t?.version || ""
					} : {
						expected_checksum: n.checksum,
						expected_aliases: n.aliases
					}
				}), E.aborted || l();
			}
			E.aborted || x(t);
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
						onClick: () => L("explain"),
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
						onClick: () => L("compare"),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c("label", { children: ["Trigger input JSON", /* @__PURE__ */ c("textarea", {
						value: h,
						onInput: (e) => {
							g(e.currentTarget.value), O(!1), A(""), M(""), I(""), x(null), N.current = crypto.randomUUID();
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => L("check"),
						children: "Check trigger input"
					}),
					(t === "admin" || t === "operator") && /* @__PURE__ */ c("button", {
						disabled: !D,
						onClick: () => A("trigger"),
						children: "Start run"
					}),
					F && /* @__PURE__ */ c("button", {
						onClick: () => L("job"),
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
								onClick: () => L(k),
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
			C && /* @__PURE__ */ c("p", {
				role: "alert",
				children: C
			}),
			b != null && /* @__PURE__ */ c(K, { data: b })
		]
	});
}
function ue({ schedule: e, mayReview: t }) {
	let [i, a] = s(null), [o, l] = s("no_conclusion"), [d, f] = s(!1), { page: p, rows: m, busy: h, error: g, load: _, run: v } = ce("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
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
			i && /* @__PURE__ */ c(r, { children: [/* @__PURE__ */ c(K, { data: i }), t && i.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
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
var de = {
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
		columns: ae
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
}, $ = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, fe = Object.keys($);
function pe(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !t.summary || typeof t.summary != "object" || fe.some((e) => {
		let n = t.summary[e];
		return typeof n != "number" || !Number.isSafeInteger(n) || n < 0;
	}) || !t.operator_insights || Object.keys(de).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function me({ snapshot: e, openRun: r }) {
	let [i, a] = s("runs"), [o, l] = s(null);
	t(() => l(null), [e, i]);
	let { columns: u } = de[i], d = e[i], f = e.window?.[i], { entries: p, change: m } = oe(d, u), h = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: fe.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: $[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c(G, {
				views: de,
				value: i,
				change: a
			}), /* @__PURE__ */ c(q, {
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
		o && /* @__PURE__ */ c(K, { data: o })
	] });
}
// src/monitor.tsx
function he({ role: t }) {
	let [n, r] = s(null), [i, a] = s(""), [o, l] = s(0), [d, f] = s(""), [p, m] = s("live"), [h, g] = s(!1), v = p === "live", [y, b] = s(null), x = e(0), S = p === "file" ? y : n;
	B([o, p], f, (e, t) => {
		p !== "file" && (f(""), t(u(v ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e), (e) => r(pe(e))));
	});
	function C(e) {
		x.current++, m(e), r(null), a(""), g(!1), f("");
	}
	async function w(e) {
		C("file"), b(null);
		let t = x.current;
		try {
			let n = await ee(e, 8, "snapshot");
			t === x.current && b(pe(JSON.parse(n)));
		} catch (e) {
			t === x.current && f(_(e));
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c(P, {
					"aria-label": "Snapshot source",
					value: p,
					change: C,
					options: [
						["live", "Live service"],
						["sample", "Example snapshot"],
						["file", "Local file"]
					]
				}),
				p === "file" ? /* @__PURE__ */ c(L, {
					label: "Open snapshot",
					open: w
				}) : /* @__PURE__ */ c("button", {
					onClick: () => l((e) => e + 1),
					children: "Refresh"
				}),
				v && /* @__PURE__ */ c("button", {
					onClick: () => {
						a(""), g(!h);
					},
					children: h ? "View snapshot" : "Operator tools"
				})
			] }),
			d && /* @__PURE__ */ c("p", {
				role: "alert",
				children: d
			}),
			v && h ? /* @__PURE__ */ c(Q, {
				role: t,
				openRun: (e) => {
					g(!1), a(e);
				}
			}) : S && /* @__PURE__ */ c(me, {
				snapshot: S,
				openRun: v ? a : void 0
			}),
			v && i && /* @__PURE__ */ c(_e, {
				id: i,
				role: t,
				refresh: o,
				reload: () => l((e) => e + 1),
				fail: f
			}, i)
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
	let [n, i] = s(!1), [a, o] = s(!1), { error: l, perform: d, signal: f } = v();
	function p() {
		if (!a) return d(async () => {
			o(!0);
			let n = await u("/runs/" + encodeURIComponent(e) + "/cancel", {}, f);
			if (n.run_id !== e || !n.status) throw Error("Cancellation unconfirmed.");
			f.aborted || t();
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
			onClick: p,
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
					a(te(t)), i(null);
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
	}), [o, l] = s(null), [d, p] = s(""), [m, h] = s("step"), [g, y] = s(!1), [x, S] = s(null), [T, O] = s(""), { busy: k, error: A, setError: M, perform: N } = v(), F = e(null), [te, R] = s(!1), V = k || te;
	t(() => () => F.current?.abort(), []);
	let [H, ie] = s(null), [U, W] = s(null), [ae, G] = s("{}"), [K, q] = s(null), [oe, J] = s(null), Y = i === "Control plane" || U !== null;
	B([Y], () => J(null), (e, t) => {
		Y && t(u("/api/v1/workspace-access", void 0, e), (e) => J(e.role));
	});
	let X = e(0);
	function Z() {
		F.current?.abort(), F.current = null, R(!1), q(null);
	}
	let [se, ce] = s("0.1.0"), Q = o?.nodes.find((e) => e.id === d), le = n(() => o?.nodes.map((e) => [e.id, e.title + " · " + e.id]) ?? [], [o?.nodes]), ue = i !== "Control plane";
	B([ue, o], M, (e, t) => {
		if (!ue || o) return;
		let n = X.current;
		t(ne("approval-flow", e), (e) => {
			X.current === n && (l(e), p(e.entry));
		});
	});
	function de(e) {
		$(e), y(!1), p(e.entry), S(null), G("{}");
	}
	function $(e) {
		X.current++, l(e), y(!0), W(null), ie(null), O(""), Z(), M("");
	}
	function fe(e) {
		V || i === e || (x === null ? (a(e), M(""), O("")) : M("Apply or discard the pending edits first."));
	}
	t(() => {
		let e = (e) => {
			(g || x !== null) && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [g, x]), B([i, o], M, (e, t) => {
		if (i !== "Topology" || !o) return;
		let n = setTimeout(() => {
			t(u("/api/v1/workflow-validations", { workflow: o }, e), ie);
		}, 240);
		return () => clearTimeout(n);
	});
	async function pe() {
		if (!o || x !== null || k || F.current) return;
		let e = new AbortController();
		F.current = e, R(!0), O(""), M("");
		try {
			let t = await f("/api/v1/draft-input-preflights", {
				workflow: o,
				...se === "0.1.0" ? {} : { report_version: se }
			}, ae, e.signal);
			e.signal.aborted || q({ report: t });
		} catch (t) {
			e.signal.aborted || q({ error: _(t) });
		} finally {
			e.signal.aborted || (F.current = null, R(!1));
		}
	}
	function me(e) {
		if (!o || x !== null) return;
		let t = X.current;
		return N(async () => {
			if (M(""), O(""), e === "review") {
				if (!(await u("/api/v1/workflow-release-preflights", { workflow: o })).document_valid) throw Error("Release preflight rejected this draft.");
				let e = await u("/api/v1/workflow-release-target-reviews", { workflow: o });
				if (t === X.current) {
					if (e.workflow?.id !== o.workflow.id || e.workflow.version !== o.workflow.version || !e.publication_ready || !/^[a-f0-9]{64}$/.test(e.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
					W(e);
				}
			} else if (U && t === X.current) {
				W(null);
				let e = await u("/api/v1/workflow-releases", {
					workflow: o,
					expected_candidate_checksum: U.candidate_checksum
				});
				if (e.status !== "published" || e.checksum !== U.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
				O("Published " + o.workflow.id + "@" + o.workflow.version);
			}
		}, (e) => {
			t === X.current && M(_(e));
		});
	}
	function ge(e) {
		x === null ? p(e) : M("Apply or discard the pending node configuration.");
	}
	function _e(e, t, n) {
		if (o && x === null && !V) try {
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
		busy: V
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
				disabled: V,
				"aria-current": i === e ? "page" : void 0,
				onClick: () => fe(e),
				children: e
			}, e))
		}),
		A && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: A
		}),
		i === "Control plane" && /* @__PURE__ */ c(he, { role: oe }),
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
			disabled: V || x !== null,
			onLoad: de,
			onSave: () => y(!1)
		}),
		i === "Topology" && o && /* @__PURE__ */ c("main", {
			class: "studio",
			children: [/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h1", { children: o.workflow.name || o.workflow.id }),
				/* @__PURE__ */ c("span", { children: o.workflow.version }),
				/* @__PURE__ */ c("output", {
					"aria-live": "polite",
					children: H ? H.valid ? "Valid DSL" : H.errors.length + " validation issues" : "Checking…"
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
									disabled: V || x !== null,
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
									disabled: V || x !== null,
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
										disabled: V || x !== null,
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
						H && !H.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: H.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						Q && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: Q.title }), /* @__PURE__ */ c("code", { children: Q.type })] }),
							/* @__PURE__ */ c("label", { children: ["Title", /* @__PURE__ */ c("input", {
								disabled: V || x !== null,
								value: Q.title,
								onInput: (e) => $(w(o, {
									...Q,
									title: e.currentTarget.value
								}))
							})] }),
							b(Q).map(([e, t]) => /* @__PURE__ */ c("label", { children: [e, /* @__PURE__ */ c(P, {
								"aria-label": e + " target",
								value: t,
								disabled: V || x !== null,
								placeholder: "Disconnected",
								options: le,
								change: (t) => _e(Q.id, e, t)
							})] }, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(ye, {
								...be,
								value: Q,
								apply: ve
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: V || x !== null,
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
								value: se,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									ce(e), Z();
								}
							})] }),
							/* @__PURE__ */ c("label", { children: ["Test input", /* @__PURE__ */ c("textarea", {
								value: ae,
								onInput: (e) => {
									G(e.currentTarget.value), Z();
								}
							})] }),
							/* @__PURE__ */ c(L, {
								label: "Open input JSON",
								disabled: V,
								open: async (e) => {
									let t = X.current;
									try {
										let n = await ee(e, 1, "JSON input");
										t === X.current && (G(n), Z());
									} catch (e) {
										t === X.current && M(_(e));
									}
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: V || !H?.valid || x !== null,
								onClick: pe,
								children: "Check input"
							}),
							K && ("error" in K ? /* @__PURE__ */ c("p", {
								class: "studio-alert",
								role: "alert",
								children: K.error
							}) : /* @__PURE__ */ c("pre", { children: JSON.stringify(K.report, null, 2) }))
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							U ? /* @__PURE__ */ c(r, { children: [
								/* @__PURE__ */ c("p", { children: [
									U.workflow.id,
									"@",
									U.workflow.version,
									" ·",
									" ",
									U.target.state
								] }),
								/* @__PURE__ */ c("code", { children: U.candidate_checksum }),
								oe === "admin" && /* @__PURE__ */ c("button", {
									disabled: V,
									onClick: () => me("publish"),
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: V || x !== null || !H?.valid,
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
