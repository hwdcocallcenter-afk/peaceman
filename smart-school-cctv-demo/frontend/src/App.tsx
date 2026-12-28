import { LiveView } from "./pages/LiveView";
import EventCenter from "./pages/EventCenter";
import { useEffect, useRef, useState } from "react";
import { ApiError, AppConfig, Dashboard as DashData, OUTCOME_LABEL, api, fmtTime, setDisplayTimezone, setUnauthorizedHandler } from "./api";
import { LOGIN_TEXT, cleanCode, loginErrorKey, markSessionEnded, takeSessionEnded } from "./loginView";
import Alerts from "./pages/Alerts";
import CameraGroups from "./pages/CameraGroups";
import Cameras from "./pages/Cameras";
import Officers from "./pages/Officers";
import Dashboard from "./pages/Dashboard";
import Health from "./pages/Health";
import Investigations from "./pages/Investigations";
import Notifications from "./pages/Notifications";
import PersonHistory from "./pages/PersonHistory";
import Playback from "./pages/Playback";
import SnapshotArchive from "./pages/SnapshotArchive";
import Audit from "./pages/Audit";
import History from "./pages/History";
import Lab from "./pages/Lab";
import Reports from "./pages/Reports";
import Students from "./pages/Students";
import Incidents from "./pages/Incidents";
import Sites from "./pages/Sites";
import Users from "./pages/Users";
import Settings from "./pages/Settings";
import Account from "./pages/Account";
import { useLive } from "./useLive";
import { useAlerts } from "./useAlerts";
import { AlertBanners } from "./components/AlertBanners";
import { VoiceAlerts, VoiceTestReport } from "./components/VoiceAlerts";
import { initLang, setLang, useLang } from "./lang";
import { Icon, IconName } from "./components/icons";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { NavView, SideNav } from "./components/SideNav";
import { loadState, saveState, setLayout } from "./liveView";
import { TopClock } from "./components/TopClock";

type Page = "dashboard" | "events" | "live" | "cameras" | "students" | "lab" | "alerts" | "history" | "audit" | "reports" | "health" | "notifications" | "sightings" | "archive" | "playback" | "investigations" | "groups" | "officers" | "incidents" | "sites" | "users" | "settings" | "account";
const APP_VERSION = "1.0.0";  // the project's package.json version
const NAV: [Page, string, boolean, IconName][] = [["dashboard", "Dashboard", false, "grid"], ["live", "Live View", false, "expand"], ["events", "Event Center", false, "gauge"], ["cameras", "Cameras", false, "video"], ["health", "Camera health", false, "pulse"],
  ["students", "Registry", true, "users"], ["alerts", "Alerts", false, "alert"], ["history", "History", false, "clock"], ["archive", "Kaydka Sawirrada", false, "image"], ["playback", "Recorder playback", true, "clock"],
  ["sightings", "Person history", true, "scan"], ["lab", "Manual Test", true, "flask"], ["audit", "Audit log", true, "list"], ["notifications", "Notifications", true, "bell"],
  ["investigations", "Video Investigation", false, "scan"], ["reports", "Reports", false, "report"],
  ["groups", "Camera Groups", true, "video"], ["officers", "Officers", true, "users"],
  ["incidents", "Incidents", false, "alert"], ["sites", "Sites", false, "map"], ["users", "Users & Roles", true, "users"], ["settings", "Settings", true, "settings"], ["account", "My account", false, "shield"]];
function Login({ onLogin }: { onLogin: () => void }) {
  // Approved design "Page 1: Login". Same server calls as before (/auth/login, /auth/login/mfa); only the screen and its messages changed.
  const lang = useLang();
  const t = LOGIN_TEXT[lang];
  useEffect(() => { initLang("en"); }, []);  // the saved language, else English: the server default is only known after sign-in
  const [u, setU] = useState("admin");  // pre-filled on purpose: the owner uses it for testing; do not remove
  const [p, setP] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [errKey, setErrKey] = useState<string>(() => (takeSessionEnded() ? "sessionEnded" : ""));
  const [serverMsg, setServerMsg] = useState("");
  const [challenge, setChallenge] = useState("");  // set when the account has MFA enabled
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [forgot, setForgot] = useState(false);
  const [copied, setCopied] = useState(false);
  const step = challenge ? "mfa" : "password";
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    try {
      if (challenge) { await api("/auth/login/mfa", { method: "POST", json: { challenge, code } }); onLogin(); return; }
      const r = await api<{ mfa_required?: boolean; challenge?: string }>("/auth/login", { method: "POST", json: { username: u, password: p } });
      if (r.mfa_required && r.challenge) { setChallenge(r.challenge); setErrKey(""); } else onLogin();
    } catch (x) {
      const status = x instanceof ApiError ? x.status : 0;  // 0: the request never got an answer
      const k = loginErrorKey(status, step);
      setErrKey(k); setServerMsg(k === "server" ? (x as Error).message : "");
      if (k === "wrongCode") setCode("");
    } finally { setBusy(false); }
  };
  const copyRequest = () => {
    try { void navigator.clipboard.writeText(t.forgotMessage(u.trim())).then(() => setCopied(true)).catch(() => {}); } catch { /* clipboard may be blocked */ }
  };
  const msg = errKey === "server" ? serverMsg : errKey ? t[errKey as keyof typeof t] as string : "";
  const msgKind = errKey === "sessionEnded" ? "info" : errKey === "throttled" ? "warn" : "bad";
  return (
    <div className="login-page">
      <div className="login-top"><span>{window.location.host}</span>
        <span className="login-lang" role="group" aria-label="Language">
          <button type="button" className={lang === "en" ? "on" : ""} aria-pressed={lang === "en"} onClick={() => setLang("en")}>EN</button>
          <button type="button" className={lang === "so" ? "on" : ""} aria-pressed={lang === "so"} onClick={() => setLang("so")}>SO</button></span></div>
      <form className="login panel" onSubmit={submit}>
        <h1 className="login-brand"><span className="tb-logo"><Icon name="video" size={22} /></span>SmartCamira</h1>
        <p className="login-sub muted">{t.subtitle}</p>
        {msg && <p className={`login-msg ${msgKind}`} role={msgKind === "info" ? "status" : "alert"}>{msg}</p>}
        {!challenge && <>
          <label>{t.username} <input value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" autoFocus /></label>
          <label>{t.password}
            <span className="login-pw"><input type={showPw ? "text" : "password"} value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" />
              <button type="button" className="ghost" aria-pressed={showPw} onClick={() => setShowPw(!showPw)}>{showPw ? t.hide : t.show}</button></span></label>
          <div className="login-row"><button type="button" className="login-link" onClick={() => { setForgot(!forgot); setCopied(false); }}>{t.forgot}</button></div>
        </>}
        {challenge && <>
          <p className="login-msg info" role="status">{t.mfaStep}</p>
          <label>{t.mfaLabel} <input className="login-code" value={code} onChange={(e) => setCode(cleanCode(e.target.value))} inputMode="numeric" autoComplete="one-time-code" maxLength={6} autoFocus /></label>
        </>}
        {forgot && !challenge && <div className="login-forgot" role="region" aria-label={t.forgotTitle}>
          <p>{t.forgotBody}</p>
          <div className="row"><button type="button" onClick={copyRequest}>{t.forgotCopy}</button><button type="button" className="ghost" onClick={() => setForgot(false)}>{t.forgotClose}</button></div>
          {copied && <p className="muted" role="status">{t.forgotCopied}</p>}
        </div>}
        <button className="primary" type="submit" disabled={busy}>{busy ? t.signingIn : challenge ? t.verify : t.signIn}</button>
        {challenge && <div className="login-row"><button type="button" className="login-link" onClick={() => { setChallenge(""); setCode(""); setErrKey(""); }}>{t.back}</button></div>}
        <p className="login-foot muted">{t.notice}<br />Version {APP_VERSION} · PILOT EDITION</p>
      </form>
    </div>
  );
}

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [page, setPage] = useState<Page>("dashboard");
  const [camerasSeen, setCamerasSeen] = useState(false);  // once opened, the Cameras page stays mounted (hidden) so a running browser webcam keeps capturing
  useEffect(() => { if (page === "cameras") setCamerasSeen(true); }, [page]);
  const [navOpen, setNavOpen] = useState(true);  // the main menu, opened and closed with the hamburger button
  const [voiceOpen, setVoiceOpen] = useState(false);  // the voice settings sit behind one button so the top bar stays uncluttered
  const [devicesOpen, setDevicesOpen] = useState(false);  // the temporary Devices panel of Live View
  useEffect(() => { if (page === "live") setNavOpen(false); setDevicesOpen(false); }, [page]);  // Live View starts with the menu hidden: the grid gets the width
  useEffect(() => { if (window.innerWidth <= 900) setNavOpen(false); }, []);  // on a phone or small tablet the menu starts hidden: open it with the hamburger
  const onLive = page === "live";
  const [role, setRole] = useState("admin");
  const [username, setUsername] = useState("admin");
  const [pending, setPending] = useState(0);  // pending alerts, for the bell
  // ---- menu: collapsed (icons only) or expanded; views of existing pages that a menu entry opens; direct links like #/alerts
  const [rail, setRail] = useState(() => { try { return window.localStorage.getItem("cctv.nav.rail") === "1"; } catch { return false; } });
  const toggleRail = () => setRail((v) => { const n = !v; try { window.localStorage.setItem("cctv.nav.rail", n ? "1" : "0"); } catch { /* not remembered */ } return n; });
  const [liveSingle, setLiveSingle] = useState(false);  // Live View is showing one camera (its 1-panel layout)
  const [pbTab, setPbTab] = useState<"device" | "local">("device");  // Playback's Device / Local tab
  const [pbStart, setPbStart] = useState<"device" | "local">("device");
  const [liveKey, setLiveKey] = useState(0);  // changing a key re-opens the page with the requested view
  const [pbKey, setPbKey] = useState(0);
  const wantDevices = useRef(false);
  useEffect(() => { if (page === "live" && wantDevices.current) { wantDevices.current = false; setDevicesOpen(true); } }, [page]);
  const navigate = (to: string, view?: NavView) => {
    const store = (() => { try { return window.localStorage; } catch { return null; } })();
    if (to === "live" && (view === "single" || view === "wall")) {  // the 1-panel layout is a Live View layout that already exists; the wall goes back to a multi-panel layout
      const st = loadState(store);
      if (view === "single" && st.layout !== 1) saveState(store, setLayout(st, 1));
      if (view === "wall" && st.layout === 1) saveState(store, setLayout(st, 16));
      if ((view === "single") !== liveSingle || page !== "live") setLiveKey((k) => k + 1);
    }
    if (to === "live" && view === "recorders") { if (page === "live") setDevicesOpen(true); else wantDevices.current = true; }
    if (to === "playback") { const t = view === "export" ? "local" : "device"; setPbStart(t); if (page !== "playback" || t !== pbTab) setPbKey((k) => k + 1); }
    setPage(to as Page);
  };
  useEffect(() => {  // direct links: #/<page> opens that page when the signed-in role may open it (administrator-only pages stay administrator-only)
    if (authed !== true) return;
    const fromHash = () => {
      const k = window.location.hash.replace(/^#\/?/, "");
      const entry = NAV.find(([key]) => key === k);
      if (entry && (role === "admin" || !entry[2])) setPage(entry[0]);
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, [authed, role]);
  useEffect(() => { if (authed === true && window.location.hash !== `#/${page}`) window.history.replaceState(null, "", `#/${page}`); }, [page, authed]);
  const [menu, setMenu] = useState<"help" | "user" | null>(null);
  const tbRef = useRef<HTMLDivElement>(null);
  const [tzReady, setTzReady] = useState(0);
  const lang = useLang();
  const alerts = useAlerts(authed === true);
  const live = useLive(authed === true, { onMessage: alerts.onLive, onOpen: alerts.onOpen });
  useEffect(() => {  // times are shown in the configured zone, always with the zone name
    if (authed) api<AppConfig>("/config").then((c) => { setDisplayTimezone(c.timezone); initLang(c.display_language); setTzReady((n) => n + 1); }).catch(() => {});
  }, [authed]);
  useEffect(() => {
    setUnauthorizedHandler(() => setAuthed((was) => { if (was === true) markSessionEnded(); return false; }));  // say "session ended" only if the user was signed in
    api<{ role: string; username: string }>("/auth/me").then((m) => { setRole(m.role); setUsername(m.username); setAuthed(true); }).catch(() => setAuthed(false));
  }, []);

  useEffect(() => {
    if (authed) api<DashData>("/dashboard").then((d) => setPending(d.pending_alerts)).catch(() => {});
  }, [authed, live.tick]);
  useEffect(() => {  // close the top-bar menus on outside click or Escape
    if (!menu) return;
    const out = (e: MouseEvent) => { if (!tbRef.current?.contains(e.target as Node)) setMenu(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(null); };
    document.addEventListener("mousedown", out); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", out); document.removeEventListener("keydown", esc); };
  }, [menu]);

  if (authed === null) return null;
  if (!authed) return <Login onLogin={() => api<{ role: string; username: string }>("/auth/me").then((m) => { setRole(m.role); setUsername(m.username); setAuthed(true); })} />;
  return (
    <div className="app vms">
      <div className="banner">PILOT EDITION - Only registered people whose consent is recorded are matched. Matches are provisional similarity results, not proof of identity, and require administrator review.</div>
      {alerts.report && <VoiceTestReport report={alerts.report} onClose={alerts.clearReport} />}
      <VoiceAlerts voice={alerts.voice} soundOn={alerts.soundOn} intervalS={alerts.gapS} error={alerts.voiceError} names={alerts.mayName()} hint={alerts.hintFor} onApprove={alerts.approve} onDismiss={alerts.dismissVoice} onInterval={alerts.setGap} />
      <AlertBanners notices={alerts.notices} onDismiss={alerts.dismiss} onDismissAll={alerts.dismissAll} onOpen={() => setPage("alerts")} />
      <div className="toasts" aria-live="polite">
        {live.toasts.map(({ key, msg }) => msg.event && (
          <div key={key} className={`toast t-${msg.event.priority === "high" ? "high" : msg.event.outcome}`}>
            <button className="x ghost" onClick={() => live.dismiss(key)} aria-label="Dismiss">x</button>
            <b>{msg.event.outcome === "technical" ? `Camera alert - ${msg.event.camera.code}` : <>{msg.event.priority === "high" && "PRIORITY - "}{OUTCOME_LABEL[msg.event.outcome]}</>}</b>
            {msg.event.outcome === "technical" ? <div><small>{msg.event.detail}</small></div> : <div>{msg.event.student ? `${msg.event.student.full_name} (${msg.event.student.student_code})` : "Unknown face - not identified"}</div>}
            <div><small>{msg.event.camera.code} {msg.event.camera.name}{msg.event.camera.district ? ` (${msg.event.camera.district})` : ""} / {msg.event.observed_branch.name} - {fmtTime(msg.event.ts)}{msg.event.similarity != null && ` - similarity ${msg.event.similarity.toFixed(3)}`}</small></div>
            {msg.event.outcome !== "technical" && msg.event.has_evidence && <img className="evidence" style={{ maxHeight: 90 }} src={`/api/events/${msg.event.id}/evidence`} alt="Evidence frame" />}
            {msg.event.rule_name && <small>Rule: {msg.event.rule_name}</small>}
            {msg.alert_id && <button onClick={() => { setPage("alerts"); live.dismiss(key); }}>Open alerts</button>}
          </div>
        ))}
      </div>
      <header className="topbar">
        <div className="tb-brand">
          <button className="tb-burger" aria-label={navOpen ? "Hide the menu" : "Show the menu"} aria-expanded={navOpen} aria-controls="main-nav" title={navOpen ? "Hide the menu" : "Show the menu"}
            onClick={() => setNavOpen((v) => !v)}><Icon name="menu" size={22} /></button>
          <span className="tb-logo"><Icon name="video" size={22} /></span><span className="tb-name">Smart CCTV</span><span className="tb-sub">Smart School Security System v2</span><span className="tb-demo">Pilot</span>
          <button className={`tb-livechip ${onLive ? "on" : ""}`} aria-current={onLive ? "page" : undefined} onClick={() => setPage("live")}><Icon name="monitor" size={17} />Live View</button>
        </div>
        <div className={`tb-right ${voiceOpen ? "voice-open" : "voice-closed"}`} ref={tbRef}>
          {onLive && <button className="tb-devices" data-devices-toggle aria-expanded={devicesOpen} aria-controls="lv-devices" aria-haspopup="dialog" onClick={() => setDevicesOpen((v) => !v)}>
            <Icon name="monitor" size={18} /><span>Devices</span><Icon name="down" size={16} /></button>}
          <span className={`tb-ops ${live.connected ? "on" : ""}`} role="status"><i aria-hidden="true" />{live.connected ? "Live Operations" : "Reconnecting..."}</span>
          {alerts.soundOn && alerts.blocked && <span className="tb-hint" role="status">The browser blocks sound until you click or press a key on this page. Click anywhere to enable alert sound.</span>}
          {alerts.needsGesture && alerts.soundOn && <button className="tb-enable" onClick={alerts.testVoice} title="Browsers keep audio blocked until you click once. This one click also tests the voice.">Enable Voice Alerts</button>}
          {!onLive && <button className="tb-icon tb-voicebtn" aria-label="Voice alert settings" aria-expanded={voiceOpen} title="Voice alert settings" onClick={() => setVoiceOpen((v) => !v)}><Icon name="more" size={20} /></button>}
          {!onLive && <>{/* voice settings: on every page except Live View, whose header follows the approved design */}
          <button className={`ghost tb-test ${alerts.namesOnline ? "on" : ""}`} aria-pressed={alerts.namesOnline} onClick={() => alerts.setNamesOnline(!alerts.namesOnline)}
            title="Off: a registered person's name is shown on screen but an online voice does not speak it (it would be sent to Microsoft). On: the name is spoken.">Say names: {alerts.namesOnline ? "on" : "off"}</button>
          <button className="ghost tb-test" onClick={alerts.testVoice} title="Check why a Somali voice can or cannot be heard">Test voice</button>
          <div className="tb-sound" role="group" aria-label="Alert sound" title="Plays on this computer's speakers only. To be heard across a building, connect an external speaker or PA system.">
            <button className={`tb-icon ${alerts.soundOn ? "" : "muted"}`} aria-pressed={!alerts.soundOn} onClick={alerts.toggleSound}
              aria-label={alerts.soundOn ? "Mute alert sound" : "Unmute alert sound"}
              title={alerts.soundOn ? "Alert sound on (click to mute)" : "Alert sound muted (click to turn on)"}><Icon name={alerts.soundOn && alerts.volume > 0 ? "volume" : "mute"} size={22} /></button>
            <input type="range" className="tb-volume" min={0} max={100} step={5} value={alerts.volume} disabled={!alerts.soundOn}
              aria-label="Alert volume" aria-valuetext={`${alerts.volume} percent${alerts.soundOn ? "" : ", muted"}`}
              onChange={(e) => alerts.setVolume(Number(e.target.value))}
              onPointerUp={alerts.preview} onKeyUp={(e) => { if (e.key.startsWith("Arrow") || e.key === "Home" || e.key === "End") alerts.preview(); }} />
          </div></>}
          <button className="tb-icon" aria-label={`Alerts, ${pending} pending`} title="Alerts" onClick={() => setPage("alerts")}><Icon name="bell" size={22} />{pending > 0 && <span className="tb-count" aria-hidden="true">{pending > 99 ? "99+" : pending}</span>}</button>
          <div className="tb-wrap">
            <button className="tb-icon" aria-label="Help" aria-expanded={menu === "help"} onClick={() => setMenu(menu === "help" ? null : "help")}><Icon name="help" size={22} /></button>
            {menu === "help" && <div className="tb-pop" role="dialog" aria-label="Help">
              <h4>About this demo</h4>
              <p>Fictional, consenting test participants only. Matches are provisional similarity results, not proof of identity, and need administrator review. A face that is not recognised is only "unidentified": it is never treated as suspicious.</p>
              <h4>Camera states</h4>
              <p><b>LIVE</b> a real source delivering frames. <b>VIDEO DEMO</b> simulated or prerecorded footage, never a real feed. <b>DISCONNECTED</b> a real source that is not delivering. <b>UNCONFIGURED</b> no source set.</p>
            </div>}
          </div>
          <button className="tb-icon tb-fs" aria-label="Full screen" title="Full screen" onClick={() => { if (document.fullscreenElement) document.exitFullscreen?.(); else document.documentElement.requestFullscreen?.().catch(() => {}); }}><Icon name="expand" size={20} /></button>
          <TopClock />
          <div className="tb-wrap">
            <button className="tb-user" aria-label="Account menu" aria-expanded={menu === "user"} onClick={() => setMenu(menu === "user" ? null : "user")}>
              <span className="tb-avatar" aria-hidden="true">{username.charAt(0).toUpperCase()}</span>
              <span className="tb-who"><b>{username}</b><small>{role === "admin" ? "Administrator" : "Reviewer"}</small></span><Icon name="down" size={18} />
            </button>
            {menu === "user" && <div className="tb-pop tb-menu" role="menu">
              <button role="menuitem" onClick={() => { setPage("account"); setMenu(null); }}><Icon name="shield" size={17} />My account</button>
              <button role="menuitem" onClick={() => { setLang(lang === "so" ? "en" : "so"); setMenu(null); }}><Icon name="globe" size={17} />{lang === "so" ? "English" : "Af-Soomaali"}</button>
              <button role="menuitem" onClick={async () => { await api("/auth/logout", { method: "POST" }); setMenu(null); setAuthed(false); }}><Icon name="logout" size={17} />Sign out</button>
            </div>}
          </div>
        </div>
      </header>
      <div className="shell">
        <nav id="main-nav" aria-label="Main" className={navOpen ? "" : "closed"} aria-hidden={!navOpen} data-rail={rail ? "1" : undefined}>
          <SideNav items={NAV.filter(([, , adminOnly]) => role === "admin" || !adminOnly)} page={page} state={{ liveSingle, devicesOpen, playbackTab: pbTab }} onNavigate={navigate} pending={pending} rail={rail} />
          <svg className="nav-cam" viewBox="0 0 120 90" aria-hidden="true" focusable="false"><path d="M18 40l62-22 10 26-62 22z" /><path d="M80 18l24-8 8 22-22 12M40 66l-8 14h20l4-8" /><circle cx="62" cy="40" r="6" /></svg>
          <button className="sn-rail" aria-pressed={rail} aria-label={rail ? "Expand the menu" : "Collapse the menu to icons"} title={rail ? "Expand the menu" : "Collapse the menu to icons"} onClick={toggleRail}><Icon name={rail ? "right" : "left"} size={18} /><span>{rail ? "" : "Collapse"}</span></button>
          <div className="nav-foot"><b>Smart CCTV</b><span>Pilot v{APP_VERSION}</span></div>
        </nav>
        <main key={tzReady} className={onLive || page === "playback" ? "main-live" : ""}>
          <ErrorBoundary resetKey={page}>
          {page === "dashboard" && <Dashboard goAlerts={() => setPage("alerts")} go={setPage} tick={live.tick} feed={live.feed} liveConnected={live.connected} isAdmin={role === "admin"} />}
          {(page === "cameras" || camerasSeen) && <div hidden={page !== "cameras"}><Cameras tick={live.tick} role={role} pageActive={page === "cameras"} /></div>}
          {page === "live" && <LiveView key={liveKey} role={role} tick={live.tick} devicesOpen={devicesOpen} onDevicesOpen={setDevicesOpen} onLayout={(n) => setLiveSingle(n === 1)} />}
          {page === "events" && <EventCenter tick={live.tick} onOpenAlerts={() => setPage("alerts")} />}
          {page === "health" && <Health tick={live.tick} />}
          {page === "students" && <Students />}
          {page === "lab" && <Lab />}
          {page === "alerts" && <Alerts tick={live.tick} onInvestigate={() => setPage("sightings")} />}
          {page === "history" && <History tick={live.tick} />}
          {page === "investigations" && <Investigations role={role} tick={live.tick} />}
          {page === "archive" && <SnapshotArchive role={role} />}
          {page === "playback" && <Playback key={pbKey} initialTab={pbStart} onTab={setPbTab} />}
          {page === "sightings" && <PersonHistory />}
          {page === "audit" && <Audit />}
          {page === "notifications" && <Notifications />}
          {page === "reports" && <Reports />}
          {page === "groups" && <CameraGroups />}
          {page === "officers" && <Officers />}
          {page === "incidents" && <Incidents tick={live.tick} />}
          {page === "sites" && <Sites tick={live.tick} />}
          {page === "users" && <Users nav={NAV} me={username} />}
          {page === "settings" && <Settings />}
          {page === "account" && <Account username={username} role={role} onSignedOut={() => setAuthed(false)} />}
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}







