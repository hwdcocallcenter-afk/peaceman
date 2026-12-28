import { Fragment, useCallback, useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { Badge } from "./ui";
import { KIND, OutboxRow, OutboxStatus, ROLE, STATUS, Sample, modeNote, statusLabel, summary, switchLabel } from "../outboxView";

/** Incident SMS outbox: what the system WOULD send about camera and recorder incidents, to whom, and what became of it. Dry run: nothing is sent in this version. */
export function SmsOutbox() {
  const [st, setSt] = useState<OutboxStatus | null>(null);
  const [rows, setRows] = useState<OutboxRow[]>([]);
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const [samples, setSamples] = useState<Sample[] | null>(null);
  const load = useCallback(() => {
    api<OutboxStatus>("/notification-outbox/status").then(setSt).catch(() => {});
    api<OutboxRow[]>(`/notification-outbox?limit=50${filter ? `&status=${filter}` : ""}`).then(setRows).catch(() => {});
  }, [filter]);
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load]);
  const [msg, setMsg] = useState("");
  const pause = () => api("/notification-outbox/switch", { method: "POST", json: { paused: true, reason: "paused by an administrator" } }).then(() => { setMsg(""); load(); }).catch((e) => setMsg(e.message));
  const resume = () => {
    const reason = window.prompt("Why is sending being resumed? (recorded in the audit log)", "");
    if (!reason) return;
    if (window.prompt("Real messages may be sent once sending is active. Type RESUME to confirm.", "") !== "RESUME") return;
    api("/notification-outbox/switch", { method: "POST", json: { paused: false, reason, confirm: "RESUME" } }).then(() => { setMsg(""); load(); }).catch((e) => setMsg(e.message));
  };
  const wording = () => (samples ? setSamples(null) : api<Sample[]>("/notification-outbox/preview").then(setSamples).catch(() => {}));

  return (
    <section className="panel" aria-label="Incident SMS outbox (dry run)">
      <h3>Incident SMS (dry run) {st && st.enabled && st.total > 0 && <Badge kind="demo">{summary(st.by_status)}</Badge>}</h3>
      <p className="notice">{modeNote(st)}</p>
      {st && st.enabled && (st.mode === "live_test" || st.mode === "live") && (
        <div className="row">
          <b>{switchLabel(st.paused)}</b>
          {st.paused ? <button className="primary" onClick={resume}>Resume sending...</button> : <button className="danger" onClick={pause}>Pause sending</button>}
        </div>
      )}
      {msg && <p className="error" role="alert">{msg}</p>}
      {st?.consent && <p className="muted"><small>SMS consent recorded for {st.consent.granted} of {st.consent.active_officers} active officers. Real messages go only to officers with recorded consent.</small></p>}
      {st && st.enabled && (
        <p className="muted"><small>Fault messages go to the camera group's officers; recorder outages and unstable cameras to the IT Team (recorders also to the Senior Officer); the Senior Officer is told once
          when an incident is still open after {Math.round(st.rules.escalate_after_s / 60)} minutes; a recovery message goes out only when an incident closes and only to those who were told it was down.
          Limits: {st.limits.per_recipient_hour} per officer per hour, {st.limits.per_hour} per hour and {st.limits.per_day} per day overall. Last hour: {st.last_hour}, last day: {st.last_day}.</small></p>
      )}
      <div className="row">
        <select value={filter} aria-label="Show messages with status" onChange={(e) => setFilter(e.target.value)}>
          <option value="">All statuses</option>
          {Object.keys(STATUS).map((k) => <option key={k} value={k}>{statusLabel(k)}</option>)}
        </select>
        <button className="ghost" onClick={wording}>{samples ? "Hide wording" : "Preview wording (Somali / English)"}</button>
      </div>
      {samples && (
        <div className="table-wrap"><table>
          <thead><tr><th>Message</th><th>Text (Somali, then English)</th><th>SMS parts</th></tr></thead>
          <tbody>{samples.map((x) => <tr key={x.label}><td>{x.label}</td><td style={{ whiteSpace: "pre-line" }}>{x.body}</td><td>{x.segments} ({x.characters} characters)</td></tr>)}</tbody>
        </table></div>
      )}
      <div className="table-wrap"><table>
        <thead><tr><th>Planned</th><th>To</th><th>Kind</th><th>Incident</th><th>Status</th><th>Reason</th><th /></tr></thead>
        <tbody>
          {rows.map((r) => (
            <Fragment key={r.id}>
              <tr>
                <td>{fmtTime(r.created_at ?? "")}</td><td>{r.recipient}<br /><small className="muted">{ROLE[r.role] ?? r.role}</small></td><td>{KIND[r.kind] ?? r.kind}</td><td>#{r.incident_id ?? "-"}</td>
                <td><Badge kind={STATUS[r.status]?.[1] ?? "muted"}>{statusLabel(r.status)}</Badge></td><td><small>{r.reason}</small></td>
                <td className="actions"><button className="ghost" onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? "Hide" : "Text"}</button></td>
              </tr>
              {open === r.id && <tr><td colSpan={7} style={{ whiteSpace: "pre-line" }}>{r.body}<br /><small className="muted">{r.segments} SMS part(s), {r.attempts} attempt(s). {r.real_message_sent ? "Sent." : "Not sent: dry run."}</small></td></tr>}
            </Fragment>
          ))}
          {!rows.length && <tr><td colSpan={7}>{st && !st.enabled ? "Switched off." : "No messages yet."}</td></tr>}
        </tbody>
      </table></div>
    </section>
  );
}
