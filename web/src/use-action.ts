import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { message } from "./client";

/** Each admitted action owns its result, error and busy state until it finishes or is cleared. */
export function useAction() {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => active.current?.abort(), []);
  function clear() {
    active.current?.abort();
    active.current = null;
    setBusy(false);
    setError("");
  }
  async function perform(work: (signal: AbortSignal) => Promise<void>, reject = (cause: unknown) => setError(message(cause))) {
    if (active.current) return;
    const owner = new AbortController();
    active.current = owner;
    setBusy(true);
    try {
      await work(owner.signal);
    } catch (cause) {
      if (!owner.signal.aborted) reject(cause);
    } finally {
      if (!owner.signal.aborted) {
        active.current = null;
        setBusy(false);
      }
    }
  }
  function read<T>(load: (signal: AbortSignal) => Promise<T>, apply: (value: T) => void, reject?: (cause: unknown) => void) {
    return perform(async signal => {
      const result = await load(signal);
      if (!signal.aborted) apply(result);
    }, reject);
  }
  return { busy, error, setError, perform, read, clear };
}
