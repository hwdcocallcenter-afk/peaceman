// Why a spoken alert might be silent, said plainly. Pure, so it is tested without a browser. A Somali voice is only ever reported when the
// browser itself lists one (language code "so" or "so-SO"...).
const isSomali = (lang: string): boolean => /^so([-_]|$)/i.test(lang);  // same rule as voiceAlert.pickSomaliVoice (no import: tests load this file directly)

export interface VoiceInfo {
  supported: boolean;                       // the browser has a speech engine at all
  voices: { lang: string; name: string }[];  // exactly what the browser lists
  interacted: boolean;                      // the person has clicked or pressed a key on this page
  soundOn: boolean;                         // the speaker button at the top is not muted
  volume: number;                           // 0..100 slider
  clips: number;                            // recorded Somali messages found on this server (/voice/alert-so*.mp3)
}
export type DiagCode = "ok" | "unsupported" | "muted" | "volume0" | "no_voices" | "no_somali";
export interface Diagnosis { code: DiagCode; text: string; details: string[] }

const list = (xs: string[], max = 8) => (xs.length > max ? `${xs.slice(0, max).join(", ")} and ${xs.length - max} more` : xs.join(", "));

export function diagnose(i: VoiceInfo): Diagnosis {
  const langs = [...new Set(i.voices.map((v) => v.lang))].sort();
  const somali = i.voices.filter((v) => isSomali(v.lang));
  const male = somali.find((v) => /muuse|\bmale\b/i.test(v.name));
  const details = [
    `Speech engine: ${i.supported ? "present" : "NOT present"}`,
    `Voices listed by the browser: ${i.voices.length}${langs.length ? ` (languages: ${list(langs)})` : ""}`,
    `Somali voices (so / so-SO): ${somali.length ? somali.map((v) => `${v.name} [${v.lang}]`).join(", ") : "none"}`,
    `Page has had a click or key press: ${i.interacted ? "yes" : "NO - browsers keep audio blocked until it does"}`,
    `Alert sound: ${i.soundOn ? "on" : "MUTED"}, volume ${i.volume}%`,
    `Recorded Somali messages found: ${i.clips}`,
  ];
  const fallback = i.clips > 0 ? "Alerts will play the recorded Somali messages instead." : "Alerts will repeat the alert tone instead (a tone, not speech) and show the Somali text.";
  if (!i.supported) return { code: "unsupported", text: `This browser has no speech engine, so it cannot speak any language. ${fallback}`, details };
  if (!i.soundOn) return { code: "muted", text: "Alert sound is muted (speaker button at the top). Unmute it, then test again.", details };
  if (i.volume <= 0) return { code: "volume0", text: "The alert volume slider is at 0. Raise it, then test again.", details };
  if (!i.voices.length) return { code: "no_voices", text: `The browser lists no speech voices at all (they may still be loading, or none are installed on this computer). ${fallback}`, details };
  if (!somali.length) return { code: "no_somali", text: `This browser has ${i.voices.length} voices but none is Somali. ${fallback} Microsoft Edge on Windows may offer a Somali voice.`, details };
  const pick = male ?? somali[0];
  return { code: "ok", text: `A Somali voice is listed: ${pick.name} [${pick.lang}]${male ? " (male)" : ""}.`, details };
}

/** What a finished test means, from what the speech engine actually reported. Never claims sound that was not confirmed. */
export type TestEvent = { t: "started"; voice: string } | { t: "ended"; ms: number } | { t: "error"; kind: "blocked" | "failed" } | { t: "silent" };
export function testOutcome(e: TestEvent): { status: "speaking" | "finished" | "blocked" | "failed" | "silent"; text: string } {
  switch (e.t) {
    case "started": return { status: "speaking", text: `The browser started speaking with "${e.voice}". If you hear nothing, check the computer's volume and the output device.` };
    case "ended": return e.ms < 400
      ? { status: "failed", text: "The voice finished almost instantly, which usually means no sound was produced. Online voices (Edge) need an internet connection; also check the computer's volume." }
      : { status: "finished", text: "The voice finished playing. If you heard it, voice alerts will work." };
    case "error": return e.kind === "blocked"
      ? { status: "blocked", text: "The browser blocked speech. Click once on the page (or press Enable voice alerts) and press Test voice again." }
      : { status: "failed", text: "The speech engine reported an error and produced no sound. Try another browser (Microsoft Edge) or check the computer's speech voices." };
    case "silent": return { status: "silent", text: "The browser accepted the request but never started speaking within 4 seconds, so nothing was heard. This is a browser or system audio problem, not a Somali-text problem." };
  }
}
