import { useCallback, useEffect, useRef, useState } from "react";
import { AlertRec, LiveMsg, api } from "./api";
import { AlertNotice, RING_WINDOW_MS, addNotice, noticeFromAlert, noticeFromLive, shouldRing, volumeGain } from "./alertNotice";
import { playAlert, unlockAudio } from "./alertSound";
import { APPROVE_ACTION, DEFAULT_INTERVAL_MS, DISMISS_ACTION, TEST_MESSAGE, VoiceLoop, VoiceSnapshot, districtNote, isVoiceKind, spokenText } from "./voiceAlert";
import { diagnose, testOutcome } from "./voiceDiag";
import type { Diagnosis } from "./voiceDiag";
import { browserSpeaker, clipHint, loadManifest, prepareClips, somaliVoiceIsOnline, userHasInteracted, voiceInfo, waitForVoices } from "./voiceSpeaker";

/** What the Test voice button found and what really happened, shown on screen (never only in a tiny hint). */
export interface VoiceReport { status: "checking" | "speaking" | "finished" | "blocked" | "failed" | "silent" | "fallback" | "unavailable"; headline: string; details: string[] }

const PREF = "cctv.alertSound";
const VOL = "cctv.alertVolume";
const GAP = "cctv.voiceIntervalS";
const NAMES = "cctv.voiceNamesOnline";  // explicit approval to send names to the online voice; absent = off
const savedGapS = (): number => {
  try { const raw = localStorage.getItem(GAP); const v = Number(raw); return raw !== null && Number.isFinite(v) && v >= 1 && v <= 60 ? v : DEFAULT_INTERVAL_MS / 1000; }
  catch { return DEFAULT_INTERVAL_MS / 1000; }
};
const BASE_TITLE = typeof document === "undefined" ? "" : document.title;
interface Latest { max_id: number; items: AlertRec[] }

const savedVolume = (): number => {
  try { const v = Number(localStorage.getItem(VOL)); return localStorage.getItem(VOL) !== null && Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : 80; }
  catch { return 80; }
};

/** New-alert announcements: a persistent red notice, one "DHIID-DHIID" per alert (bursts grouped, a flood capped), a volume
 *  slider and a mute control, and a catch-up after any gap (stream reconnect, hidden tab) so an alert raised while the page could
 *  not hear the server is still announced exactly once. */
/** Why a registered person's name is on screen but not spoken (an online voice would send it to Microsoft). */
function nameHintFor(n: AlertNotice, sp: ReturnType<typeof browserSpeaker> | null): string | null {
  return n.person && sp && sp.kind(n) === "voice" && !sp.mayNameAloud()
    ? "The name is shown on screen only: speaking it would send it to Microsoft's online voice. Turn on Say names to allow that." : null;
}

export function useAlerts(enabled: boolean) {
  const [notices, setNotices] = useState<AlertNotice[]>([]);
  const [soundOn, setSoundOn] = useState(() => { try { return localStorage.getItem(PREF) !== "off"; } catch { return true; } });
  const [volume, setVolumeState] = useState(savedVolume);
  const [blocked, setBlocked] = useState(false);  // the browser is still refusing sound until the person clicks or presses a key
  const seen = useRef(new Set<number>());
  const watermark = useRef<number | null>(null);  // newest alert id the SERVER reported at the last catch-up
  const lastRing = useRef(-1e9);
  const recent = useRef<number[]>([]);  // when the last sounds played (for the per-minute cap)
  const waiting = useRef(false);
  const soundRef = useRef(soundOn);
  soundRef.current = soundOn;
  const volRef = useRef(volume);
  volRef.current = volume;

  const ring = useCallback(() => {
    if (playAlert(volumeGain(volRef.current, !soundRef.current))) {
      const now = performance.now();
      lastRing.current = now;
      recent.current = [...recent.current.filter((t) => now - t < RING_WINDOW_MS), now];
      waiting.current = false; setBlocked(false);
    } else { waiting.current = true; setBlocked(true); }
  }, []);

  const [voice, setVoice] = useState<VoiceSnapshot>({ pending: [], phase: "idle", mode: "voice", started: false, current: null, failures: 0 });
  const [voiceError, setVoiceError] = useState("");
  const [report, setReport] = useState<VoiceReport | null>(null);  // the result of the last Test voice
  const [needsGesture, setNeedsGesture] = useState(() => !userHasInteracted());  // browsers keep audio blocked until the first click
  const [gapS, setGapS] = useState(savedGapS);
  const [namesOnline, setNamesOnlineState] = useState(() => { try { return localStorage.getItem(NAMES) === "on"; } catch { return false; } });
  const namesRef = useRef(namesOnline);
  namesRef.current = namesOnline;
  const loop = useRef<VoiceLoop | null>(null);
  const speakerRef = useRef<ReturnType<typeof browserSpeaker> | null>(null);
  if (!loop.current) {
    speakerRef.current = browserSpeaker(() => volRef.current, () => namesRef.current);
    loop.current = new VoiceLoop(speakerRef.current, { set: (f, ms) => window.setTimeout(f, ms), clear: (id) => window.clearTimeout(id) },
      () => setVoice(loop.current!.snapshot()), savedGapS() * 1000);
  }
  useEffect(() => { loop.current!.setEnabled(soundOn && volume > 0); }, [soundOn, volume]);
  useEffect(() => { if (enabled) loadManifest(); }, [enabled]);  // which recorded Somali messages are installed? (a small local file)

  const list = useRef<AlertNotice[]>([]);  // the notices on screen; kept in a ref so announcing never depends on render timing

  const accept = useCallback((n: AlertNotice | null) => {
    if (!n) return;
    const r = addNotice(list.current, n, seen.current);  // remembers the alert id: the same alert is never announced twice
    if (!r.isNew) return;
    list.current = r.list;
    setNotices(r.list);
    if (isVoiceKind(n.kind)) prepareClips(n).catch(() => {}).finally(() => loop.current!.add(n));  // only rule alerts are spoken;  // find any recording for this alert first; then spoken until a person approves or dismisses it (an alert id is never added twice)
    if (shouldRing({ isNew: true, soundOn: soundRef.current, volume: volRef.current, now: performance.now(), lastRing: lastRing.current, recent: recent.current })) ring();
  }, [ring]);
  const catchUp = useCallback(async () => {
    try {
      if (watermark.current === null) { watermark.current = (await api<Latest>("/alerts/latest")).max_id; return; }  // a fresh page announces nothing old
      const r = await api<Latest>(`/alerts/latest?after_id=${watermark.current}`);
      r.items.forEach((a) => accept(noticeFromAlert(a)));
      watermark.current = Math.max(watermark.current, r.max_id);
    } catch { /* offline: the next reconnect or timer tries again */ }
  }, [accept]);

  useEffect(() => {
    if (!enabled) return;
    catchUp();
    const timer = setInterval(catchUp, 30000);  // safety net if the live stream ever stalls silently
    const visible = () => { if (!document.hidden) catchUp(); };
    document.addEventListener("visibilitychange", visible);
    const unlock = () => { setNeedsGesture(false); unlockAudio().then((ok) => { if (ok) { setBlocked(false); loop.current!.unlock(); if (waiting.current && soundRef.current) ring(); } }); };
    window.addEventListener("pointerdown", unlock); window.addEventListener("keydown", unlock);
    return () => { loop.current!.reset(); clearInterval(timer); document.removeEventListener("visibilitychange", visible); window.removeEventListener("pointerdown", unlock); window.removeEventListener("keydown", unlock); };
  }, [enabled, catchUp, ring]);

  useEffect(() => { document.title = notices.length ? `(${notices.length}) ALERT - ${BASE_TITLE}` : BASE_TITLE; }, [notices.length]);

  const preview = useCallback(() => {  // a click is allowed to start sound: let the person hear what they chose
    unlockAudio().then((ok) => { if (ok) { playAlert(volumeGain(volRef.current, !soundRef.current)); setBlocked(false); } else setBlocked(true); });
  }, []);
  const onLive = useCallback((msg: LiveMsg) => {
    if (msg.type === "alert_update" && msg.alert_id && msg.status && msg.status !== "pending") loop.current!.resolve(msg.alert_id);  // someone else handled it
    accept(noticeFromLive(msg));
  }, [accept]);
  /** Approve / Dismiss: the voice stops at once, then the review is saved through the existing workflow. If saving fails the alert is announced again. */
  const review = useCallback(async (id: number, action: string) => {
    const n = loop.current!.snapshot().pending.find((p) => p.id === id);
    if (!n) return;
    loop.current!.resolve(id);
    setVoiceError("");
    try { await api(`/alerts/${id}/review`, { method: "POST", json: { action, notes: "" } }); }
    catch (e) { loop.current!.restore(n); setVoiceError(`The alert could not be saved (${e instanceof Error ? e.message : "request failed"}). It will be announced again.`); }
  }, []);
  /** Turning names ON needs a clear yes: they would be sent to Microsoft's online voice. Turning them off is immediate. */
  const setNamesOnline = useCallback((on: boolean) => {
    if (on && somaliVoiceIsOnline() && !window.confirm("Speaking registered people's NAMES with this online voice sends each name to Microsoft's speech service (Edge). Allow names to be spoken? You can turn this off at any time.")) return;
    setNamesOnlineState(on); namesRef.current = on;
    try { localStorage.setItem(NAMES, on ? "on" : "off"); } catch { /* the choice lasts for this page only */ }
  }, []);
  const approve = useCallback((id: number) => review(id, APPROVE_ACTION), [review]);
  const dismissVoice = useCallback((id: number) => review(id, DISMISS_ACTION), [review]);
  const setGap = useCallback((s: number) => {
    setGapS(s); loop.current!.setIntervalMs(s * 1000);
    try { localStorage.setItem(GAP, String(s)); } catch { /* the choice lasts for this page only */ }
  }, []);
  /** The Test voice button: finds out WHY a voice can or cannot be heard and reports what the speech engine really did. */
  const testVoice = useCallback(async () => {
    setNeedsGesture(false);
    await unlockAudio();
    setReport({ status: "checking", headline: "Checking this browser's voices...", details: [] });
    await waitForVoices();
    const d: Diagnosis = diagnose(voiceInfo(soundRef.current, volRef.current));
    try {  // which cameras have no confirmed district (their district is not spoken)
      const cams = await api<{ code: string; district: string | null; district_verified?: boolean }[]>("/cameras");
      const bad = cams.filter((c) => !c.district_verified).map((c) => `${c.code} (${c.district ?? "no district saved"})`);
      d.details.push(bad.length ? `Districts NOT confirmed, so not spoken: ${bad.join(", ")}` : "All camera districts are confirmed");
    } catch { d.details.push("Camera districts could not be checked"); }
    const speaker = speakerRef.current!;
    const sample = { id: 0, kind: "cross_branch", severity: "low", title: "test", camera: "CAM-01 Test", site: "", ts: "", person: null, personId: null, district: null, districtVerified: false } as const;
    await prepareClips(sample);
    const kind = speaker.kind(sample);
    if (d.code === "muted" || d.code === "volume0") { setReport({ status: "unavailable", headline: d.text, details: d.details }); return; }
    if (loop.current!.snapshot().phase === "speaking") { setReport({ status: "unavailable", headline: "An alert is being spoken right now. Approve or dismiss it, then test again.", details: d.details }); return; }
    if (kind === "tone") {
      const ok = speaker.tone();
      setReport({ status: "fallback", headline: ok ? `${d.text} (The tone just played is an alert tone, NOT Somali speech.)` : `${d.text} The browser also blocked the alert tone: click the page and test again.`, details: d.details });
      return;
    }
    let started = false, t0 = 0;
    const show = (e: Parameters<typeof testOutcome>[0]) => { const o = testOutcome(e); setReport({ status: o.status, headline: o.text, details: d.details }); };
    window.setTimeout(() => { if (!started) { speaker.cancel(); show({ t: "silent" }); } }, 4000);
    speaker.speak(spokenText(TEST_MESSAGE), {
      onStart: () => { started = true; t0 = performance.now(); show({ t: "started", voice: speaker.voiceName(sample) }); },
      onEnd: () => { started = true; show({ t: "ended", ms: t0 ? performance.now() - t0 : 0 }); },
      onError: (kind2) => { started = true; show({ t: "error", kind: kind2 }); },
    }, sample, kind);
  }, []);
  const toggleSound = useCallback(() => {
    const next = !soundRef.current;
    setSoundOn(next); soundRef.current = next;
    try { localStorage.setItem(PREF, next ? "on" : "off"); } catch { /* private window: the choice lasts for this page only */ }
    if (next) preview();
  }, [preview]);
  const setVolume = useCallback((v: number) => {
    const clean = Math.min(100, Math.max(0, Math.round(v)));
    setVolumeState(clean); volRef.current = clean;
    try { localStorage.setItem(VOL, String(clean)); } catch { /* as above */ }
  }, []);

  return {
    notices, soundOn, volume, blocked, toggleSound, setVolume, preview, onLive, onOpen: catchUp,
    voice, voiceError, report, namesOnline, setNamesOnline, mayName: () => speakerRef.current!.mayNameAloud(), hintFor: (n: AlertNotice) => [districtNote(n), nameHintFor(n, speakerRef.current), speakerRef.current!.kind(n) === "tone" ? clipHint(n) : null].filter(Boolean).join(" ") || null, clearReport: () => setReport(null), needsGesture, gapS, approve, dismissVoice, setGap, testVoice,
    dismiss: (id: number) => { list.current = list.current.filter((n) => n.id !== id); setNotices(list.current); },
    dismissAll: () => { list.current = []; setNotices([]); },
  };
}
