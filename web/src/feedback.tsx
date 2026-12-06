export function ErrorNotice({ error, review, label = "Refresh run" }: {
  error: string; review?: () => void; label?: string;
}) {
  if (!error) return null;
  return <p role="alert">{error}{review && <>{" "}<button type="button" onClick={review}>{label}</button></>}</p>;
}
