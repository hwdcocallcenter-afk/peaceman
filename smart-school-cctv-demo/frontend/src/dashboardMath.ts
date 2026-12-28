// Pure helpers behind the dashboard charts, so they can be tested without a browser. Real events in, plotted values out.
// (Time-zone work lives in timefmt.ts only; callers pass events already reduced to { date, hour, outcome }.)

export interface HourPoint { hour: number; count: number }

/** Detections per hour on `day`. Technical (camera) events are not detections. The axis covers 08:00-18:00 and widens only
 *  as far as needed to include every event, so no real event is ever left off the chart. */
export function hourlySeries(events: { date: string; hour: number; outcome: string }[], day: string): HourPoint[] {
  const counts = new Map<number, number>();
  for (const e of events) {
    if (e.outcome !== "technical" && e.date === day) counts.set(e.hour, (counts.get(e.hour) ?? 0) + 1);
  }
  const hours = [...counts.keys()];
  const lo = Math.min(8, ...hours), hi = Math.max(18, ...hours);
  return Array.from({ length: hi - lo + 1 }, (_, i) => ({ hour: lo + i, count: counts.get(lo + i) ?? 0 }));
}

/** Round y-axis tick values (0..max) that always cover `top`. */
export function yTicks(top: number): number[] {
  if (top <= 4) return [0, 1, 2, 3, 4];
  const step = [2, 5, 10, 20, 25, 50, 100, 250, 500, 1000].find((s) => top / s <= 4) ?? Math.ceil(top / 4);
  const max = Math.ceil(top / step) * step;
  return Array.from({ length: max / step + 1 }, (_, i) => i * step);
}

export interface Arc { key: string; value: number; dash: number; offset: number }

/** Donut segments as stroke-dasharray lengths on a circle of radius r. Zero-value slices are dropped. */
export function donutArcs(slices: { key: string; value: number }[], r: number): Arc[] {
  const total = slices.reduce((a, s) => a + s.value, 0);
  if (total <= 0) return [];
  const c = 2 * Math.PI * r;
  let acc = 0;
  return slices.filter((s) => s.value > 0).map((s) => {
    const dash = (s.value / total) * c;
    const arc = { key: s.key, value: s.value, dash, offset: -acc };
    acc += dash;
    return arc;
  });
}
