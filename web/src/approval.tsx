import { useAction } from "./use-action";
import { useRef, useState } from "preact/hooks";
import { message, objectRequest, request, ServiceReplyError, type GateVote, type Job, type PublishedTopology } from "./client";
import { useReads } from "./use-reads";
import { Select } from "./select";

type Schema = {
  type?: string;
  title?: string;
  properties?: Record<string, Schema>;
  required?: string[];
  enum?: unknown[];
};
export function Approval({
  runId,
  sequence,
  votesRecorded,
  node,
  onDecided,
}: {
  runId: string;
  sequence: number;
  votesRecorded: number;
  node: PublishedTopology["nodes"][number];
  onDecided(): void;
}) {
  const schema = node.form_schema as Schema | undefined;
  // The browser owns caret and keystrokes. null identifies the raw JSON editor, never a schema key.
  const fields = useRef(new Map<string | null, string>());
  const { busy, error, setError, perform } = useAction();
  const [job, setJob] = useState<Job | null>(null);
  const [attempted, setAttempted] = useState(false);
  const [raw, setRaw] = useState<string | null>(null);
  const [ballot, setBallot] = useState<GateVote | null>(null);
  const quorum = node.quorum;
  useReads([runId, sequence, votesRecorded, !!quorum], setError, (signal, receive) => {
    if (!quorum) return;
    receive(request<GateVote>(`/api/v1/runs/${encodeURIComponent(runId)}/approval-votes/${sequence}`, undefined, signal), vote => {
      if (vote.run_id !== runId || vote.waiting_event_sequence !== sequence) throw Error("Unexpected vote receipt.");
      setBallot(vote);
    });
  });
  function formText(requireFields: boolean) {
    if (raw !== null) return fields.current.get(null) ?? raw;
    const pairs: string[] = [];
    for (const [key, field] of Object.entries(schema?.properties || {})) {
      const text = fields.current.get(key);
      if (text === undefined || (text === "" && field.type !== "string")) {
        if (requireFields && schema?.required?.includes(key)) throw Error("Complete the required field " + key + ".");
      } else {
        const value = field.type === "string" ? JSON.stringify(text) : text;
        pairs.push(JSON.stringify(key) + ":" + value);
      }
    }
    return "{" + pairs.join(",") + "}";
  }
  function decide(approved: boolean) {
    if (job || attempted) return;
    return perform(async () => {
      setError("");
      const path = "/api/v1/runs/" + encodeURIComponent(runId) + "/resume?wait_ms=3000";
      const guard = { approved, expected_waiting_sequence: sequence };
      type Receipt = Job | { approved: boolean; run_id: string };
      const pending = schema ? objectRequest<Receipt>(path, guard, "form", formText(true))
                             : request<Receipt>(path, guard);
      setAttempted(true);
      const receipt = await pending;
      if (receipt.run_id !== runId)
        throw new Error(
          "Unexpected approval receipt. Refresh the run before retrying.",
        );
      if ("job_id" in receipt) setJob(receipt);
      else if (receipt.approved === approved) onDecided();
      else
        throw new Error(
          "Decision unconfirmed. Refresh the run before retrying.",
        );
    }, e => {
      if (e instanceof ServiceReplyError && [400, 422].includes(e.status)) setAttempted(false);
      setError(message(e));
    });
  }
  function checkJob() {
    if (!job) return;
    return perform(async () => {
      const next = await request<Job>(
        "/api/v1/jobs/" + encodeURIComponent(job.job_id),
      );
      if (next.job_id !== job.job_id || next.run_id !== runId)
        throw new Error("Unexpected job receipt.");
      if (next.status === "succeeded") onDecided();
      else {
        setJob(next);
        if (next.error) setError(next.error.message);
      }
    });
  }
  const progress = quorum && <p>{votesRecorded} of {quorum.required} approvals recorded.</p>;
  if (quorum && (!ballot || ballot.recorded_approved !== null || !quorum.approvers.includes(ballot.actor_id))) {
    const notice = !ballot ? "Checking your vote…"
      : ballot.recorded_approved !== null ? (ballot.recorded_approved ? "Your approval is recorded." : "Your rejection is recorded.")
      : "This gate is assigned to other approvers.";
    return <section class="studio-approval"><h3>{node.title}</h3>{progress}
      {error ? <p role="alert">{error} <button onClick={onDecided}>Refresh run</button></p> : <p>{notice}</p>}
    </section>;
  }
  function rememberInput(event: Event) {
    const field = event.target as HTMLInputElement;
    fields.current.set(field.dataset.approvalField ?? null, field.value);
  }
  const locked = busy || attempted || !!job;
  return (
    <form class="studio-approval" onInput={rememberInput} onChange={rememberInput}
      onSubmit={(e) => {
        e.preventDefault();
        decide((e.submitter as HTMLButtonElement)?.value !== "reject");
      }}
    >
      <h3>{node.title}</h3>
      {progress}
      {schema && raw === null && <button type="button" disabled={locked}
        onClick={() => setRaw(formText(false))}>Edit form as JSON</button>}
      {raw !== null && <label>Approval form JSON<textarea defaultValue={fields.current.get(null) ?? raw}
        disabled={locked} /></label>}
      {raw === null && Object.entries(schema?.properties || {}).map(([key, field]) => {
        const options =
          field.type === "boolean"
            ? ["true", "false"]
            : field.enum?.map((x) =>
                typeof x === "string" ? x : JSON.stringify(x),
              );
        const common = {
          "aria-label": field.title || key,
          "data-approval-field": key,
          defaultValue: fields.current.get(key) ?? "",
          required: field.type !== "string" && schema?.required?.includes(key),
          disabled: locked,
        };
        const numeric = field.type === "integer" || field.type === "number";
        return <label key={key}>{field.title || key}
          {options ? <Select {...common} placeholder="Choose" options={options} />
            : field.type === "object" || field.type === "array" ? <textarea {...common} />
            : numeric ? <input {...common} type="number" step={field.type === "integer" ? "1" : "any"} />
            : <input {...common} type="text" />}
        </label>;
      })}
      <div class="studio-viewbar">
        {["Approve", "Reject"].map(label => <button key={label} disabled={locked}
          type="submit" value={label.toLowerCase()}>{label}</button>)}
      </div>
      {job && (
        <p>
          {job.status} · {job.job_id}{" "}
          <button type="button" disabled={busy} onClick={checkJob}>
            Check decision
          </button>
        </p>
      )}
      {error && (
        <p role="alert">
          {error}{" "}
          {attempted && (
            <button type="button" onClick={onDecided}>
              Review current run
            </button>
          )}
        </p>
      )}
    </form>
  );
}
