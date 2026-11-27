import { useEffect, useRef } from "react";
import {
  ColorType, LineSeries, LineStyle, createChart, createSeriesMarkers, type IChartApi, type ISeriesApi, type Time,
} from "lightweight-charts";
import type { Replay } from "../api/types";
import { refitWhenShown } from "./chartUtils";

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** History up to the cutoff, each model's 10–90% fan and median, and the actual path after. */
export function ReplayChart({ replay, model }: { replay: Replay; model: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);

  useEffect(() => {
    const chart = createChart(ref.current!, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: cssVar("--surface") },
        textColor: cssVar("--text-muted"), fontFamily: cssVar("--font-sans") },
      grid: { vertLines: { color: cssVar("--grid") }, horzLines: { color: cssVar("--grid") } },
      rightPriceScale: { borderColor: cssVar("--border") },
      timeScale: { borderColor: cssVar("--border") },
    });
    chartRef.current = chart;
    const stop = refitWhenShown(chart, ref.current!);
    return () => { stop(); chart.remove(); chartRef.current = null; };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    const run = replay.runs.find((r) => r.model === model) ?? replay.runs[0];
    if (!chart || !run) return;
    const opts = { priceLineVisible: false, lastValueVisible: false };
    const series: ISeriesApi<"Line">[] = [];
    const add = (color: string, style: LineStyle, width: 1 | 2, data: { time: Time; value: number }[], title = "") => {
      const s = chart.addSeries(LineSeries, { ...opts, color, lineStyle: style, lineWidth: width, title });
      s.setData(data);
      series.push(s);
      return s;
    };
    const cut = { time: replay.cutoff as Time, value: replay.cutoff_price };
    const hist = add(cssVar("--text-muted"), LineStyle.Solid, 1,
      replay.history.map((h) => ({ time: h.session_date as Time, value: h.adj_close })));
    const pts = run.points;
    add(cssVar("--warn"), LineStyle.Dashed, 1, [cut, ...pts.map((p) => ({ time: p.session_date as Time, value: p.q90 }))], "90%");
    add(cssVar("--warn"), LineStyle.Dashed, 1, [cut, ...pts.map((p) => ({ time: p.session_date as Time, value: p.q10 }))], "10%");
    add(cssVar("--accent"), LineStyle.Solid, 2, [cut, ...pts.map((p) => ({ time: p.session_date as Time, value: p.q50 }))], "forecast");
    const actual = pts.filter((p) => p.actual != null);
    if (actual.length) {
      add(cssVar("--up"), LineStyle.Solid, 2, [cut, ...actual.map((p) => ({ time: p.session_date as Time, value: p.actual! }))], "actual");
    }
    const markers = createSeriesMarkers(hist, [{ time: replay.cutoff as Time, position: "aboveBar", shape: "arrowDown",
      color: cssVar("--text-muted"), text: "cutoff" }]);
    chart.timeScale().fitContent();
    return () => {
      if (chartRef.current !== chart) return;
      markers.detach();
      for (const s of series) chart.removeSeries(s);
    };
  }, [replay, model]);

  return <div ref={ref} className="chart chart-equity" role="img"
    aria-label={`${replay.symbol} forecast replay for ${replay.month} from cutoff ${replay.cutoff}`} />;
}
