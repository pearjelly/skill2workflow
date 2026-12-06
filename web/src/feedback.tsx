export function ErrorNotice({ error, review, label = "Refresh run" }: {
  error: string; review?: () => void; label?: string;
}) {
  if (!error) return null;
  return <p role="alert">{error}{review && <>{" "}<button type="button" onClick={review}>{label}</button></>}</p>;
}

type ButtonAction = readonly [label: string, run: () => void, disabled?: boolean];

/** Actions stay in document order. A pair can share a lock or keep dismissal available. */
export function ActionButtons({ actions, disabled }: { actions: (ButtonAction | false)[]; disabled?: boolean }) {
  return <>{actions.map((action, i) => {
    if (!action) return null;
    const [label, run, locked = disabled] = action;
    return <button key={i} disabled={locked} onClick={run}>{label}</button>;
  })}</>;
}
