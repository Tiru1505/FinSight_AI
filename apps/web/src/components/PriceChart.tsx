import { useEffect, useRef } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type SeriesMarker,
  type Time,
} from "lightweight-charts";
import type { Bar } from "../api/types";
import { refitWhenShown } from "./chartUtils";

export type PriceView = "raw" | "adjusted" | "close";

interface Props {
  bars: Bar[];
  view: PriceView;
  showVolume: boolean;
  label: string;
}

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function themeOptions() {
  return {
    layout: {
      background: { type: ColorType.Solid, color: cssVar("--surface") },
      textColor: cssVar("--text-muted"),
      fontFamily: cssVar("--font-sans"),
      attributionLogo: true,
    },
    grid: {
      vertLines: { color: cssVar("--grid") },
      horzLines: { color: cssVar("--grid") },
    },
    rightPriceScale: { borderColor: cssVar("--border") },
    timeScale: { borderColor: cssVar("--border") },
  };
}

/**
 * Lightweight Charts v5. The chart is created once per mount and destroyed on unmount.
 * Data and series are rebuilt when bars/view change. Session dates are passed as
 * 'YYYY-MM-DD' business days, so no timezone shifting happens in the browser.
 */
export function PriceChart({ bars, view, showVolume, label }: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);

  useEffect(() => {
    const el = containerRef.current!;
    const chart = createChart(el, {
      autoSize: true,
      // The wheel scrolls the page, not the chart.
      handleScroll: { mouseWheel: false, vertTouchDrag: false },
      handleScale: { mouseWheel: false },
      crosshair: { mode: CrosshairMode.Normal },
      ...themeOptions(),
    });
    chartRef.current = chart;
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onScheme = () => chart.applyOptions(themeOptions());
    media.addEventListener("change", onScheme);
    const stopRefit = refitWhenShown(chart, el);
    return () => {
      stopRefit();
      media.removeEventListener("change", onScheme);
      chart.remove();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const up = cssVar("--up");
    const down = cssVar("--down");

    let price;
    if (view === "raw") {
      price = chart.addSeries(CandlestickSeries, {
        upColor: up, downColor: down, borderUpColor: up, borderDownColor: down,
        wickUpColor: up, wickDownColor: down,
      }, 0);
      price.setData(bars.map((b) =>
        b.open == null || b.high == null || b.low == null || b.close == null
          ? { time: b.session_date as Time } // whitespace: missing provider values stay missing
          : { time: b.session_date as Time, open: b.open, high: b.high, low: b.low, close: b.close }));
    } else {
      price = chart.addSeries(LineSeries, { color: cssVar("--accent"), lineWidth: 2 }, 0);
      price.setData(bars.map((b) => {
        const v = view === "close" ? b.close : b.adj_close;
        return v == null ? { time: b.session_date as Time } : { time: b.session_date as Time, value: v };
      }));
    }

    const markers: SeriesMarker<Time>[] = [];
    for (const b of bars) {
      if (view !== "close" && b.stock_splits) {
        markers.push({ time: b.session_date as Time, position: "aboveBar", shape: "arrowDown",
          color: cssVar("--warn"), text: `Split ${b.stock_splits}:1` });
      }
    }
    const markerApi = createSeriesMarkers(price, markers);

    let volume = null;
    if (showVolume) {
      volume = chart.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, color: cssVar("--volume") }, 1);
      volume.setData(bars.map((b) =>
        b.volume == null ? { time: b.session_date as Time } : { time: b.session_date as Time, value: b.volume }));
      chart.panes()[1]?.setHeight(90);
    }
    chart.timeScale().fitContent();

    return () => {
      // On unmount the chart effect's cleanup runs first and destroys the chart
      // (and its series); only detach series from a chart that is still alive.
      if (chartRef.current !== chart) return;
      markerApi.detach();
      chart.removeSeries(price);
      if (volume) chart.removeSeries(volume);
    };
  }, [bars, view, showVolume]);

  return <div ref={containerRef} className={`chart ${view === "close" ? "chart-user" : ""}`} role="img" aria-label={label} />;
}
