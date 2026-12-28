import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, uploadWithProgress } from "../api";
import { localInputToIso } from "../timefmt";
import { Icon } from "../components/icons";
import { safeTime } from "../timefmt";
import InvestigationDetail, { Job } from "./InvestigationDetail";
import {
  InvConfig, Scope, StorageInfo, actionsFor, etaText, fileSummary, formatBytes, hms, isActive, loadProblem, progressText, statusLabel,
  uploadPhase, validInterval, validateUpload,
} from "../investigationView";

type Cfg = InvConfig & {
  sites: { id: number; name: string }[]; notice: string; video_retention_days: number; results_retention_days: number;
  storage: StorageInfo; sync_warnings: string[]; can_upload: boolean; upload_blocked_reason: string | null; computer: string;
};

function Upload({ cfg, isAdmin, onDone }: { cfg: Cfg; isAdmin: boolean; onDone: (id: number) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [site, setSite] = useState<number>(cfg.sites[0]?.id ?? 0);
  const [purpose, setPurpose] = useState("");
  const [interval, setIntervalS] = useState(cfg.interval.default);
  const [start, setStart] = useState("");
  const [scope, setScope] = useState<Scope | "">("");  // empty = the server's default for the recording's length
  const [pct, setPct] = useState<number | null>(null);
  const [err, setErr] = useState("");
  const [touched, setTouched] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const allowed = isAdmin && cfg.can_upload;
  const phase = uploadPhase(pct);

  const problem = validateUpload(file, cfg) ?? (purpose.trim().length < 3 ? "Say why this footage is being analysed (at least 3 characters)." : null)
    ?? (validInterval(interval, cfg) ? null : `The interval must be between ${cfg.interval.min} and ${cfg.interval.max} seconds.`);
  const fileProblem = file ? validateUpload(file, cfg) : null;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setTouched(true);
    if (problem || !file) { setErr(problem ?? ""); return; }
    setErr(""); setPct(0);
    const f = new FormData();
    f.append("video", file); f.append("branch_id", String(site)); f.append("purpose", purpose.trim()); f.append("interval_s", String(interval));
    if (start) f.append("recorded_start", localInputToIso(start));
    if (scope) f.append("scope", scope);
    try {
      const job = await uploadWithProgress<Job>("/investigations", f, setPct);
      setFile(null); setPurpose(""); setStart(""); setTouched(false); if (fileInput.current) fileInput.current.value = "";
      onDone(job.id);
    } catch (x) { setErr(x instanceof ApiError ? x.message : "The upload failed."); }
    finally { setPct(null); }
  };

  return (
    <form id="inv-upload" className="panel inv-upload" onSubmit={submit} aria-label="Upload a recorded video">
      <h3>Upload a recorded video</h3>
      {cfg.disk?.warning && <p className="cam-warn" role="alert">{cfg.disk.warning}</p>}
      {!allowed && <p className="notice" role="status">{isAdmin ? cfg.upload_blocked_reason : "Only administrators can upload videos. You can open the videos below, watch them and review the findings."}</p>}
      <fieldset disabled={!allowed || pct !== null} className="inv-fields">
        <div className="grid-form">
          <label>MP4 video (H.264), up to {formatBytes(cfg.max_bytes)} and {hms(cfg.max_seconds)}
            <input ref={fileInput} id="inv-file" type="file" accept=".mp4,video/mp4" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setErr(""); }} />
            <small className={fileProblem ? "error" : "muted"} aria-live="polite">{fileProblem ?? fileSummary(file)}</small></label>
          <label>Site the footage is from
            <select value={site} onChange={(e) => setSite(Number(e.target.value))}>{cfg.sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
          <label>Investigation purpose / reference (recorded in the audit log)
            <input value={purpose} maxLength={200} onChange={(e) => setPurpose(e.target.value)} placeholder="e.g. Incident report 2026-10-24, main gate" />
            {touched && purpose.trim().length < 3 && <small className="error">Required (at least 3 characters).</small>}</label>
          <label>Check a frame every (seconds)
            <input type="number" min={cfg.interval.min} max={cfg.interval.max} step={0.25} value={interval} onChange={(e) => setIntervalS(Number(e.target.value))} />
            {cfg.interval_help && <small className="muted">{cfg.interval_help}</small>}</label>
          <label>Who to list
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope | "")}>
              <option value="">Automatic (everyone up to {hms(cfg.auto_all_up_to_s ?? 7200)}; registered people only for longer recordings)</option>
              <option value="all">Every face: registered, uncertain and unknown</option>
              <option value="registered">Registered people only (others are only counted)</option>
            </select>
            <small className="muted">Unknown faces are never treated as suspicious. "Registered only" stores confirmed, consenting, registered people and just counts the rest, which keeps a week of footage manageable.</small></label>
          <label>Recording start (optional, your computer's time zone)
            <input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
            <small className="muted">Used only to show clock times next to video times. It is what you enter, not verified.</small></label>
        </div>
      </fieldset>
      <p className="muted"><small>The video is analysed locally, one video at a time, and deleted automatically after {cfg.video_retention_days} days. No alerts, emails or SMS are sent from recorded video. {cfg.storage.synced ? "" : "It stays on this computer."}</small></p>
      <div className="row">
        <button className="primary" type="submit" disabled={!allowed || phase.busy}>{phase.label}</button>
        {pct !== null && pct < 1 && <progress value={pct} max={1} aria-label="Upload progress" />}
        {pct !== null && pct >= 1 && <small className="muted" role="status">The whole file has arrived; the server is checking that it is a readable MP4.</small>}
      </div>
      {err && <p className="error" role="alert">{err}</p>}
    </form>
  );
}

type InboxFile = { name: string; size_bytes: number; modified: string; state: string };

/** Registers a recording that was copied into the workspace's inbox folder, for files too large for a browser upload (days of footage). */
function Inbox({ cfg, onDone }: { cfg: Cfg; onDone: (id: number) => void }) {
  const [files, setFiles] = useState<InboxFile[] | null>(null);
  const [folder, setFolder] = useState("");
  const [name, setName] = useState("");
  const [site, setSite] = useState<number>(cfg.sites[0]?.id ?? 0);
  const [purpose, setPurpose] = useState("");
  const [interval, setIntervalS] = useState(cfg.interval.default);
  const [scope, setScope] = useState<Scope | "">("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const refresh = () => api<{ folder: string; files: InboxFile[] }>("/investigations/inbox").then((r) => { setFiles(r.files); setFolder(r.folder); setErr(""); })
    .catch((e) => setErr(e instanceof ApiError ? e.message : String(e)));
  useEffect(() => { refresh(); }, []);
  const pick = files?.find((f) => f.name === name);
  const go = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name || purpose.trim().length < 3) { setErr("Choose a file and say why it is being analysed (at least 3 characters)."); return; }
    setBusy(true); setErr("");
    try {
      const body: Record<string, unknown> = { filename: name, branch_id: site, purpose: purpose.trim(), interval_s: interval };
      if (scope) body.scope = scope;
      const job = await api<Job>("/investigations/import", { method: "POST", json: body });
      setName(""); setPurpose(""); onDone(job.id);
    } catch (x) { setErr(x instanceof Error ? x.message : "That did not work."); refresh(); }
    finally { setBusy(false); }
  };
  return (
    <form className="panel inv-upload" onSubmit={go} aria-label="Use a recording from the inbox folder">
      <h3>Very large recording? Use the inbox folder</h3>
      <p className="muted"><small>For recordings larger than a browser upload allows: copy the MP4 into <code>{folder || cfg.inbox_label}</code> inside the project workspace, wait until Dropbox shows it as synced, then choose it here. Nothing is uploaded; the file is moved into the job's own folder. Do this on the computer that runs the server, or wait for the sync to complete there.</small></p>
      <fieldset disabled={busy} className="inv-fields"><div className="grid-form">
        <label>File in the inbox
          <select value={name} onChange={(e) => setName(e.target.value)}>
            <option value="">{files === null ? "Loading..." : files.length ? "Choose a file" : "The inbox is empty"}</option>
            {files?.map((f) => <option key={f.name} value={f.name}>{f.name} - {formatBytes(f.size_bytes)}{f.state !== "ok" ? ` (${f.state === "unstable" ? "still being copied or synced" : "online-only in Dropbox"})` : ""}</option>)}
          </select>
          {pick && pick.state !== "ok" && <small className="error">{pick.state === "unstable" ? "This file changed in the last 20 seconds. Wait for the copy or sync to finish." : "This file is online-only in Dropbox. Right-click it and choose Make available offline."}</small>}</label>
        <label>Site the footage is from
          <select value={site} onChange={(e) => setSite(Number(e.target.value))}>{cfg.sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
        <label>Investigation purpose / reference
          <input value={purpose} maxLength={200} onChange={(e) => setPurpose(e.target.value)} placeholder="e.g. Incident report, main gate, week of 19 Oct" /></label>
        <label>Check a frame every (seconds)
          <input type="number" min={cfg.interval.min} max={cfg.interval.max} step={0.25} value={interval} onChange={(e) => setIntervalS(Number(e.target.value))} /></label>
        <label>Who to list
          <select value={scope} onChange={(e) => setScope(e.target.value as Scope | "")}>
            <option value="">Automatic</option><option value="all">Every face</option><option value="registered">Registered people only</option>
          </select></label>
      </div></fieldset>
      <div className="row"><button type="submit" className="primary" disabled={busy || !name}>{busy ? "Checking the file..." : "Register and analyse"}</button>
        <button type="button" className="ghost" onClick={refresh}>Refresh the list</button></div>
      {err && <p className="error" role="alert">{err}</p>}
    </form>
  );
}

export default function Investigations({ role, tick }: { role: string; tick: number }) {
  const [cfg, setCfg] = useState<Cfg | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [err, setErr] = useState("");
  const [cfgErr, setCfgErr] = useState("");
  const load = useCallback(() => { api<Job[]>("/investigations").then((j) => { setJobs(j); setErr(""); }).catch((e) => setErr(e instanceof ApiError ? loadProblem(e.status, e.message) : String(e))); }, []);
  useEffect(() => {
    api<Cfg>("/investigations/config").then((c) => { setCfg(c); setCfgErr(""); })
      .catch((e) => setCfgErr(e instanceof ApiError ? loadProblem(e.status, e.message) : loadProblem(undefined, String(e))));
  }, []);
  useEffect(() => { load(); }, [load, tick]);
  useEffect(() => {
    if (!jobs.some((j) => isActive(j.status))) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [jobs, load]);
  const goUpload = () => { document.getElementById("inv-upload")?.scrollIntoView({ block: "start" }); document.getElementById("inv-file")?.focus(); };

  const act = async (j: Job, what: string) => {
    try {
      if (what === "cancel") await api(`/investigations/${j.id}/cancel`, { method: "POST" });
      else if (what === "restart") await api(`/investigations/${j.id}/restart`, { method: "POST" });
      else if (what === "resume") await api(`/investigations/${j.id}/resume`, { method: "POST" });
      else if (what === "hold" || what === "release_hold") await api(`/investigations/${j.id}/hold`, { method: "POST", json: { hold: what === "hold" } });
      else if (what === "delete") {
        if (!window.confirm(`Delete the video and all findings for "${j.original_name}"? This cannot be undone.`)) return;
        await api(`/investigations/${j.id}`, { method: "DELETE" });
      }
      load();
    } catch (e) { setErr(e instanceof Error ? e.message : "That did not work."); }
  };

  if (open !== null) return <InvestigationDetail jobId={open} role={role} onBack={() => { setOpen(null); load(); }} />;
  return (
    <>
      <div className="row spread">
        <h2>Video Investigation</h2>
        {role === "admin" && <button className="primary" onClick={goUpload} disabled={!cfg} aria-label="Upload video"><Icon name="video" size={18} /> Upload video</button>}
      </div>
      <p className="muted">Upload a recorded CCTV video and see when registered, consenting people appear in it. {cfg?.notice} Findings are provisional model output until a person reviews them. Unknown faces are never treated as suspicious.</p>
      {cfgErr && <p className="error" role="alert">{cfgErr}</p>}
      {cfg?.storage.notice && <p className="notice" role="note">{cfg.storage.notice}</p>}
      {cfg?.sync_warnings.map((w) => <p key={w} className="cam-warn" role="alert">{w}</p>)}
      {cfg && <Upload cfg={cfg} isAdmin={role === "admin"} onDone={(id) => { load(); setOpen(id); }} />}
      {cfg && role === "admin" && cfg.can_upload && <Inbox cfg={cfg} onDone={(id) => { load(); setOpen(id); }} />}
      {err && <p className="error" role="alert">{err}</p>}
      <div className="table-wrap"><table>
        <thead><tr><th>Video</th><th>Site / purpose</th><th>Status</th><th>Findings</th><th>Uploaded</th><th>Actions</th></tr></thead>
        <tbody>
          {jobs.map((j) => (
            <tr key={j.id}>
              <td><b>{j.original_name}</b><div><small className="muted">{formatBytes(j.size_bytes)} · {hms(j.duration_s)}</small></div></td>
              <td>{j.site.name}<div><small className="muted">{j.purpose}</small></div></td>
              <td>{statusLabel(j.status)}{isActive(j.status) && <div><progress value={j.progress} max={1} aria-label="Progress" /> <small>{progressText(j)}</small><div><small className="muted">{etaText(j.estimate)}</small></div></div>}
                {j.resumed ? <div><small className="muted">resumed {j.resumed} time{j.resumed === 1 ? "" : "s"} from its saved position</small></div> : null}
                {j.scope === "registered" && j.not_stored && <div><small className="muted">registered people only; not listed: {j.not_stored.unknown} unknown, {j.not_stored.uncertain} uncertain</small></div>}
                {j.error && j.status !== "done" && <div><small className="error">{j.error}</small></div>}{j.hold && <div><small>Legal hold</small></div>}</td>
              <td>{j.counts ? <small>{j.counts.confirmed} confirmed · {j.counts.uncertain} uncertain · {j.counts.unknown} unknown</small> : ""}</td>
              <td><small>{safeTime(j.created_at)}<br />by {j.created_by}</small>{j.video_expires_at && <div><small className="muted">video deleted {safeTime(j.video_expires_at)}</small></div>}</td>
              <td className="row">{actionsFor(j, role).map((a) => a === "open"
                ? <button key={a} onClick={() => setOpen(j.id)}>Open</button>
                : <button key={a} className={a === "delete" ? "danger" : "ghost"} onClick={() => act(j, a)}>{({ cancel: "Cancel", resume: "Resume", restart: j.status === "done" ? "Analyse again" : "Restart", hold: "Legal hold", release_hold: "Release hold", delete: "Delete" } as Record<string, string>)[a]}</button>)}</td>
            </tr>))}
          {!jobs.length && <tr><td colSpan={6}>No videos have been analysed yet.</td></tr>}
        </tbody>
      </table></div>
    </>
  );
}
