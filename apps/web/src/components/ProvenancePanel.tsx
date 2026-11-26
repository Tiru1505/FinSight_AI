import type { MarketData } from "../api/types";
import { formatDateTimeUtc, formatSession } from "../format";

export function ProvenancePanel({ data }: { data: MarketData }) {
  const { instrument, snapshots } = data;
  const f = instrument.freshness;
  const splits = data.bars.filter((b) => b.stock_splits);
  const dividends = data.bars.filter((b) => b.dividends).length;
  return (
    <section className="card provenance" aria-labelledby="prov-title">
      <h2 id="prov-title">Data source & freshness</h2>
      <dl className="facts">
        <div><dt>Provider</dt><dd>{f.provider ?? "n/a"}</dd></div>
        <div><dt>Latest stored session</dt><dd>{formatSession(f.last_session)} <span className="muted">({instrument.timezone})</span></dd></div>
        <div><dt>Freshness</dt><dd>{f.sessions_behind_note ?? "n/a"}</dd></div>
        <div><dt>Downloaded</dt><dd>{formatDateTimeUtc(f.downloaded_at)}</dd></div>
        <div><dt>Corporate actions in view</dt><dd>
          {splits.length ? splits.map((s) => `split ${s.stock_splits}:1 on ${formatSession(s.session_date)}`).join(", ") : "no splits"}
          {` · ${dividends} dividend${dividends === 1 ? "" : "s"}`}
        </dd></div>
      </dl>
      <details>
        <summary>Snapshots behind these bars ({snapshots.length})</summary>
        <ul className="snapshots">
          {snapshots.map((s) => (
            <li key={s.id}>
              <code>{s.raw_path}</code>
              <span className="muted"> · {s.row_count} rows · {s.transform_version} · sha256 {s.raw_sha256.slice(0, 12)}…</span>
            </li>
          ))}
        </ul>
      </details>
      <ul className="caveats">
        {data.caveats.map((c) => <li key={c}>{c}</li>)}
      </ul>
    </section>
  );
}
