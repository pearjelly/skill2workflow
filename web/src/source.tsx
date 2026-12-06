import { useMemo } from "preact/hooks";
import { parseDocument } from "./documents";
import { ActionButtons } from "./feedback";
import { message } from "./client";

export function JsonDraft({ value, draft, change, apply, report, source, busy }: {
  value: unknown;
  draft: string | null;
  change: (text: string | null) => void;
  apply: (parsed: unknown) => void;
  report: (error: string) => void;
  source?: boolean;
  busy?: boolean;
}) {
  const saved = useMemo(() => JSON.stringify(value, null, 2), [value]);
  const locked = draft === null || busy;
  function applyDraft() {
    try {
      apply(parseDocument(draft!));
      change(null);
    } catch (e) { report(message(e)); }
  }
  return <>
    <textarea aria-label={source ? "Workflow DSL source" : "Node JSON"}
      spellcheck={source ? false : undefined} disabled={busy}
      value={draft ?? saved} onInput={e => { change(e.currentTarget.value); report(""); }} />
    <div class="studio-viewbar">
      <ActionButtons disabled={locked} actions={[
        [source ? "Apply source" : "Apply", applyDraft],
        [source ? "Discard source edits" : "Discard", () => { change(null); report(""); }],
      ]} />
    </div>
  </>;
}
