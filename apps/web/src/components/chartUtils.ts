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
    if (lastWidth < 10 && width >= 10) {
      requestAnimationFrame(() => chart.timeScale().fitContent());
    }
    lastWidth = width;
  });
  ro.observe(el);
  return () => ro.disconnect();
}
