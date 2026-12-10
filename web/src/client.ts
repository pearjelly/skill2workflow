import { isRecord } from "./json-records.ts";
import type { components } from "./api.generated";

export type WorkspaceAccess = components["schemas"]["WorkspaceAccess"];
export type WorkspaceRole = WorkspaceAccess["role"] | null;

export type Validation = components["schemas"]["WorkflowValidation"];
export type ReleaseReview =
  components["schemas"]["WorkflowReleaseTargetReview010"];
export type RunDetail = components["schemas"]["RunDetail020"];
export type EventRecord = RunDetail["events"][number];
export type Snapshot = components["schemas"]["ControlSnapshot010"];
export type PublishedTopology = components["schemas"]["PublishedTopology"];
export type RunApproval = components["schemas"]["RunApproval"];
export type GateVote = components["schemas"]["GateVote"];
export type Job = components["schemas"]["Job"];

declare global {
  interface Window {
    skill2workflowEditorJson: {
      parseDraftJson(text: string): unknown;
      parseUniqueJson(
        text: string,
        check: (token: string) => void,
        unicode: boolean,
      ): unknown;
    };
  }
}

export async function request<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  return requestText<T>(
    path,
    body === undefined ? undefined : JSON.stringify(body),
    signal,
  );
}

type WorkflowRef = { id: string; version: string };

export function matchesWorkflow(actual: Partial<WorkflowRef> | undefined, wanted: WorkflowRef) {
  return !!actual && actual.id === wanted.id && actual.version === wanted.version;
}

export async function reviewedJob(id: string, operation: "resume" | "trigger", signal: AbortSignal, runId?: string) {
  const reply = await request<Job>("/api/v1/jobs/" + encodeURIComponent(id), undefined, signal);
  if (reply.job_id !== id || reply.operation !== operation || (runId !== undefined && reply.run_id !== runId))
    throw Error(operation === "trigger" ? "Unexpected trigger job." : "Unexpected job receipt.");
  return reply;
}

export function objectInput(text: string, label = "Trigger input"): string {
  const input = window.skill2workflowEditorJson.parseUniqueJson(
    text,
    (token) => {
      if (!Number.isFinite(Number(token)))
        throw new Error("Input numbers must be finite.");
    },
    true,
  );
  if (!isRecord(input))
    throw new Error(label + " must be a JSON object.");
  return text;
}

// Keep the user's JSON numeric tokens intact for backend integer and number contracts.
export function inputRequest<T>(
  path: string,
  fields: Record<string, unknown>,
  input: string,
  signal?: AbortSignal,
) {
  return objectRequest<T>(path, fields, "input", input, signal);
}

export function objectRequest<T>(
  path: string, fields: Record<string, unknown>, key: "input" | "form", value: string, signal?: AbortSignal,
) {
  const prefix = JSON.stringify(fields).slice(0, -1);
  return requestText<T>(
    path,
    prefix +
      (prefix === "{" ? "" : ",") +
      JSON.stringify(key) + ":" +
      objectInput(value, key === "form" ? "Approval form" : "Trigger input") +
      "}",
    signal,
  );
}

export class ServiceReplyError extends Error {
  status: number;
  constructor(status: number) { super(`Request failed (HTTP ${status}).`); this.status = status; }
}

async function requestText<T>(
  path: string,
  body?: string,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    cache: "no-store",
    credentials: "same-origin",
    redirect: "error",
    signal,
    ...(body === undefined
      ? {}
      : {
          headers: { "Content-Type": "application/json" },
          body,
        }),
  });
  if (!response.ok) {
    if (path === "/api/v1/skill-compiles" && response.status === 400) {
      const diagnostic = (await response.json().catch(() => ({}))).diagnostic;
      if (
        diagnostic?.schema_version ===
          "skill2workflow-skill-compile-diagnostic-0.6.0" &&
        typeof diagnostic.code === "string" &&
        /^[a-z_]{1,50}$/.test(diagnostic.code) &&
        (diagnostic.line === null ||
          (Number.isSafeInteger(diagnostic.line) &&
            diagnostic.line > 0 &&
            diagnostic.line <= 2097153))
      )
        throw new Error(
          diagnostic.code.replaceAll("_", " ") +
            (diagnostic.line ? " on line " + diagnostic.line : "") +
            ".",
        );
    }
    throw new ServiceReplyError(response.status);
  }
  return response.json();
}
export function downloadJson(name: string, data: unknown) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2) + "\n"], {
      type: "application/json",
    }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function message(error: unknown) {
  return error instanceof Error ? error.message : "Request failed.";
}
