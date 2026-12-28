import { useCallback, useEffect, useMemo, useState } from "react";
import { AiResult, api } from "../api";
import { FilterBar, Filters, emptyFilters, useBranches, useConfig } from "../components/ui";
import type { EventCenterData } from "../eventCenterView";
import { dayTotals, kindRows, reportCsv } from "../adminViews";

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a"); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function Reports() {
  const branches = useBranches();
  const cfg = useConfig();
  const [days, setDays] = useState(7);
  const [site, setSite] = useState("");
  const [data, setData] = useState<EventCenterData | null>(null);
  const [dataErr, setDataErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [f, setF] = useState<Filters>(emptyFilters);
  const [out, setOut] = useState<AiResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const load = useCallback(() => {
    setLoading(true);
    api<EventCenterData>(`/event-center?days=${days}${site ? `&branch_id=${site}` : ""}`).then((d) => { setData(d); setDataErr(""); }).catch((e) => setDataErr((e as Error).message)).finally(() => setLoading(false));
  }, [days, site]);
  useEffect(() => { load(); }, [load]);
  const kinds = useMemo(() => (data ? kindRows(data) : []), [data]);
  const perDay = useMemo(() => (data ? dayTotals(data) : []), [data]);
  const max = Math.max(1, ...perDay.map((d) => d.total));

  const run = async (kind: "daily-summary" | "report") => {
    setBusy(true); setErr("");
    try {
      setOut(await api<AiResult>(`/ai/${kind}`, { method: "POST", json: { branch_id: f.branch_id ? Number(f.branch_id) : null, date_from: f.date_from || null, date_to: f.date_to || null } }));
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };

  return (
    <div className="np">
      <header className="np-head"><div><h2>Reports</h2><p className="muted">Alert statistics counted from your organisation's alerts, and optional written drafts.</p></div>
        <div className="row"><label className="np-inline">Period<select value={days} onChange={(e) => setDays(Number(e.target.value))}>{[1, 7, 14, 30].map((d) => <option key={d} value={d}>{d === 1 ? "Today" : `Last ${d} days`}</option>)}</select></label>
          <label className="np-inline">Site<select value={site} onChange={(e) => setSite(e.target.value)}><option value="">All sites</option>{branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
          <button onClick={load} disabled={loading}>Refresh</button>
          <button disabled={!data} onClick={() => data && download(`smartcamira-alerts-${days}d${site ? `-site${site}` : ""}.csv`, reportCsv(data))}>Export CSV</button></div></header>
      {dataErr && <p className="error" role="alert">Statistics could not be loaded: {dataErr}</p>}
      {data && <p className="muted np-small">Times in {data.timezone}. {site ? branches.find((b) => String(b.id) === site)?.name : "All sites"}.</p>}

      <div className="kpis">
        <div className="kpi"><small>Alerts in period</small><span>{data ? data.window_total : "-"}</span></div>
        <div className="kpi"><small>Processed</small><span>{data ? data.window_processed : "-"}</span><small>{data?.processing_rate != null ? `${data.processing_rate}% processing rate` : "no alerts in period"}</small></div>
        <div className="kpi"><small>Waiting now</small><span>{data ? data.pending_total : "-"}</span></div>
      </div>

      <div className="np-grid2">
        <section className="panel"><h3>Alerts per day</h3>
          {loading && !data && <p className="muted">Loading...</p>}
          {data && !perDay.some((d) => d.total) && <p className="muted">No alerts in this period.</p>}
          {data && perDay.some((d) => d.total) && <div className="np-bars" role="img" aria-label={perDay.map((d) => `${d.date}: ${d.total}`).join(", ")}>
            {perDay.map((d) => <div key={d.date} className="np-bar"><i style={{ height: `${(d.total / max) * 100}%` }} /><b>{d.total}</b><small>{d.date.slice(5)}</small></div>)}</div>}
        </section>
        <section className="panel"><h3>Alerts by type</h3>
          <div className="table-wrap"><table><thead><tr><th>Type</th><th>Total</th><th>Processed</th><th>Pending</th></tr></thead><tbody>
            {kinds.map((k) => <tr key={k.kind}><td>{k.label}</td><td>{k.total}</td><td>{k.processed}</td><td>{k.pending}</td></tr>)}
            {data && !kinds.length && <tr><td colSpan={4} className="muted">No alerts in this period.</td></tr>}
          </tbody></table></div>
          <h4>Cameras with pending alerts</h4>
          <ul className="np-list">{(data?.top_cameras ?? []).map((c) => <li key={c.code}><b>{c.code}</b> {c.name} · {c.pending} pending</li>)}{data && !data.top_cameras.length && <li className="muted">None.</li>}</ul>
        </section>
      </div>

      <section className="panel"><h3>Written drafts</h3>
        <p className="muted">Drafted from aggregate counts only. No images, face data or names are sent to the AI service. Drafts must be checked before use.</p>
        {cfg && !cfg.ai_configured && <p className="notice">Anthropic is not configured (no API key in .env). Template summaries are shown instead.</p>}
        <FilterBar value={f} onChange={setF} branches={branches} />
        <div className="row">
          <button className="primary" disabled={busy} onClick={() => run("daily-summary")}>Daily operations summary</button>
          <button disabled={busy} onClick={() => run("report")}>Draft management report</button>
        </div>
        {err && <p className="error">{err}</p>}
        {out && <div className={`panel ai ${out.source}`}><pre>{out.text}</pre><small>{out.source === "anthropic" ? "AI-generated draft" : "Template fallback"} - {out.note}</small></div>}
      </section>
    </div>
  );
}
