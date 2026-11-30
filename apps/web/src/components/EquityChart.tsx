import { useEffect, useRef } from "react";
import {
  ColorType, LineSeries, LineStyle, createChart, type IChartApi, type ISeriesApi, type Time,
} from "lightweight-charts";
import type { BacktestPoint } from "../api/types";
import { refitWhenShown } from "./chartUtils";

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** Strategy vs buy-and-hold equity, both rebased to 100, with drawdown (%) in a second pane. */
export function EquityChart({ strategy, benchmark, label, names = ["strategy", "buy & hold"] }:
  { strategy: BacktestPoint[]; benchmark: BacktestPoint[] | null; label: string; names?: [string, string] }) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);

  useEffect(() => {
    const chart = createChart(ref.current!, {
      autoSize: true,
      handleScroll: { mouseWheel: false, vertTouchDrag: false },
      handleScale: { mouseWheel: false },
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
    if (!chart || !strategy.length) return;
    const rebase = (pts: BacktestPoint[]) => {
      const base = pts[0]!.equity;
      return pts.map((p) => ({ time: p.session_date as Time, value: (p.equity / base) * 100 }));
    };
    const series: ISeriesApi<"Line">[] = [];
    if (benchmark?.length) {
      const b = chart.addSeries(LineSeries, { color: cssVar("--series-actual"), lineWidth: 1, lineStyle: LineStyle.Dashed,
        priceLineVisible: false, lastValueVisible: false, title: names[1] }, 0);
      b.setData(rebase(benchmark));
      series.push(b);
    }
    const s = chart.addSeries(LineSeries, { color: cssVar("--accent"), lineWidth: 2, priceLineVisible: false,
      title: names[0] }, 0);
    s.setData(rebase(strategy));
    series.push(s);
    const dd = chart.addSeries(LineSeries, { color: cssVar("--down"), lineWidth: 1, priceLineVisible: false,
      priceFormat: { type: "custom", formatter: (v: number) => `${v.toFixed(0)}%` } }, 1);
    dd.setData(strategy.map((p) => ({ time: p.session_date as Time, value: p.drawdown * 100 })));
    series.push(dd);
    chart.panes()[1]?.setHeight(80);
    chart.timeScale().fitContent();
    return () => {
      if (chartRef.current !== chart) return;
      for (const x of series) chart.removeSeries(x);
    };
  }, [strategy, benchmark, names[0], names[1]]);

  return <div ref={ref} className="chart chart-equity" role="img" aria-label={label} />;
}
