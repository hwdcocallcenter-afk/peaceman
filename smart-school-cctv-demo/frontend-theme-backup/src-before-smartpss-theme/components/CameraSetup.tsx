import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, Camera, LocalDevice, api } from "../api";
import { useBranches } from "./ui";
import { SetupForm, TestResult, VENDORS, emptyForm, formProblem, sourceBody, testTone } from "../cameraSetup";

interface Saved {
  kind: "local_device" | "ip" | "nvr" | "none" | "simulated" | "video_file" | "webcam"; name: string; code: string; branch_id: number;
  device_index?: number | null; protocol?: SetupForm["protocol"]; host?: string; port?: number | null; path?: string; username?: string; has_password?: boolean;
  vendor?: SetupForm["vendor"] | null; channel?: number; stream?: "main" | "sub";
}

/** The Connect Camera dialog: USB camera, IP camera (RTSP/HTTP) or NVR/DVR channel. The password is typed here, sent once, and never shown again. */
export function CameraSetup({ cam, onClose, onChange }: { cam: Camera; onClose: () => void; onChange: () => void }) {
  const branches = useBranches();
  const [f, setF] = useState<SetupForm>(emptyForm(cam.branch.id, cam.name, cam.code));
  const [hasPassword, setHasPassword] = useState(false);
  const [devices, setDevices] = useState<LocalDevice[] | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [busy, setBusy] = useState<"" | "test" | "save" | "detect" | "disconnect">("");
  const [err, setErr] = useState("");
  const [loaded, setLoaded] = useState(false);
  const first = useRef<HTMLInputElement>(null);
  const configured = cam.source_type !== "none";
  const set = <K extends keyof SetupForm>(k: K, v: SetupForm[K]) => { setF((p) => ({ ...p, [k]: v })); setTest(null); };

  useEffect(() => {
    api<Saved>(`/cameras/${cam.id}/source`).then((s) => {
      setF((p) => ({
        ...p, name: s.name, code: s.code, branchId: s.branch_id,
        kind: s.kind === "local_device" || s.kind === "nvr" || s.kind === "ip" ? s.kind : p.kind,
        deviceIndex: s.device_index ?? null, protocol: s.protocol ?? p.protocol, host: s.host ?? "", port: s.port ? String(s.port) : "",
        path: s.kind === "nvr" ? "" : (s.path ?? ""), username: s.username ?? "", password: "",
        vendor: s.vendor ?? p.vendor, channel: s.channel ?? 1, stream: s.stream ?? "main",
      }));
      setHasPassword(!!s.has_password);
    }).catch(() => {}).finally(() => setLoaded(true));
  }, [cam.id]);
  useEffect(() => { if (loaded) first.current?.focus(); }, [loaded]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [busy, onClose]);

  const problem = formProblem(f);
  const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : "That did not work.");

  const detect = async () => {
    setBusy("detect"); setErr("");
    try { setDevices((await api<{ devices: LocalDevice[] }>("/cameras/local-devices?max_index=4")).devices); } catch (e) { setErr(message(e)); }
    finally { setBusy(""); }
  };
  const runTest = async () => {
    if (problem) { setErr(problem); return; }
    setBusy("test"); setErr(""); setTest(null);
    try { setTest(await api<TestResult>("/cameras/test-source", { method: "POST", json: { camera_id: cam.id, source: sourceBody(f) } })); }
    catch (e) { setErr(message(e)); }
    finally { setBusy(""); }
  };
  const save = async () => {
    if (problem) { setErr(problem); return; }
    setBusy("save"); setErr("");
    try {
      await api(`/cameras/${cam.id}`, { method: "PUT", json: { name: f.name.trim(), code: f.code.trim().toUpperCase(), branch_id: f.branchId, source: sourceBody(f) } });
      setF((p) => ({ ...p, password: "" }));
      onChange(); onClose();
    } catch (e) { setErr(message(e)); }
    finally { setBusy(""); }
  };
  const disconnect = async () => {
    if (!window.confirm(`Disconnect ${cam.code} ${cam.name}? Its saved address and password are erased and the channel shows "ready to connect".`)) return;
    setBusy("disconnect"); setErr("");
    try { await api(`/cameras/${cam.id}/disconnect`, { method: "POST" }); onChange(); onClose(); }
    catch (e) { setErr(message(e)); }
    finally { setBusy(""); }
  };

  const tone = testTone(test);
  return createPortal(
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <form className="modal cam-setup" role="dialog" aria-modal="true" aria-label={`Connect camera ${cam.code}`} onSubmit={(e) => { e.preventDefault(); save(); }} autoComplete="off">
        <h3>{configured ? "Edit connection" : "Connect Camera"} - {cam.code}</h3>
        <fieldset disabled={!!busy} className="inv-fields">
          <div className="grid-form">
            <label>Camera name<input ref={first} value={f.name} maxLength={80} onChange={(e) => set("name", e.target.value)} /></label>
            <label>Camera ID<input value={f.code} maxLength={16} onChange={(e) => set("code", e.target.value.toUpperCase())} /></label>
            <label>Site<select value={f.branchId} onChange={(e) => set("branchId", Number(e.target.value))}>{branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
            <label>Source type
              <select value={f.kind} onChange={(e) => set("kind", e.target.value as SetupForm["kind"])}>
                <option value="ip">IP camera (RTSP / HTTP stream)</option>
                <option value="nvr">NVR / DVR recorder channel</option>
                <option value="local_device">USB camera on this computer</option>
              </select></label>
          </div>

          {f.kind === "local_device" && <div className="cs-block">
            <div className="row"><button type="button" className="ghost" onClick={detect}>{busy === "detect" ? "Looking..." : "Detect cameras on this computer"}</button></div>
            {devices && <ul className="cs-devices">{devices.length === 0 && <li className="muted">No camera was found.</li>}
              {devices.map((d) => {
                const usable = d.available === true || f.deviceIndex === d.index;
                return <li key={d.index}><label className="check"><input type="radio" name="usb" disabled={!usable} checked={f.deviceIndex === d.index} onChange={() => set("deviceIndex", d.index)} />
                  {" "}Camera {d.index}: {d.available === true ? `available (${d.width}x${d.height})` : d.available === null ? `in use by ${d.in_use_by}` : "no camera"}</label></li>;
              })}</ul>}
            {f.deviceIndex !== null && !devices && <p className="muted"><small>Saved device: camera {f.deviceIndex}. Detect again to change it.</small></p>}
            <p className="muted"><small>The server reads this camera, so it must be plugged into the computer that runs the server. A device serves one channel only. How many USB cameras work together depends on this computer.</small></p>
          </div>}

          {f.kind !== "local_device" && <div className="cs-block">
            {f.kind === "nvr" && <>
              <label>Recorder family
                <select value={f.vendor} onChange={(e) => set("vendor", e.target.value as SetupForm["vendor"])}>{VENDORS.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}</select>
                <small className="muted">{VENDORS.find((v) => v.id === f.vendor)?.hint} These are the usual defaults; your recorder's manual is the authority.</small></label>
              <div className="grid-form">
                <label>Channel<input type="number" min={1} max={256} value={f.channel} onChange={(e) => set("channel", Number(e.target.value))} /></label>
                <label>Stream<select value={f.stream} onChange={(e) => set("stream", e.target.value as "main" | "sub")}><option value="main">Main (best quality)</option><option value="sub">Sub (lighter, recommended for several cameras)</option></select></label>
              </div></>}
            <div className="grid-form">
              <label>Address (IP or network name)<input value={f.host} onChange={(e) => set("host", e.target.value)} placeholder="the address printed on the camera or shown by your network" inputMode="url" /></label>
              <label>Port (blank = the standard port)<input value={f.port} onChange={(e) => set("port", e.target.value.replace(/\D/g, "").slice(0, 5))} inputMode="numeric" /></label>
              {(f.kind === "ip" || f.vendor === "custom") && <label>Stream path<input value={f.path} onChange={(e) => set("path", e.target.value)} placeholder="from the camera's manual" /></label>}
              <label>User name<input value={f.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" /></label>
              <label>Password
                <input type="password" value={f.password} onChange={(e) => set("password", e.target.value)} autoComplete="new-password" placeholder={hasPassword ? "saved - leave blank to keep it" : ""} />
                <small className="muted">Stored encrypted. It is never shown again, written to logs or sent back to this page.</small></label>
            </div>
            <details><summary>Advanced: type the complete stream address instead</summary>
              <label>Stream address<input type="password" value={f.advancedUrl} onChange={(e) => set("advancedUrl", e.target.value)} autoComplete="off" placeholder="rtsp://user:password@host:554/path (hidden as you type)" /></label>
            </details>
          </div>}
        </fieldset>

        <div className="row">
          <button type="button" onClick={runTest} disabled={!!busy || !!problem}>{busy === "test" ? "Testing (up to a few seconds)..." : "Test connection"}</button>
          <button type="submit" className="primary" disabled={!!busy || !!problem}>{busy === "save" ? "Saving..." : "Save and connect"}</button>
          <button type="button" className="ghost" onClick={onClose} disabled={!!busy}>Cancel</button>
          {configured && <button type="button" className="danger" onClick={disconnect} disabled={!!busy}>Disconnect</button>}
        </div>
        {problem && loaded && <p className="muted"><small>{problem}</small></p>}
        {test && <p className={tone === "fail" ? "error" : tone === "ok" ? "notice" : "muted"} role="status">{tone === "ok" ? "Test passed. " : tone === "fail" ? "Test failed. " : ""}{test.message}</p>}
        {err && <p className="error" role="alert">{err}</p>}
        <p className="muted"><small>Saving starts the connection. The card shows LIVE only after fresh pictures arrive from the camera; until then it shows Disconnected and keeps retrying automatically. A passed test does not save anything.</small></p>
      </form>
    </div>,
    document.body,
  );
}
