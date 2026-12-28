import { useCallback, useEffect, useState } from "react";
import { AuditRec, api, fmtTime, qs } from "../api";

export default function Audit() {
  const [rows, setRows] = useState<AuditRec[]>([]);
  const [q, setQ] = useState("");
  const [actor, setActor] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    api<AuditRec[]>(`/audit${qs({ q, actor, date_from: from, date_to: to, limit: 200 })}`).then((r) => { setRows(r); setErr(""); }).catch((e) => setErr(e.message));
  }, [q, actor, from, to]);
  useEffect(() => { load(); }, [load]);
  return (
    <>
      <h2>Audit log</h2>
      <p className="muted">Who changed or viewed what. Sign-ins, registry and rule changes, camera changes, alert reviews and views of reference photos or evidence frames are recorded. Biometric data and note text are never logged.</p>
      <div className="filters">
        <label>Action contains<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. enroll, alert, login" /></label>
        <label>Actor<input value={actor} onChange={(e) => setActor(e.target.value)} /></label>
        <label>From<input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label>To<input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <button onClick={load}>Refresh</button>
        <a className="button-link" href={`/api/audit/export${qs({ q, actor, date_from: from, date_to: to })}`} download title="Download the filtered log as a CSV file (the export is recorded in the log)">Export CSV</a>
      </div>
      {err && <p className="error">{err}</p>}
      <div className="table-wrap"><table>
        <thead><tr><th>Time</th><th>Actor</th><th>Role</th><th>Action</th><th>Status</th><th>Detail</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.id}><td>{fmtTime(r.ts)}</td><td>{r.actor}</td><td>{r.role}</td><td>{r.action}</td><td>{r.status_code ?? ""}</td><td>{r.detail}</td></tr>)}
          {!rows.length && <tr><td colSpan={6}>No entries.</td></tr>}</tbody>
      </table></div>
    </>
  );
}
