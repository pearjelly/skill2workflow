import { useState } from "preact/hooks";
import { parseDocument, renderableWorkflow } from "./documents";
import { message } from "./client";
import type { Workflow } from "./topology";
export function Source({
  workflow,
  onEdit,
  onPending,
}: {
  workflow: Workflow;
  onEdit: (value: Workflow) => void;
  onPending: (pending: boolean) => void;
}) {
  const [source, setSource] = useState<string | null>(null),
    [error, setError] = useState("");
  function update(value: string | null) {
    setSource(value);
    setError("");
    onPending(value !== null);
  }
  function apply() {
    try {
      const next = renderableWorkflow(parseDocument(source!));
      onEdit(next);
      update(null);
    } catch (e) {
      setError(message(e));
    }
  }
  return (
    <section class="studio-source">
      <h2>Workflow DSL</h2>
      <textarea
        aria-label="Workflow DSL source"
        spellcheck={false}
        value={source ?? JSON.stringify(workflow, null, 2)}
        onInput={(e) => update(e.currentTarget.value)}
      />
      <div class="studio-viewbar">
        <button disabled={source === null} onClick={apply}>
          Apply source
        </button>
        <button disabled={source === null} onClick={() => update(null)}>
          Discard source edits
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
