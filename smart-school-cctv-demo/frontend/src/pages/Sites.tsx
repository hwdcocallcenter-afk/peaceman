import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { HealthLite, SiteLite, siteRollup } from "../adminViews";

const LEVEL = { ok: ["ok", "All monitored cameras healthy"], warn: ["warn", "Some cameras need attention"], bad: ["bad", "Most cameras have a problem"], none: ["mut", "No cameras"] } as const;

/** Sites (stored as branches) with live camera health per site. Read-only: the server has no route to add or edit sites yet. */
export default function Sites({ tick }: { tick: number }) {
  const [sites, setSites] = useState<SiteLite[] | null>(null);
  const [health, setHealth] = useState<HealthLite[] | null>(null);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState<number | null>(null);
  const load = useCallback(() => {
    api<SiteLite[]>("/branches").then((s) => { setSites(s); setErr(""); }).catch((e) => setErr((e as Error).message));
    api<HealthLite[]>("/cameras/health").then(setHealth).catch((e) => setErr((e as Error).message));
  }, []);
  useEffect(() => { load(); }, [load, tick]);
  const roll = useMemo(() => siteRollup(sites ?? [], health ?? []), [sites, health]);
  const cur = roll.find((r) => r.site.id === sel) ?? null;
  const camsOf = (name: string) => (health ?? []).filter((h) => h.branch === name);

  return (
    <div className="np">
      <header className="np-head"><div><h2>Sites</h2><p className="muted">Where cameras are installed. Camera counts and states come from the live health monitor.</p></div><button onClick={load}>Refresh</button></header>
      <p className="np-note">Adding, renaming or locating sites, and buildings or floor plans, need new server functions that have not been approved yet. This page shows what exists.</p>
      {err && <p className="error" role="alert">Sites could not be loaded: {err}</p>}
      <div className="np-split">
        <div className="table-wrap">
          <table><thead><tr><th>Site</th><th>City</th><th>Status</th><th>Cameras</th><th>Healthy</th><th>Problems</th><th>Demo</th></tr></thead>
            <tbody>
              {sites === null && !err && <tr><td colSpan={7} className="muted">Loading...</td></tr>}
              {sites !== null && !sites.length && <tr><td colSpan={7} className="muted">No sites exist.</td></tr>}
              {roll.map((r) => (
                <tr key={r.site.id} className={`np-row${sel === r.site.id ? " sel" : ""}`} tabIndex={0} onClick={() => setSel(r.site.id)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSel(r.site.id); } }} aria-selected={sel === r.site.id}>
                  <td><b>{r.site.name}</b></td><td>{r.site.city || "-"}</td><td><span className={`np-chip ${r.site.active ? "ok" : "mut"}`}>{r.site.active ? "Active" : "Inactive"}</span></td>
                  <td>{health ? r.cameras : "-"}</td><td>{health ? r.healthy : "-"}</td>
                  <td>{health ? <span className={`np-chip ${LEVEL[r.level][0]}`}>{r.problems}</span> : "-"}</td><td>{health ? r.demo : "-"}</td></tr>))}
            </tbody></table>
        </div>
        <aside className="panel np-detail" aria-live="polite">
          {!cur && <p className="muted">Select a site to see its cameras.</p>}
          {cur && <>
            <h3>{cur.site.name}</h3>
            <p><span className={`np-chip ${LEVEL[cur.level][0]}`}>{LEVEL[cur.level][1]}</span></p>
            <ul className="np-list">{camsOf(cur.site.name).map((c) => <li key={c.id}><b>{c.code}</b> {c.name} <span className={`np-chip ${c.health_state === "healthy" ? "ok" : c.health_state === "demo" ? "info" : ["offline", "reconnecting", "no_recent_frames"].includes(c.health_state) ? "bad" : "mut"}`}>{c.health_state.replace(/_/g, " ")}</span></li>)}
              {!camsOf(cur.site.name).length && <li className="muted">No camera is assigned to this site.</li>}</ul>
          </>}
        </aside>
      </div>
    </div>
  );
}
