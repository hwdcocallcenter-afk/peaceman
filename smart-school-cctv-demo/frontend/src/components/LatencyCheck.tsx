import { useEffect, useRef, useState } from "react";
import { Camera } from "../api";
import { LiveImage } from "./LiveImage";
import { LATENCY_LIMITS, clockMs, formatClock, latencyFromReadings, ms, parseClockReading } from "../latencyCheck";

/** Point a camera at this screen: the clock below runs on this screen, the camera shows it back, and the difference is what you see. Freeze stops both, so
 *  the two clock readings belong to the same moment. It measures the preview path as it is now; it does not split the delay into parts. */
export function LatencyCheck({ cameras }: { cameras: Camera[] }) {
  const live = cameras.filter((c) => c.source_state === "LIVE" && c.source_type !== "webcam" && c.source_type !== "simulated" && c.source_type !== "video_file");
  const [id, setId] = useState<number | null>(null);
  const [now, setNow] = useState(clockMs());
  const [frozen, setFrozen] = useState<number | null>(null);
  const [reading, setReading] = useState("");
  const [served, setServed] = useState<{ age: number; seq: number } | null>(null);
  const [results, setResults] = useState<number[]>([]);
  const raf = useRef(0);
  const cam = live.find((c) => c.id === id) ?? live[0];

  useEffect(() => {
    if (frozen !== null) return;
    const tick = () => { setNow(clockMs()); raf.current = requestAnimationFrame(tick); };
    raf.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf.current);
  }, [frozen]);

  useEffect(() => {  // what the server says about the picture it just handed out (its age since it was built, and which one it is)
    if (!cam || frozen !== null) return;
    const read = () => fetch(`/api/cameras/${cam.id}/frame?probe=${Math.round(performance.now())}`, { credentials: "same-origin" }).then((r) => {
      const age = r.headers.get("x-frame-age-ms"), seq = r.headers.get("x-frame-seq");
      setServed(r.ok && age !== null && seq !== null ? { age: Number(age), seq: Number(seq) } : null);
    }).catch(() => setServed(null));
    read();
    const t = setInterval(read, 2000);
    return () => clearInterval(t);
  }, [cam?.id, frozen]);

  const parsed = parseClockReading(reading);
  const result = frozen !== null ? latencyFromReadings(frozen, parsed) : null;
  const sorted = [...results].sort((a, b) => a - b);
  const median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : null;

  return (
    <section className="panel latency-check" aria-label="Latency check">
      <h3>Latency check</h3>
      <ol className="muted">
        <li>Put the camera so that it sees this screen, with the running clock below in its picture (a phone showing a millisecond timer beside it works too).</li>
        <li>Press <b>Freeze</b>. The clock and the camera picture stop together.</li>
        <li>Read the seconds shown <b>inside the camera picture</b> and type them. The difference from the frozen clock is the delay you are seeing.</li>
      </ol>
      {!cam ? <p className="notice">No camera is LIVE from a network or USB source right now, so there is nothing to measure.</p> : <>
        <div className="row">
          <label>Camera<select value={cam.id} onChange={(e) => { setId(Number(e.target.value)); setFrozen(null); }}>
            {live.map((c) => <option key={c.id} value={c.id}>{c.code} {c.name}</option>)}</select></label>
          {frozen === null ? <button className="primary" onClick={() => { setFrozen(clockMs()); setReading(""); }}>Freeze</button>
            : <button onClick={() => setFrozen(null)}>Resume</button>}
        </div>
        <div className="lc-grid">
          <div className="lc-clock" aria-live="off"><small>Clock on this screen (seconds.milliseconds)</small><b>{formatClock(frozen ?? now)}</b>{frozen !== null && <small>frozen</small>}</div>
          <div className="lc-picture">{frozen !== null ? <LiveImage cameraId={cam.id} alt={`${cam.name} (frozen)`} paused /> : <LiveImage cameraId={cam.id} alt={cam.name} />}</div>
        </div>
        <p className="muted"><small>{served ? `The server built the newest picture ${ms(served.age)} before sending it (picture #${served.seq}). That is only one part of the delay.` : "The server's picture age is not available (no fresh picture)."}</small></p>
        {frozen !== null && <div className="row">
          <label>Seconds shown inside the camera picture<input value={reading} onChange={(e) => setReading(e.target.value)} placeholder="e.g. 12.345" inputMode="decimal" /></label>
          <button disabled={!result || result.ms === null} onClick={() => result?.ms != null && setResults((r) => [...r.slice(-19), result.ms!])}>Record this reading</button>
        </div>}
        {result && <p role="status" className={result.problem ? "muted" : "notice"}>{result.problem ?? `Observed delay for this reading: ${ms(result.ms)}.`}</p>}
        {results.length > 0 && <p><b>Median of {results.length} reading{results.length === 1 ? "" : "s"}: {ms(median)}</b> <small className="muted">(readings: {results.map((x) => Math.round(x)).join(", ")} ms) </small><button className="ghost" onClick={() => setResults([])}>Clear</button></p>}
      </>}
      <details><summary>What this does and does not measure</summary><ul>{LATENCY_LIMITS.map((l) => <li key={l}><small>{l}</small></li>)}</ul></details>
    </section>
  );
}
