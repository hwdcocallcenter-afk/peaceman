import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { Icon } from "../components/icons";
import { safeTime } from "../timefmt";
import {
  Estimate, FindingView, Lane, LANE_ORDER, Scope, LANES, boxesAt, durationText, findingTitle, formatBytes, groupByLane, hms, hmsFull, isActive, marker,
  codecLabel, loadProblem, needsReanalysis, normalizeResults, playbackNote, progressText, seekTarget, statusLabel, stopAfter, thumbsActive,
} from "../investigationView";

export interface Job {
  id: number; status: string; progress: number; original_name: string; size_bytes: number; site: { id: number; name: string }; purpose: string;
  interval_s: number; duration_s: number; resolution: string; created_by: string; created_at: string; finished_at: string | null; error: string;
  recorded_start: string | null; hold: boolean; video_available: boolean; video_state?: string; video_deleted: boolean; video_expires_at: string | null;
  counts: Record<Lane, number> | null; notice: string; brief_ignored: number; codec: string;
  thumbs: { state: string; note: string; progress: number };
  scope?: Scope; source?: string; resumed?: number; can_resume?: boolean; checkpoint_at?: string | null;
  not_stored?: { unknown: number; uncertain: number }; estimate?: Estimate;
}
interface Finding extends FindingView {
  identity_hidden: boolean; thumb_url: string | null; video_time: string; clip: { from: number; to: number }; usable_frames: number;
  description: string; unverified: boolean; label: string; clock_time: { from: string; to: string; note: string } | null;
  review: { status: string; by: string | null; at: string | null; reason: string };
}
interface Results { job: Job; findings: Finding[]; notice: string; serverOlder: boolean }

const LANE_TITLE: Record<Lane, string> = { confirmed: "Confirmed", uncertain: "Uncertain", unknown: "Unknown" };
const LANE_ICON: Record<Lane, "alert" | "scan" | "users"> = { confirmed: "scan", uncertain: "alert", unknown: "users" };

function Thumb({ f }: { f: Finding }) {
  const [broken, setBroken] = useState(false);
  if (!f.thumb_url || broken) {  // a plain silhouette, never a made-up face
    return <div className="ir-thumb ir-thumb-empty" role="img" aria-label="No thumbnail available"><Icon name="users" size={30} /></div>;
  }
  return <img className="ir-thumb" src={f.thumb_url} alt={`Face of ${findingTitle(f)}`} loading="lazy" onError={() => setBroken(true)} />;
}

function Review({ jobId, f, onSaved, onError }: { jobId: number; f: Finding; onSaved: () => void; onError: (m: string) => void }) {
  const [decision, setDecision] = useState<"confirmed" | "rejected" | "">("");
  const [reason, setReason] = useState("");
  if (f.review.status !== "unreviewed") return <p className="ir-meta"><b>Reviewed:</b> {f.review.status} by {f.review.by} - {f.review.reason}</p>;
  const save = async () => {
    if (!decision || reason.trim().length < 3) { onError("Choose a decision and write a short reason (at least 3 characters)."); return; }
    try { await api(`/investigations/${jobId}/findings/${f.id}/review`, { method: "POST", json: { decision, reason } }); onSaved(); }
    catch (e) { onError(e instanceof Error ? e.message : "Could not save the review."); }
  };
  return (
    <details className="ir-review" onClick={(e) => e.stopPropagation()}>
      <summary>Review this finding</summary>
      <div className="row">
        <select aria-label="Review decision" value={decision} onChange={(e) => setDecision(e.target.value as "confirmed" | "rejected")}>
          <option value="" disabled>Your review...</option><option value="confirmed">I confirm this finding</option><option value="rejected">I reject this finding</option></select>
        <input aria-label="Reason" placeholder="Reason (required)" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} />
        <button onClick={save} disabled={!decision}>Save review</button>
      </div>
    </details>
  );
}

export default function InvestigationDetail({ jobId, role, onBack }: { jobId: number; role: string; onBack: () => void }) {
  const [res, setRes] = useState<Results | null>(null);
  const [err, setErr] = useState("");
  const [playErr, setPlayErr] = useState("");
  const [now, setNow] = useState(0);
  const [aspect, setAspect] = useState<number | null>(null);
  const [active, setActive] = useState<number | null>(null);
  const video = useRef<HTMLVideoElement>(null);
  const stopAt = useRef<number | null>(null);

  // Whatever the server sends is made safe first (a server older than this page leaves fields out), so the page can always be drawn.
  const load = useCallback(() => {
    api<unknown>(`/investigations/${jobId}/findings`)
      .then((r) => { setRes(normalizeResults(r) as unknown as Results); setErr(""); })
      .catch((e) => setErr(e instanceof ApiError ? loadProblem(e.status, e.message) : loadProblem(undefined, e instanceof Error ? e.message : "")));
  }, [jobId]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!res || !(isActive(res.job.status) || thumbsActive(res.job.thumbs.state))) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [res, load]);

  // The boxes follow the player's own clock. The player's events keep them right even in a background tab (where animation frames
  // stop); the animation frame loop only makes them smoother while the video plays. Redraws only when the clock moved a tenth of a second.
  const follow = useCallback(() => {
    const v = video.current;
    if (!v) return;
    setNow(Math.round(v.currentTime * 10) / 10);
    if (stopAt.current !== null && v.currentTime >= stopAt.current) { v.pause(); stopAt.current = null; }
  }, []);
  useEffect(() => {
    let raf = 0;
    const tick = () => { follow(); raf = requestAnimationFrame(tick); };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [follow]);

  const seek = (f: Finding, play = true) => {
    const v = video.current;
    setActive(f.id);
    if (!v || !res) return;
    v.currentTime = seekTarget(f);
    stopAt.current = stopAfter(f, res.job.interval_s);
    follow();
    if (play) v.play().catch(() => { /* the browser may need a click first */ });
    v.scrollIntoView({ block: "nearest" });
  };

  if (!res) {  // the page's shell is always drawn: while loading, and when the results cannot be fetched
    return (
      <section className="ir" aria-label="Investigation results">
        <header className="ir-head">
          <button className="ir-back" onClick={onBack} aria-label="Back to the list of videos"><Icon name="down" size={22} /></button>
          <h2>Video Investigation <span aria-hidden="true">&ndash;</span> Results</h2>
          <span className="ir-pill" role="status">{err ? "Could not load" : "Loading..."}</span>
        </header>
        <div className="ir-card">
          {err ? <><p className="error" role="alert">{err}</p><div className="row"><button onClick={load}>Try again</button><button className="ghost" onClick={onBack}>Back to the list</button></div></>
            : <p className="muted" role="status">Loading the results...</p>}
        </div>
      </section>
    );
  }
  const job = res.job;
  const groups = groupByLane(res.findings);
  const counts = job.counts ?? { confirmed: groups.confirmed.length, uncertain: groups.uncertain.length, unknown: groups.unknown.length };
  const [rw, rh] = job.resolution.split("x").map(Number);
  const ratio = aspect ?? (rw > 0 && rh > 0 ? rw / rh : 16 / 9);
  const drawn = boxesAt(res.findings, now, job.interval_s);
  const again = async () => {
    if (!window.confirm("Analyse again replaces this analysis: the current findings and any reviews on them are deleted and made anew from the video.\n\n"
      + "If you only need the face pictures, use Create thumbnails instead: it keeps every finding and review exactly as it is.\n\nAnalyse again anyway?")) return;
    try { await api(`/investigations/${job.id}/restart`, { method: "POST" }); load(); } catch (e) { setErr(e instanceof Error ? e.message : "Could not start the analysis again."); }
  };
  const makeThumbs = async () => {
    try { await api(`/investigations/${job.id}/thumbnails`, { method: "POST" }); setErr(""); load(); }
    catch (e) { setErr(e instanceof ApiError ? loadProblem(e.status, e.message) : "Could not start creating thumbnails."); }
  };
  const th = job.thumbs;
  const advice = playbackNote(job.codec, playErr !== "");

  return (
    <section className="ir" aria-label="Investigation results">
      <header className="ir-head">
        <button className="ir-back" onClick={onBack} aria-label="Back to the list of videos"><Icon name="down" size={22} /></button>
        <h2>Video Investigation <span aria-hidden="true">&ndash;</span> Results</h2>
        <span className={`ir-pill st-${job.status}`} role="status">{job.status === "done" ? "✓ " : ""}{statusLabel(job.status)}</span>
      </header>
      <p className="notice">{job.notice}</p>
      {err && <p className="error" role="alert">{err} <button className="ghost" onClick={load}>Try again</button></p>}
      {res.serverOlder && <p className="notice" role="status">The server is running older code than this page, so face boxes and thumbnails are not available. Stop the server (Ctrl+C) and start it again to get them. The findings and times below are real.</p>}

      <ErrorBoundary resetKey={`${job.status}:${res.findings.length}`} fallback={(e, reset) => (
        <div className="ir-card" role="alert"><h3>The results could not be drawn</h3>
          <p>The job finished, but showing it failed. Nothing was lost: the findings are still stored.</p>
          <p className="muted"><small>{e.name}: {e.message}</small></p>
          <div className="row"><button onClick={reset}>Try again</button><button className="ghost" onClick={load}>Reload the results</button><button className="ghost" onClick={onBack}>Back to the list</button></div></div>)}>
      <div className="ir-grid">
        <div className="ir-col">
          <div className="ir-card ir-player">
            {job.video_available ? (
              <div className="ir-stage" style={{ aspectRatio: String(ratio), width: `min(100%, calc(62vh * ${ratio}))` }}>
                <video ref={video} controls preload="metadata" src={`/api/investigations/${job.id}/video`} aria-label="Recorded video"
                  onTimeUpdate={follow} onSeeked={follow} onSeeking={follow} onPlay={follow} onPause={follow}
                  onLoadedMetadata={(e) => { const v = e.currentTarget; if (v.videoWidth && v.videoHeight) setAspect(v.videoWidth / v.videoHeight); }}
                  onError={() => setPlayErr(playbackNote(job.codec, true) ?? "This video could not be played here. The findings are still valid.")} />
                <ErrorBoundary resetKey={now} fallback={() => null}>
                  <div className="ir-overlay" aria-hidden="true">
                    {drawn.map((b) => (
                      <div key={b.id} className={`ir-box lane-${b.lane}${active === b.id ? " on" : ""}`} data-finding={b.id}
                        style={{ left: `${b.left}%`, top: `${b.top}%`, width: `${b.width}%`, height: `${b.height}%` }}><span>{b.label}</span></div>))}
                  </div>
                </ErrorBoundary>
              </div>
            ) : (
              <p className="muted ir-novideo">{job.video_state === "incomplete" ? "The video file here is not complete yet: Dropbox may still be syncing it. The findings below are kept."
                : job.video_deleted ? "The video was deleted (retention or manual deletion). The findings remain until they expire." : "The video file was not found in the investigation folder. It may not have synced to this computer yet."}</p>
            )}
            {(playErr || advice) && <p className={playErr ? "error" : "notice"} role={playErr ? "alert" : "note"}>{playErr || advice}</p>}
            {isActive(job.status) && <p role="status">{progressText(job)} <progress value={job.progress} max={1} aria-label="Analysis progress" /></p>}
            {(job.status === "failed" || job.status === "interrupted") && <p className="error" role="alert">{job.error}</p>}
            {job.status === "done" && job.duration_s > 0 && (
              <div className="ir-strip" role="group" aria-label="Where in the video each finding is">
                {LANE_ORDER.map((lane) => (
                  <div key={lane} className={`ir-lane lane-${lane}`} title={LANES.find((l) => l.lane === lane)?.title}>
                    {groups[lane].map((f) => { const m = marker(f.start_s, f.end_s, job.duration_s);
                      return <button key={f.id} className={`ir-mark lane-${lane}`} style={{ left: `${m.left}%`, width: `${m.width}%` }} onClick={() => seek(f)}
                        aria-label={`${LANE_TITLE[lane]} finding at ${hmsFull(f.start_s)}`} />; })}
                  </div>))}
              </div>
            )}
          </div>

          <div className="ir-card">
            <h3>Job Details</h3>
            <dl className="ir-details">
              <dt>File</dt><dd>{job.original_name} <small>({formatBytes(job.size_bytes)})</small></dd>
              <dt>Site</dt><dd>{job.site.name}</dd>
              <dt>Purpose</dt><dd>{job.purpose}</dd>
              <dt>Uploaded</dt><dd>{safeTime(job.created_at)} <small>by {job.created_by}</small></dd>
              <dt>Analysis interval</dt><dd>{job.interval_s} seconds</dd>
              <dt>Video</dt><dd>{hms(job.duration_s)} <small>{job.resolution} &middot; {codecLabel(job.codec)}</small></dd>
              {job.recorded_start && <><dt>Recording start</dt><dd>{safeTime(job.recorded_start)} <small>(entered by the uploader, not verified)</small></dd></>}
              {job.video_expires_at && <><dt>Video kept until</dt><dd>{safeTime(job.video_expires_at)}{job.hold && <small> (legal hold)</small>}</dd></>}
            </dl>
            {role === "admin" && job.status === "done" && job.video_available && !thumbsActive(th.state) && (
              <div className="row"><button className="ghost" onClick={again} title="Replaces the findings and reviews with a fresh analysis">Analyse again (replaces the findings)</button></div>)}
          </div>
        </div>

        <div className="ir-col">
          <div className="ir-card">
            <h3>Findings Summary</h3>
            <div className="ir-tiles">
              {LANE_ORDER.map((lane) => (
                <div key={lane} className={`ir-tile lane-${lane}`}><Icon name={LANE_ICON[lane]} size={30} />
                  <div><span>{LANE_TITLE[lane]}</span><b>{job.status === "done" ? counts[lane] : "-"}</b></div></div>))}
            </div>
            <p className="ir-meta">{res.notice} Unknown people are not suspicious: being unknown is not a finding about anyone.</p>
            {job.status === "done" && thumbsActive(th.state) && (
              <p className="notice" role="status">Creating face boxes and thumbnails from the original video{th.state === "running" ? ` (${Math.round(th.progress * 100)}%)` : " (waiting for its turn)"}. The findings are not being changed. <progress value={th.progress} max={1} aria-label="Creating thumbnails" /></p>)}
            {job.status === "done" && th.state === "failed" && <p className="error" role="alert">{th.note}</p>}
            {job.status === "done" && th.state === "" && th.note && !needsReanalysis(res.findings) && <p className="ir-meta" role="status">{th.note}</p>}
            {job.status === "done" && !thumbsActive(th.state) && needsReanalysis(res.findings) && (
              <div className="notice" role="status">
                <p>This analysis was made before face boxes and thumbnails were saved. <b>Create thumbnails</b> reads the original video again and adds the missing pictures. The findings, times, similarity and reviews are <b>not changed</b>, and nothing is deleted.</p>
                {role === "admin" && job.video_available && !res.serverOlder
                  ? <button className="primary" onClick={makeThumbs}>Create thumbnails</button>
                  : <p className="muted"><small>{role !== "admin" ? "An administrator can create them." : res.serverOlder ? "Restart the server first so it can do this." : "The video file is not available here, so they cannot be created."}</small></p>}
              </div>)}
            {job.status === "done" && !res.findings.length && <p className="muted">No faces were found in this video.{job.brief_ignored > 0 && ` ${job.brief_ignored} one-frame detection(s) were too brief to list.`}</p>}
          </div>

          {LANE_ORDER.map((lane) => groups[lane].length > 0 && (
            <div key={lane} className="ir-card">
              <h3>{LANE_TITLE[lane]} Findings ({groups[lane].length})</h3>
              <ul className="ir-list">
                {groups[lane].map((f) => (
                  <li key={f.id} className={`ir-item lane-${lane}${active === f.id ? " on" : ""}`}>
                    <div role="button" tabIndex={0} className="ir-item-main" onClick={() => seek(f)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); seek(f); } }}
                      aria-label={`${findingTitle(f)}, ${hmsFull(f.start_s)} to ${hmsFull(f.end_s)}. Go to this moment in the video.`}>
                      <Thumb f={f} />
                      <div className="ir-info">
                        <div className="ir-title"><b>{findingTitle(f)}</b>{lane === "confirmed" && <span className="ir-badge">Confirmed</span>}{lane === "uncertain" && <span className="ir-badge warn">Uncertain</span>}</div>
                        <div>Time: {hmsFull(f.start_s)} &ndash; {hmsFull(f.end_s)}</div>
                        <div>Duration: {durationText(f)} <span className="ir-sep" /> Frames: {f.frames}</div>
                        {f.best_similarity !== null && <div>Best similarity: {f.best_similarity.toFixed(2)}</div>}
                        {lane === "uncertain" && <div className="ir-meta">{f.description.replace(/^A face was detected [^.]*\. /, "")}</div>}
                        {f.clock_time && <div className="ir-meta">Clock {safeTime(f.clock_time.from)} (not verified)</div>}
                        <div className="ir-meta">{f.unverified ? "Model finding, unverified until a person reviews it." : "Reviewed by a person."}</div>
                      </div>
                    </div>
                    <Review jobId={job.id} f={f} onSaved={load} onError={setErr} />
                  </li>))}
              </ul>
            </div>))}
        </div>
      </div>
      </ErrorBoundary>
    </section>
  );
}

