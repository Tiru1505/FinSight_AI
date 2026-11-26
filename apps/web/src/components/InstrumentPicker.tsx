import type { Instrument, Market } from "../api/types";
import { formatSession } from "../format";

interface Props {
  instruments: Instrument[];
  market: Market;
  selected: string | null;
  onMarket: (m: Market) => void;
  onSelect: (symbol: string) => void;
}

const MARKETS: { id: Market; label: string }[] = [
  { id: "india", label: "India · NSE" },
  { id: "usa", label: "United States" },
];

export function InstrumentPicker({ instruments, market, selected, onMarket, onSelect }: Props) {
  const visible = instruments.filter((i) => i.market === market);
  return (
    <nav className="picker" aria-label="Instruments">
      <div className="segmented" role="tablist" aria-label="Market">
        {MARKETS.map((m) => (
          <button key={m.id} role="tab" aria-selected={market === m.id}
            className={market === m.id ? "active" : ""} onClick={() => onMarket(m.id)}>
            {m.label}
          </button>
        ))}
      </div>
      <ul className="instrument-list">
        {visible.map((i) => {
          const empty = i.coverage.bar_count === 0;
          return (
            <li key={i.symbol}>
              <button className={`instrument ${selected === i.symbol ? "selected" : ""}`}
                aria-current={selected === i.symbol ? "true" : undefined}
                onClick={() => onSelect(i.symbol)}>
                <span className="instrument-top">
                  <span className="symbol">{i.symbol}</span>
                  {i.kind === "index" && <span className="tag">Index</span>}
                </span>
                <span className="instrument-meta">
                  {empty ? "No stored data" : `${i.coverage.bar_count.toLocaleString()} sessions · to ${formatSession(i.coverage.last_session)}`}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
