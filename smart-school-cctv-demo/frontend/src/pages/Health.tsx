import { useCallback, useEffect, useState } from "react";
import { Camera, CameraHealth, api, fmtTime } from "../api";
import { Badge } from "../components/ui";
import { LatencyCheck } from "../components/LatencyCheck";
import { driftText, gapsText, ms, summaryText } from "../latencyCheck";
import { STATE_BADGE } from "../cameraState";
import { HealthIncidents } from "../components/HealthIncidents";
import { RecorderStatusList } from "../components/RecorderStatusList";

const STATE_TEXT: Record<CameraHealth["health_state"], [string, string]> = {
  healthy: ["Healthy", "online"], no_recent_frames: ["No recent frames", "pending"], reconnecting: ["Reconnecting", "escalated"],
  offline: ["Offline", "offline"], demo: ["Demo footage", "demo"], not_monitored: ["Not monitored yet", "muted"], unconfigured: ["Unconfigured", "muted"],
};
const ago = (s: number | null | undefined) => (s == null ? "-" : s < 90 ? `${Math.round(s)} s ago` : `${Math.round(s / 60)} min ago`);

export default function Health({ tick }: { tick: number }) {
  const [rows, setRows] = useState<CameraHealth[]>([]);
  const [cams, setCams] = useState<Record<number, Camera>>({});
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    api<CameraHealth[]>("/cameras/health").then((r) => { setRows(r); setErr(""); }).catch((e) => setErr(e.message));
    api<Camera[]>("/cameras").then((c) => setCams(Object.fromEntries(c.map((x) => [x.id, x])))).catch(() => {});
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [load, tick]);
  const down = rows.filter((r) => r.health_state === "reconnecting" || r.health_state === "offline");

  return (
    <>
      <h2>Camera health</h2>
      <p className="muted">Values come from what each camera worker or browser webcam actually observed. Nothing is estimated. Simulated footage has no connection and therefore no metrics. Uptime counts only time the system was monitoring the camera.</p>
      {err && <p className="error">{err}</p>}
      <HealthIncidents tick={tick} />
      {down.map((r) => (
        <p key={r.id} className="notice" role="alert" style={{ background: "var(--bad-bg)", color: "var(--bad)" }}>
          <b>Camera failure: {r.code} {r.name}</b> - {r.last_error ?? "disconnected"}{r.reconnect && r.reconnect.attempts_since_loss > 0 && ` (reconnect attempt ${r.reconnect.attempts_since_loss}, retrying every ${r.reconnect.retry_every_seconds ?? "?"} s)`}
        </p>
      ))}
      <div className="table-wrap"><table>
        <thead><tr><th>Camera</th><th>Status</th><th>Health</th><th>Last frame</th><th>Last connected</th><th>Reconnection</th><th>Uptime</th><th>Last error</th></tr></thead>
        <tbody>
          {rows.map((r) => {
            const cam = cams[r.id];
            const [label, kind] = STATE_TEXT[r.health_state];
            const ds = cam?.source_state;
            return (
              <tr key={r.id}>
                <td><b>{r.code}</b> {r.name}<div><small className="muted">{r.branch}{r.district && ` - district ${r.district}`}</small></div></td>
                <td>{ds && <Badge kind={STATE_BADGE[ds]}>{ds}</Badge>}</td>
                <td><Badge kind={kind}>{label}</Badge></td>
                {r.metrics ? <>
                  <td>{r.last_frame_at ? <>{fmtTime(r.last_frame_at)}<div><small className="muted">{ago(r.last_frame_age_seconds)}</small></div></> : "never observed"}</td>
                  <td>{r.last_connected_at ? fmtTime(r.last_connected_at) : "never"}</td>
                  <td>{r.reconnect?.state === "reconnecting" ? <>Attempt {r.reconnect.attempts_since_loss}</> : r.reconnect?.state === "connected" ? "Connected" : "Idle"}
                    <div><small className="muted">{r.reconnect?.successful_reconnects} recovered / {r.reconnect?.total_failures} failures</small></div>
                    {r.pipeline?.retry?.parked ? <div><small className="muted">Paused after repeated refusals: edit the connection to try again.</small></div>
                      : r.pipeline?.retry?.next_retry_in_s != null && <div><small className="muted">Next try in about {Math.round(r.pipeline.retry.next_retry_in_s)} s</small></div>}</td>
                  <td>{r.uptime?.percent == null ? "no data yet" : `${r.uptime.percent}%`}
                    <div><small className="muted">{((r.uptime?.observed_seconds ?? 0) / 3600).toFixed(2)} h observed / {r.uptime?.window_hours} h window</small></div></td>
                  <td>{r.last_error ? <>{r.last_error}<div><small className="muted">{r.last_error_at && fmtTime(r.last_error_at)}</small></div></> : "none"}</td>
                </> : <td colSpan={5} className="muted">{r.note}</td>}
              </tr>
            );
          })}
        </tbody>
      </table></div>

      <h3>Recorders</h3>
      <RecorderStatusList tick={tick} />

      <h3>Live pipeline measurements</h3>
      <p className="muted"><small>Measured by each camera's worker over its last few hundred frames; "not available" means it has not been measured (yet), never zero. "Read" includes waiting for the next frame to arrive, so it is not pure decoding. Thread CPU is a percentage of one core; the decoder's own helper threads are not included. Server CPU is the whole server process.</small></p>
      <div className="table-wrap"><table>
        <thead><tr><th>Camera</th><th>Incoming</th><th>Read of a frame</th><th>Gaps / drift</th><th>Preview picture</th><th>Recognition</th><th>CPU</th></tr></thead>
        <tbody>
          {rows.filter((r) => r.metrics).map((r) => {
            const p = r.pipeline?.perf;
            return (
              <tr key={r.id}>
                <td><b>{r.code}</b> {r.name}</td>
                {p ? <>
                  <td>{p.incoming_fps > 0 ? `${p.incoming_fps} fps` : "not available"}<div><small className="muted">{p.resolution ?? "size not available"}; last frame {ms(p.last_frame_age_ms)} ago</small></div></td>
                  <td>{summaryText(p.read_ms)}<div><small className="muted">thread CPU in read: {summaryText(p.read_cpu_ms)}</small></div></td>
                  <td>{gapsText(p.frame_gaps)}<div><small className="muted">drift {driftText(p.stream_lag_drift_s)}</small></div></td>
                  <td>build {summaryText(p.preview.build_ms)}<div><small className="muted">{p.preview.jpeg_kb ? `${Math.round(p.preview.jpeg_kb.median)} KB each` : "size not available"}, {p.preview.pictures_per_s || "no"} per second built; newest is {ms(p.preview.newest_age_ms)} old</small></div></td>
                  <td>frame to result {summaryText(p.recognition.frame_to_result_ms)}<div><small className="muted">analysis {summaryText(p.recognition.analysis_ms)}; waiting {summaryText(p.recognition.queue_wait_ms)}; {p.recognition.processed} done, {p.recognition.replaced_by_newer} replaced by newer frames</small></div></td>
                  <td>reader {p.thread_cpu_pct.reader}%, recognition {p.thread_cpu_pct.recognition}%<div><small className="muted">whole server {r.pipeline?.server_cpu_pct ?? "not available"}%</small></div></td>
                </> : <td colSpan={6} className="muted">No measurements: this camera has no running worker ({r.pipeline?.worker ?? "unknown"}).</td>}
              </tr>
            );
          })}
        </tbody>
      </table></div>

      <LatencyCheck cameras={Object.values(cams)} />
    </>
  );
}


