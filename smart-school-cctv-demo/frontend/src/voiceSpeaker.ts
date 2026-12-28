// The browser side of spoken alerts. Nothing here calls a paid service and no key is stored:
//  1. LIVE speech: the browser's own Web Speech API, only with a Somali voice the browser itself lists (the male voice "Muuse" is preferred).
//     Microsoft Edge can offer Somali "Online (Natural)" voices; with them the alert sentence (camera code, alert type, site name, never a person's
//     name) is synthesised by Microsoft's online service. Chrome and Firefox usually have none.
//  2. RECORDINGS supplied by the school as local files on this server (see frontend/public/voice/README.txt): no network leaves the school.
//  3. Otherwise only the alert tone, which is never described as speech.
import { playAlert, unlockAudio } from "./alertSound";
import { volumeGain } from "./alertNotice";
import type { AlertNotice } from "./alertNotice";
import { Mode, SpeakError, Speaker, clipCandidates, pickSomaliVoice } from "./voiceAlert";
import type { VoiceInfo } from "./voiceDiag";

const synth = (): SpeechSynthesis | null => (typeof window !== "undefined" && "speechSynthesis" in window ? window.speechSynthesis : null);
export const speechSupported = (): boolean => synth() !== null;

export function somaliVoice(): SpeechSynthesisVoice | null {
  const s = synth();
  return s ? pickSomaliVoice(s.getVoices()) : null;
}

/** True once the user has clicked or pressed a key on this page (browsers allow speech and sound only after that). */
export const userHasInteracted = (): boolean => (typeof navigator !== "undefined" && "userActivation" in navigator ? navigator.userActivation.hasBeenActive : true);

/** Chrome lists voices only after they have loaded: wait (briefly) for them instead of wrongly deciding there are none. */
export function waitForVoices(timeoutMs = 2000): Promise<void> {
  const s = synth();
  if (!s || s.getVoices().length > 0) return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => { s.removeEventListener?.("voiceschanged", done); window.clearTimeout(t); resolve(); };
    const t = window.setTimeout(done, timeoutMs);
    s.addEventListener?.("voiceschanged", done);
  });
}

// Recorded messages. public/voice/manifest.json (written by `npm run voice:manifest` / the build) lists which recordings are installed, so the page
// needs no guessing. Without a manifest the files are looked for one by one. url -> is it really audio? (A missing file is answered with the app's
// HTML page, which is not audio.)
const clipSeen = new Map<string, boolean>();
let manifest: { present: Set<string>; expected: string[] } | null = null;
export async function loadManifest(): Promise<boolean> {
  try {
    const r = await fetch("/voice/manifest.json", { credentials: "same-origin", cache: "no-cache" });
    if (!r.ok || !(r.headers.get("content-type") ?? "").includes("json")) return false;
    const j = await r.json() as { version?: number; present?: unknown; expected?: unknown };
    if (j.version !== 1 || !Array.isArray(j.present) || !Array.isArray(j.expected)) return false;
    manifest = { present: new Set(j.present.filter((f): f is string => typeof f === "string")), expected: j.expected.filter((f): f is string => typeof f === "string") };
    clipSeen.clear();
    return true;
  } catch { return false; }
}
async function probe(url: string): Promise<boolean> {
  const known = clipSeen.get(url);
  if (known !== undefined) return known;
  if (manifest) { const ok = manifest.present.has(url.replace("/voice/", "")); clipSeen.set(url, ok); return ok; }
  let ok = false;
  try {
    const r = await fetch(url, { method: "HEAD", credentials: "same-origin" });
    ok = r.ok && (r.headers.get("content-type") ?? "").startsWith("audio/");
  } catch { ok = false; }
  clipSeen.set(url, ok);
  return ok;
}
/** Find (and remember) which recordings exist for this alert. Call before the alert is announced. */
export async function prepareClips(n: Pick<AlertNotice, "camera" | "kind">): Promise<void> {
  for (const u of clipCandidates(n)) if (await probe(u)) return;  // most specific first; stop at the first one that exists
}
/** The most specific recording found for this alert, or null. */
export const clipFor = (n: Pick<AlertNotice, "camera" | "kind">): string | null => clipCandidates(n).find((u) => clipSeen.get(u) === true) ?? null;
export const clipsFound = (): number => (manifest ? manifest.present.size : [...clipSeen.values()].filter(Boolean).length);
/** Why only a tone can play for this alert: which recording is missing. Never suggests the tone is speech. */
export function clipHint(n: Pick<AlertNotice, "camera" | "kind">): string {
  const want = clipCandidates(n).map((u) => u.replace("/voice/", ""));
  return `No Somali voice or recording is available for this alert, so only the alert TONE (not speech) plays. Install ${want[0]} (or ${want.slice(1).join(" / ")}) in frontend/public/voice and rebuild.${manifest ? "" : " (No recordings list was found.)"}`;
}
/** Look for the generic recording at start-up, so the Test voice report can say whether any recording exists. */
export const probeGenericClip = (): Promise<boolean> => (manifest ? Promise.resolve(manifest.present.has("alert-so.mp3")) : probe("/voice/alert-so.mp3"));

/** An online voice (like Edge's Muuse) sends what it says to the vendor's service. */
export const somaliVoiceIsOnline = (): boolean => { const v = somaliVoice(); return !!v && !v.localService; };

export function voiceInfo(soundOn: boolean, volume: number): VoiceInfo {
  const s = synth();
  return { supported: !!s, voices: s ? s.getVoices().map((v) => ({ lang: v.lang, name: v.name })) : [], interacted: userHasInteracted(), soundOn, volume, clips: clipsFound() };
}

export function browserSpeaker(getVolume: () => number, namesApproved: () => boolean = () => false): Speaker & { voiceName(n: AlertNotice): string } {
  let audio: HTMLAudioElement | null = null;
  const kind = (n: AlertNotice, noVoice = false): Mode => (!noVoice && somaliVoice() ? "voice" : clipFor(n) ? "clip" : "tone");
  return {
    kind,
    voiceName: (n) => { const k = kind(n); return k === "voice" ? somaliVoice()!.name : k === "clip" ? "recorded Somali message" : "alert tone"; },
    speak(text, h, n, mode) {
      const url = mode === "clip" ? clipFor(n) : null;
      if (mode === "clip") {
        if (!url) { h.onError("failed"); return; }
        audio?.pause();
        const a = (audio = new Audio(url));
        a.volume = Math.min(1, Math.max(0, getVolume() / 100));
        a.onplaying = () => h.onStart();
        a.onended = () => h.onEnd();
        a.onerror = () => h.onError("failed");
        a.play().catch((e: unknown) => h.onError(e instanceof DOMException && e.name === "NotAllowedError" ? "blocked" : "failed"));
        return;
      }
      const s = synth(), v = somaliVoice();
      if (!s || !v) { h.onError("failed"); return; }
      const u = new SpeechSynthesisUtterance(text);
      u.voice = v; u.lang = v.lang; u.rate = 0.95; u.volume = Math.min(1, Math.max(0, getVolume() / 100));
      u.onstart = () => h.onStart();
      u.onend = () => h.onEnd();
      u.onerror = (e) => {
        if (e.error === "canceled" || e.error === "interrupted") return;  // we cancelled it ourselves
        h.onError((e.error === "not-allowed" ? "blocked" : "failed") as SpeakError);
      };
      s.cancel();  // never queue behind anything else
      s.speak(u);
    },
    mayNameAloud: () => { const v = somaliVoice(); return !!v && (v.localService || namesApproved()); },
    cancel() { synth()?.cancel(); if (audio) { audio.pause(); audio.currentTime = 0; } },
    tone: () => playAlert(volumeGain(Math.max(getVolume(), 1), false)),
  };
}

/** A click may start audio: used by the Enable and Test buttons and by the first click on the page. */
export const unlockSpeech = (): Promise<boolean> => unlockAudio();
