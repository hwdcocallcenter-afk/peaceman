import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, Camera, api } from "../api";
import { useBranches } from "./ui";
import {
  CHANNEL_GAP_MS, ChannelResult, DiscoverResult, MapRow, NVR_CHANNELS, NvrDeviceInfo, STATUS_TEXT, applyMappings, assignedOf, autoAssign, defaultBranchId, emptyRows,
  mappingProblems, mappingTargets, reportedResult, samePicture, stopAfter, summary,
} from "../nvrMapping";

/** Discover the channels of a recorder, preview each, and map the reviewed ones to cameras. The password is never shown or sent back.
 *  With `device` (a registered recorder) its saved login is used and the channel list comes from the recorder itself; without it, the login is
 *  typed here (or a camera's saved one is reused) and channels 1-8 are tested by number. */
export function NvrDiscovery({ cams, device, onClose, onChange }: { cams: Camera[]; device?: NvrDeviceInfo; onClose: () => void; onChange: () => void }) {
  const branches = useBranches();
  const saved = device ? undefined : cams.find((c) => c.source_type === "ip");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("554");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [hasSaved, setHasSaved] = useState(false);
  const [dev, setDev] = useState<NvrDeviceInfo | undefined>(device);
  const [report, setReport] = useState<DiscoverResult | null>(null);
  const [fallback, setFallback] = useState("8");  // used only when the recorder could not report its channels
  const [channels, setChannels] = useState<number[]>(device?.channel_count ? device.channels.map((c) => c.channel) : NVR_CHANNELS);
  const [results, setResults] = useState<ChannelResult[]>([]);
  const [current, setCurrent] = useState<number | null>(null);
  const [rows, setRows] = useState<MapRow[]>(emptyRows(channels));
  const [busy, setBusy] = useState<"" | "discover" | "apply">("");
  const [err, setErr] = useState("");
  const [done, setDone] = useState("");
  const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : "That did not work.");

  useEffect(() => {
    if (!saved) return;
    api<{ host?: string; port?: number | null; username?: string; has_password?: boolean }>(`/cameras/${saved.id}/source`).then((s) => {
      setHost(s.host ?? ""); setPort(String(s.port ?? 554)); setUsername(s.username ?? ""); setHasSaved(!!s.has_password);
    }).catch(() => {});
  }, [saved?.id]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [busy, onClose]);

  const login = () => (device ? { nvr_id: device.id }
    : { host: host.trim(), port: Number(port) || 554, username: username.trim(), camera_id: saved?.id ?? null, ...(password ? { password } : {}) });

  const discover = async () => {
    setBusy("discover"); setErr(""); setDone(""); setResults([]); setReport(null);
    const got: ChannelResult[] = [];
    let list = NVR_CHANNELS;
    let info = dev;
    try {
      if (device) {  // 1. ask the recorder for ALL its channels and which have a camera
        const r = await api<DiscoverResult>(`/nvr/devices/${device.id}/discover`, { method: "POST" });
        setReport(r); setDev(r.device); info = r.device;
        if (r.stage === "auth" || r.stage === "network") { setChannels([]); setRows([]); return; }  // no channel test: it would only fail (or lock the account)
        const n = Math.min(256, Math.max(1, Number(fallback) || 8));
        list = r.ok && r.device.channel_count ? r.device.channels.map((c) => c.channel) : Array.from({ length: n }, (_, i) => i + 1);
      }
      setChannels(list); setRows(emptyRows(list));
      for (const channel of list) {  // 2. one channel after another: never two logins at once
        const known = info?.channels.find((c) => c.channel === channel);
        const reported = known ? reportedResult(known) : null;
        if (reported) { got.push(reported); setResults([...got]); continue; }
        setCurrent(channel);
        if (got.some((g) => g.status !== "empty" && g.status !== "offline")) await new Promise((ok) => setTimeout(ok, CHANNEL_GAP_MS));
        const r = await api<ChannelResult>("/nvr/probe", { method: "POST", json: { ...login(), channel } });
        got.push(r); setResults([...got]);
        if (stopAfter(r)) {
          for (const rest of list.filter((n) => n > channel)) got.push({ channel: rest, status: "not_tested", ok: false, message: "Not tested: the test stopped after the problem above, so no further login attempts were made." });
          setResults([...got]);
          break;
        }
      }
    } catch (e) { setErr(message(e)); }
    finally {
      setBusy(""); setCurrent(null);
      const assigned = info ? assignedOf(info) : undefined;
      setRows(autoAssign(got, cams, list, assigned, defaultBranchId(cams, assigned)));  // suggestion only: nothing is saved until Apply
    }
  };
  const targets = mappingTargets(cams);
  const problems = results.length ? mappingProblems(rows, results, cams) : [];
  const twins = samePicture(results);
  const setRow = (channel: number, patch: Partial<MapRow>) => setRows((p) => p.map((r) => (r.channel === channel ? { ...r, ...patch } : r)));
  const applyNow = async () => {
    if (problems.length) return;
    if (!window.confirm(`Apply this mapping?\n\n${summary(rows, cams)}\n\nCameras that already show their channel are left exactly as they are. Names, sites, districts and history of existing cameras are not changed.`)) return;
    setBusy("apply"); setErr("");
    try {
      const out = await api<Camera[]>("/nvr/apply", { method: "POST", json: { ...login(), confirm: true, mappings: applyMappings(rows) } });
      setDone(out.length ? `${out.length} camera${out.length === 1 ? "" : "s"} now use their own recorder channel. Each picture appears once its own stream delivers frames.`
        : "Nothing needed to change: every chosen camera already shows its channel.");
      setPassword(""); onChange();
    } catch (e) { setErr(message(e)); }
    finally { setBusy(""); }
  };
  const nowOn = (n: number) => dev?.cameras[String(n)];
  const counted = channels.length;

  return createPortal(
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div className="modal nvr-disc" role="dialog" aria-modal="true" aria-label="Discover recorder channels">
        <h3>{device ? `Channels of ${device.name}` : "Discover recorder (NVR) channels"}</h3>
        <p className="muted"><small>Dahua / Amcrest recorder, main stream (/cam/realmonitor?channel=N&amp;subtype=0). {device ? "The recorder is asked for all its channels; channels it reports as empty or offline are not tested. " : ""}Channels are tested one after another; a refused login stops the test so the account is not locked. Nothing is saved until you press Apply.</small></p>
        {device ? <p className="nvr-devline"><b>{device.host}:{device.port}</b> (web {device.http_port}) · user <b>{device.username}</b> · password saved</p>
          : <fieldset disabled={!!busy} className="inv-fields">
            <div className="grid-form">
              <label>Recorder address<input value={host} onChange={(e) => setHost(e.target.value)} inputMode="url" /></label>
              <label>RTSP port<input value={port} onChange={(e) => setPort(e.target.value.replace(/\D/g, "").slice(0, 5))} inputMode="numeric" /></label>
              <label>User name<input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" /></label>
              <label>Password<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" placeholder={hasSaved ? "saved - leave blank to use it" : ""} /></label>
            </div>
          </fieldset>}
        {report && <p className={report.ok ? "notice" : "error"} role="status">{report.message}</p>}
        {device && report && !report.ok && report.stage === "api" && <label className="nvr-fallback">Channels to test by number (the recorder did not report its count)
          <input value={fallback} inputMode="numeric" onChange={(e) => setFallback(e.target.value.replace(/\D/g, "").slice(0, 3))} /></label>}
        <div className="row">
          <button className="primary" onClick={discover} disabled={!!busy || (!device && (!host.trim() || !username.trim()))}>
            {busy === "discover" ? (current ? `Testing channel ${current} of ${counted}...` : "Asking the recorder...") : results.length ? "Discover again" : device ? "Discover all channels" : "Discover channels 1-8"}</button>
          <button className="ghost" onClick={onClose} disabled={!!busy}>Close</button>
        </div>

        {(results.length > 0 || busy === "discover") && channels.length > 0 && <div className="nvr-grid">
          {channels.map((n) => {
            const r = results.find((x) => x.channel === n);
            const row = rows.find((x) => x.channel === n);
            const title = dev?.channels.find((c) => c.channel === n)?.title;
            const now = nowOn(n);
            return <div key={n} className={`nvr-ch ${r?.ok ? "ok" : "off"}`}>
              <div className="nvr-head"><b>Channel {n}</b> <span className={r?.ok ? "notice" : "muted"}>{r ? STATUS_TEXT[r.status] : busy ? (current === n ? "testing..." : "waiting") : "-"}</span></div>
              {(title || now) && <small className="muted">{title ? `"${title}"` : ""}{title && now ? " · " : ""}{now ? `now ${now.code} ${now.name}` : ""}</small>}
              {r?.preview ? <img src={r.preview} alt={`Channel ${n} preview`} /> : <div className="nvr-empty">{r ? "No picture" : ""}</div>}
              {r && !r.ok && <small className="muted">{r.message}</small>}
              {r?.ok && <small className="muted">{r.width}x{r.height}</small>}
              {twins.get(n) && <small className="error">Same picture as channel {twins.get(n)!.join(", ")}. Check the recorder's channel setup before mapping.</small>}
              {r?.ok && row && <label>Show as
                <select value={String(row.target)} disabled={!!busy} onChange={(e) => setRow(n, { target: e.target.value === "" ? "" : e.target.value === "new" ? "new" : Number(e.target.value) })}>
                  <option value="">Not mapped</option>
                  {targets.map((c) => <option key={c.id} value={c.id}>{c.code} {c.name}</option>)}
                  <option value="new">New camera...</option>
                </select></label>}
              {r?.ok && row?.target === "new" && <div className="nvr-new">
                <input placeholder="Camera ID, e.g. CAM-06" value={row.code} maxLength={16} onChange={(e) => setRow(n, { code: e.target.value.toUpperCase() })} aria-label={`New camera ID for channel ${n}`} />
                <input placeholder="Camera name" value={row.name} maxLength={80} onChange={(e) => setRow(n, { name: e.target.value })} aria-label={`New camera name for channel ${n}`} />
                <select value={row.branchId ?? ""} onChange={(e) => setRow(n, { branchId: e.target.value ? Number(e.target.value) : null })} aria-label={`Site of the new camera for channel ${n}`}>
                  <option value="">Choose site...</option>
                  {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </select>
                <input placeholder="District (optional, confirm later)" value={row.district ?? ""} maxLength={80} onChange={(e) => setRow(n, { district: e.target.value })} aria-label={`District of the new camera for channel ${n}`} />
              </div>}
            </div>;
          })}
        </div>}

        {results.length > 0 && !busy && <>
          {problems.length > 0 && <ul className="muted nvr-problems">{problems.map((p) => <li key={p}><small>{p}</small></li>)}</ul>}
          <p className="muted"><small>{device
            ? "Auto-assign filled in: channels that already have a camera keep it; each other working channel gets a camera with no source yet, then a new camera ID (CAM-05 stays the webcam). Check each picture, choose the site of each new camera, then press Apply."
            : "Auto-assign filled in: channels 1-4 = CAM-01 to CAM-04, channels 5-8 = CAM-06 to CAM-09 (CAM-05 stays the webcam). Channels without a picture are left out. Check each picture, choose the site of each new camera, then press Apply."}</small></p>
          <div className="row">
            <button onClick={() => setRows(autoAssign(results, cams, channels, dev ? assignedOf(dev) : undefined))} disabled={!!busy}>Auto-assign again</button>
            <button className="ghost" onClick={() => setRows(emptyRows(channels))} disabled={!!busy}>Clear</button>
            <button className="primary" onClick={applyNow} disabled={!!busy || problems.length > 0}>Apply mapping</button>
          </div>
        </>}
        {done && <p className="notice" role="status">{done}</p>}
        {err && <p className="error" role="alert">{err}</p>}
      </div>
    </div>,
    document.body,
  );
}
