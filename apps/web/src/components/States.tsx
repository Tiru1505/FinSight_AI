import type { ApiError } from "../api/client";

export function ErrorState({ error, onRetry, title = "Couldn't load data" }:
  { error: ApiError; onRetry?: () => void; title?: string }) {
  return (
    <div className="state state-error" role="alert">
      <strong>{title}</strong>
      <p>{error.message}</p>
      <p className="muted small">
        code <code>{error.code}</code>{error.status ? ` · HTTP ${error.status}` : ""}
        {error.requestId ? ` · request ${error.requestId}` : ""}
      </p>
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
