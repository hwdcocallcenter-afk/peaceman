import { useCallback, useEffect, useState } from "react";
import { AlertRec, api } from "../api";
import { LiveImage } from "../components/LiveImage";
import { EventSnapshot } from "../components/EventSnapshot";
import { useLang } from "../lang";
import { fmtTime } from "../timefmt";
import { EventCenterData, KIND_COLOR, KIND_LABEL, KIND_ORDER, ageText, dayLabel, rateCaption, ringDash, trendBars } from "../eventCenterView";

const kindText = (k: string) => KIND_LABEL[k] ?? k;

/** SmartPSS-style Event Center: what is still unprocessed, how fast alarms are handled, the last days, and the alarm in front of you with its camera. */
export default function EventCenter({ tick, onOpenAlerts }: { tick: number; onOpenAlerts: () => void }) {
  const lang = useLang();
  const [days, setDays] = useState(7);
  const [data, setData] = useState<EventCenterData | null>(null);
  const [pending, setPending] = useState<AlertRec[]>([]);
  const [sel, setSel] = useState<number | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api<EventCenterData>(`/event-center?days=${days}`).then((d) => { setData(d); setErr(""); }).catch((e) => setErr((e as Error).message));
    api<AlertRec[]>("/alerts?status=pending").then(setPending).catch(() => {});
  }, [days]);
  useEffect(() => { load(); }, [load, tick]);
  useEffect(() => { const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);
  useEffect(() => { if (sel == null || !pending.some((a) => a.id === sel)) setSel(pending[0]?.id ?? null); }, [pending, sel]);

  const cur = pending.find((a) => a.id === sel) ?? null;
  const act = async (action: "acknowledge" | "dismiss") => {
    if (!cur) return;
    setBusy(true); setErr("");
    try { await api(`/alerts/${cur.id}/review`, { method: "POST", json: { action, notes: "" } }); load(); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(false); }
  };
  const ring = ringDash(data?.processing_rate ?? null);
  const bars = data ? trendBars(data.trend) : [];

  return (
    <div className="ec">
      <div className="ec-head">
        <div><h2>Event Center</h2><p className="muted">Alarms that need a person, how fast they are handled, and the camera behind each one. Counted from the alerts of your organization.</p></div>
        <label className="ec-days">Period
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[1, 7, 14, 30].map((d) => <option key={d} value={d}>{d === 1 ? "Today" : `Last ${d} days`}</option>)}
          </select></label>
      </div>
      {err && <p className="error" role="alert">{err}</p>}

      <div className="ec-row ec-top">
        <section className="ec-card" aria-label="Unprocessed alerts">
          <h4>Unprocessed</h4>
          <div className={`ec-big ${data && data.pending_total ? "warn" : ""}`}>{data ? data.pending_total : "-"}</div>
          <p className="muted">Oldest waiting: {data ? ageText(data.oldest_pending_hours) : "-"}</p>
          <button onClick={onOpenAlerts}>Open Alerts</button>
        </section>
        <section className="ec-card" aria-label="Processing rate">
          <h4>Processing rate</h4>
          <svg viewBox="0 0 140 140" className="ec-ring" role="img" aria-label={`Processing rate ${ring.label}`}>
            <circle cx="70" cy="70" r="54" className="ec-ring-bg" />
            <circle cx="70" cy="70" r="54" className="ec-ring-fg" strokeDasharray={ring.dash} transform="rotate(-90 70 70)" />
            <text x="70" y="76" textAnchor="middle" className="ec-ring-t">{ring.label}</text>
          </svg>
          <p className="muted">{data ? rateCaption(data) : ""}</p>
        </section>
        <section className="ec-card ec-wide" aria-label="By type">
          <h4>By type (pending / total)</h4>
          {KIND_ORDER.map((k) => {
            const c = data?.by_kind[k];
            const all = Math.max(1, ...KIND_ORDER.map((x) => data?.by_kind[x]?.total ?? 0));
            return <div key={k} className="ec-kind"><span className="ec-dot" style={{ background: KIND_COLOR[k] }} /><span className="ec-kl">{kindText(k)}</span>
              <span className="ec-bar"><i style={{ width: `${((c?.total ?? 0) / all) * 100}%`, background: KIND_COLOR[k] }} /></span>
              <b>{c ? `${c.pending} / ${c.total}` : "-"}</b></div>;
          })}
        </section>
      </div>

      <div className="ec-row">
        <section className="ec-card ec-wide" aria-label="Daily trend">
          <h4>Alerts per day</h4>
          <div className="ec-trend" role="img" aria-label="Alerts per day, stacked by type">
            {bars.map((b) => <div key={b.date} className="ec-col" title={`${dayLabel(b.date)}: ${b.total}`}>
              <div className="ec-stack" style={{ height: `${Math.max(b.frac * 100, b.total ? 4 : 0)}%` }}>
                {b.segments.map((s) => <i key={s.kind} style={{ flex: s.n, background: KIND_COLOR[s.kind] }} title={`${kindText(s.kind)}: ${s.n}`} />)}</div>
              <small>{dayLabel(b.date)}</small><b>{b.total}</b></div>)}
          </div>
          <div className="ec-legend">{KIND_ORDER.map((k) => <span key={k}><i style={{ background: KIND_COLOR[k] }} />{kindText(k)}</span>)}</div>
        </section>
        <section className="ec-card" aria-label="Cameras with most waiting alerts">
          <h4>Cameras with most waiting</h4>
          {data && !data.top_cameras.length && <p className="muted">No alerts are waiting.</p>}
          {data?.top_cameras.map((c) => <div key={c.code} className="ec-cam"><span>{c.code} {c.name}</span><b>{c.pending}</b></div>)}
        </section>
      </div>

      <div className="ec-row ec-work">
        <section className="ec-card ec-list" aria-label="Waiting alerts">
          <h4>Waiting for a decision ({pending.length})</h4>
          {!pending.length && <p className="muted">Nothing is waiting.</p>}
          <ul>{pending.slice(0, 40).map((a) => (
            <li key={a.id} className={a.id === sel ? "on" : ""}>
              <button onClick={() => setSel(a.id)}>
                <span className="ec-dot" style={{ background: KIND_COLOR[a.kind] ?? "#94979a" }} />
                <span className="ec-l1">{kindText(a.kind)}</span>
                <span className="ec-l2">{a.event.camera.code} {a.event.camera.name} · {fmtTime(a.event.ts)}</span>
              </button></li>))}</ul>
        </section>
        <section className="ec-card ec-view" aria-label="Selected alert">
          {!cur ? <p className="muted">Select an alert to see its camera.</p> : <>
            <h4>{kindText(cur.kind)} · {cur.event.camera.code} {cur.event.camera.name}</h4>
            <div className="ec-media">
              <div><small className="muted">Camera now</small>
                {cur.event.camera.id ? <div className="ec-live"><LiveImage key={cur.event.camera.id} cameraId={cur.event.camera.id} alt={`${cur.event.camera.code} now`} /></div> : <p className="muted">No camera picture.</p>}</div>
              <div><small className="muted">Picture from the event</small><EventSnapshot e={cur.event} lang={lang} /></div>
            </div>
            <p>{cur.event.student ? <>Registered person: <b>{cur.event.student.full_name}</b> ({cur.event.student.student_code})</> : "No registered person."}
              {cur.event.similarity != null && <> · similarity {cur.event.similarity.toFixed(3)}</>} · {cur.event.input_source}</p>
            <p className="muted"><small>A match is provisional and needs a person's review; it is not proof of identity.</small></p>
            <div className="row">
              <button className="primary" disabled={busy} onClick={() => act("acknowledge")}>Approve</button>
              <button disabled={busy} onClick={() => act("dismiss")}>Dismiss</button>
              <button className="ghost" onClick={onOpenAlerts}>More actions in Alerts</button>
            </div></>}
        </section>
      </div>
    </div>
  );
}
