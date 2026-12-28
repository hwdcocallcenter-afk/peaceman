import { useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { configRows } from "../adminViews";

interface SmsStatus { sms_configured: boolean; sms_provider: string | null; message: string }
interface EmailStatus { configured: boolean; transport: string | null; problem: string | null; last_test: { status?: string; ts?: string } | null; verified_by_test: boolean }

/** System settings as the server reports them. Read-only: settings live in the server configuration and change only when an administrator edits it and restarts. */
export default function Settings() {
  const [cfg, setCfg] = useState<Record<string, unknown> | null>(null);
  const [sms, setSms] = useState<SmsStatus | null>(null);
  const [email, setEmail] = useState<EmailStatus | null>(null);
  const [errs, setErrs] = useState<string[]>([]);
  useEffect(() => {
    const fail = (what: string) => (e: unknown) => setErrs((x) => [...x, `${what}: ${(e as Error).message}`]);
    api<Record<string, unknown>>("/config").then(setCfg).catch(fail("Configuration"));
    api<SmsStatus>("/notifications/status").then(setSms).catch(fail("SMS status"));
    api<EmailStatus>("/notifications/email/status").then(setEmail).catch(fail("Email status"));
  }, []);
  return (
    <div className="np">
      <header className="np-head"><div><h2>Settings</h2><p className="muted">How this server is configured. Values are read from the server; nothing on this page changes them.</p></div></header>
      <p className="np-note">Settings are kept in the server's configuration file and take effect after a restart. Editing them from this page needs a new, approved server function. Recognition thresholds and image-quality gates are never shown or editable here.</p>
      {errs.map((e) => <p key={e} className="error" role="alert">{e}</p>)}
      <div className="np-grid2">
        <section className="panel"><h3>General and recognition</h3>
          {!cfg && !errs.length && <p className="muted">Loading...</p>}
          {cfg && <dl className="np-kv">{configRows(cfg).map(([k, v]) => <div key={k} className="np-kvr"><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
          {cfg && cfg.face_engine_available === false && <p className="error">Face engine unavailable: {String(cfg.face_engine_error ?? "")}</p>}
        </section>
        <section className="panel"><h3>Integrations</h3>
          <dl className="np-kv">
            <div className="np-kvr"><dt>Email alerts</dt><dd>{email ? (email.configured ? <span className="np-chip ok">Configured{email.transport ? ` (${email.transport === "gmail_api" ? "Gmail API" : email.transport})` : ""}</span> : <span className="np-chip mut">{email.problem ?? "Not configured"}</span>) : "-"}</dd></div>
            <div className="np-kvr"><dt>Last email test</dt><dd>{email?.last_test?.status ? `${email.last_test.status}${email.last_test.ts ? ` · ${fmtTime(email.last_test.ts)}` : ""}` : "Not tested since the server started"}{email && !email.verified_by_test ? " (not verified)" : ""}</dd></div>
            <div className="np-kvr"><dt>SMS</dt><dd>{sms ? <span className={`np-chip ${sms.sms_configured ? "ok" : "mut"}`}>{sms.sms_configured ? `Configured (${sms.sms_provider})` : "Not configured"}</span> : "-"}</dd></div>
            <div className="np-kvr"><dt>AI summaries</dt><dd>{cfg ? (cfg.ai_configured ? "Configured" : "Not configured (template fallback)") : "-"}</dd></div>
          </dl>
          {sms && !sms.sms_configured && <p className="muted np-small">{sms.message}</p>}
          <p className="muted np-small">Secrets (passwords, keys) are never sent to this page.</p>
        </section>
      </div>
    </div>
  );
}
