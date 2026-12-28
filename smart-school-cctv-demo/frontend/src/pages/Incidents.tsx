import { useCallback, useEffect, useMemo, useState } from "react";
import { api, fmtTime } from "../api";
import { IncidentRow, durationText, incidentKinds, incidentTone } from "../adminViews";

interface Status { mode: string; enabled: boolean; running: boolean; warming_up: boolean; last_check: string | null; errors: number; open_total: number; open_raw_total: number; correlated_cameras: number }

/** Camera and recorder incidents, from the health-incident engine (/api/health-incidents). Observe-only: this page never sends anything. */
export default function Incidents({ tick }: { tick: number }) {
  const [state, setState] = useState<"open" | "closed" | "all">("open");
  const [kind, setKind] = useState("");
  const [q, setQ] = useState("");
  const [rows, setRows] = useState<IncidentRow[] | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState<number | null>(null);
  const [detail, setDetail] = useState<IncidentRow | null>(null);
  const [detailErr, setDetailErr] = useState("");

  const load = useCallback(() => {
    api<IncidentRow[]>(`/health-incidents?state=${state}&limit=500`).then((r) => { setRows(r); setErr(""); }).catch((e) => setErr((e as Error).message));
    api<Status>("/health-incidents/status").then(setStatus).catch(() => {});
  }, [state]);
  useEffect(() => { load(); }, [load, tick]);
  useEffect(() => { const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);
  useEffect(() => {
    if (sel == null) { setDetail(null); return; }
    setDetailErr("");
    api<IncidentRow>(`/health-incidents/${sel}`).then(setDetail).catch((e) => { setDetail(null); setDetailErr((e as Error).message); });
  }, [sel, tick]);

  const kinds = useMemo(() => incidentKinds(rows ?? []), [rows]);
  const shown = useMemo(() => (rows ?? []).filter((r) => (!kind || r.kind === kind) && (!q || `${r.subject} ${r.kind_label} ${r.summary ?? ""}`.toLowerCase().includes(q.toLowerCase()))), [rows, kind, q]);

  return (
    <div className="np">
      <header className="np-head"><div><h2>Incidents</h2><p className="muted">Camera and recorder faults detected by the health monitor. Observe-only: no message is sent from here.</p></div>
        <button onClick={load}>Refresh</button></header>

      {status && !status.enabled && <p className="notice" role="status">The incident engine is switched off on the server (HEALTH_INCIDENTS_ENABLED), so no new incidents are being opened. Existing records are still listed.</p>}
      {status?.enabled && status.warming_up && <p className="notice" role="status">The incident engine has just started and is still warming up.</p>}

      <div className="kpis">
        <div className="kpi"><small>Open (root causes)</small><span>{status ? status.open_total : "-"}</span><small>{status ? `${status.open_raw_total} open records in total` : ""}</small></div>
        <div className="kpi"><small>Cameras inside a recorder outage</small><span>{status ? status.correlated_cameras : "-"}</span><small>counted once, under the outage</small></div>
        <div className="kpi"><small>Engine</small><span className="np-small">{status ? (status.enabled ? (status.running ? "Running" : "Stopped") : "Off") : "-"}</span><small>{status?.last_check ? `last check ${fmtTime(status.last_check)}` : "no check yet"}</small></div>
      </div>

      <div className="filters">
        <label>State<select value={state} onChange={(e) => { setState(e.target.value as typeof state); setSel(null); }}><option value="open">Open</option><option value="closed">Closed</option><option value="all">All</option></select></label>
        <label>Type<select value={kind} onChange={(e) => setKind(e.target.value)}><option value="">All types</option>{kinds.map((k) => <option key={k.kind} value={k.kind}>{k.label}</option>)}</select></label>
        <label className="np-grow">Search<input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Camera, recorder or summary" /></label>
      </div>
      {err && <p className="error" role="alert">Incidents could not be loaded: {err}</p>}

      <div className="np-split">
        <div className="table-wrap">
          <table><thead><tr><th>#</th><th>Fault</th><th>Camera / recorder</th><th>State</th><th>Opened</th><th>Lasted</th><th>Flaps</th></tr></thead>
            <tbody>
              {rows === null && !err && <tr><td colSpan={7} className="muted">Loading...</td></tr>}
              {rows !== null && !shown.length && <tr><td colSpan={7} className="muted">{rows.length ? "No incident matches the filters." : state === "open" ? "No open incidents. Cameras and recorders report no fault." : "No incidents recorded."}</td></tr>}
              {shown.map((r) => { const t = incidentTone(r); return (
                <tr key={r.id} className={`np-row${sel === r.id ? " sel" : ""}`} tabIndex={0} onClick={() => setSel(r.id)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSel(r.id); } }} aria-selected={sel === r.id}>
                  <td>{r.id}</td><td>{r.kind_label}{r.covered_by_parent && <small className="muted"> · part of {r.parent_subject}</small>}</td><td>{r.subject}</td>
                  <td><span className={`np-chip ${t.tone}`}>{t.word}</span></td><td>{fmtTime(r.opened_at ?? "")}</td><td>{durationText(r.duration_s)}</td><td>{r.flap_count}</td></tr>); })}
            </tbody></table>
        </div>
        <aside className="panel np-detail" aria-live="polite">
          {sel == null && <p className="muted">Select an incident to see its timeline and affected cameras.</p>}
          {detailErr && <p className="error" role="alert">{detailErr}</p>}
          {detail && <>
            <h3>#{detail.id} · {detail.kind_label}</h3>
            <dl className="np-kv"><dt>Subject</dt><dd>{detail.subject}</dd><dt>State</dt><dd><span className={`np-chip ${incidentTone(detail).tone}`}>{incidentTone(detail).word}</span> <small className="muted">{detail.state}</small></dd>
              <dt>Opened</dt><dd>{fmtTime(detail.opened_at ?? "")}</dd><dt>Recovered</dt><dd>{detail.recovered_at ? fmtTime(detail.recovered_at) : "-"}</dd>
              <dt>Closed</dt><dd>{detail.closed_at ? fmtTime(detail.closed_at) : "-"}</dd><dt>Duration</dt><dd>{durationText(detail.duration_s)}</dd>{detail.summary && <><dt>Summary</dt><dd>{detail.summary}</dd></>}</dl>
            {!!detail.affected_cameras?.length && <><h4>Affected cameras ({detail.affected_camera_count})</h4><ul className="np-list">{detail.affected_cameras.map((c) => <li key={c.incident_id}>{c.subject} <span className={`np-chip ${c.closed ? "ok" : "bad"}`}>{c.closed ? "Closed" : "Open"}</span></li>)}</ul></>}
            <h4>Timeline</h4>
            <ul className="np-list">{(detail.events ?? []).map((e, i) => <li key={i}><b>{fmtTime(e.ts ?? "")}</b> {e.event}{e.detail ? <small className="muted"> · {e.detail}</small> : null}</li>)}
              {!detail.events?.length && <li className="muted">No events recorded.</li>}</ul>
          </>}
        </aside>
      </div>
    </div>
  );
}
