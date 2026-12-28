// The alert sound: a clear two-tone "DHIID-DHIID" (a low-high pair, played twice) made with the Web Audio API, so no audio file
// is needed. It plays on THIS computer's speakers only; reaching a whole building needs an external speaker or PA system.
// Browsers refuse to play sound until the person has interacted with the page; until then playAlert() returns false and the
// caller waits for the first click or key press (unlock) instead of failing silently.
import { ALERT_PATTERN } from "./alertNotice";

let ctx: AudioContext | null = null;
let out: AudioNode | null = null;

function context(): AudioContext | null {
  const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AC) return null;
  if (!ctx) {
    ctx = new AC();
    const comp = ctx.createDynamicsCompressor();  // lets the tones be loud without clipping into distortion
    comp.threshold.value = -12; comp.knee.value = 6; comp.ratio.value = 6; comp.attack.value = 0.002; comp.release.value = 0.1;
    comp.connect(ctx.destination);
    out = comp;
  }
  return ctx;
}

/** Try to start audio. True when the browser allows sound now. Safe to call from a click or key handler. */
export async function unlockAudio(): Promise<boolean> {
  const c = context();
  if (!c) return false;
  if (c.state !== "running") await Promise.race([c.resume().catch(() => {}), new Promise((r) => setTimeout(r, 250))]);
  return c.state === "running";
}

/** Plays "DHIID-DHIID" at `gain` (0..1, from volumeGain). Returns false (and plays nothing) when audio is still blocked.
 *  A gain of 0 (muted or volume 0) plays nothing and counts as handled. */
export function playAlert(gain: number): boolean {
  if (gain <= 0) return true;
  const c = context();
  if (!c || !out || c.state !== "running") { c?.resume().catch(() => {}); return false; }
  const t0 = c.currentTime + 0.03;
  for (const n of ALERT_PATTERN) {
    // a square wave carries much further than a sine at the same level; the triangle underneath keeps it from sounding harsh
    for (const [type, share] of [["square", 0.55], ["triangle", 0.45]] as const) {
      const osc = c.createOscillator(), g = c.createGain();
      osc.type = type; osc.frequency.value = n.hz;
      const start = t0 + n.at, end = start + n.dur;
      g.gain.setValueAtTime(0.0001, start);
      g.gain.exponentialRampToValueAtTime(Math.max(gain * share, 0.0002), start + 0.012);
      g.gain.setValueAtTime(Math.max(gain * share, 0.0002), end - 0.04);
      g.gain.exponentialRampToValueAtTime(0.0001, end);
      osc.connect(g).connect(out);
      osc.start(start); osc.stop(end + 0.02);
    }
  }
  return true;
}
