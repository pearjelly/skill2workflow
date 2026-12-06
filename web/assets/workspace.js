import { a as e, c as t, i as n, l as r, n as i, o as a, r as o, s, t as c } from "./vendor.js";
// src/topology.ts
var l = {
	next: "on_success",
	failure: "on_failure",
	fallback: "on_fallback"
};
function u(e) {
	if (e.type === "end" || e.type === "failure") return [];
	let t = (e.branches || []).map((t, n) => [`${e.type === "parallel" ? "parallel" : "branch"}_${n}`, typeof t == "string" ? t : t.to]);
	if (e.type === "decision") return [...t, ["default", e.default || ""]];
	let n = [["next", e.on_success || ""]];
	return e.type !== "start" && n.push(["failure", e.on_failure || ""]), (e.type === "tool_call" || e.on_fallback) && n.push(["fallback", e.on_fallback || ""]), e.type === "parallel" && n.push(...t), e.type === "for_each" && n.push(["body", e.body || ""]), n;
}
function d(e, t, n) {
	let r = e.label?.toLowerCase(), i = r === "success" ? "next" : r === "next" && n !== "0.3.0" ? void 0 : r;
	for (let [e] of t) if (e === i) return e;
	for (let n = t.length - 1; n >= 0; n--) if (t[n][1] === e.to) return t[n][0];
	return t[0]?.[0] || "next";
}
function f(e, t) {
	let n = t;
	for (let r = 2; e.has(n); r++) n = `${t}_${r}`;
	return n;
}
function p(e, t) {
	let n = f(new Set(e.nodes.map((e) => e.id)), t), r = {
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
function m(e, t) {
	let n = e.nodes.find((e) => e.id === t.id);
	if (!n) throw Error("Choose a node in this workflow.");
	let r = e.nodes.map((e) => e === n ? t : e), i = u(n), a = u(t);
	if (i.length === a.length && i.every(([e, t], n) => a[n][0] === e && a[n][1] === t)) return {
		...e,
		nodes: r
	};
	let o = i.filter(([, e]) => e), s = new Map(a), c = [], l = /* @__PURE__ */ new Set(), p = new Set(e.edges.map((e) => e.id));
	for (let t of e.edges) {
		if (t.from !== n.id) {
			c.push(t);
			continue;
		}
		let r = d(t, o, e.schema_version), i = s.get(r);
		i && (l.add(r), c.push({
			...t,
			to: i
		}));
	}
	for (let [e, n] of s) if (n && !l.has(e)) {
		let r = f(p, `edge_${t.id}_${e}`);
		p.add(r), c.push({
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
function h(e, t, n) {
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
	let r = t === "body" ? "body" : t === "default" ? "default" : l[t];
	if (!r) throw Error("Choose a valid output port.");
	let i = { ...e };
	return n ? i[r] = n : delete i[r], i;
}
function g(e, t, n, r) {
	let i = e.nodes.find((e) => e.id === t);
	if (!i || !u(i).some((e) => e[0] === n) || r && !e.nodes.some((e) => e.id === r)) throw Error("The selected connection no longer exists.");
	return m(e, h(i, n, r));
}
function _(e, t) {
	return {
		...e,
		entry: e.entry === t ? "" : e.entry,
		nodes: e.nodes.filter((e) => e.id !== t).map((e) => {
			let n = e;
			for (let [r, i] of u(e)) i === t && (n = h(n, r, ""));
			return n;
		}),
		edges: e.edges.filter((e) => e.from !== t && e.to !== t)
	};
}
// src/graph.tsx
var v = 196, y = 68, b = /* @__PURE__ */ new WeakMap();
function x({ workflow: r, selected: s, onSelect: l, onWire: d, active: f }) {
	let p = n(() => {
		let e = b.get(r.edges);
		if (e && e.ids.length === r.nodes.length && e.ids.every((e, t) => r.nodes[t].id === e)) return e.diagram;
		let t = new o({ multigraph: !0 });
		t.setGraph({
			rankdir: "LR",
			ranksep: 64,
			nodesep: 32,
			marginx: 32,
			marginy: 32
		});
		let n = r.nodes.map((e) => e.id);
		for (let e of n) t.setNode("n:" + e, {
			width: v,
			height: y
		});
		return r.edges.forEach((e, n) => {
			t.hasNode("n:" + e.from) && t.hasNode("n:" + e.to) && t.setEdge("n:" + e.from, "n:" + e.to, {}, String(n));
		}), i(t), b.set(r.edges, {
			ids: n,
			diagram: t
		}), t;
	}, [r.nodes, r.edges]), m = n(() => p.edges().map((e) => /* @__PURE__ */ c("polyline", {
		"marker-end": "url(#flow-arrow)",
		points: p.edge(e).points.map((e) => e.x + "," + e.y).join(" ")
	}, e.name)), [p]), h = e(null), g = p.graph(), [_, x] = a(1), S = e(null), C = g.width || 160, w = g.height || 120;
	function T() {
		let e = S.current;
		e && x(Math.min(1, e.clientWidth / C, Math.max(220, e.clientHeight) / w));
	}
	return /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c("div", {
		class: "studio-zoom",
		role: "group",
		"aria-label": "Canvas zoom",
		children: [
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom out",
				onClick: () => x((e) => Math.max(.1, e / 1.25)),
				children: "−"
			}),
			/* @__PURE__ */ c("output", { children: [Math.round(_ * 100), "%"] }),
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom in",
				onClick: () => x((e) => Math.min(3, e * 1.25)),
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
				r.nodes.map((e) => {
					let t = p.node("n:" + e.id), n = d ? u(e) : [];
					return /* @__PURE__ */ c("g", {
						transform: `translate(${t.x - v / 2} ${t.y - y / 2})`,
						role: "button",
						tabIndex: 0,
						"aria-label": e.title + " (" + e.type + ")",
						"aria-pressed": s === e.id,
						class: "studio-node" + (s === e.id ? " selected" : "") + (f === e.id ? " running" : ""),
						onClick: () => l(e.id),
						onKeyDown: (t) => {
							(t.key === "Enter" || t.key === " ") && (t.preventDefault(), l(e.id));
						},
						onPointerUp: () => {
							h.current && d?.(h.current.id, h.current.port, e.id), h.current = null;
						},
						children: [
							/* @__PURE__ */ c("title", { children: [
								e.title,
								" · ",
								e.id
							] }),
							/* @__PURE__ */ c("rect", {
								width: v,
								height: y,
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
							d && n.map(([t], r) => /* @__PURE__ */ c("circle", {
								cx: v,
								cy: (r + 1) * y / (n.length + 1),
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
async function S(e, t, n) {
	return D(e, t === void 0 ? void 0 : JSON.stringify(t), n);
}
function C(e, t = "Trigger input") {
	let n = window.skill2workflowEditorJson.parseUniqueJson(e, (e) => {
		if (!Number.isFinite(Number(e))) throw Error("Input numbers must be finite.");
	}, !0);
	if (!n || typeof n != "object" || Array.isArray(n)) throw Error(t + " must be a JSON object.");
	return e;
}
function w(e, t, n, r) {
	return T(e, t, "input", n, r);
}
function T(e, t, n, r, i) {
	let a = JSON.stringify(t).slice(0, -1);
	return D(e, a + (a === "{" ? "" : ",") + JSON.stringify(n) + ":" + C(r, n === "form" ? "Approval form" : "Trigger input") + "}", i);
}
var E = class extends Error {
	status;
	constructor(e) {
		super(`Request failed (HTTP ${e}).`), this.status = e;
	}
};
async function D(e, t, n) {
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
		throw new E(r.status);
	}
	return r.json();
}
function O(e, t) {
	let n = URL.createObjectURL(new Blob([JSON.stringify(t, null, 2) + "\n"], { type: "application/json" })), r = document.createElement("a");
	r.href = n, r.download = e, r.click(), setTimeout(() => URL.revokeObjectURL(n), 1e3);
}
function k(e) {
	return e instanceof Error ? e.message : "Request failed.";
}
// src/events.ts
function A(e, t, n) {
	let r = "", i = "", a = [];
	for (let t of e.split("\n")) t.startsWith("event:") ? r = t.slice(6).trim() : t.startsWith("id:") ? i = t.slice(3).trim() : t.startsWith("data:") && a.push(t.slice(5).trimStart());
	if (r !== "run_event") return null;
	let o = JSON.parse(a.join("\n"));
	if (o.run_id !== t || !Number.isSafeInteger(o.sequence) || String(o.sequence) !== i || !o.event || typeof o.event.type != "string") throw Error("Invalid run event.");
	if (o.sequence <= n) return null;
	if (o.sequence !== n + 1) throw Error("Run event sequence skipped. Refresh the run.");
	return o;
}
async function j(e, t, n, r) {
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
						let i = A(o.slice(0, n), e, t);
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
function M({ options: e, placeholder: t, change: n, ...r }) {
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
var { examples: N, nodeTypes: P } = {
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
function F({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
async function I(e, t, n) {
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
async function ee(e, t) {
	if (!N.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return z(L(await n.text()));
}
function te({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: o }) {
	let [l, u] = a(N[0]), [d, f] = a(!1), [p, m] = a(""), [h, g] = a(null), _ = e({
		workflow: t,
		dirty: n
	});
	_.current = {
		workflow: t,
		dirty: n
	};
	let v = e(!0);
	s(() => (v.current = !0, () => {
		v.current = !1;
	}), []);
	async function y(e) {
		let n = t;
		f(!0), m(""), g(null);
		try {
			let t, r = "", a = !1;
			if (!e) t = await ee(l);
			else {
				let n = await I(e, 8, "document");
				if (/\.md$/i.test(e.name)) {
					let e = await S("/api/v1/skill-compiles", {
						skill_markdown: n,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					t = z(e.workflow), e.review.ordered_step_count || (r = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = L(n);
					if (R(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						t = z((await S("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (n) {
						if (!(n instanceof E) || n.status !== 400 || !R(e.extra)) throw n;
						t = z(e.extra.source_workflow), r = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", a = !0;
					}
					else t = z(e);
				}
			}
			if (!v.current) return;
			_.current.dirty || _.current.workflow !== n || r ? g({
				draft: t,
				recover: a,
				reason: r || "The current draft has unsaved edits."
			}) : i(t);
		} catch (e) {
			m(k(e));
		} finally {
			f(!1);
		}
	}
	async function b(e = !1) {
		if (!t) return;
		let n = t;
		if (e) {
			f(!0);
			try {
				n = (await S("/api/v1/graph-exports", { workflow: t })).graph;
			} catch (e) {
				m(k(e));
				return;
			} finally {
				f(!1);
			}
		}
		O(t.workflow.id + (e ? ".litegraph.json" : ".workflow.json"), n), e || o();
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-docs",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(M, {
						"aria-label": "Workflow example",
						value: l,
						disabled: d || r,
						options: N,
						change: u
					}),
					/* @__PURE__ */ c("button", {
						disabled: d || r,
						onClick: () => y(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(F, {
						label: "Open DSL or SKILL.md",
						accept: ".json,.md",
						disabled: d || r,
						open: y
					}),
					/* @__PURE__ */ c("button", {
						disabled: !t || r || d,
						onClick: () => b(),
						children: "Save DSL"
					}),
					/* @__PURE__ */ c("button", {
						disabled: !t || r || d,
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
							i(h.draft), g(null);
						},
						disabled: r,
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
function B(e, t, n) {
	s(() => {
		let e = new AbortController(), { signal: r } = e, i = n(r, (e, n) => {
			e.then((e) => {
				if (!r.aborted) return n(e);
			}).catch((e) => {
				r.aborted || t(k(e));
			});
		});
		return () => {
			e.abort(), i?.();
		};
	}, e);
}
// src/approval.tsx
function V({ runId: e, sequence: t, votesRecorded: n, node: r, onDecided: i }) {
	let o = r.form_schema, [s, l] = a(Object.create(null)), [u, d] = a(!1), [f, p] = a(""), [m, h] = a(null), [g, _] = a(!1), [v, y] = a(null), [b, x] = a(null), C = r.quorum;
	B([
		e,
		t,
		n,
		!!C
	], p, (n, r) => {
		C && r(S(`/api/v1/runs/${encodeURIComponent(e)}/approval-votes/${t}`, void 0, n), (n) => {
			if (n.run_id !== e || n.waiting_event_sequence !== t) throw Error("Unexpected vote receipt.");
			x(n);
		});
	});
	function w(e) {
		let t = [];
		for (let [n, r] of Object.entries(o?.properties || {})) if (!Object.hasOwn(s, n) || s[n] === "" && r.type !== "string") {
			if (e && o?.required?.includes(n)) throw Error("Complete the required field " + n + ".");
		} else {
			let e = r.type === "string" ? JSON.stringify(s[n]) : s[n];
			t.push(JSON.stringify(n) + ":" + e);
		}
		return "{" + t.join(",") + "}";
	}
	async function D(n) {
		if (!(u || m || g)) {
			p(""), d(!0);
			try {
				let r = "/api/v1/runs/" + encodeURIComponent(e) + "/resume?wait_ms=3000", a = {
					approved: n,
					expected_waiting_sequence: t
				}, s = o ? T(r, a, "form", v ?? w(!0)) : S(r, a);
				_(!0);
				let c = await s;
				if (c.run_id !== e) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
				if ("job_id" in c) h(c);
				else if (c.approved === n) i();
				else throw Error("Decision unconfirmed. Refresh the run before retrying.");
			} catch (e) {
				e instanceof E && [400, 422].includes(e.status) && _(!1), p(k(e));
			} finally {
				d(!1);
			}
		}
	}
	async function O() {
		if (m && !u) {
			d(!0);
			try {
				let t = await S("/api/v1/jobs/" + encodeURIComponent(m.job_id));
				if (t.job_id !== m.job_id || t.run_id !== e) throw Error("Unexpected job receipt.");
				t.status === "succeeded" ? i() : (h(t), t.error && p(t.error.message));
			} catch (e) {
				p(k(e));
			} finally {
				d(!1);
			}
		}
	}
	let A = C && /* @__PURE__ */ c("p", { children: [
		n,
		" of ",
		C.required,
		" approvals recorded."
	] });
	if (C && (!b || b.recorded_approved !== null || !C.approvers.includes(b.actor_id))) {
		let e = b ? b.recorded_approved === null ? "This gate is assigned to other approvers." : b.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded." : "Checking your vote…";
		return /* @__PURE__ */ c("section", {
			class: "studio-approval",
			children: [
				/* @__PURE__ */ c("h3", { children: r.title }),
				A,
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
			e.preventDefault(), D(e.submitter?.value !== "reject");
		},
		children: [
			/* @__PURE__ */ c("h3", { children: r.title }),
			A,
			o && v === null && /* @__PURE__ */ c("button", {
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
			v === null && Object.entries(o?.properties || {}).map(([e, t]) => {
				let n = t.type === "boolean" ? ["true", "false"] : t.enum?.map((e) => typeof e == "string" ? e : JSON.stringify(e)), r = {
					"aria-label": t.title || e,
					value: Object.hasOwn(s, e) ? s[e] : "",
					required: t.type !== "string" && o?.required?.includes(e),
					disabled: u || g || !!m
				}, i = (t) => l({
					...s,
					[e]: t
				});
				return /* @__PURE__ */ c("label", { children: [t.title || e, n ? /* @__PURE__ */ c(M, {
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
function ne(e, t) {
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
function K({ views: e, value: n, change: r }) {
	return /* @__PURE__ */ c(t, { children: Object.keys(e).map((t) => /* @__PURE__ */ c("button", {
		"aria-pressed": t === n,
		onClick: () => r(t),
		children: e[t].title ?? t
	}, t)) });
}
function q({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function J({ label: e, change: t }) {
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
function Y(t, r) {
	let i = n(() => ne(t, r), [t, r]), o = e(""), [, s] = a(0), c = i(o.current);
	function l(e) {
		let t = i(o.current);
		o.current = e, i(e) !== t && s((e) => e + 1);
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
}, Q = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function re({ path: e, title: t }) {
	let [n, r] = a("Checking…");
	return B([e], r, (t, n) => {
		n(S(e, void 0, t), (e) => r(e.status));
	}), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var ie = [];
function ae(t, n) {
	let [r, i] = a(null), o = r?.path === t ? r : null, [c, l] = a(!1), [u, d] = a(""), f = e(null);
	s(() => () => f.current?.abort(), []);
	async function p(e, t) {
		f.current?.abort();
		let n = new AbortController();
		f.current = n, l(!0), d("");
		try {
			let r = await e(n.signal);
			n.signal.aborted || t(r);
		} catch (e) {
			n.signal.aborted || d(k(e));
		} finally {
			n.signal.aborted || l(!1);
		}
	}
	function m(e = "") {
		let r = e ? (t.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(e) : "";
		return p((e) => S(t + r, void 0, e), (r) => {
			let a = n ? r[n] : [];
			if (!Array.isArray(a)) throw Error("Unexpected service projection.");
			i((n) => ({
				path: t,
				page: r,
				rows: e && n?.path === t ? [...n.rows, ...a] : a
			}));
		});
	}
	function h() {
		i(null), m();
	}
	return {
		page: o?.page,
		rows: o?.rows ?? ie,
		busy: c,
		error: u,
		setError: d,
		run: p,
		load: m,
		reset: h
	};
}
function $({ openRun: e, role: t }) {
	let [n, r] = a("versions"), [i, o] = a(null), [l, u] = a(0), d = Z[n], { page: f, rows: p, busy: m, error: h, setError: g, load: _, reset: v } = ae(d.path, d.field), { entries: y, change: b } = Y(p, d.columns);
	s(() => {
		o(null), v();
	}, [n, l]);
	function x(t) {
		n === "runs" ? e(H(t, "run_id")) : o(t);
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					/* @__PURE__ */ c(K, {
						views: Z,
						value: n,
						change: r
					}),
					/* @__PURE__ */ c("button", {
						disabled: m,
						onClick: () => u((e) => e + 1),
						children: "Reload"
					}),
					/* @__PURE__ */ c("button", {
						onClick: async () => {
							try {
								O("skill2workflow-support-bundle.json", await S("/api/v1/support-bundle"));
							} catch (e) {
								g(k(e));
							}
						},
						children: "Download support bundle"
					})
				]
			}),
			/* @__PURE__ */ c(J, {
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
			n === "readiness" ? /* @__PURE__ */ c("div", { children: [
				/* @__PURE__ */ c(re, {
					path: "/healthz",
					title: "Service health"
				}),
				/* @__PURE__ */ c(re, {
					path: "/readyz",
					title: "Service readiness"
				}),
				f && /* @__PURE__ */ c(q, { data: f })
			] }, l) : /* @__PURE__ */ c(X, {
				entries: y,
				columns: Z[n].columns,
				choose: x
			}),
			f?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => _(f.window.next_cursor),
				children: "Load older records"
			}),
			f && i && n === "versions" && /* @__PURE__ */ c(oe, {
				role: t,
				row: i,
				complete: !f?.window?.truncated && !f?.window?.has_more,
				versions: p,
				openRun: e,
				refresh: () => u((e) => e + 1)
			}, H(i, "workflow_id") + ":" + H(i, "version")),
			f && i && n === "schedules" && /* @__PURE__ */ c(se, {
				mayReview: t === "admin",
				schedule: H(i, "schedule_id")
			}, H(i, "schedule_id")),
			f && i && n === "audit" && /* @__PURE__ */ c(q, { data: i })
		]
	});
}
function oe({ role: n, row: r, versions: i, complete: o, openRun: l, refresh: u }) {
	let d = H(r, "workflow_id"), f = H(r, "version"), p = encodeURIComponent(d) + "/" + encodeURIComponent(f), [m, h] = a("{}"), [g, _] = a(""), [v, y] = a(""), [b, x] = a(null), [C, T] = a(!1), [E, D] = a(""), [O, A] = a(!1), j = e(new AbortController()), [N, P] = a(""), F = e(crypto.randomUUID()), [I, L] = a("");
	s(() => () => j.current.abort(), []);
	async function R(e) {
		if (!O) {
			A(!0), y(""), D("");
			try {
				let t, n = (e, t) => S(e, t, j.current.signal);
				if (e === "explain" && (t = await n("/api/v1/workflow-explanations/" + p)), e === "compare" && (t = await n("/api/v1/workflow-diffs/" + p + "/" + encodeURIComponent(g))), e === "check" && (t = await w("/api/v1/workflow-preflights/" + p, {}, m, j.current.signal), j.current.signal.aborted || T(t.ready === !0)), e === "trigger" && (t = await w("/api/v1/triggers/" + p + "?wait_ms=3000", {
					source: "live-ui",
					idempotency_key: F.current
				}, m, j.current.signal), j.current.signal.aborted || (typeof t.job_id == "string" ? L(t.job_id) : typeof t.run_id == "string" && P(t.run_id), T(!1))), e === "job") {
					if (t = await n("/api/v1/jobs/" + encodeURIComponent(I)), t.job_id !== I || t.operation !== "trigger") throw Error("Unexpected trigger job.");
					!j.current.signal.aborted && t.status === "succeeded" && (P(String(t.run_id)), L(""));
				}
				if (e === "promote" || e === "deprecate") {
					let t = i.find((e) => e.workflow_id === d && Array.isArray(e.aliases) && e.aliases.includes("production"));
					if (e === "promote" && !t && !o) throw Error("Refresh a complete registry before changing the production alias.");
					await n("/api/v1/workflow-" + (e === "promote" ? "promotions" : "deprecations"), {
						workflow_id: d,
						version: f,
						...e === "promote" ? {
							alias: "production",
							expected_current_version: t?.version || ""
						} : {
							expected_checksum: r.checksum,
							expected_aliases: r.aliases
						}
					}), j.current.signal.aborted || u();
				}
				j.current.signal.aborted || x(t);
			} catch (e) {
				j.current.signal.aborted || y(k(e));
			} finally {
				j.current.signal.aborted || A(!1);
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
					/* @__PURE__ */ c("label", { children: ["Compare to", /* @__PURE__ */ c(M, {
						value: g,
						change: _,
						placeholder: "Select version",
						options: i.filter((e) => e.workflow_id === d && e.version !== f).map((e) => H(e, "version"))
					})] }),
					/* @__PURE__ */ c("button", {
						disabled: !g,
						onClick: () => R("compare"),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c("label", { children: ["Trigger input JSON", /* @__PURE__ */ c("textarea", {
						value: m,
						onInput: (e) => {
							h(e.currentTarget.value), T(!1), D(""), P(""), L(""), x(null), F.current = crypto.randomUUID();
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => R("check"),
						children: "Check trigger input"
					}),
					(n === "admin" || n === "operator") && /* @__PURE__ */ c("button", {
						disabled: !C,
						onClick: () => D("trigger"),
						children: "Start run"
					}),
					I && /* @__PURE__ */ c("button", {
						onClick: () => R("job"),
						children: "Check trigger job"
					}),
					N && /* @__PURE__ */ c("button", {
						onClick: () => l(N),
						children: "Review started run"
					}),
					n === "admin" && r.status === "published" && /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c("button", {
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
			b != null && /* @__PURE__ */ c(q, { data: b })
		]
	});
}
function se({ schedule: e, mayReview: r }) {
	let [i, o] = a(null), [s, l] = a("no_conclusion"), [u, d] = a(!1), { page: f, rows: p, busy: m, error: h, load: g, run: _ } = ae("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function v() {
		i && (d(!1), _((e) => S("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(H(i, "dispatch_id")) + "/review", {
			expected_completed_at: i.completed_at,
			outcome: s
		}, e), () => {
			o(null), g();
		}));
	}
	let y = n(() => ne(p, Q)(""), [p]);
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: e }),
			/* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(),
				children: "Load dispatch evidence"
			}),
			f && /* @__PURE__ */ c(X, {
				entries: y,
				columns: Q,
				choose: (e) => {
					o(e), d(!1);
				}
			}),
			f?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(f.window.next_cursor),
				children: "Load older dispatches"
			}),
			i && /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c(q, { data: i }), r && i.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: m,
				children: [
					/* @__PURE__ */ c("label", { children: ["Review outcome", /* @__PURE__ */ c(M, {
						value: s,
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
var ce = {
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
}, le = {
	workflow_count: "Workflow versions",
	run_count: "Runs",
	audit_event_count: "Audit events",
	connector_count: "Connectors"
}, ue = Object.keys(le);
function de(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !t.summary || typeof t.summary != "object" || ue.some((e) => {
		let n = t.summary[e];
		return typeof n != "number" || !Number.isSafeInteger(n) || n < 0;
	}) || !t.operator_insights || Object.keys(ce).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function fe({ snapshot: e, openRun: t }) {
	let [r, i] = a("runs"), [o, l] = a(null);
	s(() => l(null), [e, r]);
	let { columns: u } = ce[r], d = e[r], f = e.window?.[r], { entries: p, change: m } = Y(d, u), h = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: ue.map((t) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: le[t] }), /* @__PURE__ */ c("dd", { children: e.summary[t] })] }, t))
		}),
		/* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [/* @__PURE__ */ c(K, {
				views: ce,
				value: r,
				change: i
			}), /* @__PURE__ */ c(J, {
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
				choose: (e) => r === "runs" && t ? t(H(e, "run_id")) : l(e)
			})
		}),
		o && /* @__PURE__ */ c(q, { data: o })
	] });
}
// src/monitor.tsx
function pe({ role: t }) {
	let [r, i] = a(null), [o, s] = a(null), [l, u] = a(null), [d, f] = a(""), [p, m] = a(null), [h, g] = a([]), [_, v] = a(0), [y, b] = a(""), [C, w] = a("live"), [T, E] = a(!1), D = C === "live", [O, A] = a(null), N = e(0);
	B([
		_,
		C,
		O
	], b, (e, t) => {
		b(""), C === "file" ? u(O) : t(S(D ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e), (e) => u(de(e)));
	}), B([
		d,
		_,
		D
	], b, (e, t) => {
		if (m(null), i(null), s(null), g([]), !d || !D) return;
		let n = 0;
		function r() {
			let t = ++n;
			S("/api/v1/runs/" + encodeURIComponent(d) + "/approval", void 0, e).then((r) => {
				if (r.run_id !== d) throw Error("Approval belongs to another run.");
				!e.aborted && t === n && s(r.gate);
			}).catch((r) => {
				!e.aborted && t === n && b(k(r));
			});
		}
		t(S("/runs/" + encodeURIComponent(d), void 0, e), async (n) => {
			m(n), g(n.events), n.run.status === "waiting" && r();
			let { workflow_id: a, workflow_version: o } = n.run;
			t(S("/api/v1/workflow-definitions/" + encodeURIComponent(a) + "/" + encodeURIComponent(o), void 0, e), i), [
				"completed",
				"failed",
				"cancelled",
				"interrupted"
			].includes(n.run.status) || await j(d, n.events.at(-1)?.sequence || 0, e, (t) => !e.aborted && (g((e) => [...e.slice(-99), t]), t.type === "gate_vote_recorded" && r(), ![
				"run_completed",
				"run_failed",
				"run_cancelled",
				"run_interrupted",
				"human_gate_waiting",
				"human_gate_resumed"
			].includes(t.type) || (v((e) => e + 1), !1)));
		});
	});
	function P(e) {
		N.current++, w(e), u(null), f(""), E(!1), b("");
	}
	async function L(e) {
		P("file"), A(null);
		let t = N.current;
		try {
			let n = JSON.parse(await I(e, 8, "snapshot"));
			t === N.current && A(de(n));
		} catch (e) {
			t === N.current && b(k(e));
		}
	}
	let R = n(() => l && /* @__PURE__ */ c(fe, {
		snapshot: l,
		openRun: D ? f : void 0
	}), [l, D]), z = h.at(-1)?.node_id, ee = n(() => r && /* @__PURE__ */ c(x, {
		workflow: r,
		selected: "",
		onSelect: () => {},
		active: z
	}), [r, z]);
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c(M, {
					"aria-label": "Snapshot source",
					value: C,
					change: P,
					options: [
						["live", "Live service"],
						["sample", "Example snapshot"],
						["file", "Local file"]
					]
				}),
				C === "file" ? /* @__PURE__ */ c(F, {
					label: "Open snapshot",
					open: L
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
			D && T ? /* @__PURE__ */ c($, {
				role: t,
				openRun: (e) => {
					E(!1), f(e);
				}
			}) : R,
			D && p?.run.run_id === d && p && /* @__PURE__ */ c("article", { children: [
				/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: p.run.run_id }), /* @__PURE__ */ c("span", { children: p.run.status })] }),
				p.run.status === "waiting" && o && t !== "admin" && t !== "approver" && /* @__PURE__ */ c("p", { children: [o.node.title, " · Waiting for approval"] }),
				p.run.status === "waiting" && o && (t === "admin" || t === "approver") && /* @__PURE__ */ c(V, {
					runId: d,
					node: o.node,
					votesRecorded: o.votes_recorded,
					sequence: o.expected_waiting_sequence,
					onDecided: () => v((e) => e + 1)
				}, d + ":" + o.node.id + ":" + o.expected_waiting_sequence),
				(t === "admin" || t === "operator") && [
					"waiting",
					"running",
					"created"
				].includes(p.run.status) && /* @__PURE__ */ c(me, {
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
function me({ id: n, onReview: r }) {
	let [i, o] = a(!1), [l, u] = a(!1), [d, f] = a(""), p = e(new AbortController());
	s(() => () => p.current.abort(), []);
	async function m() {
		if (!l) {
			u(!0);
			try {
				let e = await S("/runs/" + encodeURIComponent(n) + "/cancel", {}, p.current.signal);
				if (e.run_id !== n || !e.status) throw Error("Cancellation unconfirmed.");
				p.current.signal.aborted || r();
			} catch (e) {
				p.current.signal.aborted || f(k(e));
			}
		}
	}
	return /* @__PURE__ */ c("section", { children: [i ? /* @__PURE__ */ c(t, { children: [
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
				onClick: r,
				children: "Refresh run"
			})
		]
	})] });
}
// src/source.tsx
function he({ value: e, draft: r, change: i, apply: a, report: o, source: s, busy: l }) {
	let u = n(() => JSON.stringify(e, null, 2), [e]), d = r === null || l;
	return /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c("textarea", {
		"aria-label": s ? "Workflow DSL source" : "Node JSON",
		spellcheck: !s && void 0,
		disabled: l,
		value: r ?? u,
		onInput: (e) => {
			i(e.currentTarget.value), o("");
		}
	}), /* @__PURE__ */ c("div", {
		class: "studio-viewbar",
		children: [/* @__PURE__ */ c("button", {
			disabled: d,
			onClick: () => {
				try {
					a(L(r)), i(null);
				} catch (e) {
					o(k(e));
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
function ge() {
	let [r, i] = a(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [o, l] = a(null), [d, f] = a(""), [h, v] = a("step"), [y, b] = a(!1), [C, T] = a(null), [E, D] = a(""), [O, A] = a(""), [j, N] = a(null), [L, R] = a(null), [V, H] = a(!1), [ne, U] = a("{}"), [W, G] = a(null), [K, q] = a(null), J = r === "Control plane" || L !== null;
	B([J], () => q(null), (e, t) => {
		J && t(S("/api/v1/workspace-access", void 0, e), (e) => q(e.role));
	});
	let Y = e(0), [X, Z] = a("0.1.0"), Q = o?.nodes.find((e) => e.id === d), re = n(() => o?.nodes.map((e) => [e.id, e.title + " · " + e.id]) ?? [], [o?.nodes]), ie = r !== "Control plane";
	B([ie, o], A, (e, t) => {
		if (!ie || o) return;
		let n = Y.current;
		t(ee("approval-flow", e), (e) => {
			Y.current === n && (l(e), f(e.entry));
		});
	});
	function ae(e) {
		$(e), b(!1), f(e.entry), T(null), U("{}");
	}
	function $(e) {
		Y.current++, l(e), b(!0), R(null), N(null), D(""), G(null), A("");
	}
	function oe(e) {
		V || r === e || (C === null ? (i(e), A(""), D("")) : A("Apply or discard the pending edits first."));
	}
	s(() => {
		let e = (e) => {
			(y || C !== null) && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [y, C]), B([r, o], A, (e, t) => {
		if (r !== "Topology" || !o) return;
		let n = setTimeout(() => {
			t(S("/api/v1/workflow-validations", { workflow: o }, e), N);
		}, 240);
		return () => clearTimeout(n);
	});
	async function se(e) {
		if (!o || V || C !== null) return;
		let t = Y.current;
		H(!0), A(""), D("");
		try {
			if (e === "preview") {
				let e = await w("/api/v1/draft-input-preflights", {
					workflow: o,
					...X === "0.1.0" ? {} : { report_version: X }
				}, ne);
				t === Y.current && G(e);
			} else if (e === "review") {
				if (!(await S("/api/v1/workflow-release-preflights", { workflow: o })).document_valid) throw Error("Release preflight rejected this draft.");
				let e = await S("/api/v1/workflow-release-target-reviews", { workflow: o });
				if (t === Y.current) {
					if (e.workflow?.id !== o.workflow.id || e.workflow.version !== o.workflow.version || !e.publication_ready || !/^[a-f0-9]{64}$/.test(e.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
					R(e);
				}
			} else if (L && t === Y.current) {
				R(null);
				let e = await S("/api/v1/workflow-releases", {
					workflow: o,
					expected_candidate_checksum: L.candidate_checksum
				});
				if (e.status !== "published" || e.checksum !== L.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
				D("Published " + o.workflow.id + "@" + o.workflow.version);
			}
		} catch (e) {
			t === Y.current && A(k(e));
		} finally {
			H(!1);
		}
	}
	function ce(e) {
		C === null ? f(e) : A("Apply or discard the pending node configuration.");
	}
	function le(e, t, n) {
		if (o && C === null && !V) try {
			$(g(o, e, t, n));
		} catch (e) {
			A(k(e));
		}
	}
	function ue(e) {
		let t = e;
		if (!t || t.id !== Q?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		$(m(o, t));
	}
	let de = {
		draft: C,
		change: T,
		report: A,
		busy: V
	};
	return /* @__PURE__ */ c(t, { children: [
		/* @__PURE__ */ c("nav", {
			class: "studio-nav",
			"aria-label": "Workflow workspace",
			children: [
				"Topology",
				"Source",
				"Control plane"
			].map((e) => /* @__PURE__ */ c("button", {
				disabled: V,
				"aria-current": r === e ? "page" : void 0,
				onClick: () => oe(e),
				children: e
			}, e))
		}),
		O && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: O
		}),
		r === "Control plane" && /* @__PURE__ */ c(pe, { role: K }),
		r === "Source" && o && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(he, {
				...de,
				source: !0,
				value: o,
				apply: (e) => $(z(e))
			})]
		}),
		r === "Topology" && /* @__PURE__ */ c(te, {
			workflow: o,
			dirty: y,
			disabled: V || C !== null,
			onLoad: ae,
			onSave: () => b(!1)
		}),
		r === "Topology" && o && /* @__PURE__ */ c("main", {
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
								/* @__PURE__ */ c("label", { children: ["DSL version", /* @__PURE__ */ c(M, {
									value: o.schema_version,
									disabled: V || C !== null,
									options: Object.keys(P),
									change: (e) => {
										$({
											...o,
											schema_version: e
										}), v("step");
									}
								})] }),
								/* @__PURE__ */ c(M, {
									"aria-label": "New node type",
									value: h,
									change: v,
									options: P[o.schema_version] ?? []
								}),
								/* @__PURE__ */ c("button", {
									disabled: V || C !== null,
									onClick: () => {
										if (o.nodes.length >= 1e3) {
											A("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = p(o, h);
										$(e), f(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c("label", { children: [
									"Entry",
									" ",
									/* @__PURE__ */ c(M, {
										value: o.entry,
										disabled: V || C !== null,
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
						/* @__PURE__ */ c(x, {
							workflow: o,
							selected: d,
							onSelect: ce,
							onWire: le
						}),
						j && !j.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: j.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						Q && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: Q.title }), /* @__PURE__ */ c("code", { children: Q.type })] }),
							/* @__PURE__ */ c("label", { children: ["Title", /* @__PURE__ */ c("input", {
								disabled: V || C !== null,
								value: Q.title,
								onInput: (e) => $(m(o, {
									...Q,
									title: e.currentTarget.value
								}))
							})] }),
							u(Q).map(([e, t]) => /* @__PURE__ */ c("label", { children: [e, /* @__PURE__ */ c(M, {
								"aria-label": e + " target",
								value: t,
								disabled: V || C !== null,
								placeholder: "Disconnected",
								options: re,
								change: (t) => le(Q.id, e, t)
							})] }, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(he, {
								...de,
								value: Q,
								apply: ue
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: V || C !== null,
								onClick: () => {
									$(_(o, Q.id)), f("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(o.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c("label", { children: ["Check scope", /* @__PURE__ */ c(M, {
								value: X,
								options: [
									["0.1.0", "Input contract"],
									["0.2.0", "HTTP mappings"],
									["0.3.0", "HTTP requests"]
								],
								change: (e) => {
									Z(e), G(null);
								}
							})] }),
							/* @__PURE__ */ c("label", { children: ["Test input", /* @__PURE__ */ c("textarea", {
								value: ne,
								onInput: (e) => {
									U(e.currentTarget.value), G(null);
								}
							})] }),
							/* @__PURE__ */ c(F, {
								label: "Open input JSON",
								disabled: V,
								open: async (e) => {
									let t = Y.current;
									try {
										let n = await I(e, 1, "JSON input");
										t === Y.current && (U(n), G(null));
									} catch (e) {
										t === Y.current && A(k(e));
									}
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: V || !j?.valid || C !== null,
								onClick: () => se("preview"),
								children: "Check input"
							}),
							W != null && /* @__PURE__ */ c("pre", { children: JSON.stringify(W, null, 2) })
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							L ? /* @__PURE__ */ c(t, { children: [
								/* @__PURE__ */ c("p", { children: [
									L.workflow.id,
									"@",
									L.workflow.version,
									" ·",
									" ",
									L.target.state
								] }),
								/* @__PURE__ */ c("code", { children: L.candidate_checksum }),
								K === "admin" && /* @__PURE__ */ c("button", {
									disabled: V,
									onClick: () => se("publish"),
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: V || C !== null || !j?.valid,
								onClick: () => se("review"),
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
var _e = document.getElementById("workflow-workspace");
_e && r(/* @__PURE__ */ c(ge, {}), _e);
