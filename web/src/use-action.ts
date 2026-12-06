import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { message } from "./client";

/** Admit one user action until its request and response handling finish. */
export function useAction() {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const active = useRef(false);
  const [controller] = useState(() => new AbortController());
  const { signal } = controller;
  useLayoutEffect(() => () => controller.abort(), [controller]);
  async function perform(work: () => Promise<void>, reject = (cause: unknown) => setError(message(cause))) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    try {
      await work();
    } catch (cause) {
      if (!signal.aborted) reject(cause);
    } finally {
      active.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }
  return { busy, error, setError, perform, signal };
}
