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
var v = 196, y = 68;
function b({ workflow: r, selected: s, onSelect: l, onWire: d, active: f }) {
	let p = n(() => {
		let e = new o({ multigraph: !0 });
		e.setGraph({
			rankdir: "LR",
			ranksep: 64,
			nodesep: 32,
			marginx: 32,
			marginy: 32
		});
		let t = new Set(r.nodes.map((e) => e.id));
		for (let t of r.nodes) e.setNode("n:" + t.id, {
			width: v,
			height: y
		});
		return r.edges.forEach((n, r) => {
			t.has(n.from) && t.has(n.to) && e.setEdge("n:" + n.from, "n:" + n.to, {}, String(r));
		}), i(e), e;
	}, [r]), [m, h] = a(null), g = p.graph(), [_, b] = a(1), x = e(null), S = g.width || 160, C = g.height || 120;
	function w() {
		let e = x.current;
		e && b(Math.min(1, e.clientWidth / S, Math.max(220, e.clientHeight) / C));
	}
	return /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c("div", {
		class: "studio-zoom",
		role: "group",
		"aria-label": "Canvas zoom",
		children: [
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom out",
				onClick: () => b((e) => Math.max(.1, e / 1.25)),
				children: "−"
			}),
			/* @__PURE__ */ c("output", { children: [Math.round(_ * 100), "%"] }),
			/* @__PURE__ */ c("button", {
				"aria-label": "Zoom in",
				onClick: () => b((e) => Math.min(3, e * 1.25)),
				children: "+"
			}),
			/* @__PURE__ */ c("button", {
				onClick: w,
				children: "Fit graph"
			})
		]
	}), /* @__PURE__ */ c("div", {
		ref: x,
		class: "studio-graph",
		"aria-label": "Workflow topology",
		children: /* @__PURE__ */ c("svg", {
			viewBox: `0 0 ${S} ${C}`,
			width: S * _,
			height: C * _,
			role: "group",
			"aria-label": "Workflow nodes and connections",
			onPointerUp: () => h(null),
			onPointerCancel: () => h(null),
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
				p.edges().map((e) => /* @__PURE__ */ c("polyline", {
					"marker-end": "url(#flow-arrow)",
					points: p.edge(e).points.map((e) => e.x + "," + e.y).join(" ")
				}, e.name)),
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
							m && d?.(m.id, m.port, e.id), h(null);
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
									n.preventDefault(), n.stopPropagation(), n.currentTarget.hasPointerCapture(n.pointerId) && n.currentTarget.releasePointerCapture(n.pointerId), h({
										id: e.id,
										port: t
									});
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
async function x(e, t, n) {
	return E(e, t === void 0 ? void 0 : JSON.stringify(t), n);
}
function S(e, t = "Trigger input") {
	let n = window.skill2workflowEditorJson.parseUniqueJson(e, (e) => {
		if (!Number.isFinite(Number(e))) throw Error("Input numbers must be finite.");
	}, !0);
	if (!n || typeof n != "object" || Array.isArray(n)) throw Error(t + " must be a JSON object.");
	return e;
}
function C(e, t, n, r) {
	return w(e, t, "input", n, r);
}
function w(e, t, n, r, i) {
	let a = JSON.stringify(t).slice(0, -1);
	return E(e, a + (a === "{" ? "" : ",") + JSON.stringify(n) + ":" + S(r, n === "form" ? "Approval form" : "Trigger input") + "}", i);
}
var T = class extends Error {
	status;
	constructor(e) {
		super(`Request failed (HTTP ${e}).`), this.status = e;
	}
};
async function E(e, t, n) {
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
		throw new T(r.status);
	}
	return r.json();
}
function D(e, t) {
	let n = URL.createObjectURL(new Blob([JSON.stringify(t, null, 2) + "\n"], { type: "application/json" })), r = document.createElement("a");
	r.href = n, r.download = e, r.click(), setTimeout(() => URL.revokeObjectURL(n), 1e3);
}
function O(e) {
	return e instanceof Error ? e.message : "Request failed.";
}
// src/events.ts
function k(e, t, n) {
	let r = "", i = "", a = [];
	for (let t of e.split("\n")) t.startsWith("event:") ? r = t.slice(6).trim() : t.startsWith("id:") ? i = t.slice(3).trim() : t.startsWith("data:") && a.push(t.slice(5).trimStart());
	if (r !== "run_event") return null;
	let o = JSON.parse(a.join("\n"));
	if (o.run_id !== t || !Number.isSafeInteger(o.sequence) || String(o.sequence) !== i || !o.event || typeof o.event.type != "string") throw Error("Invalid run event.");
	if (o.sequence <= n) return null;
	if (o.sequence !== n + 1) throw Error("Run event sequence skipped. Refresh the run.");
	return o;
}
async function A(e, t, n, r) {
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
						let i = k(o.slice(0, n), e, t);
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
// src/approval.tsx
function j({ runId: e, sequence: t, votesRecorded: n, node: r, onDecided: i }) {
	let o = r.form_schema, [l, u] = a(Object.create(null)), [d, f] = a(!1), [p, m] = a(""), [h, g] = a(null), [_, v] = a(!1), [y, b] = a(null), [S, C] = a(null), E = r.quorum;
	s(() => {
		if (!E) return;
		let n = new AbortController();
		return x(`/api/v1/runs/${encodeURIComponent(e)}/approval-votes/${t}`, void 0, n.signal).then((r) => {
			if (r.run_id !== e || r.waiting_event_sequence !== t) throw Error("Unexpected vote receipt.");
			n.signal.aborted || C(r);
		}).catch((e) => {
			n.signal.aborted || m(O(e));
		}), () => n.abort();
	}, [
		e,
		t,
		n,
		!!E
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
	async function k(n) {
		if (!(d || h || _)) {
			m(""), f(!0);
			try {
				let r = "/api/v1/runs/" + encodeURIComponent(e) + "/resume?wait_ms=3000", a = {
					approved: n,
					expected_waiting_sequence: t
				}, s = o ? w(r, a, "form", y ?? D(!0)) : x(r, a);
				v(!0);
				let c = await s;
				if (c.run_id !== e) throw Error("Unexpected approval receipt. Refresh the run before retrying.");
				if ("job_id" in c) g(c);
				else if (c.approved === n) i();
				else throw Error("Decision unconfirmed. Refresh the run before retrying.");
			} catch (e) {
				e instanceof T && [400, 422].includes(e.status) && v(!1), m(O(e));
			} finally {
				f(!1);
			}
		}
	}
	async function A() {
		if (h && !d) {
			f(!0);
			try {
				let t = await x("/api/v1/jobs/" + encodeURIComponent(h.job_id));
				if (t.job_id !== h.job_id || t.run_id !== e) throw Error("Unexpected job receipt.");
				t.status === "succeeded" ? i() : (g(t), t.error && m(t.error.message));
			} catch (e) {
				m(O(e));
			} finally {
				f(!1);
			}
		}
	}
	let j = E && /* @__PURE__ */ c("p", { children: [
		n,
		" of ",
		E.required,
		" approvals recorded."
	] });
	if (E && (!S || S.recorded_approved !== null || !E.approvers.includes(S.actor_id))) {
		let e = S ? S.recorded_approved === null ? "This gate is assigned to other approvers." : S.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded." : "Checking your vote…";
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
			e.preventDefault(), k(e.submitter?.value !== "reject");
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
function M(e, t) {
	let n = e[t];
	return Array.isArray(n) ? n.join(", ") : String(n ?? "");
}
function N(e, t) {
	let n = e.map((e, n) => {
		let r = t.map((t) => M(e, t));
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
function P({ label: e, change: t }) {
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
function F(t, r) {
	let i = n(() => N(t, r), [t, r]), o = e(""), [, s] = a(0), c = i(o.current);
	function l(e) {
		let t = i(o.current);
		o.current = e, i(e) !== t && s((e) => e + 1);
	}
	return {
		entries: c,
		change: l
	};
}
function I({ entries: t, columns: r, choose: i }) {
	let a = e(i);
	return a.current = i, n(() => /* @__PURE__ */ c("table", { children: [/* @__PURE__ */ c("thead", { children: /* @__PURE__ */ c("tr", { children: r.map((e) => /* @__PURE__ */ c("th", { children: e.replaceAll("_", " ") }, e)) }) }), /* @__PURE__ */ c("tbody", { children: t.map(({ row: e, key: t, values: n }) => /* @__PURE__ */ c("tr", { children: n.map((t, n) => /* @__PURE__ */ c("td", { children: n ? t : /* @__PURE__ */ c("button", {
		onClick: () => a.current(e),
		children: t || "Details"
	}) }, r[n])) }, t)) })] }), [t, r]);
}
// src/operator.tsx
var L = {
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
}, R = [
	"dispatch_id",
	"status",
	"completed_at",
	"run_id"
];
function z({ data: e }) {
	return /* @__PURE__ */ c("pre", {
		class: "studio-json",
		children: JSON.stringify(e, null, 2)
	});
}
function B({ path: e, title: t }) {
	let [n, r] = a("Checking…");
	return s(() => {
		let t = new AbortController();
		return x(e, void 0, t.signal).then((e) => {
			t.signal.aborted || r(e.status);
		}).catch((e) => {
			t.signal.aborted || r(O(e));
		}), () => t.abort();
	}, [e]), /* @__PURE__ */ c("p", { children: [
		t,
		" · ",
		n
	] });
}
function V({ openRun: t, role: n }) {
	let [r, i] = a("versions"), [o, l] = a(null), [u, d] = a(null), [f, p] = a([]), [m, h] = a(0), { entries: g, change: _ } = F(f, L[r].columns), [v, y] = a(""), [b, S] = a(!1), C = e(null);
	async function w(e = "") {
		C.current?.abort();
		let t = new AbortController();
		C.current = t;
		let n = L[r];
		S(!0), y("");
		try {
			let r = await x(n.path + (e ? "&cursor=" + encodeURIComponent(e) : ""), void 0, t.signal), i = n.field ? r[n.field] : [];
			if (!Array.isArray(i)) throw Error("Unexpected service projection.");
			t.signal.aborted || (p((t) => e ? [...t, ...i] : i), d(r));
		} catch (e) {
			t.signal.aborted || y(O(e));
		} finally {
			t.signal.aborted || S(!1);
		}
	}
	s(() => (l(null), d(null), p([]), w(), () => C.current?.abort()), [r, m]);
	function T(e) {
		r === "runs" ? t(M(e, "run_id")) : l(e);
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-table",
		children: [
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [
					Object.keys(L).map((e) => /* @__PURE__ */ c("button", {
						"aria-pressed": e === r,
						onClick: () => i(e),
						children: e
					})),
					/* @__PURE__ */ c("button", {
						disabled: b,
						onClick: () => h((e) => e + 1),
						children: "Reload"
					}),
					/* @__PURE__ */ c("button", {
						onClick: async () => {
							try {
								D("skill2workflow-support-bundle.json", await x("/api/v1/support-bundle"));
							} catch (e) {
								y(O(e));
							}
						},
						children: "Download support bundle"
					})
				]
			}),
			/* @__PURE__ */ c(P, {
				label: "Filter service records",
				change: _
			}),
			v && /* @__PURE__ */ c("p", {
				role: "alert",
				children: v
			}),
			u?.window && /* @__PURE__ */ c("p", { children: [
				f.length,
				" loaded of ",
				u.window.total,
				u.window.truncated || u.window.has_more ? " · bounded window" : ""
			] }),
			r === "readiness" ? /* @__PURE__ */ c("div", { children: [
				/* @__PURE__ */ c(B, {
					path: "/healthz",
					title: "Service health"
				}),
				/* @__PURE__ */ c(B, {
					path: "/readyz",
					title: "Service readiness"
				}),
				u && /* @__PURE__ */ c(z, { data: u })
			] }, m) : /* @__PURE__ */ c(I, {
				entries: g,
				columns: L[r].columns,
				choose: T
			}),
			u?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: b,
				onClick: () => w(u.window.next_cursor),
				children: "Load older records"
			}),
			o && r === "versions" && /* @__PURE__ */ c(H, {
				role: n,
				row: o,
				complete: !u?.window?.truncated && !u?.window?.has_more,
				versions: f,
				openRun: t,
				refresh: () => h((e) => e + 1)
			}, M(o, "workflow_id") + ":" + M(o, "version")),
			o && r === "schedules" && /* @__PURE__ */ c(U, {
				mayReview: n === "admin",
				schedule: M(o, "schedule_id")
			}, M(o, "schedule_id")),
			o && r === "audit" && /* @__PURE__ */ c(z, { data: o })
		]
	});
}
function H({ role: n, row: r, versions: i, complete: o, openRun: l, refresh: u }) {
	let d = M(r, "workflow_id"), f = M(r, "version"), p = encodeURIComponent(d) + "/" + encodeURIComponent(f), [m, h] = a("{}"), [g, _] = a(""), [v, y] = a(""), [b, S] = a(null), [w, T] = a(!1), [E, D] = a(""), [k, A] = a(!1), j = e(new AbortController()), [N, P] = a(""), F = e(crypto.randomUUID()), [I, L] = a("");
	s(() => () => j.current.abort(), []);
	async function R(e) {
		if (!k) {
			A(!0), y(""), D("");
			try {
				let t, n = (e, t) => x(e, t, j.current.signal);
				if (e === "explain" && (t = await n("/api/v1/workflow-explanations/" + p)), e === "compare" && (t = await n("/api/v1/workflow-diffs/" + p + "/" + encodeURIComponent(g))), e === "check" && (t = await C("/api/v1/workflow-preflights/" + p, {}, m, j.current.signal), j.current.signal.aborted || T(t.ready === !0)), e === "trigger" && (t = await C("/api/v1/triggers/" + p + "?wait_ms=3000", {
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
				j.current.signal.aborted || S(t);
			} catch (e) {
				j.current.signal.aborted || y(O(e));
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
				disabled: k,
				children: [
					/* @__PURE__ */ c("button", {
						onClick: () => R("explain"),
						children: "Review workflow plan"
					}),
					/* @__PURE__ */ c("label", { children: ["Compare to", /* @__PURE__ */ c("select", {
						value: g,
						onChange: (e) => _(e.currentTarget.value),
						children: [/* @__PURE__ */ c("option", {
							value: "",
							children: "Select version"
						}), i.filter((e) => e.workflow_id === d && e.version !== f).map((e) => /* @__PURE__ */ c("option", { children: M(e, "version") }))]
					})] }),
					/* @__PURE__ */ c("button", {
						disabled: !g,
						onClick: () => R("compare"),
						children: "Compare versions"
					}),
					/* @__PURE__ */ c("label", { children: ["Trigger input JSON", /* @__PURE__ */ c("textarea", {
						value: m,
						onInput: (e) => {
							h(e.currentTarget.value), T(!1), D(""), P(""), L(""), S(null), F.current = crypto.randomUUID();
						}
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => R("check"),
						children: "Check trigger input"
					}),
					(n === "admin" || n === "operator") && /* @__PURE__ */ c("button", {
						disabled: !w,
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
			b != null && /* @__PURE__ */ c(z, { data: b })
		]
	});
}
function U({ schedule: r, mayReview: i }) {
	let [o, l] = a(null), [u, d] = a([]), [f, p] = a(null), [m, h] = a("no_conclusion"), [g, _] = a(!1), [v, y] = a(""), [b, S] = a(!1), C = e(new AbortController());
	s(() => () => C.current.abort(), []);
	async function w(e = "") {
		S(!0), y("");
		try {
			let t = await x("/api/v1/recurring-schedules/" + encodeURIComponent(r) + "/dispatch-pages?max_items=100" + (e ? "&cursor=" + encodeURIComponent(e) : ""), void 0, C.current.signal);
			C.current.signal.aborted || (l(t), d((n) => [...e ? n : [], ...t.dispatches]));
		} catch (e) {
			C.current.signal.aborted || y(O(e));
		} finally {
			C.current.signal.aborted || S(!1);
		}
	}
	async function T() {
		if (f) {
			_(!1), S(!0);
			try {
				await x("/api/v1/recurring-schedule-dispatches/" + encodeURIComponent(M(f, "dispatch_id")) + "/review", {
					expected_completed_at: f.completed_at,
					outcome: m
				}, C.current.signal), C.current.signal.aborted || (p(null), await w());
			} catch (e) {
				C.current.signal.aborted || y(O(e));
			} finally {
				C.current.signal.aborted || S(!1);
			}
		}
	}
	let E = n(() => N(u, R)(""), [u]);
	return /* @__PURE__ */ c("article", {
		class: "studio-operator",
		children: [
			/* @__PURE__ */ c("h3", { children: r }),
			/* @__PURE__ */ c("button", {
				disabled: b,
				onClick: () => w(),
				children: "Load dispatch evidence"
			}),
			o && /* @__PURE__ */ c(I, {
				entries: E,
				columns: R,
				choose: (e) => {
					p(e), _(!1);
				}
			}),
			o?.window?.next_cursor && /* @__PURE__ */ c("button", {
				disabled: b,
				onClick: () => w(o.window.next_cursor),
				children: "Load older dispatches"
			}),
			f && /* @__PURE__ */ c(t, { children: [/* @__PURE__ */ c(z, { data: f }), i && f.status === "uncertain" && /* @__PURE__ */ c("fieldset", {
				disabled: b,
				children: [
					/* @__PURE__ */ c("label", { children: ["Review outcome", /* @__PURE__ */ c("select", {
						value: m,
						onChange: (e) => {
							h(e.currentTarget.value), _(!1);
						},
						children: [
							"no_conclusion",
							"effect_confirmed",
							"effect_not_observed"
						].map((e) => /* @__PURE__ */ c("option", { children: e }))
					})] }),
					/* @__PURE__ */ c("button", {
						onClick: () => _(!0),
						children: "Record review"
					}),
					g && /* @__PURE__ */ c("button", {
						onClick: T,
						children: ["Confirm review for ", M(f, "dispatch_id")]
					})
				]
			})] }),
			v && /* @__PURE__ */ c("p", {
				role: "alert",
				children: v
			})
		]
	});
}
// src/snapshot.tsx
var W = {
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
}, G = {
	runs: "Runs",
	workflows: "Registry",
	audit_events: "Audit",
	connectors: "Connectors",
	version_comparisons: "Version changes"
};
function K(e) {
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
	}) || !t.operator_insights || Object.keys(W).some((e) => !Array.isArray(t[e]) || t[e].some((e) => !e || typeof e != "object" || Array.isArray(e)))) throw Error("Unrecognized control-plane snapshot.");
	return t;
}
function ee({ snapshot: e, openRun: t }) {
	let [r, i] = a("runs"), [o, l] = a(null);
	s(() => l(null), [e, r]);
	let u = W[r], d = e[r], f = e.window?.[r], { entries: p, change: m } = F(d, u), h = n(() => JSON.stringify({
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
			children: [Object.keys(W).map((e) => /* @__PURE__ */ c("button", {
				"aria-pressed": e === r,
				onClick: () => i(e),
				children: G[e]
			}, e)), /* @__PURE__ */ c(P, {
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
			children: /* @__PURE__ */ c(I, {
				entries: p,
				columns: u,
				choose: (e) => r === "runs" && t ? t(M(e, "run_id")) : l(e)
			})
		}),
		o && /* @__PURE__ */ c("pre", {
			class: "studio-json",
			children: JSON.stringify(o, null, 2)
		})
	] });
}
// src/monitor.tsx
function te({ role: t }) {
	let [r, i] = a(null), [o, l] = a(null), [u, d] = a(null), [f, p] = a(""), [m, h] = a(null), [g, _] = a([]), [v, y] = a(0), [S, C] = a(""), [w, T] = a("live"), [E, D] = a(!1), k = w === "live", [M, N] = a(null), P = e(0);
	s(() => {
		let e = new AbortController();
		if (C(""), w === "file") d(M);
		else return x(k ? "/api/v1/control-snapshot" : "../examples/control-plane-snapshot.json", void 0, e.signal).then((t) => {
			e.signal.aborted || d(K(t));
		}).catch((t) => {
			e.signal.aborted || C(O(t));
		}), () => e.abort();
	}, [
		v,
		w,
		M
	]), s(() => {
		if (h(null), i(null), l(null), _([]), !f || !k) return;
		let e = new AbortController(), t = 0;
		function n() {
			let n = ++t;
			x("/api/v1/runs/" + encodeURIComponent(f) + "/approval", void 0, e.signal).then((r) => {
				if (r.run_id !== f) throw Error("Approval belongs to another run.");
				!e.signal.aborted && n === t && l(r.gate);
			}).catch((r) => {
				!e.signal.aborted && n === t && C(O(r));
			});
		}
		return x("/runs/" + encodeURIComponent(f), void 0, e.signal).then(async (t) => {
			if (e.signal.aborted) return;
			h(t), _(t.events), t.run.status === "waiting" && n();
			let { workflow_id: r, workflow_version: a } = t.run;
			x("/api/v1/workflow-definitions/" + encodeURIComponent(r) + "/" + encodeURIComponent(a), void 0, e.signal).then((t) => {
				e.signal.aborted || i(t);
			}).catch((t) => {
				e.signal.aborted || C(O(t));
			}), [
				"completed",
				"failed",
				"cancelled",
				"interrupted"
			].includes(t.run.status) || await A(f, t.events.at(-1)?.sequence || 0, e.signal, (t) => !e.signal.aborted && (_((e) => [...e.slice(-99), t]), t.type === "gate_vote_recorded" && n(), ![
				"run_completed",
				"run_failed",
				"run_cancelled",
				"run_interrupted",
				"human_gate_waiting",
				"human_gate_resumed"
			].includes(t.type) || (y((e) => e + 1), !1)));
		}).catch((t) => {
			e.signal.aborted || C(O(t));
		}), () => {
			e.abort();
		};
	}, [
		f,
		v,
		k
	]);
	function F(e) {
		P.current++, T(e), d(null), p(""), D(!1), C("");
	}
	async function I(e) {
		F("file"), N(null);
		let t = P.current;
		try {
			if (e.size > 8388608) throw Error("Choose a snapshot of at most 8 MiB.");
			let n = JSON.parse(new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer()));
			t === P.current && N(K(n));
		} catch (e) {
			t === P.current && C(O(e));
		}
	}
	let L = n(() => u && /* @__PURE__ */ c(ee, {
		snapshot: u,
		openRun: k ? p : void 0
	}), [u, k]), R = g.at(-1)?.node_id, z = n(() => r && /* @__PURE__ */ c(b, {
		workflow: r,
		selected: "",
		onSelect: () => {},
		active: R
	}), [r, R]);
	return /* @__PURE__ */ c("section", {
		class: "studio-monitor",
		children: [
			/* @__PURE__ */ c("header", { children: [
				/* @__PURE__ */ c("h2", { children: "Control plane" }),
				/* @__PURE__ */ c("select", {
					"aria-label": "Snapshot source",
					value: w,
					onChange: (e) => F(e.currentTarget.value),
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
				w === "file" ? /* @__PURE__ */ c("label", {
					class: "studio-file",
					children: ["Open snapshot", /* @__PURE__ */ c("input", {
						type: "file",
						accept: ".json",
						onChange: (e) => {
							let t = e.currentTarget.files?.[0];
							e.currentTarget.value = "", t && I(t);
						}
					})]
				}) : /* @__PURE__ */ c("button", {
					onClick: () => y((e) => e + 1),
					children: "Refresh"
				}),
				k && /* @__PURE__ */ c("button", {
					onClick: () => {
						p(""), D(!E);
					},
					children: E ? "View snapshot" : "Operator tools"
				})
			] }),
			S && /* @__PURE__ */ c("p", {
				role: "alert",
				children: S
			}),
			k && E ? /* @__PURE__ */ c(V, {
				role: t,
				openRun: (e) => {
					D(!1), p(e);
				}
			}) : L,
			k && m?.run.run_id === f && m && /* @__PURE__ */ c("article", { children: [
				/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h3", { children: m.run.run_id }), /* @__PURE__ */ c("span", { children: m.run.status })] }),
				m.run.status === "waiting" && o && t !== "admin" && t !== "approver" && /* @__PURE__ */ c("p", { children: [o.node.title, " · Waiting for approval"] }),
				m.run.status === "waiting" && o && (t === "admin" || t === "approver") && /* @__PURE__ */ c(j, {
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
				].includes(m.run.status) && /* @__PURE__ */ c(q, {
					id: f,
					onReview: () => y((e) => e + 1)
				}, f + ":" + v),
				z,
				/* @__PURE__ */ c("ol", { children: g.map((e) => /* @__PURE__ */ c("li", { children: [
					e.type,
					" · ",
					e.node_id || m.run.workflow_id
				] }, e.sequence)) })
			] })
		]
	});
}
function q({ id: n, onReview: r }) {
	let [i, o] = a(!1), [l, u] = a(!1), [d, f] = a(""), p = e(new AbortController());
	s(() => () => p.current.abort(), []);
	async function m() {
		if (!l) {
			u(!0);
			try {
				let e = await x("/runs/" + encodeURIComponent(n) + "/cancel", {}, p.current.signal);
				if (e.run_id !== n || !e.status) throw Error("Cancellation unconfirmed.");
				p.current.signal.aborted || r();
			} catch (e) {
				p.current.signal.aborted || f(O(e));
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
// src/documents.tsx
var { examples: J, nodeTypes: Y } = {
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
function X(e) {
	return window.skill2workflowEditorJson.parseDraftJson(e);
}
function Z(e) {
	return typeof e == "object" && !!e && !Array.isArray(e);
}
function Q(e) {
	if (!Z(e) || !Z(e.workflow) || typeof e.workflow.id != "string" || typeof e.workflow.version != "string" || typeof e.entry != "string" || !Array.isArray(e.nodes) || !Array.isArray(e.edges) || e.nodes.some((e) => !Z(e) || typeof e.id != "string" || typeof e.type != "string" || typeof e.title != "string" || e.branches != null && (!Array.isArray(e.branches) || e.branches.some((t) => e.type === "parallel" ? typeof t != "string" : !Z(t) || typeof t.to != "string"))) || e.edges.some((e) => !Z(e) || typeof e.from != "string" || typeof e.to != "string")) throw Error("Open a Workflow DSL document with workflow identity, nodes and edges.");
	if (e.nodes.length > 1e3) throw Error("The canvas supports up to 1,000 nodes. Review larger workflows with the installed CLI.");
	return e;
}
async function ne(e, t) {
	if (!J.includes(e)) throw Error("Example not available.");
	let n = await fetch("../examples/workflows/" + e + ".workflow.json", {
		signal: t,
		redirect: "error",
		credentials: "same-origin"
	});
	if (!n.ok) throw Error("Example unavailable.");
	return Q(X(await n.text()));
}
function re({ workflow: t, dirty: n, disabled: r, onLoad: i, onSave: o }) {
	let [l, u] = a(J[0]), [d, f] = a(!1), [p, m] = a(""), [h, g] = a(null), _ = e({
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
			if (!e) t = await ne(l);
			else {
				if (e.size > 8388608) throw Error("Choose a document of at most 8 MiB.");
				let n = new TextDecoder("utf-8", { fatal: !0 }).decode(await e.arrayBuffer());
				if (/\.md$/i.test(e.name)) {
					let e = await x("/api/v1/skill-compiles", {
						skill_markdown: n,
						diagnostics: !0,
						diagnostic_version: "0.6.0"
					});
					t = Q(e.workflow), e.review.ordered_step_count || (r = "This Skill has no ordered steps. The compiler created a descriptive fallback step.");
				} else {
					let e = X(n);
					if (Z(e) && e.version === "skill2workflow-litegraph-0.1.0") try {
						t = Q((await x("/api/v1/graph-imports", { graph: e })).workflow);
					} catch (n) {
						if (!(n instanceof T) || n.status !== 400 || !Z(e.extra)) throw n;
						t = Q(e.extra.source_workflow), r = "Graph import failed. Open its embedded DSL to replace the current draft and discard the visual edits.", a = !0;
					}
					else t = Q(e);
				}
			}
			if (!v.current) return;
			_.current.dirty || _.current.workflow !== n || r ? g({
				draft: t,
				recover: a,
				reason: r || "The current draft has unsaved edits."
			}) : i(t);
		} catch (e) {
			m(O(e));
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
				n = (await x("/api/v1/graph-exports", { workflow: t })).graph;
			} catch (e) {
				m(O(e));
				return;
			} finally {
				f(!1);
			}
		}
		D(t.workflow.id + (e ? ".litegraph.json" : ".workflow.json"), n), e || o();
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
						children: J.map((e) => /* @__PURE__ */ c("option", { children: e }, e))
					}),
					/* @__PURE__ */ c("button", {
						disabled: d || r,
						onClick: () => y(),
						children: "Load example"
					}),
					/* @__PURE__ */ c("label", {
						class: "studio-file",
						children: ["Open DSL or SKILL.md", /* @__PURE__ */ c("input", {
							type: "file",
							accept: ".json,.md",
							disabled: d || r,
							onChange: (e) => {
								let t = e.currentTarget.files?.[0];
								e.currentTarget.value = "", t && y(t);
							}
						})]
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
// src/source.tsx
function ie({ workflow: e, onEdit: t, onPending: n }) {
	let [r, i] = a(null), [o, s] = a("");
	function l(e) {
		i(e), s(""), n(e !== null);
	}
	function u() {
		try {
			t(Q(X(r))), l(null);
		} catch (e) {
			s(O(e));
		}
	}
	return /* @__PURE__ */ c("section", {
		class: "studio-source",
		children: [
			/* @__PURE__ */ c("h2", { children: "Workflow DSL" }),
			/* @__PURE__ */ c("textarea", {
				"aria-label": "Workflow DSL source",
				spellcheck: !1,
				value: r ?? JSON.stringify(e, null, 2),
				onInput: (e) => l(e.currentTarget.value)
			}),
			/* @__PURE__ */ c("div", {
				class: "studio-viewbar",
				children: [/* @__PURE__ */ c("button", {
					disabled: r === null,
					onClick: u,
					children: "Apply source"
				}), /* @__PURE__ */ c("button", {
					disabled: r === null,
					onClick: () => l(null),
					children: "Discard source edits"
				})]
			}),
			o && /* @__PURE__ */ c("p", {
				role: "alert",
				children: o
			})
		]
	});
}
// src/workspace.tsx
function ae() {
	let [n, r] = a(() => {
		let e = new URLSearchParams(window.location.search).get("view");
		return e === "inspector" ? "Source" : e === "control" ? "Control plane" : "Topology";
	}), [i, o] = a(null), [l, d] = a(""), [f, h] = a("step"), [v, y] = a(!1), [S, w] = a(null), [T, E] = a(""), [D, k] = a(""), [A, j] = a(null), [M, N] = a(null), [P, F] = a(!1), [I, L] = a("{}"), [R, z] = a(null), [B, V] = a(null), H = n === "Control plane" || M !== null;
	s(() => {
		if (!H) return;
		let e = new AbortController();
		return x("/api/v1/workspace-access", void 0, e.signal).then((t) => {
			e.signal.aborted || V(t.role);
		}).catch(() => {
			e.signal.aborted || V(null);
		}), () => e.abort();
	}, [H]);
	let U = e(0), [W, G] = a(!1), [K, ee] = a("0.1.0"), q = i?.nodes.find((e) => e.id === l), J = n !== "Control plane";
	s(() => {
		if (!J || i) return;
		let e = new AbortController(), t = U.current;
		return ne("approval-flow", e.signal).then((n) => {
			!e.signal.aborted && U.current === t && (o(n), d(n.entry));
		}).catch((t) => {
			e.signal.aborted || k(O(t));
		}), () => e.abort();
	}, [J, i]);
	function Z(e) {
		Q(e), y(!1), d(e.entry), w(null), L("{}");
	}
	function Q(e) {
		U.current++, o(e), y(!0), N(null), j(null), E(""), z(null), k("");
	}
	function ae(e) {
		P || n === e || (S !== null || W ? k("Apply or discard the pending edits first.") : (r(e), k(""), E("")));
	}
	s(() => {
		let e = () => {
			if (v || S !== null || W) return !0;
		}, t = (t) => {
			e() && (t.preventDefault(), t.returnValue = "");
		};
		return window.addEventListener("beforeunload", t), () => window.removeEventListener("beforeunload", t);
	}, [
		v,
		S,
		W
	]), s(() => {
		if (n !== "Topology" || !i) return;
		let e = new AbortController(), t = setTimeout(() => {
			x("/api/v1/workflow-validations", { workflow: i }, e.signal).then((t) => {
				e.signal.aborted || j(t);
			}).catch((t) => {
				e.signal.aborted || k(O(t));
			});
		}, 240);
		return () => {
			clearTimeout(t), e.abort();
		};
	}, [n, i]);
	async function $(e) {
		if (!i || P || S !== null) return;
		let t = U.current;
		F(!0), k(""), E("");
		try {
			if (e === "preview") {
				let e = await C("/api/v1/draft-input-preflights", {
					workflow: i,
					...K === "0.1.0" ? {} : { report_version: K }
				}, I);
				t === U.current && z(e);
			} else if (e === "review") {
				if (!(await x("/api/v1/workflow-release-preflights", { workflow: i })).document_valid) throw Error("Release preflight rejected this draft.");
				let e = await x("/api/v1/workflow-release-target-reviews", { workflow: i });
				if (t === U.current) {
					if (e.workflow?.id !== i.workflow.id || e.workflow.version !== i.workflow.version || !e.publication_ready || !/^[a-f0-9]{64}$/.test(e.candidate_checksum)) throw Error("This version cannot be published to the selected target.");
					N(e);
				}
			} else if (M && t === U.current) {
				N(null);
				let e = await x("/api/v1/workflow-releases", {
					workflow: i,
					expected_candidate_checksum: M.candidate_checksum
				});
				if (e.status !== "published" || e.checksum !== M.candidate_checksum) throw Error("Publication outcome could not be confirmed. Refresh the registry before retrying.");
				E("Published " + i.workflow.id + "@" + i.workflow.version);
			}
		} catch (e) {
			t === U.current && k(O(e));
		} finally {
			F(!1);
		}
	}
	function oe(e) {
		S === null ? d(e) : k("Apply or discard the pending node configuration.");
	}
	function se(e, t, n) {
		if (i && S === null && !P) try {
			Q(g(i, e, t, n));
		} catch (e) {
			k(O(e));
		}
	}
	function ce() {
		if (i && q && S !== null) try {
			let e = X(S);
			if (!e || e.id !== q.id || typeof e.title != "string" || typeof e.type != "string") throw Error("Keep the current node ID and provide a title and type.");
			Q(m(i, e)), w(null);
		} catch (e) {
			k(O(e));
		}
	}
	return /* @__PURE__ */ c(t, { children: [
		/* @__PURE__ */ c("nav", {
			class: "studio-nav",
			"aria-label": "Workflow workspace",
			children: [
				"Topology",
				"Source",
				"Control plane"
			].map((e) => /* @__PURE__ */ c("button", {
				disabled: P,
				"aria-current": n === e ? "page" : void 0,
				onClick: () => ae(e),
				children: e
			}, e))
		}),
		D && /* @__PURE__ */ c("div", {
			class: "studio-alert",
			role: "alert",
			children: D
		}),
		n === "Control plane" && /* @__PURE__ */ c(te, { role: B }),
		n === "Source" && i && /* @__PURE__ */ c(ie, {
			workflow: i,
			onEdit: Q,
			onPending: G
		}),
		n === "Topology" && /* @__PURE__ */ c(re, {
			workflow: i,
			dirty: v,
			disabled: P || S !== null,
			onLoad: Z,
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
									disabled: P || S !== null,
									onChange: (e) => {
										Q({
											...i,
											schema_version: e.currentTarget.value
										}), h("step");
									},
									children: Object.keys(Y).map((e) => /* @__PURE__ */ c("option", { children: e }, e))
								})] }),
								/* @__PURE__ */ c("select", {
									"aria-label": "New node type",
									value: f,
									onChange: (e) => h(e.currentTarget.value),
									children: (Y[i.schema_version] ?? []).map((e) => /* @__PURE__ */ c("option", { children: e }))
								}),
								/* @__PURE__ */ c("button", {
									disabled: P || S !== null,
									onClick: () => {
										if (i.nodes.length >= 1e3) {
											k("The canvas supports up to 1,000 nodes.");
											return;
										}
										let [e, t] = p(i, f);
										Q(e), d(t);
									},
									children: "Add node"
								}),
								/* @__PURE__ */ c("label", { children: [
									"Entry",
									" ",
									/* @__PURE__ */ c("select", {
										disabled: P || S !== null,
										value: i.entry,
										onChange: (e) => Q({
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
						/* @__PURE__ */ c(b, {
							workflow: i,
							selected: l,
							onSelect: oe,
							onWire: se
						}),
						A && !A.valid && /* @__PURE__ */ c("ul", {
							class: "studio-issues",
							children: A.errors.map((e, t) => /* @__PURE__ */ c("li", { children: [e.node_index != null && `Node ${e.node_index + 1} · `, e.code] }, t))
						})
					]
				}), /* @__PURE__ */ c("aside", {
					class: "studio-inspector",
					children: [
						q && /* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("header", { children: [/* @__PURE__ */ c("h2", { children: q.title }), /* @__PURE__ */ c("code", { children: q.type })] }),
							/* @__PURE__ */ c("label", { children: ["Title", /* @__PURE__ */ c("input", {
								disabled: P || S !== null,
								value: q.title,
								onInput: (e) => Q(m(i, {
									...q,
									title: e.currentTarget.value
								}))
							})] }),
							u(q).map(([e, t]) => /* @__PURE__ */ c("label", { children: [e, /* @__PURE__ */ c("select", {
								"aria-label": e + " target",
								value: t,
								disabled: P || S !== null,
								onChange: (t) => se(q.id, e, t.currentTarget.value),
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
							/* @__PURE__ */ c("details", { children: [
								/* @__PURE__ */ c("summary", { children: "Node configuration" }),
								/* @__PURE__ */ c("textarea", {
									"aria-label": "Node JSON",
									value: S ?? JSON.stringify(q, null, 2),
									disabled: P,
									onInput: (e) => w(e.currentTarget.value)
								}),
								/* @__PURE__ */ c("button", {
									disabled: S === null || P,
									onClick: ce,
									children: "Apply"
								}),
								/* @__PURE__ */ c("button", {
									disabled: S === null || P,
									onClick: () => w(null),
									children: "Discard"
								})
							] }),
							/* @__PURE__ */ c("button", {
								disabled: P || S !== null,
								onClick: () => {
									Q(_(i, q.id)), d("");
								},
								children: "Delete node"
							})
						] }),
						/* @__PURE__ */ c("section", { children: [
							/* @__PURE__ */ c("h2", { children: "Preflight" }),
							/* @__PURE__ */ c("details", { children: [/* @__PURE__ */ c("summary", { children: "Input schema" }), /* @__PURE__ */ c("pre", { children: JSON.stringify(i.input_schema || {}, null, 2) })] }),
							/* @__PURE__ */ c("label", { children: ["Check scope", /* @__PURE__ */ c("select", {
								value: K,
								onChange: (e) => {
									ee(e.currentTarget.value), z(null);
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
								value: I,
								onInput: (e) => {
									L(e.currentTarget.value), z(null);
								}
							})] }),
							/* @__PURE__ */ c("label", {
								class: "studio-file",
								children: ["Open input JSON", /* @__PURE__ */ c("input", {
									type: "file",
									accept: ".json",
									disabled: P,
									onChange: async (e) => {
										let t = e.currentTarget.files?.[0];
										if (e.currentTarget.value = "", !t) return;
										let n = U.current;
										try {
											if (t.size > 1048576) throw Error("Choose a JSON input of at most 1 MiB.");
											let e = new TextDecoder("utf-8", { fatal: !0 }).decode(await t.arrayBuffer());
											n === U.current && (L(e), z(null));
										} catch (e) {
											k(O(e));
										}
									}
								})]
							}),
							/* @__PURE__ */ c("button", {
								disabled: P || !A?.valid || S !== null,
								onClick: () => $("preview"),
								children: "Check input"
							}),
							R != null && /* @__PURE__ */ c("pre", { children: JSON.stringify(R, null, 2) })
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
								B === "admin" && /* @__PURE__ */ c("button", {
									disabled: P,
									onClick: () => $("publish"),
									children: "Publish this version"
								})
							] }) : /* @__PURE__ */ c("button", {
								disabled: P || S !== null || !A?.valid,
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
var $ = document.getElementById("workflow-workspace");
$ && r(/* @__PURE__ */ c(ae, {}), $);
