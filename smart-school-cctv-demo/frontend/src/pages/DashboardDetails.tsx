import { useCallback, useEffect, useRef, useState } from "react";
import { Camera, Dashboard as D, EventRec, LiveMsg, OUTCOME_LABEL, api, fmtTime, getDisplayTimezone, qs, todayInZone, zoneParts } from "../api";
import { lastFrameText } from "../cameraState";
import { Icon, IconName } from "../components/icons";
import { LiveImage } from "../components/LiveImage";
import { StateBadge } from "../components/StateBadge";
import { Filters, Similarity, emptyFilters, useBranches } from "../components/ui";
import { donutArcs, hourlySeries, yTicks } from "../dashboardMath";

const OUTCOMES = ["normal", "cross_branch", "rule_match", "unrecognized", "technical"] as const;
const OUTCOME_COLOR: Record<string, string> = { normal: "#22c55e", cross_branch: "#fbbf24", rule_match: "#fb923c", unrecognized: "#a1a9b2", technical: "#00b5fc" };
const OUTCOME_ICON: Record<string, IconName> = { normal: "check", cross_branch: "alert", rule_match: "alert", unrecognized: "alert", technical: "wrench" };

/** Outcome pill: colour + icon + words. An unidentified face is neutral grey, never alarm-coloured. */
function OutcomePill({ outcome }: { outcome: string }) {
  return <span className={`op op-${outcome}`}><Icon name={OUTCOME_ICON[outcome] ?? "alert"} size={14} />{OUTCOME_LABEL[outcome] ?? outcome}</span>;
}

function DashFilters({ value, onApply }: { value: Filters; onApply: (f: Filters) => void }) {
  const branches = useBranches();
  const [draft, setDraft] = useState<Filters>(value);
  return (
    <form className="dash-filters" onSubmit={(e) => { e.preventDefault(); onApply(draft); }}>
      <label>Branch
        <span className="field"><Icon name="sitemap" size={16} />
          <select value={draft.branch_id} onChange={(e) => setDraft({ ...draft, branch_id: e.target.value })}>
            <option value="">All Branches</option>{branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></span></label>
      <label>From<span className="field"><Icon name="calendar" size={16} /><input type="date" value={draft.date_from} onChange={(e) => setDraft({ ...draft, date_from: e.target.value })} /></span></label>
      <label>To<span className="field"><Icon name="calendar" size={16} /><input type="date" value={draft.date_to} onChange={(e) => setDraft({ ...draft, date_to: e.target.value })} /></span></label>
      <button className="primary" type="submit"><Icon name="filter" size={16} />Apply</button>
      <button type="button" className="outline" onClick={() => { setDraft(emptyFilters); onApply(emptyFilters); }}><Icon name="refresh" size={16} />Clear</button>
    </form>
  );
}

function Kpi({ tone, icon, value, label, children, onClick }: { tone: string; icon: IconName; value: number; label: string; children?: React.ReactNode; onClick?: () => void }) {
  const body = <>
    <span className="k-top"><span className="k-ico"><Icon name={icon} size={22} /></span><span className="k-num">{value}</span></span>
    <span className="k-label">{label}</span>{children}
  </>;
  return onClick ? <button className={`kpi k-${tone}`} onClick={onClick}>{body}</button> : <div className={`kpi k-${tone}`}>{body}</div>;
}

/** One camera picture at a time, with previous/next. Webcam and unconfigured channels have no server picture, so they are not offered here. */
function LivePreview({ cams }: { cams: Camera[] }) {
  const list = cams.filter((c) => c.source_type !== "webcam" && c.source_type !== "none");
  const [i, setI] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const idx = Math.min(i, Math.max(list.length - 1, 0));
  const c = list[idx];
  return (
    <section className="dp panel" aria-label="Live preview">
      <div className="dp-head"><h3><span className="dot-live" aria-hidden="true" />Live Preview</h3>
        <button className="icon-btn" aria-label="Full screen" title="Full screen" disabled={!c} onClick={() => box.current?.requestFullscreen?.().catch(() => {})}><Icon name="expand" /></button></div>
      {!c ? <p className="muted">No camera picture to preview. Webcam channels are shown on the Cameras page.</p> : <>
        <div className="dp-frame" ref={box}>
          <LiveImage key={c.id} cameraId={c.id} alt={`${c.code} ${c.name}`} />
          <div className="dp-cap"><b>{c.code} {c.name}</b><small>{c.branch.name}</small></div>
          <div className="dp-state"><StateBadge state={c.source_state} /></div>
        </div>
        <div className="dp-nav">
          <button className="icon-btn" aria-label="Previous camera" onClick={() => setI((idx - 1 + list.length) % list.length)}><Icon name="left" /></button>
          <div className="dp-dots" role="tablist" aria-label="Choose camera">
            {list.map((x, n) => <button key={x.id} role="tab" aria-selected={n === idx} aria-label={`${x.code} ${x.name}`} className={n === idx ? "on" : ""} onClick={() => setI(n)} />)}
          </div>
          <button className="icon-btn" aria-label="Next camera" onClick={() => setI((idx + 1) % list.length)}><Icon name="right" /></button>
        </div></>}
    </section>
  );
}

function Donut({ counts }: { counts: Record<string, number> }) {
  const R = 52, SW = 16;
  const slices = OUTCOMES.map((k) => ({ key: k, value: counts[k] ?? 0 }));
  const total = slices.reduce((a, s) => a + s.value, 0);
  const arcs = donutArcs(slices, R);
  return (
    <div className="donut-row">
      <svg viewBox="0 0 140 140" className="donut" role="img" aria-label={`Outcomes: ${slices.map((s) => `${OUTCOME_LABEL[s.key]} ${s.value}`).join(", ")}. Total ${total}.`}>
        <circle cx="70" cy="70" r={R} fill="none" stroke="#353a41" strokeWidth={SW} />
        {arcs.map((a) => <circle key={a.key} cx="70" cy="70" r={R} fill="none" stroke={OUTCOME_COLOR[a.key]} strokeWidth={SW}
          strokeDasharray={`${Math.max(a.dash - 1.5, 0.5)} ${2 * Math.PI * R}`} strokeDashoffset={a.offset} transform="rotate(-90 70 70)" />)}
        <text x="70" y="68" textAnchor="middle" className="donut-n">{total}</text>
        <text x="70" y="86" textAnchor="middle" className="donut-t">Total</text>
      </svg>
      <ul className="legend">{slices.map((s) => <li key={s.key}><i style={{ background: OUTCOME_COLOR[s.key] }} aria-hidden="true" /><span>{OUTCOME_LABEL[s.key]}</span><b>{s.value}</b></li>)}</ul>
    </div>
  );
}

/** Detections per hour today (real events, shown in the display time zone). */
function Glance({ events, tz }: { events: EventRec[]; tz: string }) {
  const day = todayInZone(tz);
  const series = hourlySeries(events.map((e) => ({ ...zoneParts(e.ts, tz), outcome: e.outcome })), day);
  const ticks = yTicks(Math.max(...series.map((p) => p.count)));
  const W = 480, H = 230, L = 38, R = 14, T = 12, B = 30;
  const top = ticks[ticks.length - 1];
  const x = (n: number) => L + (series.length === 1 ? 0 : (n / (series.length - 1)) * (W - L - R));
  const y = (v: number) => T + (1 - v / top) * (H - T - B);
  const pts = series.map((p, n) => `${x(n)},${y(p.count)}`);
  const total = series.reduce((a, p) => a + p.count, 0);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="glance" role="img" aria-label={`Detections per hour today, ${total} in total (camera events not counted).`}>
      <defs><linearGradient id="gl-fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#00b7ff" stopOpacity=".55" /><stop offset="100%" stopColor="#00b7ff" stopOpacity="0" /></linearGradient></defs>
      {ticks.map((t) => <g key={t}><line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke="#434a53" strokeWidth="1" strokeDasharray={t === 0 ? undefined : "3 4"} /><text x={L - 8} y={y(t) + 4} textAnchor="end" className="ax">{t}</text></g>)}
      {series.map((p, n) => p.hour % 2 === 0 && <text key={p.hour} x={x(n)} y={H - 8} textAnchor="middle" className="ax">{String(p.hour).padStart(2, "0")}:00</text>)}
      <polygon points={`${x(0)},${y(0)} ${pts.join(" ")} ${x(series.length - 1)},${y(0)}`} fill="url(#gl-fill)" />
      <polyline points={pts.join(" ")} fill="none" stroke="#8bdbfa" strokeWidth="2.2" strokeLinejoin="round" />
      {series.map((p, n) => <circle key={p.hour} cx={x(n)} cy={y(p.count)} r="3.2" fill="#25292f" stroke="#b5e9fd" strokeWidth="1.8"><title>{`${String(p.hour).padStart(2, "0")}:00 - ${p.count} detection${p.count === 1 ? "" : "s"}`}</title></circle>)}
    </svg>
  );
}

export default function DashboardDetails({ goAlerts, go, tick, feed }: { goAlerts: () => void; go: (page: "cameras" | "history") => void; tick: number; feed: LiveMsg[] }) {
  const [f, setF] = useState<Filters>(emptyFilters);
  const [d, setD] = useState<D | null>(null);
  const [err, setErr] = useState("");
  const [cams, setCams] = useState<Camera[]>([]);
  const [recentDay, setRecentDay] = useState<EventRec[]>([]);
  const tz = getDisplayTimezone();

  const load = useCallback(() => {
    api<Camera[]>("/cameras").then(setCams).catch(() => {});
    api<D>(`/dashboard${qs({ ...f, branch_id: f.branch_id })}`).then(setD).catch((e) => setErr(e.message));
  }, [f]);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load, tick]);
  useEffect(() => {  // events from yesterday on: a late-evening UTC event can already be "today" in the display zone
    const from = todayInZone(tz, 1);
    api<EventRec[]>(`/events${qs({ date_from: from, branch_id: f.branch_id, limit: 500 })}`).then(setRecentDay).catch(() => {});
  }, [tz, f.branch_id, tick]);

  if (err) return <p className="error">{err}</p>;
  if (!d) return <p>Loading...</p>;
  const st = (k: string) => d.camera_states?.[k] ?? 0;
  return (
    <div className="dash dash-details">
      <DashFilters value={f} onApply={setF} />

      <div className="kpis dash-kpis">
        <Kpi tone="blue" icon="users" value={d.students_enrolled} label="Enrolled demo students"><small>{d.students_with_templates} with face template</small></Kpi>
        <Kpi tone="green" icon="sitemap" value={d.active_branches} label="Active branches" />
        <Kpi tone="accent" icon="video" value={d.cameras} label="Cameras">
          <small className="k-states">
            <span title="LIVE"><i className="sd s-live" />LIVE {st("LIVE")}</span><span title="VIDEO DEMO"><i className="sd s-demo" />DEMO {st("VIDEO DEMO")}</span>
            <span title="DISCONNECTED"><i className="sd s-off" />DISCONNECTED {st("DISCONNECTED")}</span>
            {st("UNCONFIGURED") > 0 && <span title="UNCONFIGURED"><i className="sd s-none" />UNCONFIGURED {st("UNCONFIGURED")}</span>}
          </small></Kpi>
        <Kpi tone="navy" icon="scan" value={d.events_today} label="Recognition events today" />
        <Kpi tone="amber" icon="alert" value={d.pending_cross_branch} label="Pending cross-branch alerts" onClick={goAlerts}><small>{d.pending_alerts} alerts pending in total</small></Kpi>
      </div>

      <div className="dash-row r2">
        <section className="panel" aria-label="Cameras">
          <div className="dp-head"><h3><Icon name="video" size={22} />Cameras <small className="muted">(district labels are configured, not verified)</small></h3>
            <button className="outline sm" onClick={() => go("cameras")}>View All Cameras<Icon name="arrow" size={15} /></button></div>
          <div className="table-wrap"><table className="dt">
            <thead><tr><th>Camera</th><th>District</th><th>Site</th><th>Status</th><th>Last frame</th><th>Latest event</th></tr></thead>
            <tbody>{cams.map((c) => (
              <tr key={c.id}>
                <td><span className="cam-cell"><Icon name="video" size={16} />{c.code} {c.name}</span></td>
                <td>{c.district ?? "district not set"}</td><td>{c.branch.name}</td>
                <td><StateBadge state={c.source_state} /></td>
                <td>{lastFrameText(c, fmtTime).replace(" (generated or prerecorded footage)", " (prerecorded)")}</td>
                <td>{c.last_event ? <><span>{OUTCOME_LABEL[c.last_event.outcome]}</span><small className="sub">{fmtTime(c.last_event.ts)}</small></> : "No event yet"}</td>
              </tr>
            ))}{!cams.length && <tr><td colSpan={6}>No cameras.</td></tr>}</tbody>
          </table></div>
        </section>
        <LivePreview cams={cams} />
      </div>

      <div className="dash-row r3">
        <section className="panel" aria-label="Live detections">
          <div className="dp-head"><h3><Icon name="scan" size={22} />Live Detections <small className="muted">(as they happen)</small></h3></div>
          {!feed.length && <div className="empty"><Icon name="scan" size={46} /><p className="muted">Waiting for detections. Start the webcam on the Cameras page or configure a video/IP source.</p></div>}
          <ul className="feed">
            {feed.map((m, i) => m.event && (
              <li key={`${m.event.id}-${i}`} className={m.event.priority === "high" ? "high" : ""}>
                <OutcomePill outcome={m.event.outcome} />
                {m.event.priority === "high" && <span className="op op-priority">PRIORITY</span>}{" "}
                {m.event.student ? <><b>{m.event.student.full_name}</b> ({m.event.student.student_code})</> : "unknown face"} at {m.event.camera.code}{m.event.camera.district && ` (${m.event.camera.district})`} / {m.event.observed_branch.name}
                {m.event.rule_name && <> - rule: {m.event.rule_name}</>} - <Similarity s={m.event.similarity} /> <small>{fmtTime(m.event.ts)}</small>
              </li>
            ))}
          </ul>
        </section>
        <section className="panel" aria-label="Outcomes">
          <div className="dp-head"><h3><Icon name="chart" size={22} />Outcomes <small className="muted">(filtered range)</small></h3></div>
          <Donut counts={d.outcome_counts} />
        </section>
        <section className="panel" aria-label="Today at a glance">
          <div className="dp-head"><h3><Icon name="calendar" size={22} />Today at a Glance</h3></div>
          <Glance events={recentDay} tz={tz} />
          <p className="muted note">Detections per hour, {tz}. Camera events are not counted.</p>
        </section>
      </div>

      <section className="panel" aria-label="Recent activity">
        <div className="dp-head"><h3><Icon name="list2" size={22} />Recent Activity</h3>
          <button className="outline sm" onClick={() => go("history")}>View Full Activity<Icon name="arrow" size={15} /></button></div>
        <div className="table-wrap"><table className="dt">
          <thead><tr><th>Time</th><th>Outcome</th><th>Student</th><th>Registered branch</th><th>Observed at</th><th>Score</th><th>Source</th></tr></thead>
          <tbody>
            {d.recent.map((e) => (
              <tr key={e.id}>
                <td>{fmtTime(e.ts)}</td>
                <td><OutcomePill outcome={e.outcome} /></td>
                <td>{e.student ? `${e.student.student_code} ${e.student.full_name}` : "-"}</td>
                <td>{e.registered_branch?.name ?? "-"}</td>
                <td>{e.camera.code}{e.camera.district && ` (${e.camera.district})`} / {e.observed_branch.name}</td>
                <td><Similarity s={e.similarity} /></td>
                <td>{e.input_source === "sample" ? <span className="op op-sample">sample data</span> : e.input_source === "live" ? <span className="src-live"><i className="sd s-live" />live</span> : e.input_source}</td>
              </tr>
            ))}
            {!d.recent.length && <tr><td colSpan={7}>No events in this range.</td></tr>}
          </tbody>
        </table></div>
      </section>
    </div>
  );
}
