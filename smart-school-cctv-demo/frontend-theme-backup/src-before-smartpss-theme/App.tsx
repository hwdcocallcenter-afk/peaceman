import { LiveView } from "./pages/LiveView";
import EventCenter from "./pages/EventCenter";
import { useEffect, useRef, useState } from "react";
import { AppConfig, Dashboard as DashData, OUTCOME_LABEL, api, fmtTime, setDisplayTimezone, setUnauthorizedHandler } from "./api";
import Alerts from "./pages/Alerts";
import Cameras from "./pages/Cameras";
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
import { useLive } from "./useLive";
import { useAlerts } from "./useAlerts";
import { AlertBanners } from "./components/AlertBanners";
import { VoiceAlerts, VoiceTestReport } from "./components/VoiceAlerts";
import { initLang, setLang, useLang } from "./lang";
import { Icon, IconName } from "./components/icons";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { SideNav } from "./components/SideNav";
import { TopClock } from "./components/TopClock";

type Page = "dashboard" | "events" | "live" | "cameras" | "students" | "lab" | "alerts" | "history" | "audit" | "reports" | "health" | "notifications" | "sightings" | "archive" | "playback" | "investigations";
const APP_VERSION = "1.0.0";  // the project's package.json version
const NAV: [Page, string, boolean, IconName][] = [["dashboard", "Dashboard", false, "grid"], ["live", "Live View", false, "expand"], ["events", "Event Center", false, "gauge"], ["cameras", "Cameras", false, "video"], ["health", "Camera health", false, "pulse"],
  ["students", "Registry", true, "users"], ["alerts", "Alerts", false, "alert"], ["history", "History", false, "clock"], ["archive", "Kaydka Sawirrada", false, "image"], ["playback", "Recorder playback", true, "clock"],
  ["sightings", "Person history", true, "scan"], ["lab", "Manual Test", true, "flask"], ["audit", "Audit log", true, "list"], ["notifications", "Notifications", true, "bell"],
  ["investigations", "Video Investigation", false, "scan"], ["reports", "Reports", false, "report"]];
function Login({ onLogin }: { onLogin: () => void }) {
  const [u, setU] = useState("admin");
  const [p, setP] = useState("");
  const [err, setErr] = useState("");
  const [challenge, setChallenge] = useState("");  // set when the account has MFA enabled
  const [code, setCode] = useState("");
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      if (challenge) { await api("/auth/login/mfa", { method: "POST", json: { challenge, code } }); onLogin(); return; }
      const r = await api<{ mfa_required?: boolean; challenge?: string }>("/auth/login", { method: "POST", json: { username: u, password: p } });
      if (r.mfa_required && r.challenge) { setChallenge(r.challenge); setErr(""); } else onLogin();
    } catch (x) { setErr((x as Error).message); }
  };
  return (
    <form className="login panel" onSubmit={submit}>
      <h1 className="login-brand"><span className="tb-logo"><Icon name="video" size={22} /></span>Smart School CCTV</h1>
      <p className="demo-pill">PILOT EDITION</p>
      <label>Username <input value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" /></label>
      <label>Password <input type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" disabled={!!challenge} /></label>
      {challenge && <label>Authenticator code <input value={code} onChange={(e) => setCode(e.target.value)} inputMode="numeric" autoComplete="one-time-code" autoFocus /></label>}
      {err && <p className="error">{err}</p>}
      <button className="primary" type="submit">Sign in as demo administrator</button>
    </form>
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
    setUnauthorizedHandler(() => setAuthed(false));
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
          <span className="tb-logo"><Icon name="video" size={22} /></span><span className="tb-name">Smart CCTV</span><span className="tb-sub">Smart School Security System</span><span className="tb-demo">Pilot</span>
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
              <button role="menuitem" onClick={() => { setLang(lang === "so" ? "en" : "so"); setMenu(null); }}><Icon name="globe" size={17} />{lang === "so" ? "English" : "Af-Soomaali"}</button>
              <button role="menuitem" onClick={async () => { await api("/auth/logout", { method: "POST" }); setMenu(null); setAuthed(false); }}><Icon name="logout" size={17} />Sign out</button>
            </div>}
          </div>
        </div>
      </header>
      <div className="shell">
        <nav id="main-nav" aria-label="Main" className={navOpen ? "" : "closed"} aria-hidden={!navOpen}>
          <SideNav items={NAV.filter(([, , adminOnly]) => role === "admin" || !adminOnly)} page={page} onPage={setPage} pending={pending} />
          <svg className="nav-cam" viewBox="0 0 120 90" aria-hidden="true" focusable="false"><path d="M18 40l62-22 10 26-62 22z" /><path d="M80 18l24-8 8 22-22 12M40 66l-8 14h20l4-8" /><circle cx="62" cy="40" r="6" /></svg>
          <div className="nav-foot"><b>Smart CCTV</b><span>Pilot v{APP_VERSION}</span></div>
        </nav>
        <main key={tzReady} className={onLive || page === "playback" ? "main-live" : ""}>
          <ErrorBoundary resetKey={page}>
          {page === "dashboard" && <Dashboard goAlerts={() => setPage("alerts")} go={setPage} tick={live.tick} feed={live.feed} liveConnected={live.connected} isAdmin={role === "admin"} />}
          {(page === "cameras" || camerasSeen) && <div hidden={page !== "cameras"}><Cameras tick={live.tick} role={role} pageActive={page === "cameras"} /></div>}
          {page === "live" && <LiveView role={role} tick={live.tick} devicesOpen={devicesOpen} onDevicesOpen={setDevicesOpen} />}
          {page === "events" && <EventCenter tick={live.tick} onOpenAlerts={() => setPage("alerts")} />}
          {page === "health" && <Health tick={live.tick} />}
          {page === "students" && <Students />}
          {page === "lab" && <Lab />}
          {page === "alerts" && <Alerts tick={live.tick} onInvestigate={() => setPage("sightings")} />}
          {page === "history" && <History tick={live.tick} />}
          {page === "investigations" && <Investigations role={role} tick={live.tick} />}
          {page === "archive" && <SnapshotArchive role={role} />}
          {page === "playback" && <Playback />}
          {page === "sightings" && <PersonHistory />}
          {page === "audit" && <Audit />}
          {page === "notifications" && <Notifications />}
          {page === "reports" && <Reports />}
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}







