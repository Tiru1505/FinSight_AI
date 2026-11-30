import type { IChartApi } from "lightweight-charts";

/**
 * Re-fit the time scale when the container goes from (near) zero width to a real width.
 * A chart laid out while hidden (background tab, collapsed panel) otherwise keeps the
 * minimum bar spacing and squeezes all data against the right edge.
 * Returns a disconnect function.
 */
export function refitWhenShown(chart: IChartApi, el: HTMLElement): () => void {
  let lastWidth = el.getBoundingClientRect().width;
  const ro = new ResizeObserver(([entry]) => {
    const width = entry?.contentRect.width ?? 0;
    // Also after a big change, e.g. the stock list was opened or closed.
    if (width >= 10 && (lastWidth < 10 || Math.abs(width - lastWidth) > 60)) {
      requestAnimationFrame(() => chart.timeScale().fitContent());
    }
    lastWidth = width;
  });
  ro.observe(el);
  return () => ro.disconnect();
}
