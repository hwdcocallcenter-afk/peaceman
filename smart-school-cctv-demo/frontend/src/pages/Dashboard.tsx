import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertRec, Camera, EventRec, LiveMsg, api } from "../api";
import { Icon, IconName } from "../components/icons";
import { LiveImage } from "../components/LiveImage";
import { slug } from "../components/StateBadge";
import { AlarmItem, GRID_SIZES, RecorderLite, StorageRow, TONE_LABEL, alarmQueue, bytesText, camerasOnline, eventLine, gridCameras, gridCols, healthOverall, initials, rateText,
  recognitionRows, recorderSummary, storageSummary } from "../dashboardVms";
import { getDisplayTimezone, timeInZone } from "../timefmt";
import DashboardDetails from "./DashboardDetails";
import { liveState, recorderDetail, recorderLabel, recorderTone, relativeAge } from "../recorderStatus";
const CHIP = { ok: "va-ok", bad: "va-critical", warn: "va-warning", muted: "va-info" } as const;

type Go = (page: "live" | "alerts" | "events" | "health" | "cameras" | "history" | "sightings" | "students") => void;
interface Resources { available: boolean; reason: string; cpu_percent: number | null; ram_percent: number | null; ram_used_bytes: number | null; ram_total_bytes: number | null; network: { rx_bps: number | null; tx_bps: number | null; total_bps: number | null } }
interface Recorder extends RecorderLite { port: number }

const timeOnly = (iso: string | null): string => (iso ? timeInZone(iso, getDisplayTimezone()) : "");

/** Loads one thing on a timer and keeps the last good value: a failed refresh never blanks the panel (the panel says when its data is old or missing). */
function usePoll<T>(path: string, everyMs: number, tick: number, enabled = true): { data: T | null; error: string; loaded: boolean } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const load = useCallback(() => {
    api<T>(path).then((d) => { setData(d); setError(""); setLoaded(true); }).catch((e) => { setError(e instanceof Error ? e.message : "Could not load."); setLoaded(true); });
  }, [path]);
  useEffect(() => {
    if (!enabled) return;
    load();
    const t = setInterval(load, everyMs);
    return () => clearInterval(t);
  }, [load, everyMs, enabled, tick]);
  return { data, error, loaded };
}

function Kpi({ icon, tone, label, value, sub, subTone }: { icon: IconName; tone: string; label: string; value: React.ReactNode; sub?: React.ReactNode; subTone?: string }) {
  return (
    <div className={`vd-kpi vk-${tone}`}>
      <span className="vk-ico"><Icon name={icon} size={30} /></span>
      <div><div className="vk-label">{label}</div><div className="vk-value">{value}</div>{sub != null && <div className={`vk-sub ${subTone ?? ""}`}>{sub}</div>}</div>
    </div>
  );
}

function Panel({ title, action, onAction, children, className = "", label }: { title: React.ReactNode; action?: string; onAction?: () => void; children: React.ReactNode; className?: string; label: string }) {
  return (
    <section className={`vd-panel ${className}`} aria-label={label}>
      <header><h3>{title}</h3>{action && <button className="vd-link" onClick={onAction}>{action}<Icon name="arrow" size={14} /></button>}</header>
      {children}
    </section>
  );
}

function Meter({ icon, label, pct, text, note }: { icon: IconName; label: string; pct: number | null; text: string; note?: string }) {
  return (
    <div className="vd-meter">
      <Icon name={icon} size={20} /><span className="vm-name">{label}</span>
      <div className="vm-bar" role="img" aria-label={pct == null ? `${label} not measured` : `${label} ${pct} percent`}><i style={{ width: `${pct ?? 0}%` }} className={pct != null && pct >= 90 ? "hot" : ""} /></div>
      <b title={note}>{text}</b>
    </div>
  );
}

export default function Dashboard({ goAlerts, go, tick, feed, liveConnected, isAdmin }: { goAlerts: () => void; go: Go; tick: number; feed: LiveMsg[]; liveConnected: boolean; isAdmin: boolean }) {
  const cams = usePoll<Camera[]>("/cameras", 10000, tick);
  const recs = usePoll<Recorder[]>("/nvr/devices", 20000, tick);
  const stor = usePoll<StorageRow[]>("/nvr/storage-summary", 30000, 0, isAdmin);  // recorder data is for administrators only
  const alerts = usePoll<AlertRec[]>("/alerts?status=pending", 20000, tick);
  const events = usePoll<EventRec[]>("/events?limit=40", 20000, tick);
  const res = usePoll<Resources>("/system/resources", 5000, 0);
  const [size, setSize] = useState<number>(9);
  const wall = useRef<HTMLDivElement>(null);

  const camList = cams.data ?? [];
  const recList = recs.data ?? [];
  const on = camerasOnline(camList as never);
  const rs = recorderSummary(recList);
  const ss = storageSummary(stor.data ?? []);
  const queue = useMemo(() => alarmQueue({ cams: camList as never, recorders: recList, storage: stor.data ?? [], alerts: (alerts.data ?? []) as never }), [camList, recList, stor.data, alerts.data]);
  const health = healthOverall({ queue, liveConnected });
  const shown = gridCameras(camList, size);
  const critical = queue.filter((q) => q.tone === "critical").length;
  const recog = recognitionRows((events.data ?? []) as never, 3) as unknown as EventRec[];
  const recent = (events.data ?? []).slice(0, 4);
  const r = res.data;

  return (
    <div className="vd">
      <header className="vd-title"><div><h2>Dashboard</h2><p>System overview and live monitoring</p></div></header>

      <div className="vd-kpis">
        <Kpi icon="video" tone="blue" label="Cameras Online" value={<>{on.online} / {on.total}</>}
          sub={on.pct == null ? "No camera configured" : <>{on.pct}% online{on.demo ? ` · ${on.demo} demo` : ""}</>} subTone={on.online === on.total && on.total > 0 ? "ok" : on.total ? "warn" : ""} />
        <Kpi icon="server" tone="slate" label="Recorders (NVR)" value={rs.count} sub={recs.loaded ? rs.text : "Loading..."} subTone={rs.offline ? "bad" : rs.count ? "ok" : ""} />
        <Kpi icon="camera" tone="blue" label="Recorder Channels" value={<>{rs.channelsOnline}<small> / {rs.channelsTotal}</small></>}
          sub="online on reachable recorders" />
        <Kpi icon="bell" tone="amber" label="Open Alarms" value={queue.length} sub={critical ? `${critical} critical` : queue.length ? "none critical" : "Nothing open"} subTone={critical ? "bad" : ""} />
        <Kpi icon="database" tone="slate" label="Storage" value={ss.pct == null ? "—" : `${ss.pct}%`}
          sub={ss.pct == null ? (!isAdmin ? "Shown to administrators" : stor.loaded ? "Not reported by a recorder" : "Loading...") : ss.freeBytes != null ? `${bytesText(ss.freeBytes)} free` : "capacity as reported"} subTone={ss.level === "critical" ? "bad" : ss.level === "warning" ? "warn" : ""} />
        <Kpi icon="heart" tone={health.level === "normal" ? "green" : health.level === "attention" ? "amber" : "red"} label="System Health" value={<span className={`vk-health ${health.level}`}>{health.text}</span>}
          sub={liveConnected ? "Live updates connected" : "Live updates reconnecting..."} subTone={liveConnected ? "" : "warn"} />
      </div>

      <div className="vd-mid">
        <Panel label="Live View" className="vd-live" title={<><i className={`vd-dot ${liveConnected ? "ok" : "warn"}`} />Live View</>}>
          <div className="vd-livebar">
            <div className="vd-sizes" role="group" aria-label="Grid size">
              {GRID_SIZES.map((n) => <button key={n} className={size === n ? "on" : ""} aria-pressed={size === n} title={`${n} cameras`} onClick={() => setSize(n)}><Icon name={n === 4 ? "grid" : n === 9 ? "grid" : "list2"} size={16} /><span>{n}</span></button>)}
            </div>
            <button className="vd-icon" aria-label="Full screen" title="Full screen" onClick={() => wall.current?.requestFullscreen?.().catch(() => {})}><Icon name="expand" size={16} /></button>
            <button className="vd-link" onClick={() => go("live")}>Open Live View<Icon name="arrow" size={14} /></button>
          </div>
          <div className="vd-wall" ref={wall} style={{ gridTemplateColumns: `repeat(${gridCols(size)}, minmax(0, 1fr))` }}>
            {!cams.loaded && <p className="vd-empty">Loading cameras...</p>}
            {cams.loaded && !shown.length && <p className="vd-empty">No camera picture to show yet. Cameras with a network or USB source appear here.</p>}
            {Array.from({ length: size }, (_, i) => shown[i] ?? null).map((c, i) => c === null ? (
              cams.loaded ? <div key={`empty-${i}`} className="vd-tile vd-slot" aria-label="Empty slot"><span>Empty slot</span></div> : null
            ) : (
              <button key={c.id} className="vd-tile" onClick={() => go("live")} aria-label={`${c.code} ${c.name}, ${c.source_state}. Open Live View`}>
                {c.source_state === "LIVE" || c.source_state === "VIDEO DEMO" ? <LiveImage cameraId={c.id} alt="" /> : <span className="vd-nosig"><Icon name="alert" size={22} />{c.source_state === "UNCONFIGURED" ? "No source" : "No signal"}</span>}
                <span className="vd-cap"><i className={`vd-dot ${c.source_state === "LIVE" ? "ok" : c.source_state === "VIDEO DEMO" ? "info" : "bad"}`} />{c.code} <b>{c.name}</b></span>
                <span className={`vd-state cs-${slug(c.source_state)}`}>{c.source_state === "LIVE" ? "LIVE" : c.source_state === "VIDEO DEMO" ? "DEMO" : "OFFLINE"}</span>
              </button>))}
          </div>
          {cams.error && <p className="vd-note bad" role="alert">Cameras could not be refreshed: {cams.error}</p>}
        </Panel>

        <div className="vd-side">
          <Panel label="Alarm queue" title={<>Alarm Queue ({queue.length})</>} action="View All" onAction={goAlerts}>
            <ul className="vd-alarms">
              {queue.slice(0, 5).map((q: AlarmItem) => (
                <li key={q.key} className={`va-${q.tone}`}>
                  <span className="va-ico"><Icon name="alert" size={22} /></span>
                  <div><b>{q.title}</b><small>{q.where}</small></div>
                  <time>{q.ts ? timeOnly(q.ts) : ""}</time>
                  <span className={`va-chip va-${q.tone}`}>{TONE_LABEL[q.tone]}</span>
                </li>))}
              {!queue.length && <li className="vd-empty">{alerts.loaded && cams.loaded ? "No open alarms. Cameras, recorders and disks report no problem." : "Loading..."}</li>}
            </ul>
            {alerts.error && <p className="vd-note bad" role="alert">Alerts could not be refreshed: {alerts.error}</p>}
          </Panel>

          <Panel label="Face recognition" title={<>Face Recognition (Recent)</>} action="View All" onAction={() => go("sightings")}>
            <ul className="vd-faces">
              {recog.map((e) => (
                <li key={e.id}>
                  <span className="vf-avatar" aria-hidden="true">{initials(e.student!.full_name)}</span>
                  <div><b>{e.student!.full_name}</b><small>Student · ID: {e.student!.student_code}</small></div>
                  <div className="vf-r"><span className="va-chip va-review" title="A similarity result, not proof of identity">Provisional match</span><small>{timeOnly(e.ts)} · {e.camera.code} {e.camera.name}</small></div>
                </li>))}
              {!recog.length && <li className="vd-empty">{events.loaded ? "No registered person recognised recently. Faces that are not recognised are not listed." : "Loading..."}</li>}
            </ul>
          </Panel>
        </div>
      </div>

      <div className="vd-bot">
        <Panel label="Recorders" title="Recorders (NVR)" action="View All" onAction={() => go("cameras")}>
          <table className="vd-table"><thead><tr><th /><th>Status</th><th>Channels</th><th>Disk</th></tr></thead>
            <tbody>
              {recList.map((d) => {
                const st = (stor.data ?? []).find((s) => s.id === d.id);
                const chans = d.channels.filter((c) => c.state !== "empty");
                const pct = st?.storage?.used_percent;
                return (
                  <tr key={d.id}>
                    <td><b>{d.name}</b><small>{d.host}</small></td>
                    <td title={recorderDetail(d)}><span className={`va-chip ${CHIP[recorderTone(d)]}`}>{recorderLabel(d)}</span>{d.connection?.checked_at && <small>checked {relativeAge(d.connection.checked_at)}</small>}</td>
                    <td>{liveState(d) === "online" ? `${chans.filter((c) => c.state === "online").length} / ${chans.length}` : `0 / ${chans.length || d.channel_count || 0}`}</td>
                    <td title={st?.error ?? ""}>{pct != null ? `${pct}%` : "—"}</td>
                  </tr>);
              })}
              {!recList.length && <tr><td colSpan={4} className="vd-empty">{recs.loaded ? "No recorder registered yet (add one in Live View, Devices)." : "Loading..."}</td></tr>}
            </tbody></table>
        </Panel>

        <Panel label="System resources" title="System Resources">
          {r && !r.available && <p className="vd-note">{r.reason}</p>}
          <Meter icon="cpu" label="CPU" pct={r?.cpu_percent ?? null} text={r?.cpu_percent == null ? "not measured" : `${Math.round(r.cpu_percent)}%`} />
          <Meter icon="memory" label="RAM" pct={r?.ram_percent ?? null} text={r?.ram_percent == null ? "not measured" : `${Math.round(r.ram_percent)}%`} note={r?.ram_used_bytes != null ? `${bytesText(r.ram_used_bytes)} of ${bytesText(r.ram_total_bytes)}` : undefined} />
          <div className="vd-meter vd-net"><Icon name="wifi" size={20} /><span className="vm-name">Network</span><span className="vm-flat" aria-hidden="true" /><b>{rateText(r?.network.total_bps ?? null)}</b></div>
          <small className="vd-foot">Measured on the computer that runs this server{res.error ? `. Last refresh failed: ${res.error}` : "."}</small>
        </Panel>

        <Panel label="Recent events" title="Recent Events" action="View All" onAction={() => go("events")}>
          <ul className="vd-events">
            {recent.map((e) => { const l = eventLine(e as never); return (
              <li key={e.id}><i className={`vd-dot ${l.dot === "ok" ? "ok" : l.dot === "warn" ? "warn" : l.dot === "info" ? "info" : "mut"}`} /><span>{l.text}<small> · {e.camera.code} {e.camera.name}</small></span><time>{timeOnly(e.ts)}</time></li>); })}
            {!recent.length && <li className="vd-empty">{events.loaded ? "No events yet." : "Loading..."}</li>}
          </ul>
        </Panel>
      </div>

      <details className="vd-more">
        <summary>More: cameras table, outcomes, today at a glance, live detections and full activity</summary>
        <DashboardDetails goAlerts={goAlerts} go={go} tick={tick} feed={feed} />
      </details>
    </div>
  );
}
