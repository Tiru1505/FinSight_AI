import { useEffect, useRef } from "react";
import { ColorType, LineSeries, LineStyle, createChart, type IChartApi, type Time } from "lightweight-charts";
import type { Prediction } from "../api/types";
import { refitWhenShown } from "./chartUtils";

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

const bp = (v: number | null) => (v == null ? null : v * 1e4);

/** Actual next-session return vs the model's point forecast and 80% interval, in basis points.
 *  Plotted at the cutoff session (when the forecast was made). */
export function ForecastChart({ predictions, label }: { predictions: Prediction[]; label: string }) {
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
      localization: { priceFormatter: (p: number) => `${p.toFixed(0)} bp` },
    });
    chartRef.current = chart;
    const stopRefit = refitWhenShown(chart, ref.current!);
    return () => { stopRefit(); chart.remove(); chartRef.current = null; };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const line = (color: string, style = LineStyle.Solid, width: 1 | 2 = 1) =>
      chart.addSeries(LineSeries, { color, lineStyle: style, lineWidth: width, priceLineVisible: false,
        lastValueVisible: false });
    const actual = line(cssVar("--series-actual"));
    const lo = line(cssVar("--warn"), LineStyle.Dashed);
    const hi = line(cssVar("--warn"), LineStyle.Dashed);
    const point = line(cssVar("--accent"), LineStyle.Solid, 2);
    const pts = (key: "y_true" | "y_pred" | "q10" | "q90") => predictions.map((p) => {
      const v = bp(p[key]);
      return v == null ? { time: p.session_date as Time } : { time: p.session_date as Time, value: v };
    });
    actual.setData(pts("y_true"));
    lo.setData(pts("q10"));
    hi.setData(pts("q90"));
    point.setData(pts("y_pred"));
    chart.timeScale().fitContent();
    return () => {
      if (chartRef.current !== chart) return;
      for (const s of [actual, lo, hi, point]) chart.removeSeries(s);
    };
  }, [predictions]);

  return <div ref={ref} className="chart chart-small" role="img" aria-label={label} />;
}
