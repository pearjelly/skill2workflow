import { useEffect, useState } from "preact/hooks";
import { message, objectRequest, request, ServiceReplyError, type GateVote, type Job, type PublishedTopology } from "./client";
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
  const [fields, setFields] = useState<Record<string, string>>(Object.create(null));
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [job, setJob] = useState<Job | null>(null);
  const [attempted, setAttempted] = useState(false);
  const [raw, setRaw] = useState<string | null>(null);
  const [ballot, setBallot] = useState<GateVote | null>(null);
  const quorum = node.quorum;
  useEffect(() => {
    if (!quorum) return;
    const abort = new AbortController();
    request<GateVote>(`/api/v1/runs/${encodeURIComponent(runId)}/approval-votes/${sequence}`, undefined, abort.signal)
      .then((vote) => {
        if (vote.run_id !== runId || vote.waiting_event_sequence !== sequence) throw Error("Unexpected vote receipt.");
        if (!abort.signal.aborted) setBallot(vote);
      })
      .catch((e) => { if (!abort.signal.aborted) setError(message(e)); });
    return () => abort.abort();
  }, [runId, sequence, votesRecorded, !!quorum]);
  function formText(requireFields: boolean) {
    const pairs: string[] = [];
    for (const [key, field] of Object.entries(schema?.properties || {})) {
      if (!Object.hasOwn(fields, key) || (fields[key] === "" && field.type !== "string")) {
        if (requireFields && schema?.required?.includes(key)) throw Error("Complete the required field " + key + ".");
      } else {
        const value = field.type === "string" ? JSON.stringify(fields[key]) : fields[key];
        pairs.push(JSON.stringify(key) + ":" + value);
      }
    }
    return "{" + pairs.join(",") + "}";
  }
  async function decide(approved: boolean) {
    if (busy || job || attempted) return;
    setError("");
    setBusy(true);
    try {
      const path = "/api/v1/runs/" + encodeURIComponent(runId) + "/resume?wait_ms=3000";
      const guard = { approved, expected_waiting_sequence: sequence };
      type Receipt = Job | { approved: boolean; run_id: string };
      const pending = schema ? objectRequest<Receipt>(path, guard, "form", raw ?? formText(true))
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
    } catch (e) {
      if (e instanceof ServiceReplyError && [400, 422].includes(e.status)) setAttempted(false);
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function checkJob() {
    if (!job || busy) return;
    setBusy(true);
    try {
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
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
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
  return (
    <form
      class="studio-approval"
      onSubmit={(e) => {
        e.preventDefault();
        decide((e.submitter as HTMLButtonElement)?.value !== "reject");
      }}
    >
      <h3>{node.title}</h3>
      {progress}
      {schema && raw === null && <button type="button" disabled={busy || attempted}
        onClick={() => setRaw(formText(false))}>Edit form as JSON</button>}
      {raw !== null && <label>Approval form JSON<textarea value={raw} disabled={busy || attempted}
        onInput={(event) => setRaw(event.currentTarget.value)} /></label>}
      {raw === null && Object.entries(schema?.properties || {}).map(([key, field]) => {
        const options =
          field.type === "boolean"
            ? ["true", "false"]
            : field.enum?.map((x) =>
                typeof x === "string" ? x : JSON.stringify(x),
              );
        const common = {
          "aria-label": field.title || key,
          value: Object.hasOwn(fields, key) ? fields[key] : "",
          required: field.type !== "string" && schema?.required?.includes(key),
          disabled: busy || attempted || !!job,
        };
        const change = (value: string) =>
          setFields({ ...fields, [key]: value });
        return (
          <label key={key}>
            {field.title || key}
            {options ? (
              <select
                {...common}
                onChange={(e) => change(e.currentTarget.value)}
              >
                <option value="">Choose</option>
                {options.map((value) => (
                  <option key={value}>{value}</option>
                ))}
              </select>
            ) : ["object", "array"].includes(field.type || "") ? (
              <textarea
                {...common}
                onInput={(e) => change(e.currentTarget.value)}
              />
            ) : ["integer", "number"].includes(field.type || "") ? (
              <input
                {...common}
                type="number"
                step={field.type === "integer" ? "1" : "any"}
                onInput={(e) => change(e.currentTarget.value)}
              />
            ) : (
              <input
                {...common}
                type="text"
                onInput={(e) => change(e.currentTarget.value)}
              />
            )}
          </label>
        );
      })}
      <div class="studio-viewbar">
        <button
          disabled={busy || attempted || !!job}
          type="submit"
          value="approve"
        >
          Approve
        </button>
        <button
          disabled={busy || attempted || !!job}
          type="submit"
          value="reject"
        >
          Reject
        </button>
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
