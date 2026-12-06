import { useEffect } from "preact/hooks";
import { message } from "./client";

type Receive = <T>(pending: Promise<T>, apply: (value: T) => void | Promise<void>) => void;

/** Only the active view may display the result or error from one of its reads. */
export function useReads(keys: readonly unknown[], fail: (error: string) => void,
  start: (signal: AbortSignal, receive: Receive) => void | (() => void)) {
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const cleanup = start(signal, (pending, apply) => {
      pending.then(value => { if (!signal.aborted) return apply(value); })
        .catch(error => { if (!signal.aborted) fail(message(error)); });
    });
    return () => { controller.abort(); cleanup?.(); };
  }, keys);
}
