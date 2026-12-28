import { useState } from "react";
import { ApiError, api } from "../api";

/** The signed-in person's own security: two-step verification (TOTP) and signing out everywhere. Uses the existing /api/auth routes only. */
export default function Account({ username, role, onSignedOut }: { username: string; role: string; onSignedOut: () => void }) {
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [offPw, setOffPw] = useState("");
  const [offCode, setOffCode] = useState("");
  const [msg, setMsg] = useState<{ kind: "ok" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setMsg(null);
    try { await fn(); } catch (e) { setMsg({ kind: "bad", text: e instanceof ApiError ? e.message : "The server could not be reached." }); } finally { setBusy(false); }
  };
  const digits = (v: string) => v.replace(/\D/g, "").slice(0, 6);
  return (
    <div className="np">
      <header className="np-head"><div><h2>My account</h2><p className="muted">Signed in as <b>{username}</b> · {role === "admin" ? "Administrator" : "Reviewer"}</p></div></header>
      {msg && <p className={msg.kind === "ok" ? "np-ok" : "error"} role={msg.kind === "ok" ? "status" : "alert"}>{msg.text}</p>}
      <div className="np-grid2">
        <section className="panel"><h3>Two-step verification</h3>
          <p className="muted">Adds a 6-digit code from an authenticator app at every sign-in.</p>
          {!setup && <button className="primary" disabled={busy} onClick={() => run(async () => { setSetup(await api("/auth/mfa/setup", { method: "POST" })); setCode(""); })}>Set up two-step verification</button>}
          {setup && <div className="np-form">
            <p>1. In your authenticator app choose <b>Enter a setup key</b> and type this key:</p>
            <p><code className="np-secret" aria-label="Setup key">{setup.secret.replace(/(.{4})/g, "$1 ").trim()}</code></p>
            <p className="muted np-small">Or open this link on the phone that has the app: <a href={setup.otpauth_uri}>add to authenticator</a>. The key is shown only now.</p>
            <label>2. Enter the 6-digit code it shows<input value={code} onChange={(e) => setCode(digits(e.target.value))} inputMode="numeric" autoComplete="one-time-code" maxLength={6} /></label>
            <div className="row"><button className="primary" disabled={busy || code.length !== 6} onClick={() => run(async () => { await api("/auth/mfa/enable", { method: "POST", json: { code } }); setSetup(null); setMsg({ kind: "ok", text: "Two-step verification is on. You will be asked for a code at the next sign-in." }); })}>Turn on</button>
              <button className="ghost" disabled={busy} onClick={() => setSetup(null)}>Cancel</button></div>
          </div>}
          <p className="muted np-small">If it is already on, the server says so; turn it off below first to replace the authenticator.</p>
          <h4>Turn off</h4>
          <div className="np-form">
            <label>Password<input type="password" value={offPw} onChange={(e) => setOffPw(e.target.value)} autoComplete="current-password" /></label>
            <label>Current 6-digit code<input value={offCode} onChange={(e) => setOffCode(digits(e.target.value))} inputMode="numeric" autoComplete="one-time-code" maxLength={6} /></label>
            <button className="danger" disabled={busy || !offPw || offCode.length !== 6} onClick={() => run(async () => { await api("/auth/mfa/disable", { method: "POST", json: { password: offPw, code: offCode } }); setOffPw(""); setOffCode(""); setMsg({ kind: "ok", text: "Two-step verification is off. Other sessions were signed out." }); })}>Turn off two-step verification</button>
          </div>
        </section>
        <section className="panel"><h3>Sessions</h3>
          <p className="muted">Signs this account out on every browser and device, including this one.</p>
          <button className="danger" disabled={busy} onClick={() => { if (window.confirm("Sign out of SmartCamira on every device, including this one?")) run(async () => { await api("/auth/logout-all", { method: "POST" }); onSignedOut(); }); }}>Sign out everywhere</button>
          <p className="muted np-small">A list of individual sessions and changing the password from here need new server functions that have not been approved yet.</p>
        </section>
      </div>
    </div>
  );
}
