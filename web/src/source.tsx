import { useMemo } from "preact/hooks";
import { parseDocument } from "./documents";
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
  return <>
    <textarea aria-label={source ? "Workflow DSL source" : "Node JSON"}
      spellcheck={source ? false : undefined} disabled={busy}
      value={draft ?? saved} onInput={e => { change(e.currentTarget.value); report(""); }} />
    <div class="studio-viewbar">
      <button disabled={locked} onClick={() => {
        try {
          apply(parseDocument(draft!));
          change(null);
        } catch (e) { report(message(e)); }
      }}>{source ? "Apply source" : "Apply"}</button>
      <button disabled={locked} onClick={() => { change(null); report(""); }}>
        {source ? "Discard source edits" : "Discard"}
      </button>
    </div>
  </>;
}
