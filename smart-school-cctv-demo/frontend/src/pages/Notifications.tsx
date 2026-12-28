import { useCallback, useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { Icon } from "../components/icons";
import { Badge, useBranches } from "../components/ui";
import { SmsOutbox } from "../components/SmsOutbox";

interface Recipient { id: number; name: string; channel: string; enabled: boolean; destination: string; branch_ids: number[] }
interface Status { sms_configured: boolean; message: string; includes_name: boolean; unknown_face_alerts: boolean }

interface EmailStatus {
  configured: boolean; problem: string | null; sender: string | null; recipient: string | null; verified_by_test: boolean;
  transport?: "gmail_api" | "smtp"; authorised_account?: string | null;
  last_test: { status: string; detail: string; ts: string } | null;
  startup_check: { status: string; detail: string; ts: string } | null;
}

/** Gmail alert emails: configuration state, and a real test email. "Sent" is shown only if Gmail actually accepted the message. */
function EmailPanel() {
  const [st, setSt] = useState<EmailStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const load = useCallback(() => { api<EmailStatus>("/notifications/email/status").then(setSt).catch(() => {}); }, []);
  useEffect(load, [load]);
  const test = async () => {
    setBusy(true); setErr("");
    try { await api("/notifications/email/test", { method: "POST" }); load(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  if (!st) return null;
  const t = st.last_test;
  return (
    <section className="panel" aria-label="Email alerts">
      <h3><Icon name="mail" size={20} /> Email alerts (Gmail)</h3>
      {st.configured
        ? <p className="notice" style={{ background: "var(--ok-bg)", color: "var(--ok)" }}><b>Configured.</b> Alerts about registered people are emailed from {st.sender} to {st.recipient}, one email per alert, with no photos or face data.
            {" "}Sent {st.transport === "gmail_api" ? <>through the <b>Gmail API over HTTPS</b>{st.authorised_account && <> (approved by {st.authorised_account})</>}</> : <>by <b>Gmail SMTP</b></>}.
            {!st.verified_by_test && <> Delivery has <b>not been verified yet</b>: send a test email.</>}</p>
        : <p className="notice">{st.problem} Add <code>GMAIL_ADDRESS</code>, <code>GMAIL_APP_PASSWORD</code> (a 16-character Google app password) and <code>ALERT_RECIPIENT_EMAIL</code> to the <code>.env</code> file, then restart the app. No email is sent until then.</p>}
      <p className="muted"><small>Alerts about registered people on live cameras are emailed <b>automatically</b>: nobody needs to press anything. Manual test images, unknown faces and sample data are never emailed.
        {st.startup_check && <> Startup check ({fmtTime(st.startup_check.ts)}): <b>{st.startup_check.status}</b> - {st.startup_check.detail}. A sign-in is not proof of delivery: only a sent test email or alert is.</>}</small></p>
      <div className="row">
        <button className="primary" onClick={test} disabled={busy || !st.configured}>{busy ? "Sending..." : "Send test email"}</button>
        {t && <span className={t.status === "sent" ? "ok-note" : "error"} role="status" style={{ padding: "4px 10px", borderRadius: 8 }}>
          Last test: <b>{t.status}</b> - {t.detail} <small>{fmtTime(t.ts)}</small></span>}
      </div>
      {err && <p className="error" role="alert">{err}</p>}
    </section>
  );
}
export default function Notifications() {
  const branches = useBranches();
  const [st, setSt] = useState<Status | null>(null);
  const [rows, setRows] = useState<Recipient[]>([]);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [sites, setSites] = useState<number[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => {
    api<Status>("/notifications/status").then(setSt).catch(() => {});
    api<Recipient[]>("/notifications/recipients").then(setRows).catch(() => {});
  }, []);
  useEffect(load, [load]);
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); setMsg({ ok: true, text: ok }); load(); } catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
  };
  const bname = (id: number) => branches.find((b) => b.id === id)?.name ?? `#${id}`;

  return (
    <>
      <h2>Notifications</h2>
      <EmailPanel />
      <SmsOutbox />
      <p className="muted">Recipients are told only when a registered person is matched reliably. Unidentified faces never notify anyone. Messages contain the alert text only, never photos or face data, and state that a match is a candidate that needs human verification.</p>
      {st && <p className="notice" style={st.sms_configured ? { background: "var(--ok-bg)", color: "var(--ok)" } : undefined}>
        <b>{st.sms_configured ? "SMS configured" : "SMS unavailable"}:</b> {st.message}
        {st.sms_configured && <> Delivery to real phones has not been verified by this system; check the delivery log on each alert.</>}
      </p>}
      {msg && <p className={msg.ok ? "notice" : "error"} role="status">{msg.text}</p>}
      <div className="panel form" style={{ maxWidth: 520 }}>
        <h3>Add recipient</h3>
        <label>Name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Duty officer, Riverside" /></label>
        <label>Mobile number (international format)<input value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+15551234567" inputMode="tel" /></label>
        <div><small className="muted">Only alerts from these sites (none ticked = all sites)</small><div className="check-list">
          {branches.map((b) => <label key={b.id}><input type="checkbox" checked={sites.includes(b.id)}
            onChange={() => setSites(sites.includes(b.id) ? sites.filter((x) => x !== b.id) : [...sites, b.id])} />{b.name}</label>)}</div></div>
        <div className="row"><button className="primary" onClick={() => run(async () => {
          await api("/notifications/recipients", { method: "POST", json: { name, phone, branch_ids: sites } });
          setName(""); setPhone(""); setSites([]);
        }, "Recipient added.")}>Add</button></div>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Name</th><th>Channel</th><th>Number</th><th>Sites</th><th>Status</th><th>Actions</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{r.name}</td><td>{r.channel.toUpperCase()}</td><td>{r.destination}</td>
              <td>{r.branch_ids.length ? r.branch_ids.map(bname).join(", ") : "All sites"}</td>
              <td><Badge kind={r.enabled ? "online" : "muted"}>{r.enabled ? "Enabled" : "Disabled"}</Badge></td>
              <td className="actions">
                <button className="ghost" onClick={() => run(() => api(`/notifications/recipients/${r.id}`, { method: "PUT", json: { name: r.name, enabled: !r.enabled, branch_ids: r.branch_ids } }), "Updated.")}>{r.enabled ? "Disable" : "Enable"}</button>
                <button className="danger" onClick={() => window.confirm(`Remove ${r.name}?`) && run(() => api(`/notifications/recipients/${r.id}`, { method: "DELETE" }), "Removed.")}>Remove</button>
              </td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={6}>No recipients yet. Alerts still appear on the dashboard.</td></tr>}
        </tbody>
      </table></div>
    </>
  );
}
