import { useCallback, useEffect, useRef, useState } from "react";
import { AppConfig, Camera, RecognizeResult, TrackView, api, imageForm, sendWebcamOffline } from "../api";
import { summarizeScan, trackLabel } from "../recognitionOutcome";
import { useWebcam } from "../components/FaceCapture";
import { ResultCard, useBranches } from "../components/ui";
import { connectionText, lastFrameText, webcamHelp } from "../cameraState";
import { LiveImage } from "../components/LiveImage";
import { STATES, StateBadge, slug } from "../components/StateBadge";
import { RecentEvents } from "../components/RecentEvents";
import { fmtTime } from "../api";
import { CameraSetup } from "../components/CameraSetup";
import { NvrDiscovery } from "../components/NvrDiscovery";
import { RecorderStatusList } from "../components/RecorderStatusList";
import { connectLabel, placeholder } from "../cameraSetup";
import { LAYOUTS, Layout, LayoutChoice, ViewState, addView, arrange, browserStore, columnsFor, deleteView, layoutLabel, loadState, renameView, saveState, selectView, setLayout, tileList, updateView } from "../cameraViews";

const SOURCES = [["simulated", "Simulated demo footage (not a real camera)"], ["video_file", "Video demo file (backend/demo_media; not a real camera)"],
  ["webcam", "Browser webcam"]] as const;  // real cameras are connected with the Connect Camera form

function SourceConfig({ cam, onChange }: { cam: Camera; onChange: () => void }) {
  const [type, setType] = useState<Camera["source_type"] | "">(SOURCES.some(([k]) => k === cam.source_type) ? cam.source_type : "");
  const [url, setUrl] = useState("");
  const [err, setErr] = useState("");
  const [district, setDistrict] = useState(cam.district ?? "");
  const setVerified = async (verified: boolean) => {
    setErr("");
    try { await api(`/cameras/${cam.id}`, { method: "PUT", json: { district_verified: verified } }); onChange(); } catch (e) { setErr((e as Error).message); }
  };
  const saveDistrict = async () => {
    setErr("");
    try { await api(`/cameras/${cam.id}`, { method: "PUT", json: { district } }); onChange(); } catch (e) { setErr((e as Error).message); }
  };
  const save = async () => {
    setErr("");
    try { await api(`/cameras/${cam.id}`, { method: "PUT", json: { source_type: type, source_url: url } }); setUrl(""); onChange(); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <details>
      <summary>Settings (district, demo and browser-webcam sources)</summary>
      <div className="form">
        <label>District label (configured, not verified)<input value={district} onChange={(e) => setDistrict(e.target.value)} maxLength={80} /></label>
        <div className="row"><button onClick={saveDistrict} disabled={district.trim() === (cam.district ?? "")}>Save district</button>
          {cam.district_verified
            ? <button className="ghost" onClick={() => setVerified(false)}>Withdraw confirmation</button>
            : <button className="primary" onClick={() => setVerified(true)} disabled={!cam.district || district.trim() !== (cam.district ?? "")}
                title="Confirm that this really is the district where the camera is. Spoken alerts name the district only after this.">Confirm this district</button>}</div>
        <p className="muted"><small>{cam.district_verified
          ? `Confirmed by ${cam.district_verified_by ?? "an administrator"}${cam.district_verified_at ? " on " + fmtTime(cam.district_verified_at) : ""}: spoken alerts name this district.`
          : "Not confirmed: this is an unverified label (the starting values are only defaults), so spoken alerts do not name it."}</small></p>
        <label>Source<select value={type} onChange={(e) => setType(e.target.value as Camera["source_type"] | "")}><option value="">Choose a demo or webcam source</option>
          {SOURCES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        {type === "video_file" && <label>File name<input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="face_demo.avi" /></label>}
        {(type === "simulated" || type === "video_file") && <p className="muted"><small>Demo footage is labelled VIDEO DEMO, is never shown as live CCTV and never sends emails or text messages.</small></p>}
        <div className="row"><button onClick={save} disabled={!type}>Apply</button></div>
        {err && <p className="error">{err}</p>}
      </div>
    </details>
  );
}

function Tile({ cam, onChange, cfg, tick, isAdmin, parked = false, pageActive = true }: { cam: Camera; onChange: () => void; cfg: AppConfig | null; tick: number; isAdmin: boolean; parked?: boolean; pageActive?: boolean }) {
  const branches = useBranches();
  const [setup, setSetup] = useState(false);
  const ph = placeholder(cam);
  const wrap = useRef<HTMLDivElement>(null);
  const [err, setErr] = useState("");
  const setStatus = useCallback((status: "online" | "offline") =>
    api(`/cameras/${cam.id}`, { method: "PUT", json: { status } }).then(onChange)
      .catch((e) => setErr(`The server could not be told that the webcam is ${status}: ${e instanceof Error ? e.message : "request failed"}`)), [cam.id, onChange]);
  const web = useWebcam(() => setStatus("offline"));
  const webRef = useRef(web);
  webRef.current = web;  // the upload timer below must not restart on every render (useWebcam returns a new object each time)
  const [scanning, setScanning] = useState(false);
  const [result, setResult] = useState<RecognizeResult | null>(null);
  const [note, setNote] = useState("");
  const [faces, setFaces] = useState<TrackView[]>([]);
  const busy = useRef(false);
  const stalls = useRef(0);
  const lastRefresh = useRef(-1e9);
  const stateRef = useRef(cam.source_state);
  stateRef.current = cam.source_state;

  const scanOnce = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const b = await webRef.current.capture({ requireFresh: true });  // only a NEW picture is ever uploaded
      if (!b) {
        stalls.current += 1;
        if (stalls.current >= 3) setNote("The camera is on but is not producing new pictures, so nothing is being sent to the server. Check that no other program is using it.");
        return;
      }
      stalls.current = 0;
      const st = webRef.current.stats.current;
      const r = await api<RecognizeResult>("/recognize", { method: "POST", body: imageForm(b, {
        camera_id: String(cam.id), input_source: "live",
        ...(st ? { client_width: String(st.width), client_height: String(st.height), client_brightness: String(st.brightness) } : {}) }) });
      setErr("");
      const t = performance.now();  // the server has just counted a real frame: refresh a stale card now (at most every 2 s)
      if (stateRef.current !== "LIVE" && t - lastRefresh.current > 2000) { lastRefresh.current = t; onChange(); }
      setFaces(r.tracks ?? []);  // per-face status: Recognizing… / Unknown / Registered (confirmed only)
      if (r.outcome === "rejected") { const s = summarizeScan(r); setNote(r.tracks?.length ? "" : `${s.title}. ${s.detail}`); }
      else { setNote(""); setResult(r); }
    } catch (e) { setErr(e instanceof Error ? `A picture could not be sent to the server: ${e.message}` : "A picture could not be sent to the server."); }
    finally { busy.current = false; }
  }, [cam.id, onChange]);

  useEffect(() => {  // closing the page or leaving the Cameras page stops the camera: tell the server so it never shows a false LIVE
    if (!web.active) return;
    const bye = () => sendWebcamOffline(cam.id);
    window.addEventListener("pagehide", bye);
    return () => { window.removeEventListener("pagehide", bye); bye(); };
  }, [web.active, cam.id]);

  const periodMs = Math.max(200, 1000 / (cfg?.process_fps || 1));  // at most 5 a second; busy.current skips a tick while one is in flight
  useEffect(() => {
    if (!scanning || !web.active) return;
    const t = setInterval(scanOnce, periodMs);
    return () => clearInterval(t);
  }, [scanning, web.active, scanOnce, periodMs]);

  const toggleCam = async () => {
    setErr("");
    if (web.active) { web.stop(); setScanning(false); await setStatus("offline"); return; }
    if (await web.start()) { await setStatus("online"); setScanning(true); } // starting the webcam = operator consent; recognition runs automatically
    else await setStatus("offline");
  };

  const full = () => wrap.current?.requestFullscreen?.().catch(() => {});

  const help = cam.source_type === "webcam" ? webcamHelp({ active: web.active, scanning, error: web.error ?? "", serverState: cam.source_state, wasLost: cam.status === "offline" && !!cam.last_connected_at }) : null;

  return (
    <article className={`cam-card st-${slug(cam.source_state)}${parked ? " cam-parked" : ""}`} aria-label={`${cam.code} ${cam.name}`} hidden={parked}>
      <header className="cam-head">
        <div className="cam-title"><span className="cam-code">{cam.code}</span><h3 className="cam-name">{cam.name}</h3>
          <p className="cam-where" title="Configured label; the physical location has not been verified">{cam.district ? `District: ${cam.district}` : "District: not set"} · {cam.branch.name}</p></div>
        <StateBadge state={cam.source_state} />
      </header>

      <div className="cam-media">
        <section className="cam-feed tile-video" ref={wrap} aria-label={`Feed: ${cam.name}, ${cam.source_state}`}>
          {ph
            ? <div className="video-empty cam-placeholder"><b>{ph.title}</b><small>{ph.text}</small>
                {isAdmin ? <button className="primary" onClick={() => setSetup(true)}>{ph.action === "connect" ? "Connect Camera" : "Edit connection"}</button>
                  : <small>An administrator can connect this camera.</small>}</div>
            : cam.source_type !== "webcam"
            ? <LiveImage cameraId={cam.id} alt={`${cam.name} - ${cam.label}`} paused={!pageActive} />
            : <>
                <video ref={web.videoRef} muted playsInline className={web.active ? "" : "hidden"} />
                {!web.active && help && <div className="video-empty"><b>{help.title}</b><ol>{help.steps.map((s) => <li key={s}>{s}</li>)}</ol></div>}
              </>}
          <span className={`tag ct-${slug(cam.source_state)}`}>{cam.source_state}</span>
          {(scanning && web.active) || (cam.monitoring && cam.status !== "offline" && cam.source_state === "LIVE") ? <span className="tag rec">RECOGNITION ACTIVE</span> : null}
          <button className="ghost fs" onClick={full} title="Full screen" aria-label={`Full screen: ${cam.name}`}>Full screen</button>
        </section>
        {cam.source_state === "VIDEO DEMO" &&
          <p className="cam-demo-note" role="note">{cam.source_type === "simulated" ? "SIMULATED FEED — NOT REAL CCTV" : "DEMO FOOTAGE — NOT REAL CCTV"}</p>}
      </div>
      {cam.source_state === "DISCONNECTED" && cam.source_message && <p className="cam-warn" role="status">{cam.source_message}</p>}

      <section className="cam-sec">
        <h4>Faahfaahin / Details</h4>
        <dl className="cam-dl">
          <dt>Source</dt><dd>{cam.label}</dd>
          <dt>Last frame</dt><dd>{lastFrameText(cam, fmtTime)}</dd>
          <dt>Connection</dt><dd>{connectionText(cam)}{cam.last_error && cam.source_state === "LIVE" && <> (earlier error: {cam.last_error})</>}</dd>
          <dt>Site</dt><dd><select aria-label={`Site for ${cam.code}`} value={cam.branch.id} onChange={(e) => api(`/cameras/${cam.id}`, { method: "PUT", json: { branch_id: Number(e.target.value) } }).then(onChange)}>
            {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></dd>
        </dl>
        {cam.source_type === "webcam" && <>
          <div className="row">
            <button onClick={toggleCam}>{web.active ? "Stop webcam" : (cam.last_connected_at || web.error ? "Reconnect webcam" : "Start webcam")}</button>
            <label className="check"><input type="checkbox" disabled={!web.active} checked={scanning} onChange={(e) => setScanning(e.target.checked)} /> Automatic recognition</label>
          </div>
          {web.active && help && help.steps.length > 0 && <p className="cam-warn">{help.title}. {help.steps.join(" ")}</p>}
          {scanning && <p className="notice">Faces in view are automatically compared with authorised, enrolled people. Keep this page open: browser webcams are processed only while it is.</p>}
          {scanning && web.active && faces.length > 0 && <ul className="face-status" aria-live="polite" aria-label="Faces in view">
            {faces.map((f) => { const l = trackLabel(f); return <li key={f.track} className={`fs-${l.tone}`}>{l.text}</li>; })}</ul>}
          {note && <p className="muted"><small>{note}</small></p>}
          {err && <p className="error">{err}</p>}
          {result && <ResultCard r={result} onClose={() => setResult(null)} />}
        </>}
        {cam.source_type === "simulated" && <p className="muted"><small>Generated footage with no faces: no recognition runs on this card.</small></p>}
        {isAdmin && !ph && cam.source_type !== "webcam" && <div className="row"><button onClick={() => setSetup(true)}>{connectLabel(cam)}</button></div>}
        {isAdmin && cam.source_type === "webcam" && <div className="row"><button className="ghost" onClick={() => setSetup(true)}>Connect a network or USB camera instead</button></div>}
      </section>

      <section className="cam-sec cam-events" aria-label="Latest events">
        <RecentEvents cameraId={cam.id} tick={tick} />
      </section>

      {isAdmin && <section className="cam-sec"><SourceConfig cam={cam} onChange={onChange} /></section>}
      {setup && <CameraSetup cam={cam} onClose={() => setSetup(false)} onChange={onChange} />}
    </article>
  );
}

/** `pageActive` is false while another page is showing: the page stays mounted (so a running browser webcam keeps capturing) but stops polling for pictures. */
export default function Cameras({ tick, role = "admin", pageActive = true }: { tick: number; role?: string; pageActive?: boolean }) {
  const [cams, setCams] = useState<Camera[]>([]);
  const [cfg, setCfg] = useState<AppConfig | null>(null);
  const load = useCallback(() => { api<Camera[]>("/cameras").then(setCams).catch(() => {}); }, []);
  useEffect(() => { api<AppConfig>("/config").then(setCfg).catch(() => {}); }, []);
  useEffect(() => { load(); }, [load, tick]);
  useEffect(() => { if (!pageActive) return; load(); const t = setInterval(load, 4000); return () => clearInterval(t); }, [load, pageActive]);  // the state comes from frame delivery, which pushes no event
  const [vs, setVs] = useState<ViewState>(() => loadState(browserStore()));
  const [pick, setPick] = useState<number[] | null>(null);  // cameras ticked for the next save; null = the ones showing now
  const [name, setName] = useState("");
  const [msg, setMsg] = useState("");
  const [nvrOpen, setNvrOpen] = useState(false);
  const apply =(next: ViewState) => { setVs(next); saveState(browserStore(), next); };
  const { shown, missing } = arrange(cams, vs);
  const tiles = tileList(cams, vs);  // one keyed list: a hidden webcam tile must stay mounted (see cameraViews.tileList)
  const active = vs.views.find((v) => v.id === vs.activeId);
  const effective = (vs.layout || (active ? active.layout : 0)) as LayoutChoice;
  const ticked = pick ?? shown.map((c) => c.id);
  const saveLayout: Layout = (effective || LAYOUTS.find((l) => l >= ticked.length) || 16) as Layout;
  const done = (r: ReturnType<typeof addView>, ok: string) => { if (r.ok) { apply(r.state); setMsg(ok); setPick(null); } else setMsg(r.error); return r.ok; };
  return (
    <div className="camwall">
      <RecorderStatusList tick={tick} onlyProblems />
      <div className="cw-top">
        <div><h2>Camera wall</h2><p className="cw-sub">{cams.length} camera channel{cams.length === 1 ? "" : "s"}</p></div>
        <ul className="cw-legend" aria-label="Cameras by state">
          {STATES.map((s) => <li key={s}><StateBadge state={s} /><b>{cams.filter((c) => c.source_state === s).length}</b></li>)}
        </ul>
        {role === "admin" && <button onClick={() => setNvrOpen(true)}>Discover NVR channels</button>}
      </div>
      {nvrOpen && <NvrDiscovery cams={cams} onClose={() => setNvrOpen(false)} onChange={load} />}
      {role === "admin" && cams.some((c) => c.source_type === "simulated" || c.source_type === "video_file") &&
        <div className="notice cw-demo" role="status">
          <b>{cams.filter((c) => c.source_type === "simulated" || c.source_type === "video_file").length} channel(s) still show simulated or prerecorded demo footage.</b>{" "}
          Remove it to show "Camera Not Connected" until a real camera is connected. Names, sites and recorded events are not changed.{" "}
          <button className="primary" onClick={async () => {
            if (!window.confirm("Remove simulated and prerecorded demo footage from all camera channels? Real camera sources, names, sites and recorded events are not changed.")) return;
            try { await api("/cameras/disconnect-demo", { method: "POST" }); load(); } catch (e) { window.alert(e instanceof Error ? e.message : "That did not work."); }
          }}>Remove demo footage from all channels</button>
        </div>}
      <details className="cw-help">
        <summary>What do these states mean?</summary>
        <p>Tiles tagged <b>LIVE</b> are real sources that are delivering frames (browser webcam, USB webcam on this computer, or IP camera). <b>VIDEO DEMO</b> is simulated or prerecorded footage, never a real feed. <b>DISCONNECTED</b> means a real source is configured but not delivering. <b>UNCONFIGURED</b> means no source is set. District names are configured labels, not verified locations. Recognition runs automatically on every source that contains faces. Change a camera's site to demonstrate cross-site alerts.</p>
      </details>
      <section className="cw-views" aria-label="Layout and saved views">
        <div className="cw-layouts" role="group" aria-label="Tiles on the wall">
          <span className="muted">Layout</span>
          {([0, ...LAYOUTS] as LayoutChoice[]).map((l) => (
            <button key={l} className={effective === l ? "primary" : "ghost"} aria-pressed={effective === l} onClick={() => { apply(setLayout(vs, l)); setMsg(""); }}>{layoutLabel(l)}</button>
          ))}
        </div>
        <label className="cw-viewpick">View
          <select value={vs.activeId ?? ""} onChange={(e) => { apply(selectView(vs, e.target.value || null)); setPick(null); setMsg(""); }}>
            <option value="">All cameras</option>
            {vs.views.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
          </select>
        </label>
        <details className="cw-viewmanage">
          <summary>Manage views</summary>
          <fieldset className="cw-camlist"><legend>Cameras in a new or updated view</legend>
            {cams.map((c) => (
              <label key={c.id}><input type="checkbox" checked={ticked.includes(c.id)}
                onChange={(e) => setPick(e.target.checked ? [...ticked, c.id] : ticked.filter((x) => x !== c.id))} /> {c.code} {c.name}</label>
            ))}
          </fieldset>
          <div className="row">
            <input value={name} maxLength={40} placeholder="View name" aria-label="View name" onChange={(e) => setName(e.target.value)} />
            <button onClick={() => { if (done(addView(vs, name, saveLayout, ticked), "View saved.")) setName(""); }}>Save as new view</button>
            {active && <>
              <button onClick={() => done(updateView(vs, active.id, saveLayout, ticked), "View updated.")}>Update "{active.name}"</button>
              <button onClick={() => { if (done(renameView(vs, active.id, name), "View renamed.")) setName(""); }}>Rename to the name above</button>
              <button className="danger" onClick={() => { if (window.confirm(`Delete the view "${active.name}"? Cameras are not affected.`)) { apply(deleteView(vs, active.id)); setMsg("View deleted."); } }}>Delete</button>
            </>}
          </div>
          <p className="muted"><small>Views are kept in this browser only. They hold camera choices and a layout, never addresses or passwords.</small></p>
        </details>
        {msg && <p className="cw-viewmsg" role="status">{msg}</p>}
        {missing > 0 && <p className="notice" role="status">{missing} camera{missing === 1 ? "" : "s"} in this view no longer exist{missing === 1 ? "s" : ""} and {missing === 1 ? "is" : "are"} not shown.</p>}
      </section>
      <div className={`cam-grid${columnsFor(effective) ? ` cols-${columnsFor(effective)}` : ""}`}>
        {tiles.map((t) => <Tile key={t.cam.id} cam={t.cam} onChange={load} cfg={cfg} tick={tick} isAdmin={role === "admin"} parked={t.parked} pageActive={pageActive} />)}
      </div>
    </div>
  );
}





