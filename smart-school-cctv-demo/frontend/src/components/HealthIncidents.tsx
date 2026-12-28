import { useCallback, useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { Badge } from "./ui";
import { EVENT_LABEL, Incident, IncidentStatus, STATE_LABEL, duration, groupIncidents, headlineText, modeNote } from "../incidentView";

/** Camera health incidents: one line per camera or recorder fault, from the first confirmed failure to its closure. Observe-only: nothing here sends anything. */
export function HealthIncidents({ tick }: { tick: number }) {
  const [st, setSt] = useState<IncidentStatus | null>(null);
  const [rows, setRows] = useState<Incident[]>([]);
  const [show, setShow] = useState<"open" | "all">("open");
  const [sel, setSel] = useState<Incident | null>(null);
  const load = useCallback(() => {
    api<IncidentStatus>("/health-incidents/status").then(setSt).catch(() => {});
    api<Incident[]>(`/health-incidents?state=${show}&limit=50`).then(setRows).catch(() => {});
  }, [show]);
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load, tick]);
  const open = (i: Incident) => (sel?.id === i.id ? setSel(null) : api<Incident>(`/health-incidents/${i.id}`).then(setSel).catch(() => {}));

  return (
    <section className="panel" aria-label="Camera and recorder incidents">
      <h3>Incidents {st && st.open_total > 0 && <Badge kind="offline">{headlineText(st)}</Badge>}</h3>
      <p className="muted"><small>{modeNote(st)} A camera must stay down for a grace period before an incident opens, and stay healthy for a while before it closes, so a flickering connection is one incident, not many.</small></p>
      <div className="row">
        <button className={show === "open" ? "primary" : "ghost"} onClick={() => setShow("open")}>Open</button>
        <button className={show === "all" ? "primary" : "ghost"} onClick={() => setShow("all")}>All</button>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Fault</th><th>Camera / recorder</th><th>State</th><th>Opened</th><th>Lasted</th><th>Flaps</th><th /></tr></thead>
        <tbody>
          {groupIncidents(rows).flatMap(({ incident: i, children }) => [i, ...children].map((r, n) => {
            const [label, kind] = STATE_LABEL[r.state];
            const sub = n === 0;
            return (
              <tr key={r.id} className={sub ? undefined : "muted"}>
                <td>{sub ? r.kind_label : <>&nbsp;&nbsp;↳ {r.kind_label}</>}</td>
                <td>{r.subject}<br /><small className="muted">{sub && children.length > 0 ? `Affects ${children.length} ${children.length === 1 ? "camera" : "cameras"}: ${children.map((c) => c.subject.split(" ")[0]).join(", ")}` : (r.summary.split(" - ")[1] ?? "")}</small></td>
                <td><Badge kind={kind}>{label}</Badge></td><td>{fmtTime(r.opened_at)}</td><td>{duration(r.duration_s)}</td><td>{r.flap_count}</td>
                <td className="actions"><button className="ghost" onClick={() => open(r)}>{sel?.id === r.id ? "Hide" : "Log"}</button></td>
              </tr>
            );
          }))}
          {!rows.length && <tr><td colSpan={7}>{show === "open" ? "No open incidents." : "No incidents recorded yet."}</td></tr>}
        </tbody>
      </table></div>
      {sel?.events && (
        <div className="table-wrap"><table>
          <thead><tr><th>Time</th><th>Event</th><th>Detail</th></tr></thead>
          <tbody>{sel.events.map((e, n) => <tr key={n}><td>{fmtTime(e.ts)}</td><td>{EVENT_LABEL[e.event] ?? e.event}</td><td>{e.detail}</td></tr>)}</tbody>
        </table></div>
      )}
    </section>
  );
}
