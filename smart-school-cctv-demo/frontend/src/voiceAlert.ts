// Spoken Somali alerts. The logic is separate from the browser so it can be tested without one.
//
// A VoiceLoop keeps ONE list of alerts that still wait for a person (Approve or Dismiss) and speaks them one after another, each complete
// message followed by a short pause, until the list is empty. It never speaks two messages at once, never starts a second loop, and
// ignores an alert it has already seen. It only reports "speaking" after the browser says speech really started.
import type { AlertNotice } from "./alertNotice";

/** Approve and Dismiss use the existing, authorised review workflow. "Approve" is an acknowledgement: it records that a person has seen the
 *  alert and is responding. It does NOT confirm an identity (that stays the separate "confirm" action, which needs a written reason). */
export const APPROVE_ACTION = "acknowledge";
export const DISMISS_ACTION = "dismiss";

export const DEFAULT_INTERVAL_MS = 4000;  // pause between two spoken messages (configurable in the panel)
export const START_DELAY_MS = 600;        // lets the short alert tone finish before the first message
export const START_DEADLINE_MS = 9000;    // the browser must start speaking within this (an online voice needs a moment), else we treat audio as blocked
export const WATCHDOG_MS = 25000;         // some browsers never report the end of a message: move on after this
export const MAX_FAILURES = 3;            // after this many failed messages the alert tone is used instead
export const MAX_PENDING = 20;

/** Only alerts produced by a security RULE are announced aloud: a cross-site rule (the built-in default check) or a rule an administrator set up for a
 *  registered person. A registered person simply recognised at their own site, an unknown face, or a camera fault never speaks. Unknown or
 *  unregistered faces cannot produce these alerts at all (an alert needs a registered, consented person). */
export const VOICE_KINDS = ["cross_branch", "rule_match"] as const;
export const isVoiceKind = (kind: string): boolean => (VOICE_KINDS as readonly string[]).includes(kind);

/** The cameras that have recordings in the manifest (CAM-01 .. CAM-09). */
export const EXPECTED_CAMERAS = Array.from({ length: 9 }, (_, i) => `CAM-${String(i + 1).padStart(2, "0")}`);
/** Every recording the school should supply: one per camera (a recording cannot contain a name or a district, so the type of alert does not matter),
 *  then one optional generic recording. */
export function expectedClips(): { file: string; camera: string | null; text: string | null }[] {
  return [...EXPECTED_CAMERAS.map((camera) => ({ file: `alert-so-${camera}.mp3`, camera, text: somaliClipText({ camera: `${camera} x` }) })), { file: "alert-so.mp3", camera: null, text: null }];
}

/** The camera code of a notice ("CAM-05 Local Webcam" -> "CAM-05"). */
export const cameraCode = (n: Pick<AlertNotice, "camera">): string => n.camera.split(/\s+/)[0] || "";

/** The person's NAME is personal data. With Edge's online Somali voice, anything spoken is synthesised by Microsoft's speech service, so a name is
 *  spoken only when (a) the voice runs on this computer, or (b) an administrator has explicitly allowed names to be sent there (a switch that is OFF
 *  by default). The name is always shown on screen. It comes from the matched registered-person record of the alert (never typed in or defaulted). */

/** What a RECORDING says: a recording cannot contain a name or a district, so it says only that a registered person was seen at this camera;
 *  the name and district are shown on screen. */
export function somaliClipText(n: Pick<AlertNotice, "camera">): string {
  const code = cameraCode(n);
  return `Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada${code ? " " + code : ""}. Fadlan hubi goobta.`;
}

/** The live spoken announcement:
 *    "Fiiro gaar ah! [NAME] ayaa lagu arkay kaamirada degmada [DISTRICT], [CAMERA]. Fadlan hubi goobta."
 *  NAME is the matched registered person (an alert exists only for a registered, consented person; an unknown face never reaches here).
 *  DISTRICT is spoken ONLY while an administrator has confirmed the camera's district; otherwise that clause is left out. Never a guess. */
export function somaliMessage(n: Pick<AlertNotice, "camera" | "person" | "personId" | "district" | "districtVerified">, opts: { names?: boolean } = {}): string {
  const code = cameraCode(n);
  const name = opts.names && n.personId != null ? (n.person ?? "").trim() : "";  // no registered-person record behind the alert: no name
  const district = n.districtVerified ? (n.district ?? "").trim() : "";
  const where = `kaamirada${district ? ` degmada ${district},` : ""}${code ? " " + code : ""}`;
  return `Fiiro gaar ah! ${name || "Qof diiwaangashan"} ayaa lagu arkay ${where}. Fadlan hubi goobta.`;
}

/** Why the district is not in the announcement (shown to the operator and in the Test voice report). Never invents one. */
export function districtNote(n: Pick<AlertNotice, "camera" | "district" | "districtVerified">): string | null {
  const code = cameraCode(n) || "this camera";
  if (!n.district) return `No district is saved for ${code}, so none is spoken. An administrator can set and confirm it on the Cameras page.`;
  if (!n.districtVerified) return `The district "${n.district}" for ${code} is not confirmed, so it is not spoken. An administrator can confirm it on the Cameras page.`;
  return null;
}

/** Where a recorded Somali message for this alert may be, most specific first. The school supplies these files; none is required. */
export function clipCandidates(n: Pick<AlertNotice, "camera">): string[] {
  const code = cameraCode(n).replace(/[^A-Za-z0-9_-]/g, "");
  return [...(code ? [`/voice/alert-so-${code}.mp3`] : []), "/voice/alert-so.mp3"];
}

/** The short sample used by the Test voice button (a made-up camera name, nothing real). */
export const TEST_MESSAGE = "Tijaabo codka. Kaamirada CAM 01 ayaa dhacdo qabatay. Haddii aad kan maqlayso, digniinaha codka way shaqeynayaan.";

/** The text handed to the speech engine: "CAM-01" is read as "CAM 01". */
export const spokenText = (text: string): string => text.replace(/\b([A-Za-z]+)-(\d+)/g, "$1 $2");

/** The Somali voice of this browser, if it has one. */
export function pickSomaliVoice<V extends { lang: string; name?: string }>(voices: V[]): V | null {
  const somali = voices.filter((v) => /^so([-_]|$)/i.test(v.lang));
  const score = (v: V) => (/muuse|\bmale\b/i.test(v.name ?? "") ? 2 : /ubax|female/i.test(v.name ?? "") ? 0 : 1);  // the male voice (Muuse) first
  return somali.slice().sort((a, b) => score(b) - score(a))[0] ?? null;
}

export type Phase = "idle" | "speaking" | "gap" | "blocked" | "muted";
/** voice = the browser speaks the Somali text; clip = a Somali recording supplied by the school is played; tone = only the alert tone (NOT speech). */
export type Mode = "voice" | "clip" | "tone";
export type SpeakError = "blocked" | "failed";
export interface Speaker {
  kind(n: AlertNotice, noVoice?: boolean): Mode;  // what this browser can really do for THIS alert right now
  speak(text: string, h: { onStart(): void; onEnd(): void; onError(kind: SpeakError): void }, n: AlertNotice, mode: Mode): void;
  cancel(): void;
  mayNameAloud(): boolean;  // true when speaking a person's name sends it nowhere (a local voice) or an administrator has allowed it
  tone(): boolean;  // the plain alert tone; false when the browser blocks audio
}
export interface Timers { set(fn: () => void, ms: number): number; clear(id: number): void }
export interface VoiceSnapshot { pending: AlertNotice[]; phase: Phase; mode: Mode; started: boolean; current: number | null; failures: number }

export class VoiceLoop {
  private pending: AlertNotice[] = [];
  private known = new Set<number>();
  private idx = 0;
  private phase: Phase = "idle";
  private mode: Mode = "voice";
  private started = false;
  private current: number | null = null;
  private failures = 0;
  private gen = 0;
  private timer: number | null = null;
  private dogStart: number | null = null;
  private dogEnd: number | null = null;
  private enabled = true;

  private sp: Speaker;
  private tm: Timers;
  private onChange: () => void;
  intervalMs: number;

  constructor(sp: Speaker, tm: Timers, onChange: () => void = () => {}, intervalMs = DEFAULT_INTERVAL_MS) {
    this.sp = sp; this.tm = tm; this.onChange = onChange; this.intervalMs = intervalMs;
  }

  snapshot(): VoiceSnapshot {
    return { pending: this.pending.slice(), phase: this.phase, mode: this.mode, started: this.started, current: this.current, failures: this.failures };
  }
  private emit() { this.onChange(); }

  /** A new alert. Returns false (and does nothing) when this alert is already known: repeating never creates a second entry. */
  add(n: AlertNotice): boolean {
    if (this.known.has(n.id)) return false;
    this.known.add(n.id);
    this.pending.push(n);
    if (this.pending.length > MAX_PENDING) this.pending.shift();  // the oldest drops out of the voice list only; it stays in the alert list
    this.emit();
    if (this.phase === "idle") this.kick(START_DELAY_MS);
    return true;
  }

  /** The person pressed Approve or Dismiss (or another operator changed the alert). Speech for it stops AT ONCE. */
  resolve(id: number): boolean {
    const i = this.pending.findIndex((p) => p.id === id);
    if (i < 0) return false;
    const wasCurrent = this.current === id;
    this.pending.splice(i, 1);
    if (this.idx > i) this.idx -= 1;
    if (wasCurrent) this.silence();
    if (!this.pending.length) { this.clearTimer(); this.phase = this.enabled ? "idle" : "muted"; this.started = false; this.current = null; }
    else if (wasCurrent && this.enabled && this.phase !== "blocked") this.kick(300);
    this.emit();
    return true;
  }

  /** Saving the review failed: put the alert back so it is not silenced by mistake. */
  restore(n: AlertNotice): void {
    this.known.delete(n.id);
    this.add(n);
  }

  /** After a click or key press the browser may allow audio again. */
  unlock(): void {
    if (this.phase === "blocked") { this.phase = "gap"; this.kick(100); this.emit(); }
  }

  setEnabled(on: boolean): void {
    if (on === this.enabled) return;
    this.enabled = on;
    if (!on) { this.clearTimer(); this.silence(); this.phase = "muted"; this.emit(); }
    else { this.phase = "idle"; if (this.pending.length) this.kick(START_DELAY_MS); this.emit(); }
  }

  setIntervalMs(ms: number): void { this.intervalMs = Math.min(60000, Math.max(1000, Math.round(ms))); }

  /** Forget everything (signing out). */
  reset(): void {
    this.clearTimer(); this.silence();
    this.pending = []; this.known.clear(); this.idx = 0; this.phase = "idle"; this.failures = 0; this.mode = "voice";
    this.emit();
  }

  private clearTimer() { if (this.timer !== null) { this.tm.clear(this.timer); this.timer = null; } }
  private clearDogs() {
    if (this.dogStart !== null) { this.tm.clear(this.dogStart); this.dogStart = null; }
    if (this.dogEnd !== null) { this.tm.clear(this.dogEnd); this.dogEnd = null; }
  }
  /** Stop whatever is being said and make any late callback from the speech engine harmless. */
  private silence() {
    this.gen += 1;
    this.clearDogs();
    if (this.phase === "speaking") this.sp.cancel();
    this.started = false; this.current = null;
    if (this.phase === "speaking") this.phase = "gap";
  }
  private kick(ms: number) {
    if (!this.enabled) { this.phase = "muted"; return; }
    if (this.phase === "speaking" || this.phase === "blocked") return;
    this.clearTimer();
    this.phase = "gap";
    this.timer = this.tm.set(() => this.next(), ms);
  }

  private next() {
    this.timer = null;
    if (!this.enabled) { this.phase = "muted"; this.emit(); return; }
    if (!this.pending.length) { this.phase = "idle"; this.emit(); return; }
    if (this.idx >= this.pending.length) this.idx = 0;
    const n = this.pending[this.idx];
    this.mode = this.sp.kind(n, this.failures >= MAX_FAILURES);  // after repeated speech failures: a recording if there is one, else the tone
    if (this.mode === "tone") {
      if (!this.sp.tone()) { this.phase = "blocked"; this.started = false; this.current = null; this.emit(); return; }
      this.phase = "gap"; this.started = true; this.current = null; this.idx += 1;
      this.kick(this.intervalMs); this.emit();
      return;
    }
    this.phase = "speaking"; this.started = false; this.current = n.id;
    const g = ++this.gen;
    this.dogStart = this.tm.set(() => {  // speech never started: audio is most likely blocked until the person interacts with the page
      if (g !== this.gen || this.started) return;
      this.gen += 1; this.clearDogs(); this.sp.cancel();
      this.phase = "blocked"; this.current = null; this.emit();
    }, START_DEADLINE_MS);
    this.dogEnd = this.tm.set(() => {  // started but never ended: move on rather than hang
      if (g !== this.gen) return;
      this.sp.cancel(); this.failures += 1; this.finish();
    }, WATCHDOG_MS);
    this.emit();
    this.sp.speak(spokenText(somaliMessage(n, { names: this.sp.mayNameAloud() })), {
      onStart: () => { if (g === this.gen) { this.started = true; this.emit(); } },
      onEnd: () => { if (g === this.gen) { this.failures = 0; this.finish(); } },
      onError: (kind) => {
        if (g !== this.gen) return;
        this.clearDogs();
        if (kind === "blocked") { this.gen += 1; this.phase = "blocked"; this.started = false; this.current = null; this.emit(); }
        else { this.failures += 1; this.finish(); }
      },
    }, n, this.mode);
  }

  /** One message is complete: wait the configured pause, then the next alert (or the same one again). */
  private finish() {
    this.gen += 1; this.clearDogs();
    this.phase = "gap"; this.started = false; this.current = null; this.idx += 1;
    this.kick(this.intervalMs); this.emit();
  }
}
