import { useState } from "react";
import { ApiError, api } from "../api/client";
import type { AssistantResult, ResearchDocument } from "../api/types";
import { useApi } from "../api/useApi";
import { useAuth } from "../auth";
import { formatSession } from "../format";
import { ErrorState, Loading } from "./States";

const KIND: Record<string, { label: string; cls: string; title: string }> = {
  document: { label: "Document", cls: "kind-doc", title: "Stated in an ingested document" },
  app_data: { label: "FinSight data", cls: "kind-data", title: "From FinSight's own stored prices, forecasts or backtests" },
  general: { label: "General", cls: "kind-general", title: "General explanation, not a sourced fact" },
  unsupported: { label: "Unsupported", cls: "kind-bad", title: "No valid citation: treat with caution" },
};

function Answer({ r, simple }: { r: AssistantResult; simple: boolean }) {
  return (
    <div className="answer">
      <p className="answer-summary">{r.answer.summary}</p>
      <ul className="claims">
        {r.answer.claims.map((c, i) => {
          const k = KIND[c.kind] ?? KIND.general!;
          return (
            <li key={i}>
              <span className={`kind ${k.cls}`} title={k.title}>{k.label}</span>
              <span>{c.text}</span>
              {c.citations.map((x) => <a key={x} className="cite" href={`#src-${r.id}-${x}`}>[{x}]</a>)}
            </li>
          );
        })}
      </ul>
      {r.answer.evidence_gaps.length > 0 && (
        <div className="gaps" role="note"><strong>Evidence gaps</strong>
          <ul>{r.answer.evidence_gaps.map((g) => <li key={g}>{g}</li>)}</ul></div>
      )}
      {(r.warnings.length > 0 || r.answer.caveats.length > 0) && (
        <ul className="warn-list small">{[...r.warnings, ...r.answer.caveats].map((w) => <li key={w}>{w}</li>)}</ul>
      )}
      <details open={!simple && r.sources.length > 0}>
        <summary>{simple ? `Where this came from (${r.sources.length + r.app_data.length})` : `Sources (${r.sources.length} passages, ${r.app_data.length} app-data facts)`}</summary>
        <ol className="sources">
          {r.sources.map((s) => (
            <li key={s.label} id={`src-${r.id}-${s.label}`} className={s.cited ? "cited" : ""}>
              <strong>[{s.label}] {s.url ? <a href={s.url} target="_blank" rel="noreferrer noopener">{s.title}</a> : s.title}</strong>
              <span className="muted small"> · {s.publisher ?? "unknown publisher"} · {s.published_date ? formatSession(s.published_date) : "undated"}
                {s.page ? ` · p.${s.page}` : ""}{s.cited ? " · cited" : ""}{s.suspicious ? " · ⚠ instruction-like text" : ""}</span>
              <blockquote>{s.snippet}{s.snippet.length >= 400 ? "…" : ""}</blockquote>
            </li>
          ))}
          {r.app_data.map((f) => (
            <li key={f.label} id={`src-${r.id}-${f.label}`} className={f.cited ? "cited" : ""}>
              <strong>[{f.label}] App data · {f.tool.replace("_", " ")} · {f.symbol}</strong>
              <blockquote>{f.summary}</blockquote>
            </li>
          ))}
        </ol>
      </details>
      {simple ? <p className="muted small">{r.disclaimer}</p> : <p className="muted small">{r.provider === "mock" ? "Offline mock answer" : `${r.model}`} · embeddings {r.embedding_model} ·
        {` ${Math.round(r.latency_ms)} ms · `}{r.disclaimer}</p>}
    </div>
  );
}

function Documents({ symbol }: { symbol: string }) {
  const { isAdmin } = useAuth();
  const [state, reload] = useApi((s) => api.documents(symbol, s), [symbol]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const upload = async (form: HTMLFormElement) => {
    setBusy(true);
    setError(null);
    try {
      await api.uploadDocument(new FormData(form));
      form.reset();
      reload();
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setBusy(false);
    }
  };
  const remove = async (d: ResearchDocument) => {
    if (!window.confirm(`Delete "${d.title}" and its search index? This cannot be undone.`)) return;
    try { await api.deleteDocument(d.source_id); reload(); } catch (e) { setError(e as ApiError); }
  };

  return (
    <details className="docs">
      <summary>Documents for {symbol} ({state.status === "success" ? state.data.items.length : "…"})</summary>
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} />}
      {state.status === "success" && (
        <ul className="doc-list">
          {state.data.items.length === 0 && <li className="muted small">No documents yet. Upload a filing, report or article you're allowed to use.</li>}
          {state.data.items.map((d) => (
            <li key={d.source_id}>
              <span><strong>{d.title}</strong> <span className="muted small">· {d.publisher ?? "unknown"} ·
                {d.published_date ? ` ${formatSession(d.published_date)}` : " undated"} · {d.chunk_count} chunks
                {d.flags.length ? " · ⚠ flagged text" : ""}</span></span>
              {isAdmin && <button className="link small" onClick={() => remove(d)}>Delete</button>}
            </li>
          ))}
        </ul>
      )}
      {isAdmin ? <form className="upload-form" onSubmit={(e) => { e.preventDefault(); void upload(e.currentTarget); }}>
        <label>File (PDF, TXT, MD, HTML)<input name="file" type="file" accept=".pdf,.txt,.md,.html,.htm" required /></label>
        <label>Source ID<input name="source_id" required pattern="[A-Za-z0-9._\-]{1,128}" placeholder="infy-q2-fy27" /></label>
        <label>Title<input name="title" required maxLength={512} /></label>
        <label>Publisher<input name="publisher" maxLength={256} /></label>
        <label>Published<input name="published_date" type="date" /></label>
        <label>Link (optional)<input name="url" type="url" /></label>
        <label className="wide">Source and usage rights<input name="license_note" required minLength={3}
          placeholder="e.g. Company press release, public; personal research use" /></label>
        <input type="hidden" name="symbols" value={symbol} />
        <button className="btn btn-small" type="submit" disabled={busy}>{busy ? "Indexing…" : "Add document"}</button>
        {error && <span className="small bad-text" role="alert">{error.message}</span>}
      </form> : <p className="muted small">Only admins can add or delete documents.</p>}
    </details>
  );
}

/** `simple` is the everyday version: no provider details and no document management. */
export function AssistantPanel({ symbol, name, simple = false }: { symbol: string; name: string; simple?: boolean }) {
  const [status] = useApi((s) => api.assistantStatus(s), []);
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<AssistantResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const ask = async (text = question) => {
    if (!text.trim() || busy) return;
    setQuestion(text);
    setBusy(true);
    setError(null);
    try {
      setResult(await api.ask(text, [symbol]));
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setBusy(false);
    }
  };

  const st = status.status === "success" ? status.data : null;
  return (
    <section className="card assistant" aria-labelledby="as-title">
      <div className="card-head">
        <h2 id="as-title">{simple ? `Ask about ${name}` : "Research assistant"}</h2>
        {st && !simple && <span className="muted small">{st.provider === "gemini" ? `Gemini · ${st.model}` :
          st.provider === "mock" ? "Offline mode" : "Unavailable"} · {st.documents} document(s)</span>}
      </div>
      {simple && <p className="muted">Answers use FinSight's own data and the reports added by an admin, and show where each point came from.</p>}
      {simple && st?.provider === "mock" && <p className="notice">Basic mode: answers are short quotes rather than full explanations.</p>}
      {st && !simple && st.provider === "mock" && (
        <p className="small warn-note" role="note">
          Offline mode: no Gemini API key is set, so answers are extractive quotes from your documents and search is
          keyword-based. Add <code>GEMINI_API_KEY</code> to <code>.env</code> and restart the API for full answers.
        </p>
      )}
      {st && st.vector_store !== "ok" && <p className="small bad-text" role="alert">{simple ? "The assistant is unavailable right now." : st.vector_store}</p>}
      <form className="ask-form" onSubmit={(e) => { e.preventDefault(); void ask(); }}>
        <label className="sr-only" htmlFor="ask-input">Your question</label>
        <textarea id="ask-input" value={question} maxLength={1000} rows={2} required
          placeholder={`Type a question about ${name}`}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void ask(); } }} />
        <button className="btn btn-small" type="submit" disabled={busy || !question.trim()}>{busy ? "Thinking…" : "Ask"}</button>
      </form>
      {simple && !result && !busy && <div className="chips">
        {[`How has ${name} done recently?`, `How risky has ${name} been?`, `Can ${name} be predicted?`].map((q) =>
          <button key={q} className="chip" onClick={() => void ask(q)}>{q}</button>)}</div>}
      {busy && <Loading label="Looking through the sources…" />}
      {error && <ErrorState error={error} title="The assistant could not answer" />}
      {result && !busy && <Answer r={result} simple={simple} />}
      {!simple && <Documents symbol={symbol} />}
    </section>
  );
}
