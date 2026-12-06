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
// src/documents.tsx
var { examples: M, nodeTypes: N } = {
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
function P({ label: e, accept: t = ".json", disabled: n, open: r }) {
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
async function F(e, t, n) {
	if (e.size > t * 1024 * 1024) throw Error(`Choose a ${n} of at most ${t} MiB.`);
	return new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
}
function I(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function L(e) {
	return typeof e == "object" && !!e && !Array.isArray(e);
}
function R(e) {
	if (!L(e) || !L(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !Array.isArray(e.nodes) || !Array.isArray(e.edges) || e.nodes.some((e) => !L(e) || typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" || e.branches != null && (!Array.isArray(e.branches) || e.branches.some((t) => e.type === "parallel" ? typeof t != "string" : !L(t) || typeof t.to != "string"))) || e.edges.some((e) => !L(e) || typeof e.from != "string" || typeof e.to != "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function z(e, t) {
	if (!M.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return R(I(await n.text()));
}
function ee({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: o }) {
	let [l, u] = a(M[0]), [d, f] = a(!1), [p, m] = a(""), [h, g] = a(null), _ = e({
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
			if (!e) t = await z(l);
			else {
				let n = await F(e, 8, "document");
				if (/\.md$/i.test(e.name)) {
					let e = await S("/api/v1/skill-compiles", {
						skill_markdown: n,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					t = R(e.workflow), e.review.ordered_step_count || (r = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = I(n);
					if (L(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						t = R((await S("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (n) {
						if (!(n instanceof E) || n.status !== 400 || !L(e.extra)) throw n;
						t = R(e.extra.source_workflow), r = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", a = !0;
					}
					else t = R(e);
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
					/* @__PURE__ */ c("select", {
						"aria-label": "Workflow example",
						value: l,
						disabled: d || r,
						onChange: (e) => u(e.currentTarget.value),
						children: M.map((e) => /* @__PURE__ */ c("option", { children: e }, e))
					}),
					/* @__PURE__ */ c("button", {
						disabled: d || r,
						onClick: () => y(),
						children: "Load example"
					}),
					/* @__PURE__ */ c(P, {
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
// src/approval.tsx
function B({ runId: e, sequence: t, votesRecorded: n, node: r, onDecided: i }) {
	let o = r.form_schema, [l, u] = a(Object.create(null)), [d, f] = a(!1), [p, m] = a(""), [h, g] = a(null), [_, v] = a(!1), [y, b] = a(null), [x, C] = a(null), w = r.quorum;
	s(() => {
		if (!w) return;
		let n = new AbortController();
		return S(`/api/v1/runs/${encodeURIComponent(e)}/approval-votes/${t}`, void 0, n.signal).then((r) => {
			if (r.run_id !== e || r.waiting_event_sequence !== t) throw Error("Unexpected vote receipt.");
			n.signal.aborted || C(r);
		}).catch((e) => {
			n.signal.aborted || m(k(e));
		}), () => n.abort();
	}, [
		e,
		t,
		n,
		!!w
	]);
	function D(e) {
		let t = [];
		for (let [n, r] of Object.entries(o?.properties || {})) if (!Object.hasOwn(l, n) || l[n] === "" && r.type !== "string") {
			if (e && o?.required?.includes(n)) throw Error("Complete the required field " + n + ".");
		} else {
			let e = r.type === "string" ? JSON.stringify(l[n]) : l[n];
			t.push(JSON.stringify(n) + ":" + e);
		}
		return "{" + t.join(",") + "}";
	}
	async function O(n) {
		if (!(d || h || _)) {
			m(""), f(!0);
			try {
				let r = "/api/v1/runs/" + encodeURIComponent(e) + "/resume?wait_ms=3000", a = {
					approved: n,
					expected_waiting_sequence: t
				}, s = o ? T(r, a, "form", y ?? D(!0)) : S(r, a);
				v(!0);
				let c = await s;
				if (c.run_id !== e) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
				if ("job_id" in c) g(c);
				else if (c.approved === n) i();
				else throw Error("Decision unconfirmed. Refresh the run before retrying.");
			} catch (e) {
				e instanceof E && [400, 422].includes(e.status) && v(!1), m(k(e));
			} finally {
				f(!1);
			}
		}
	}
	async function A() {
		if (h && !d) {
			f(!0);
			try {
				let t = await S("/api/v1/jobs/" + encodeURIComponent(h.job_id));
				if (t.job_id !== h.job_id || t.run_id !== e) throw Error("Unexpected job receipt.");
				t.status === "succeeded" ? i() : (g(t), t.error && m(t.error.message));
			} catch (e) {
				m(k(e));
			} finally {
				f(!1);
			}
		}
	}
	let j = w && /* @__PURE__ */ c("p", { children: [
		n,
		" of ",
		w.required,
		" approvals recorded."
	] });
	if (w && (!x || x.recorded_approved !== null || !w.approvers.includes(x.actor_id))) {
		let e = x ? x.recorded_approved === null ? "This gate is assigned to other approvers." : x.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded." : "Checking your vote…";
		return /* @__PURE__ */ c("section", {
			class: "studio-approval",
			children: [
				/* @__PURE__ */ c("h3", { children: r.title }),
				j,
				p ? /* @__PURE__ */ c("p", {
					role: "alert",
					children: [
						p,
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
			e.preventDefault(), O(e.submitter?.value !== "reject");
		},
		children: [
			/* @__PURE__ */ c("h3", { children: r.title }),
			j,
			o && y === null && /* @__PURE__ */ c("button", {
				type: "button",
				disabled: d || _,
				onClick: () => b(D(!1)),
				children: "Edit form as JSON"
			}),
			y !== null && /* @__PURE__ */ c("label", { children: ["Approval form JSON", /* @__PURE__ */ c("textarea", {
				value: y,
				disabled: d || _,
				onInput: (e) => b(e.currentTarget.value)
			})] }),
			y === null && Object.entries(o?.properties || {}).map(([e, t]) => {
				let n = t.type === "boolean" ? ["true", "false"] : t.enum?.map((e) => typeof e == "string" ? e : JSON.stringify(e)), r = {
					"aria-label": t.title || e,
					value: Object.hasOwn(l, e) ? l[e] : "",
					required: t.type !== "string" && o?.required?.includes(e),
					disabled: d || _ || !!h
				}, i = (t) => u({
					...l,
					[e]: t
				});
				return /* @__PURE__ */ c("label", { children: [t.title || e, n ? /* @__PURE__ */ c("select", {
					...r,
					onChange: (e) => i(e.currentTarget.value),
					children: [/* @__PURE__ */ c("option", {
						value: "",
						children: "Choose"
					}), n.map((e) => /* @__PURE__ */ c("option", { children: e }, e))]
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
					disabled: d || _ || !!h,
					type: "submit",
					value: "approve",
					children: "Approve"
				}), /* @__PURE__ */ c("button", {
					disabled: d || _ || !!h,
					type: "submit",
					value: "reject",
					children: "Reject"
				})]
			}),
			h && /* @__PURE__ */ c("p", { children: [
				h.status,
				" · ",
				h.job_id,
				" ",
				/* @__PURE__ */ c("button", {
					type: "button",
					disabled: d,
					onClick: A,
					children: "Check decision"
				})
			] }),
			p && /* @__PURE__ */ c("p", {
				role: "alert",
				children: [
					p,
					" ",
					_ && /* @__PURE__ */ c("button", {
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
function V(e, t) {
	let n = e[t];
	return Array.isArray(n) ? n.join(", ") : String(n ?? "");
}
function H(e, t) {
	let n = e.map((e, n) => {
		let r = t.map((t) => V(e, t));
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
function U({ label: e, change: t }) {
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
function W(t, r) {
	let i = n(() => H(t, r), [t, r]), o = e(""), [, s] = a(0), c = i(o.current);
	function l(e) {
		let t = i(o.current);
		o.current = e, i(e) !== t && s((e) => e + 1);
	}
	return {
		entries: c,
		change: l
	};
}
function G({ entries: t, columns: r, choose: i }) {
	let a = e(i);
	return a.current = i, n(() => /* @__PURE__ */ c("table", { children: [/* @__PURE__ */ c("thead", { children: /* @__PURE__ */ c("tr", { children: r.map((e) => /* @__PURE__ */ c("th", { children: e.replaceAll("_", " ") }, e)) }) }), /* @__PURE__ */ c("tbody", { children: t.map(({ row: e, key: t, values: n }) => /* @__PURE__ */ c("tr", { children: n.map((t, n) => /* @__PURE__ */ c("td", { children: n ? t : /* @__PURE__ */ c("button", {
		onClick: () => a.current(e),
		children: t || "Details"
	}) }, r[n])) }, t)) })] }), [t, r]);
}
// src/operator.tsx
var K = {
	versions: {
		path: "/api/v1/workflows",
		field: "versions",
		columns: [
			"workflow_id",
			"version",
			"status",
			"aliases"
		]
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
		columns: [
			"run_id",
			"workflow_id",
			"status",
			"current_node"
		]
	},
	audit: {
		path: "/api/v1/audit-events?max_items=100",
		field: "events",
		columns: [
			"type",
			"workflow_id",
			"run_id",
			"timestamp"
		]
	},
	readiness: {
		path: "/api/v1/operational-readiness",
		field: "",
		columns: []
	}
}, q = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function J({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function Y({ path: e, title: t }) {
	let [n, r] = a("Checking…");
	return s(() => {
		let t = new AbortController();
		return S(e, void 0, t.signal).then((e) => {
			t.signal.aborted || r(e.status);
		}).catch((e) => {
			t.signal.aborted || r(k(e));
		}), () => t.abort();
	}, [e]), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
var te = [];
function X(t, n) {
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
		rows: o?.rows ?? te,
		busy: c,
		error: u,
		setError: d,
		run: p,
		load: m,
		reset: h
	};
}
function ne({ openRun: e, role: t }) {
	let [n, r] = a("versions"), [i, o] = a(null), [l, u] = a(0), d = K[n], { page: f, rows: p, busy: m, error: h, setError: g, load: _, reset: v } = X(d.path, d.field), { entries: y, change: b } = W(p, d.columns);
	s(() => {
		o(null), v();
	}, [n, l]);
	function x(t) {
		n === "runs" ? e(V(t, "run_id")) : o(t);
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					Object.keys(K).map((e) => /* @__PURE__ */ c("button", {
						"aria-pressed": e === n,
						onClick: () => r(e),
						children: e
					})),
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
			/* @__PURE__ */ c(U, {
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
				/* @__PURE__ */ c(Y, {
					path: "/healthz",
					title: "Service health"
				}),
				/* @__PURE__ */ c(Y, {
					path: "/readyz",
					title: "Service readiness"
				}),
				f && /* @__PURE__ */ c(J, { data: f })
			] }, l) : /* @__PURE__ */ c(G, {
				entries: y,
				columns: K[n].columns,
				choose: x
			}),
			f?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => _(f.window.next_cursor),
				children: "Load older records"
			}),
			f && i && n === "versions" && /* @__PURE__ */ c(re, {
				role: t,
				row: i,
				complete: !f?.window?.truncated && !f?.window?.has_more,
				versions: p,
				openRun: e,
				refresh: () => u((e) => e + 1)
			}, V(i, "workflow_id") + ":" + V(i, "version")),
			f && i && n === "schedules" && /* @__PURE__ */ c(Z, {
				mayReview: t === "admin",
				schedule: V(i, "schedule_id")
			}, V(i, "schedule_id")),
			f && i && n === "audit" && /* @__PURE__ */ c(J, { data: i })
		]
	});
}
function re({ role: n, row: r, versions: i, complete: o, openRun: l, refresh: u }) {
	let d = V(r, "workflow_id"), f = V(r, "version"), p = encodeURIComponent(d) + "/" + encodeURIComponent(f), [m, h] = a("{}"), [g, _] = a(""), [v, y] = a(""), [b, x] = a(null), [C, T] = a(!1), [E, D] = a(""), [O, A] = a(!1), j = e(new AbortController()), [M, N] = a(""), P = e(crypto.randomUUID()), [F, I] = a("");
	s(() => () => j.current.abort(), []);
	async function L(e) {
		if (!O) {
			A(!0), y(""), D("");
			try {
				let t, n = (e, t) => S(e, t, j.current.signal);
				if (e === "explain" && (t = await n("/api/v1/workflow-explanations/" + p)), e === "compare" && (t = await n("/api/v1/workflow-diffs/" + p + "/" + encodeURIComponent(g))), e === "check" && (t = await w("/api/v1/workflow-preflights/" + p, {}, m, j.current.signal), j.current.signal.aborted || T(t.ready === !0)), e === "trigger" && (t = await w("/api/v1/triggers/" + p + "?wait_ms=3000", {
					source: "live-ui",
					idempotency_key: P.current
				}, m, j.current.signal), j.current.signal.aborted || (typeof t.job_id == "string" ? I(t.job_id) : typeof t.run_id == "string" && N(t.run_id), T(!1))), e === "job") {
					if (t = await n("/api/v1/jobs/" + encodeURIComponent(F)), t.job_id !== F || t.operation !== "trigger") throw Error("Unexpected trigger job.");
					!j.current.signal.aborted && t.status === "succeeded" && (N(String(t.run_id)), I(""));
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
						onClick: () => L("explain"),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c("label", { children: ["Compare to", /* @__PURE__ */ c("select", {
						value: g,
						onChange: (e) => _(e.currentTarget.value),
						children: [/* @__PURE__ */ c("option", {
							value: "",
							children: "Select version"
						}), i.filter((e) => e.workflow_id === d && e.version !== f).map((e) => /* @__PURE__ */ c("option", { children: V(e, "version") }))]
					})] }),
					/* @__PURE__ */ c("button", {
						disabled: !g,
						onClick: () => L("compare"),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c("label", { children: ["Trigger input JSON", /* @__PURE__ */ c("textarea", {
						value: m,
						onInput: (e) => {
							h(e.currentTarget.value), T(!1), D(""), N(""), I(""), x(null), P.current = crypto.randomUUID();
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => L("check"),
						children: "Check trigger input"
					}),
					(n === "admin" || n === "operator") && /* @__PURE__ */ c("button", {
						disabled: !C,
						onClick: () => D("trigger"),
						children: "Start run"
					}),
					F && /* @__PURE__ */ c("button", {
						onClick: () => L("job"),
						children: "Check trigger job"
					}),
					M && /* @__PURE__ */ c("button", {
						onClick: () => l(M),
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
								onClick: () => L(E),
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
function Z({ schedule: e, mayReview: r }) {
	let [i, o] = a(null), [s, l] = a("no_conclusion"), [u, d] = a(!1), { page: f, rows: p, busy: m, error: h, load: g, run: _ } = X("/api/v1/recurring-schedules/" + encodeURIComponent(e) + "/dispatch-pages?max_items=100", "dispatches");
	function v() {
		i && (d(!1), _((e) => S("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(V(i, "dispatch_id")) + "/review", {
			expected_completed_at: i.completed_at,
			outcome: s
		}, e), () => {
			o(null), g();
		}));
	}
	let y = n(() => H(p, q)(""), [p]);
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: e }),
			/* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(),
				children: "Load dispatch evidence"
			}),
			f && /* @__PURE__ */ c(G, {
				entries: y,
				columns: q,
				choose: (e) => {
					o(e), d(!1);
				}
			}),
			f?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: m,
				onClick: () => g(f.window.next_cursor),
				children: "Load older dispatches"
			}),
			i && /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c(J, { data: i }), r && i.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: m,
				children: [
					/* @__PURE__ */ c("label", { children: ["Review outcome", /* @__PURE__ */ c("select", {
						value: s,
						onChange: (e) => {
							l(e.currentTarget.value), d(!1);
						},
						children: [
							"no_conclusion",
							"effect_confirmed",
							"effect_not_observed"
						].map((e) => /* @__PURE__ */ c("option", { children: e }))
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => d(!0),
						children: "Record review"
					}),
					u && /* @__PURE__ */ c("button", {
						onClick: v,
						children: ["Confirm review for ", V(i, "dispatch_id")]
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
var Q = {
	runs: [
		"run_id",
		"workflow_id",
		"status",
		"current_node"
	],
	workflows: [
		"workflow_id",
		"version",
		"status"
	],
	audit_events: [
		"type",
		"workflow_id",
		"run_id",
		"timestamp"
	],
	connectors: [
		"id",
		"name",
		"kind",
		"status"
	],
	version_comparisons: [
		"workflow_id",
		"versions",
		"from_status",
		"to_status",
		"node_count_delta",
		"edge_count_delta"
	]
}, $ = {
	runs: "Runs",
	workflows: "Registry",
	audit_events: "Audit",
	connectors: "Connectors",
	version_comparisons: "Version changes"
};
function ie(e) {
	if (!e || typeof e != "object") throw Error("Choose a control-plane snapshot.");
	let t = e;
	if (t.schema_version !== "skill2workflow-control-snapshot-0.1.0" || !t.summary || typeof t.summary != "object" || [
		"workflow_count",
		"run_count",
		"audit_event_count",
		"connector_count"
	].some((e) => {
		let n = t.summary[e];
		return typeof n != "number" || !Number.isSafeInteger(n) || n < 0;
	}) || !t.operator_insights || Object.keys(Q).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function ae({ snapshot: e, openRun: t }) {
	let [r, i] = a("runs"), [o, l] = a(null);
	s(() => l(null), [e, r]);
	let u = Q[r], d = e[r], f = e.window?.[r], { entries: p, change: m } = W(d, u), h = n(() => JSON.stringify({
		summary: e.summary,
		insights: e.operator_insights
	}, null, 2), [e]);
	return /* @__PURE__ */ c("section", { children: [
		/* @__PURE__ */ c("dl", {
			class: "studio-stats",
			children: [
				["Workflow versions", e.summary.workflow_count],
				["Runs", e.summary.run_count],
				["Audit events", e.summary.audit_event_count],
				["Connectors", e.summary.connector_count]
			].map(([e, t]) => /* @__PURE__ */ c("div", { children: [/* @__PURE__ */ c("dt", { children: e }), /* @__PURE__ */ c("dd", { children: t })] }, e))
		}),
		/* @__PURE__ */ c("div", {
			class: "studio-viewbar",
			children: [Object.keys(Q).map((e) => /* @__PURE__ */ c("button", {
				"aria-pressed": e === r,
				onClick: () => i(e),
				children: $[e]
			}, e)), /* @__PURE__ */ c(U, {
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
			children: /* @__PURE__ */ c(G, {
				entries: p,
				columns: u,
				choose: (e) => r === "runs" && t ? t(V(e, "run_id")) : l(e)
			})
		}),
		o && /* @__PURE__ */ c("pre", {
			class: "studio-json",
			children: JSON.stringify(o, null, 2)
		})
	] });
}
// src/monitor.tsx
function oe({ role: t }) {
	let [r, i] = a(null), [o, l] = a(null), [u, d] = a(null), [f, p] = a(""), [m, h] = a(null), [g, _] = a([]), [v, y] = a(0), [b, C] = a(""), [w, T] = a("live"), [E, D] = a(!1), O = w === "live", [A, M] = a(null), N = e(0);
	s(() => {
		let e = new AbortController();
		if (C(""), w === "file") d(A);
		else return S(O ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e.signal).then((t) => {
			e.signal.aborted || d(ie(t));
		}).catch((t) => {
			e.signal.aborted || C(k(t));
		}), () => e.abort();
	}, [
		v,
		w,
		A
	]), s(() => {
		if (h(null), i(null), l(null), _([]), !f || !O) return;
		let e = new AbortController(), t = 0;
		function n() {
			let n = ++t;
			S("/api/v1/runs/" + encodeURIComponent(f) + "/approval", void 0, e.signal).then((r) => {
				if (r.run_id !== f) throw Error("Approval belongs to another run.");
				!e.signal.aborted && n === t && l(r.gate);
			}).catch((r) => {
				!e.signal.aborted && n === t && C(k(r));
			});
		}
		return S("/runs/" + encodeURIComponent(f), void 0, e.signal).then(async (t) => {
			if (e.signal.aborted) return;
			h(t), _(t.events), t.run.status === "waiting" && n();
			let { workflow_id: r, workflow_version: a } = t.run;
			S("/api/v1/workflow-definitions/" + encodeURIComponent(r) + "/" + encodeURIComponent(a), void 0, e.signal).then((t) => {
				e.signal.aborted || i(t);
			}).catch((t) => {
				e.signal.aborted || C(k(t));
			}), [
				"completed",
				"failed",
				"cancelled",
				"interrupted"
			].includes(t.run.status) || await j(f, t.events.at(-1)?.sequence || 0, e.signal, (t) => !e.signal.aborted && (_((e) => [...e.slice(-99), t]), t.type === "gate_vote_recorded" && n(), ![
				"run_completed",
				"run_failed",
				"run_cancelled",
				"run_interrupted",
				"human_gate_waiting",
				"human_gate_resumed"
			].includes(t.type) || (y((e) => e + 1), !1)));
		}).catch((t) => {
			e.signal.aborted || C(k(t));
		}), () => {
			e.abort();
		};
	}, [
		f,
		v,
		O
	]);
	function I(e) {
		N.current++, T(e), d(null), p(""), D(!1), C("");
	}
	async function L(e) {
		I("file"), M(null);
		let t = N.current;
		try {
			let n = JSON.parse(await F(e, 8, "snapshot"));
			t === N.current && M(ie(n));
		} catch (e) {
			t === N.current && C(k(e));
		}
	}
	let R = n(() => u && /* @__PURE__ */ c(ae, {
		snapshot: u,
		openRun: O ? p : void 0
	}), [u, O]), z = g.at(-1)?.node_id, ee = n(() => r && /* @__PURE__ */ c(x, {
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
				/* @__PURE__ */ c("select", {
					"aria-label": "Snapshot source",
					value: w,
					onChange: (e) => I(e.currentTarget.value),
					children: [
						/* @__PURE__ */ c("option", {
							value: "live",
							children: "Live service"
						}),
						/* @__PURE__ */ c("option", {
							value: "sample",
							children: "Example snapshot"
						}),
						/* @__PURE__ */ c("option", {
							value: "file",
							children: "Local file"
						})
					]
				}),
				w === "file" ? /* @__PURE__ */ c(P, {
					label: "Open snapshot",
					open: L
				}) : /* @__PURE__ */ c("button", {
					onClick: () => y((e) => e + 1),
					children: "Refresh"
				}),
				O && /* @__PURE__ */ c("button", {
					onClick: () => {
						p(""), D(!E);
					},
					children: E ? "View snapshot" : "Operator tools"
				})
			] }),
			b && /* @__PURE__ */ c("p", {
				role: "alert",
				children: b
			}),
			O && E ? /* @__PURE__ */ c(ne, {
				role: t,
				openRun: (e) => {
					D(!1), p(e);
				}
			}) : R,
			O && m?.run.run_id === f && m && /* @__PURE__ */ c("article", { children: [
				/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: m.run.run_id }), /* @__PURE__ */ c("span", { children: m.run.status })] }),
				m.run.status === "waiting" && o && t !== "admin" && t !== "approver" && /* @__PURE__ */ c("p", { children: [o.node.title, " · Waiting for approval"] }),
				m.run.status === "waiting" && o && (t === "admin" || t === "approver") && /* @__PURE__ */ c(B, {
					runId: f,
					node: o.node,
					votesRecorded: o.votes_recorded,
					sequence: o.expected_waiting_sequence,
					onDecided: () => y((e) => e + 1)
				}, f + ":" + o.node.id + ":" + o.expected_waiting_sequence),
				(t === "admin" || t === "operator") && [
					"waiting",
					"running",
					"created"
				].includes(m.run.status) && /* @__PURE__ */ c(se, {
					id: f,
					onReview: () => y((e) => e + 1)
				}, f + ":" + v),
				ee,
				/* @__PURE__ */ c("ol", { children: g.map((e) => /* @__PURE__ */ c("li", { children: [
					e.type,
					" · ",
					e.node_id || m.run.workflow_id
				] }, e.sequence)) })
			] })
		]
	});
}
function se({ id: n, onReview: r }) {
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
function ce({ value: e, draft: r, change: i, apply: a, report: o, source: s, busy: l }) {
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
					a(I(r)), i(null);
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
function le() {
	let [n, r] = a(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [i, o] = a(null), [l, d] = a(""), [f, h] = a("step"), [v, y] = a(!1), [b, C] = a(null), [T, E] = a(""), [D, O] = a(""), [A, j] = a(null), [M, I] = a(null), [L, B] = a(!1), [V, H] = a("{}"), [U, W] = a(null), [G, K] = a(null), q = n === "Control plane" || M !== null;
	s(() => {
		if (!q) return;
		let e = new AbortController();
		return S("/api/v1/workspace-access", void 0, e.signal).then((t) => {
			e.signal.aborted || K(t.role);
		}).catch(() => {
			e.signal.aborted || K(null);
		}), () => e.abort();
	}, [q]);
	let J = e(0), [Y, te] = a("0.1.0"), X = i?.nodes.find((e) => e.id === l), ne = n !== "Control plane";
	s(() => {
		if (!ne || i) return;
		let e = new AbortController(), t = J.current;
		return z("approval-flow", e.signal).then((n) => {
			!e.signal.aborted && J.current === t && (o(n), d(n.entry));
		}).catch((t) => {
			e.signal.aborted || O(k(t));
		}), () => e.abort();
	}, [ne, i]);
	function re(e) {
		Z(e), y(!1), d(e.entry), C(null), H("{}");
	}
	function Z(e) {
		J.current++, o(e), y(!0), I(null), j(null), E(""), W(null), O("");
	}
	function Q(e) {
		L || n === e || (b === null ? (r(e), O(""), E("")) : O("Apply or discard the pending edits first."));
	}
	s(() => {
		let e = (e) => {
			(v || b !== null) && (e.preventDefault(), e.returnValue = "");
		};
		return window.addEventListener("beforeunload", e), () => window.removeEventListener("beforeunload", e);
	}, [v, b]), s(() => {
		if (n !== "Topology" || !i) return;
		let e = new AbortController(), t = setTimeout(() => {
			S("/api/v1/workflow-validations", { workflow: i }, e.signal).then((t) => {
				e.signal.aborted || j(t);
			}).catch((t) => {
				e.signal.aborted || O(k(t));
			});
		}, 240);
		return () => {
			clearTimeout(t), e.abort();
		};
	}, [n, i]);
	async function $(e) {
		if (!i || L || b !== null) return;
		let t = J.current;
		B(!0), O(""), E("");
		try {
			if (e === "preview") {
				let e = await w("/api/v1/draft-input-preflights", {
					workflow: i,
					...Y === "0.1.0" ? {} : { report_version: Y }
				}, V);
				t === J.current && W(e);
			} else if (e === "review") {
				if (!(await S("/api/v1/workflow-release-preflights", { workflow: i })).document_valid) throw Error("Release preflight rejected this draft.");
				let e = await S("/api/v1/workflow-release-target-reviews", { workflow: i });
				if (t === J.current) {
					if (e.workflow?.id !== i.workflow.id || e.workflow.version !== i.workflow.version || !e.publication_ready || !/^[a-f0-9]{64}$/.test(e.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
					I(e);
				}
			} else if (M && t === J.current) {
				I(null);
				let e = await S("/api/v1/workflow-releases", {
					workflow: i,
					expected_candidate_checksum: M.candidate_checksum
				});
				if (e.status !== "published" || e.checksum !== M.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
				E("Published " + i.workflow.id + "@" + i.workflow.version);
			}
		} catch (e) {
			t === J.current && O(k(e));
		} finally {
			B(!1);
		}
	}
	function ie(e) {
		b === null ? d(e) : O("Apply or discard the pending node configuration.");
	}
	function ae(e, t, n) {
		if (i && b === null && !L) try {
			Z(g(i, e, t, n));
		} catch (e) {
			O(k(e));
		}
	}
	function se(e) {
		let t = e;
		if (!t || t.id !== X?.id || typeof t.title != "string" || typeof t.type != "string") throw Error("Keep the current node ID and provide a title and type.");
		Z(m(i, t));
	}
	let le = {
		draft: b,
		change: C,
		report: O,
		busy: L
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
				disabled: L,
				"aria-current": n === e ? "page" : void 0,
				onClick: () => Q(e),
				children: e
			}, e))
		}),
		D && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: D
		}),
		n === "Control plane" && /* @__PURE__ */ c(oe, { role: G }),
		n === "Source" && i && /* @__PURE__ */ c("section", {
			class: "studio-source",
			children: [/* @__PURE__ */ c("h2", { children: "Workflow DSL" }), /* @__PURE__ */ c(ce, {
				...le,
				source: !0,
				value: i,
				apply: (e) => Z(R(e))
			})]
		}),
		n === "Topology" && /* @__PURE__ */ c(ee, {
			workflow: i,
			dirty: v,
			disabled: L || b !== null,
			onLoad: re,
			onSave: () => y(!1)
		}),
		n === "Topology" && i && /* @__PURE__ */ c("main", {
			class: "studio",
			children: [/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h1", { children: i.workflow.name || i.workflow.id }),
				/* @__PURE__ */ c("span", { children: i.workflow.version }),
				/* @__PURE__ */ c("output", {
					"aria-live": "polite",
					children: A ? A.valid ? "Valid DSL" : A.errors.length + " validation issues" : "Checking…"
				})
			] }), /* @__PURE__ */ c("div", {
				class: "studio-workspace",
				children: [/* @__PURE__ */ c("section", {
					class: "studio-canvas",
					children: [
						/* @__PURE__ */ c("div", {
							class: "studio-viewbar",
							children: [
								/* @__PURE__ */ c("label", { children: ["DSL version", /* @__PURE__ */ c("select", {
									value: i.schema_version,
									disabled: L || b !== null,
									onChange: (e) => {
										Z({
											...i,
											schema_version: e.currentTarget.value
										}), h("step");
									},
									children: Object.keys(N).map((e) => /* @__PURE__ */ c("option", { children: e }, e))
								})] }),
								/* @__PURE__ */ c("select", {
									"aria-label": "New node type",
									value: f,
									onChange: (e) => h(e.currentTarget.value),
									children: (N[i.schema_version] ?? []).map((e) => /* @__PURE__ */ c("option", { children: e }))
								}),
								/* @__PURE__ */ c("button", {
									disabled: L || b !== null,
									onClick: () => {
										if (i.nodes.length >= 1e3) {
											O("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = p(i, f);
										Z(e), d(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c("label", { children: [
									"Entry",
									" ",
									/* @__PURE__ */ c("select", {
										disabled: L || b !== null,
										value: i.entry,
										onChange: (e) => Z({
											...i,
											entry: e.currentTarget.value
										}),
										children: [/* @__PURE__ */ c("option", {
											value: "",
											children: "Select entry"
										}), i.nodes.map((e) => /* @__PURE__ */ c("option", {
											value: e.id,
											children: e.title
										}))]
									})
								] })
							]
						}),
						/* @__PURE__ */ c(x, {
							workflow: i,
							selected: l,
							onSelect: ie,
							onWire: ae
						}),
						A && !A.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: A.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						X && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: X.title }), /* @__PURE__ */ c("code", { children: X.type })] }),
							/* @__PURE__ */ c("label", { children: ["Title", /* @__PURE__ */ c("input", {
								disabled: L || b !== null,
								value: X.title,
								onInput: (e) => Z(m(i, {
									...X,
									title: e.currentTarget.value
								}))
							})] }),
							u(X).map(([e, t]) => /* @__PURE__ */ c("label", { children: [e, /* @__PURE__ */ c("select", {
								"aria-label": e + " target",
								value: t,
								disabled: L || b !== null,
								onChange: (t) => ae(X.id, e, t.currentTarget.value),
								children: [/* @__PURE__ */ c("option", {
									value: "",
									children: "Disconnected"
								}), i.nodes.map((e) => /* @__PURE__ */ c("option", {
									value: e.id,
									children: [
										e.title,
										" · ",
										e.id
									]
								}))]
							})] }, e)),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Node configuration" }), /* @__PURE__ */ c(ce, {
								...le,
								value: X,
								apply: se
							})] }),
							/* @__PURE__ */ c("button", {
								disabled: L || b !== null,
								onClick: () => {
									Z(_(i, X.id)), d("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(i.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c("label", { children: ["Check scope", /* @__PURE__ */ c("select", {
								value: Y,
								onChange: (e) => {
									te(e.currentTarget.value), W(null);
								},
								children: [
									/* @__PURE__ */ c("option", {
										value: "0.1.0",
										children: "Input contract"
									}),
									/* @__PURE__ */ c("option", {
										value: "0.2.0",
										children: "HTTP mappings"
									}),
									/* @__PURE__ */ c("option", {
										value: "0.3.0",
										children: "HTTP requests"
									})
								]
							})] }),
							/* @__PURE__ */ c("label", { children: ["Test input", /* @__PURE__ */ c("textarea", {
								value: V,
								onInput: (e) => {
									H(e.currentTarget.value), W(null);
								}
							})] }),
							/* @__PURE__ */ c(P, {
								label: "Open input JSON",
								disabled: L,
								open: async (e) => {
									let t = J.current;
									try {
										let n = await F(e, 1, "JSON input");
										t === J.current && (H(n), W(null));
									} catch (e) {
										t === J.current && O(k(e));
									}
								}
							}),
							/* @__PURE__ */ c("button", {
								disabled: L || !A?.valid || b !== null,
								onClick: () => $("preview"),
								children: "Check input"
							}),
							U != null && /* @__PURE__ */ c("pre", { children: JSON.stringify(U, null, 2) })
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Publication" }),
							M ? /* @__PURE__ */ c(t, { children: [
								/* @__PURE__ */ c("p", { children: [
									M.workflow.id,
									"@",
									M.workflow.version,
									" ·",
									" ",
									M.target.state
								] }),
								/* @__PURE__ */ c("code", { children: M.candidate_checksum }),
								G === "admin" && /* @__PURE__ */ c("button", {
									disabled: L,
									onClick: () => $("publish"),
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: L || b !== null || !A?.valid,
								onClick: () => $("review"),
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
var ue = document.getElementById("workflow-workspace");
ue && r(/* @__PURE__ */ c(le, {}), ue);
