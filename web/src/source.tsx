import { useMemo, useState, useRef } from "preact/hooks";
import { parseDocument } from "./documents";
import { ActionButtons } from "./feedback";
import { message } from "./client";

/** Native text edits already appear in the field. Render when ownership changes or new text arrives from a file. */
export function useTextBuffer<T extends string | null>(initial: T) {
  const text = useRef(initial);
  const [, redraw] = useState(0);
  function change(next: T, external = false) {
    if (next === text.current) return;
    const changedOwner = (next === null) !== (text.current === null);
    text.current = next;
    if (external || changedOwner) redraw(n => n + 1);
  }
  return [text, change] as const;
}

export function JsonDraft({ value, draft, change, apply, report, source, busy }: {
  value: unknown;
  draft: { readonly current: string | null };
  change: (text: string | null) => void;
  apply: (parsed: unknown) => void;
  report: (error: string) => void;
  source?: boolean;
  busy?: boolean;
}) {
  const saved = useMemo(() => JSON.stringify(value, null, 2), [value]);
  const locked = draft.current === null || busy;
  function applyDraft() {
    try {
      apply(parseDocument(draft.current!));
      change(null);
    } catch (e) { report(message(e)); }
  }
  return <>
    <textarea aria-label={source ? "Workflow DSL source" : "Node JSON"}
      spellcheck={source ? false : undefined} disabled={busy}
      value={draft.current ?? saved} onInput={e => { change(e.currentTarget.value); report(""); }} />
    <div class="studio-viewbar">
      <ActionButtons disabled={locked} actions={[
        [source ? "Apply source" : "Apply", applyDraft],
        [source ? "Discard source edits" : "Discard", () => { change(null); report(""); }],
      ]} />
    </div>
  </>;
}
