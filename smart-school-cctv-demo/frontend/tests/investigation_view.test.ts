import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  LANES, actionsFor, boxLabel, boxesAt, durationText, fileSummary, findingTitle, formatBytes, groupByLane, hms, hmsFull, isActive, loadProblem, marker,
  codecLabel, defaultScope, etaText, samplesFor, needsReanalysis, normalizeFinding, normalizeResults, playbackNote, progressText, seekTarget, stopAfter, thumbsActive, uploadPhase, validInterval, validateUpload,
} from "../src/investigationView.ts";
import { safeTime } from "../src/timefmt.ts";

const cfg = { max_bytes: 2 * 1024 ** 3, max_seconds: 7200, interval: { min: 0.25, max: 5, default: 0.5 }, storage_problem: null, enabled: true };

test("upload checks: only non-empty MP4 files within the size limit", () => {
  assert.equal(validateUpload({ name: "gate.mp4", size: 5_000_000 }, cfg), null);
  assert.equal(validateUpload({ name: "GATE.MP4", size: 5_000_000 }, cfg), null);
  assert.match(validateUpload(null, cfg)!, /Choose/);
  assert.match(validateUpload({ name: "gate.avi", size: 10 }, cfg)!, /Only MP4/);
  assert.match(validateUpload({ name: "gate.mp4.exe", size: 10 }, cfg)!, /Only MP4/);
  assert.match(validateUpload({ name: "gate.mp4", size: 0 }, cfg)!, /empty/);
  assert.match(validateUpload({ name: "gate.mp4", size: 3 * 1024 ** 3 }, cfg)!, /limit/);
});

test("sampling interval must stay inside the server's limits", () => {
  assert.ok(validInterval(0.5, cfg) && validInterval(0.25, cfg) && validInterval(5, cfg));
  assert.ok(!validInterval(0.1, cfg) && !validInterval(9, cfg) && !validInterval(Number.NaN, cfg));
});

test("times and sizes read naturally", () => {
  assert.equal(hms(0), "0:00"); assert.equal(hms(75), "1:15"); assert.equal(hms(3725), "1:02:05"); assert.equal(hms(-4), "0:00");
  assert.equal(formatBytes(2 * 1024 ** 3), "2.0 GB"); assert.equal(formatBytes(5_242_880), "5.0 MB");
});

test("timeline markers stay inside the bar, and a very short finding is still clickable", () => {
  assert.deepEqual(marker(0, 50, 100), { left: 0, width: 50 });
  const tiny = marker(10, 10, 3600);
  assert.ok(tiny.width >= 0.8 && tiny.left > 0);
  const edge = marker(99.9, 130, 100);
  assert.ok(edge.left + edge.width <= 100.0001);
});

test("the three lanes are always confirmed, uncertain and unknown, and unknown is never called suspicious", () => {
  assert.deepEqual(LANES.map((l) => l.lane), ["confirmed", "uncertain", "unknown"]);
  assert.match(LANES[2].hint, /not a security finding/);
  assert.doesNotMatch(JSON.stringify(LANES), /suspicious|intruder|threat/i);
});

test("progress text and active states", () => {
  assert.ok(isActive("queued") && isActive("running") && !isActive("done"));
  assert.match(progressText({ status: "running", progress: 0.5, duration_s: 600 }), /50%.*5:00 of 10:00/);
  assert.match(progressText({ status: "done", progress: 1, duration_s: 600 }), /Finished/);
  assert.equal(progressText({ status: "interrupted", progress: 0.3, duration_s: 600 }), "Interrupted");
});

test("what each role may do: reviewers only open; administrators manage, but never delete a running or held job", () => {
  const job = { status: "done", hold: false, video_available: true };
  assert.deepEqual(actionsFor(job, "reviewer"), ["open"]);
  assert.deepEqual(actionsFor(job, "admin"), ["open", "restart", "hold", "delete"]);  // a finished analysis can be run again
  assert.deepEqual(actionsFor({ ...job, hold: true }, "admin"), ["open", "restart", "release_hold"]);
  assert.ok(actionsFor({ ...job, status: "running" }, "admin").includes("cancel") && !actionsFor({ ...job, status: "running" }, "admin").includes("delete"));
  assert.ok(actionsFor({ ...job, status: "interrupted" }, "admin").includes("restart"));
  assert.ok(!actionsFor({ ...job, status: "interrupted", video_available: false }, "admin").includes("restart"));
});

const page = readFileSync(new URL("../src/pages/Investigations.tsx", import.meta.url), "utf8");
test("the page says what it is: local, unverified findings, no alerts, reviewers cannot upload", () => {
  assert.match(page, /stays on this computer/);
  assert.match(page, /provisional model output until a person reviews/);
  const detail = readFileSync(new URL("../src/pages/InvestigationDetail.tsx", import.meta.url), "utf8");
  assert.match(page, /isAdmin=\{role === "admin"\}/);  // reviewers see the form disabled with the reason; only administrators can use it
  assert.match(page, /No alerts, emails or SMS are sent from recorded video/);
  assert.match(detail, /Go to this moment in the video/);
  assert.doesNotMatch(page, /\bintruder\b|suspicious (person|face|individual)/i);  // the only mention is "never treated as suspicious"
});

test("the chosen file is summarised with its name and size, and an empty choice says so", () => {
  assert.equal(fileSummary({ name: "gate.mp4", size: 5_242_880 }), "gate.mp4 - 5.0 MB");
  assert.equal(fileSummary(null), "No file chosen yet");
});

test("the upload button walks through uploading, then checking, then back to ready", () => {
  assert.deepEqual(uploadPhase(null), { label: "Upload and analyse", busy: false });
  assert.deepEqual(uploadPhase(0.42), { label: "Uploading 42%", busy: true });
  assert.deepEqual(uploadPhase(1), { label: "Checking the video...", busy: true });
});

test("a server that does not know the feature is reported as older code to restart, not as a mystery", () => {
  assert.match(loadProblem(404, "Not Found"), /older code.*start it again/);
  assert.match(loadProblem(401, "x"), /signed out/);
  assert.equal(loadProblem(500, "Boom"), "Boom");
});

test("the Upload video button and the upload panel are always on the page for administrators; blocked uploads explain why", () => {
  const src = readFileSync(new URL("../src/pages/Investigations.tsx", import.meta.url), "utf8");
  assert.match(src, /role === "admin" && <button className="primary" onClick=\{goUpload\}[^>]*aria-label="Upload video"/);
  assert.match(src, /\{cfg && <Upload cfg=\{cfg\} isAdmin=\{role === "admin"\}/);   // no longer hidden behind storage or settings conditions
  assert.doesNotMatch(src, /cfg\.enabled && !cfg\.storage_problem && <Upload/);
  assert.match(src, /!allowed && <p className="notice" role="status">/);              // the reason is shown instead of hiding the form
  assert.match(src, /Only administrators can upload videos/);
  assert.match(src, /type="file" accept="\.mp4,video\/mp4"/);
  assert.match(src, /Investigation purpose \/ reference/);
  assert.match(src, /cfg\?\.storage\.notice/);                                       // where videos are kept is always stated
  assert.match(src, /cfg\?\.sync_warnings\.map/);
  assert.match(src, /<progress value=\{pct\} max=\{1\} aria-label="Upload progress"/);
});

// ---------------------------------------------------------------- the results page
const finding = (over: Record<string, unknown> = {}) => ({
  id: 1, lane: "confirmed" as const, student: { student_code: "S-1", full_name: "Test Person" }, start_s: 11, end_s: 14, frames: 6, best_similarity: 0.78,
  boxes: [[11, 0.3, 0.3, 0.1, 0.2], [11.5, 0.31, 0.3, 0.1, 0.2], [12, 0.32, 0.31, 0.1, 0.2], [14, 0.4, 0.3, 0.1, 0.2]], ...over,
});

test("times and durations read like the approved design: 00:00:11, 3.0 s", () => {
  assert.equal(hmsFull(11), "00:00:11"); assert.equal(hmsFull(3725), "01:02:05"); assert.equal(hmsFull(-3), "00:00:00");
  assert.equal(durationText({ start_s: 11, end_s: 14 }), "3.0 s"); assert.equal(durationText({ start_s: 5, end_s: 5 }), "0.0 s");
});

test("a name and code appear only for a confirmed finding; unknown is only ever Unknown; nothing says suspicious", () => {
  assert.equal(findingTitle(finding()), "S-1 Test Person");
  assert.equal(boxLabel(finding()), "S-1 (Confirmed)");
  assert.equal(findingTitle(finding({ lane: "unknown", student: null })), "Unknown person");
  assert.equal(boxLabel(finding({ lane: "unknown", student: null })), "Unknown");
  assert.equal(boxLabel(finding({ lane: "uncertain", student: null })), "Uncertain");
  assert.equal(findingTitle(finding({ lane: "uncertain", student: { student_code: "LEAK", full_name: "Leak" } })), "Uncertain detection");  // never a name outside the confirmed lane
  for (const l of ["confirmed", "uncertain", "unknown"] as const) assert.doesNotMatch(boxLabel(finding({ lane: l })) + findingTitle(finding({ lane: l })), /suspicious|intruder|threat/i);
});

test("boxes are drawn only where the analysis really found the face, nearest in time, as percentages of the frame", () => {
  const f = [finding()];
  assert.deepEqual(boxesAt(f, 12, 0.5), [{ id: 1, lane: "confirmed", label: "S-1 (Confirmed)", left: 32, top: 31, width: 10, height: 20 }]);
  const near = boxesAt(f, 11.6, 0.5)[0];
  assert.equal(near.left, 31);                      // the sample at 11.5 is nearest to 11.6
  assert.deepEqual(boxesAt(f, 5, 0.5), []);         // before the finding: nothing
  assert.deepEqual(boxesAt(f, 10.6, 0.5), []);      // not even half a second early: the face was first seen at 11
  assert.equal(boxesAt(f, 10.8, 0.5).length, 1);    // within one sample of the first one
  assert.deepEqual(boxesAt(f, 14.5, 0.5), []);      // and nothing after the last sample either
  assert.deepEqual(boxesAt(f, 13, 0.5), []);        // a gap with no sample within tolerance: nothing is invented between samples
  assert.deepEqual(boxesAt([finding({ boxes: [] })], 12, 0.5), []);
  assert.equal(boxesAt([finding(), finding({ id: 2, lane: "unknown", student: null })], 12, 0.5).length, 2);  // two faces at once
});

test("clicking a finding goes to its start and pauses a little after its end", () => {
  assert.equal(seekTarget({ start_s: 11 }), 11); assert.equal(seekTarget({ start_s: -2 }), 0);
  assert.equal(stopAfter({ end_s: 14 }, 0.5), 15); assert.equal(stopAfter({ end_s: 14 }, 2), 18);
});

test("findings are grouped into the three lanes in time order", () => {
  const g = groupByLane([finding({ id: 3, start_s: 20 }), finding({ id: 1, start_s: 2 }), finding({ id: 2, lane: "unknown", student: null, start_s: 5 })]);
  assert.deepEqual(g.confirmed.map((f) => f.id), [1, 3]); assert.deepEqual(g.unknown.map((f) => f.id), [2]); assert.deepEqual(g.uncertain, []);
});

test("an analysis from before boxes and thumbnails existed is recognised so the page can offer to run it again", () => {
  const old = { thumb_url: null, boxes: [] as number[][] };
  assert.equal(needsReanalysis([old, old]), true);
  assert.equal(needsReanalysis([{ ...old, thumb_url: "/x" }]), false);
  assert.equal(needsReanalysis([{ ...old, boxes: [[1, 0, 0, 1, 1]] }]), false);
  assert.equal(needsReanalysis([]), false);
  assert.equal(needsReanalysis([{ ...old, identity_hidden: true }]), false);  // a hidden identity is not "old": it is withheld on purpose
});

test("the results page is built from real data only: no sample identities, counts, times or placeholder faces in the source", () => {
  const src = readFileSync(new URL("../src/pages/InvestigationDetail.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(src, /DEMO-\d|\bYOU\b|Test Person|Unknown Person|\.(jpg|png|webp)\b/);  // nothing hard-coded to show
  assert.match(src, /src=\{f\.thumb_url\}/);                       // thumbnails come from the server, per finding
  assert.match(src, /boxesAt\(res\.findings, now/);                  // the overlay is computed from the analysed positions
  assert.match(src, /Job Details/); assert.match(src, /Findings Summary/); assert.match(src, /Analysis interval/);
  assert.match(src, /role="button"[\s\S]{0,200}onClick=\{\(\) => seek\(f\)\}/);   // a finding is clickable and keyboard-operable
  assert.match(src, /aria-label="No thumbnail available"/);          // a missing thumbnail is a silhouette, never a made-up face
  assert.doesNotMatch(src, /\bintruder\b|suspicious (person|face|individual)/i);  // unknown is never called suspicious
});

// ---------------------------------------------------------------- the blank screen
// What a server that started before face boxes and thumbnails existed sends: findings WITHOUT `boxes` and `thumb_url`.
const oldServer = () => ({
  job: { id: 3, status: "done", progress: 1, original_name: "vv.mp4", size_bytes: 20538431, site: { id: 1, name: "Riverside Campus" }, purpose: "Test", interval_s: 0.5,
    duration_s: 95.6, resolution: "478x850", created_by: "admin", created_at: "2026-10-26T18:55:48Z", counts: { confirmed: 1, uncertain: 0, unknown: 1 }, notice: "n", video_available: true },
  findings: [
    { id: 5, lane: "confirmed", identity_hidden: false, student: { student_code: "S-1", full_name: "Test Person" }, start_s: 87.8, end_s: 89.3, video_time: "1:27-1:29",
      clip: { from: 84.8, to: 92.3 }, frames: 10, usable_frames: 4, matched_frames: 4, best_similarity: 0.64, description: "d", unverified: true, label: "l",
      review: { status: "unreviewed", by: null, at: null, reason: "" }, clock_time: null },
    { id: 6, lane: "unknown", identity_hidden: false, student: null, start_s: 56.1, end_s: 58.6, frames: 6, usable_frames: 5, best_similarity: null },
  ],
  notice: "x",
});

test("REGRESSION blank screen: results from a server older than the page are drawn safely instead of crashing", () => {
  const r = normalizeResults(oldServer());
  assert.equal(r.serverOlder, true);                                   // the page can tell the person the server needs a restart
  assert.equal(r.findings.length, 2);
  for (const f of r.findings) { assert.ok(Array.isArray(f.boxes) && f.boxes.length === 0); assert.equal(f.thumb_url, null); }
  assert.doesNotThrow(() => boxesAt(r.findings as never, 88, 0.5));    // this is what threw "boxes is not iterable"
  assert.doesNotThrow(() => needsReanalysis(r.findings as never));
  assert.doesNotThrow(() => groupByLane(r.findings as never));
  assert.equal(r.findings[0].start_s, 87.8); assert.equal(r.findings[0].student?.student_code, "S-1");  // the real findings and times survive
  assert.equal(r.job.resolution, "478x850");
});

test("the helpers themselves no longer crash on a finding without boxes", () => {
  assert.deepEqual(boxesAt([{ id: 1, lane: "confirmed", student: null, start_s: 1, end_s: 2, frames: 1, best_similarity: null } as never], 1, 0.5), []);
  assert.equal(needsReanalysis([{ thumb_url: undefined, boxes: undefined } as never]), true);
});

test("a current server's results are recognised as current", () => {
  const cur = oldServer();
  Object.assign(cur.job, { codec: "h264", thumbs: { state: "", note: "", progress: 0 } });  // what a current server adds to the job
  cur.findings.forEach((f) => Object.assign(f, { boxes: [[1, 0.1, 0.1, 0.1, 0.1]], thumb_url: "/api/x" }));
  const r = normalizeResults(cur);
  assert.equal(r.serverOlder, false); assert.equal(r.findings[0].thumb_url, "/api/x"); assert.equal(r.findings[0].boxes.length, 1);
});

test("garbage in the response never throws and always yields something drawable", () => {
  const junk: unknown[] = [null, undefined, 42, "text", [], {}, { job: null, findings: "nope" }, { job: 5, findings: [null, 7, "x", [], {}] },
    { findings: [{ lane: "weird", student: 5, start_s: "a", end_s: NaN, boxes: "no", frames: null, review: 3, clip: "x", clock_time: 9 }] },
    { findings: [{ lane: "unknown", boxes: [[1, 2], "x", null, [1, 2, 3, 4, NaN], [1, 0.1, 0.1, 0.2, 0.2]] }] }, { job: { resolution: "wide", counts: "x", site: null } }];
  for (const j of junk) {
    const r = normalizeResults(j);
    assert.ok(Array.isArray(r.findings));
    for (const f of r.findings) {
      assert.ok(["confirmed", "uncertain", "unknown"].includes(f.lane));
      assert.ok(Number.isFinite(f.start_s) && Number.isFinite(f.end_s) && Array.isArray(f.boxes));
      assert.ok(f.boxes.every((b) => b.length === 5 && b.every(Number.isFinite)));
      assert.ok(f.lane === "confirmed" || f.student === null);          // a name can only ever appear in the confirmed lane
    }
    assert.match(String(r.job.resolution), /^\d+x\d+$/); assert.equal(typeof r.job.status, "string");
    assert.doesNotThrow(() => { boxesAt(r.findings as never, 1, 0.5); groupByLane(r.findings as never); needsReanalysis(r.findings as never); });
  }
  assert.equal(normalizeFinding({ lane: "unknown", boxes: [[1, 2], [1, 0.1, 0.1, 0.2, 0.2]] }).boxes.length, 1);  // only well-formed boxes are kept
});

test("a malformed or missing time shows a dash or the raw text, never an exception", () => {
  assert.doesNotThrow(() => { safeTime("not a date"); safeTime(""); safeTime(null); safeTime(undefined); });
  assert.equal(safeTime(null), "-"); assert.equal(safeTime(""), "-");
  assert.ok(safeTime("2026-10-26T18:55:48Z").includes("2026"));
});

test("the page always keeps a shell and a safety net: loading, error with retry, boundaries around the page and the results", () => {
  const detail = readFileSync(new URL("../src/pages/InvestigationDetail.tsx", import.meta.url), "utf8");
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  const boundary = readFileSync(new URL("../src/components/ErrorBoundary.tsx", import.meta.url), "utf8");
  assert.match(detail, /if \(!res\) \{[\s\S]{0,300}<header className="ir-head">[\s\S]{0,700}Loading the results/);    // a header is drawn even before any data
  assert.match(detail, /Could not load[\s\S]{0,400}Try again/);                                                       // an error is actionable
  assert.match(detail, /normalizeResults\(r\)/);                                                                      // nothing from the server is trusted raw
  assert.match(detail, /<ErrorBoundary resetKey=\{`\$\{job\.status\}/);                                                 // a crash inside the results stays inside the page
  assert.match(detail, /older code than this page/);                                                                  // and the real cause is explained
  assert.doesNotMatch(detail, /\bfmtTime\(/);                                                                         // only the non-throwing time helper
  assert.match(app, /<main key=\{tzReady\}[^>]*>\s*<ErrorBoundary resetKey=\{page\}>/);                                    // one broken page cannot blank the whole app
  assert.match(boundary, /getDerivedStateFromError/); assert.match(boundary, /componentDidCatch/);
  assert.match(boundary, /Try again/); assert.match(boundary, /Reload the page/);
});
// ---------------------------------------------------------------- thumbnails for old results, and playback advice
test("the video's format is named, and browsers get honest advice about playing it", () => {
  assert.equal(codecLabel("h264"), "H.264"); assert.equal(codecLabel("hvc1"), "H.265 (HEVC)"); assert.equal(codecLabel("fmp4"), "MPEG-4 Part 2"); assert.equal(codecLabel(""), "unknown");
  assert.equal(playbackNote("h264", false), null);                                   // H.264 is expected to play: no warning
  assert.match(playbackNote("h264", true)!, /normally plays.*damaged, still syncing/);  // but if it fails, say what is likely
  assert.match(playbackNote("hevc", false)!, /H\.265.*cannot play.*convert it to H\.264/);   // known not to play: said up front, with a way out
  assert.match(playbackNote("fmp4", true)!, /MPEG-4 Part 2.*cannot play/);
  assert.equal(playbackNote("", false), null);                                       // unknown format and nothing failed: say nothing
  assert.match(playbackNote("", true)!, /cannot play this video's format/);          // unknown and failed: a clear message, never a broken player
  for (const c of ["h264", "hevc", "fmp4", ""]) assert.match(playbackNote(c, true)!, /findings are (still )?valid|findings are still valid/);
});

test("results from before this feature get safe defaults for the codec and the thumbnail state, and a server without them is 'older'", () => {
  const r = normalizeResults({ job: { id: 1, status: "done" }, findings: [] });
  assert.equal(r.job.codec, ""); assert.deepEqual(r.job.thumbs, { state: "", note: "", progress: 0 }); assert.equal(r.serverOlder, true);
  const cur = normalizeResults({ job: { id: 1, status: "done", codec: "H264", thumbs: { state: "running", note: "n", progress: 0.4 } }, findings: [] });
  assert.equal(cur.job.codec, "h264"); assert.deepEqual(cur.job.thumbs, { state: "running", note: "n", progress: 0.4 }); assert.equal(cur.serverOlder, false);
  assert.ok(thumbsActive("queued") && thumbsActive("running") && !thumbsActive("") && !thumbsActive("failed"));
});

test("Create thumbnails keeps the findings; Analyse again is a clearly explained, confirmed fallback", () => {
  const src = readFileSync(new URL("../src/pages/InvestigationDetail.tsx", import.meta.url), "utf8");
  assert.match(src, /\/investigations\/\$\{job\.id\}\/thumbnails`, \{ method: "POST" \}/);                    // its own endpoint
  assert.match(src, /Create thumbnails<\/b> reads the original video again[\s\S]{0,260}not changed<\/b>, and nothing is deleted/);
  assert.match(src, /role === "admin" && job\.video_available && !res\.serverOlder/);                         // admins only, with a usable video, on a server that can do it
  assert.match(src, /Analyse again replaces this analysis[\s\S]{0,300}use Create thumbnails instead/);       // the destructive path says so before it runs
  assert.match(src, /window\.confirm\(/);
  assert.match(src, /Analyse again \(replaces the findings\)/);
  assert.match(src, /Creating face boxes and thumbnails from the original video/);                          // progress is visible
  assert.match(src, /th\.state === "failed" && <p className="error" role="alert">\{th\.note\}/);            // a failure is shown, not hidden
  assert.match(src, /codecLabel\(job\.codec\)/);                                                             // the format is in Job Details
  assert.match(src, /playbackNote\(job\.codec, true\)/);                                                     // a playback failure is explained, never a broken player
});

test("long recordings default to registered people only, short ones to everyone", () => {
  assert.equal(defaultScope(600), "all");
  assert.equal(defaultScope(7200), "all");
  assert.equal(defaultScope(7201), "registered");
  assert.equal(defaultScope(168 * 3600), "registered");
  assert.equal(defaultScope(null), "all");
});

test("the time left says when it is only a rough guess", () => {
  const e = { samples_total: 100, samples_done: 10, seconds_left: 3700, basis: "measured", samples_per_second: 2 };
  assert.equal(etaText(e), "about 1:01:40 left");
  assert.match(etaText({ ...e, basis: "typical speed (not measured yet)" }), /rough guess/);
  assert.equal(etaText({ ...e, seconds_left: 30 }), "about 30 s left");
  assert.equal(etaText({ ...e, seconds_left: 0 }), "almost done");
  assert.equal(etaText(undefined), "");
  assert.equal(etaText({ ...e, samples_total: 0 }), "");
});

test("sample counts and the resume action", () => {
  assert.equal(samplesFor(168 * 3600, 0.5), 1209600);
  assert.equal(samplesFor(10, 4), 3);
  const j = { status: "interrupted", hold: false, video_available: true, can_resume: true };
  assert.deepEqual(actionsFor(j, "admin").slice(0, 3), ["open", "resume", "restart"]);
  assert.ok(!actionsFor({ ...j, can_resume: false }, "admin").includes("resume"));
  assert.deepEqual(actionsFor(j, "viewer"), ["open"]);
});