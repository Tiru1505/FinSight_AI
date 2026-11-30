import type { ApiError } from "../api/client";

export function ErrorState({ error, onRetry, title = "Couldn't load data" }:
  { error: ApiError; onRetry?: () => void; title?: string }) {
  return (
    <div className="state state-error" role="alert">
      <strong>{title}</strong>
      <p>{error.message}</p>
      {error.requestId && <p className="muted small">Reference for support: <code>{error.requestId}</code></p>}
      {onRetry && <button className="btn" onClick={onRetry}>Try again</button>}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="state state-empty">
      <strong>{title}</strong>
      <div className="muted">{children}</div>
    </div>
  );
}

export function Loading({ label }: { label: string }) {
  return <div className="state state-loading" aria-busy="true" aria-live="polite"><span className="spinner" />{label}</div>;
}
