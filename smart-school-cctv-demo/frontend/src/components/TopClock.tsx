import { useEffect, useState } from "react";
import { clockParts, getDisplayTimezone, nowMs, dateFromMs } from "../timefmt";

/** The date and time of the display zone with seconds and the zone's own name, for the top bar. */
export function TopClock() {
  const [now, setNow] = useState(nowMs());
  useEffect(() => { const t = setInterval(() => setNow(nowMs()), 1000); return () => clearInterval(t); }, []);
  const c = clockParts(dateFromMs(now), getDisplayTimezone());
  return <div className="tb-clock" aria-label="Current date and time"><span>{c.date}</span><b>{c.time} {c.zone}</b></div>;
}
