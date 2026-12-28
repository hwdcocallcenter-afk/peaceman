import { fmtTime } from "../api";
import type { VoiceReport } from "../useAlerts";
import { VoiceSnapshot, somaliMessage } from "../voiceAlert";

export function voiceStatus(v: VoiceSnapshot, soundOn: boolean): { text: string; tone: "ok" | "warn" | "bad" } {
  if (!soundOn || v.phase === "muted") return { text: "Sound is muted, so nothing is being spoken. Unmute it with the speaker button at the top.", tone: "warn" };
  if (v.phase === "blocked") return { text: "The browser is blocking audio. Click anywhere on this page (or press Test voice) to allow it. Nothing is being spoken yet.", tone: "bad" };
  if (v.mode === "clip") return { text: v.phase === "speaking" ? (v.started ? "Playing a recorded Somali message (the site is shown below)." : "Starting the recorded message...") : "Repeats the recorded Somali message until you press Approve or Dismiss.", tone: "ok" };
  if (v.mode === "tone") return { text: v.failures >= 3 ? "Speaking failed several times: repeating the alert tone instead." : "No Somali voice in this browser: repeating an alert TONE (not speech). The Somali message is shown here. Press Test voice to see why.", tone: "warn" };
  if (v.phase === "speaking") return { text: v.started ? "Speaking in Somali now." : "Starting the Somali voice...", tone: "ok" };
  return { text: "The message repeats until you press Approve or Dismiss.", tone: "ok" };
}

/** Alerts that are still being announced. Approve and Dismiss stop the voice for that alert at once and save the review. */
export function VoiceAlerts({ voice, soundOn, intervalS, error, hint, names, onApprove, onDismiss, onInterval }: {
  voice: VoiceSnapshot; soundOn: boolean; intervalS: number; error: string; names: boolean; hint: (n: VoiceSnapshot["pending"][number]) => string | null;
  onApprove: (id: number) => void; onDismiss: (id: number) => void; onInterval: (s: number) => void;
}) {
  if (!voice.pending.length && !error) return null;
  const st = voiceStatus(voice, soundOn);
  return (
    <section className="voice-panel" role="region" aria-label="Spoken alerts" aria-live="assertive">
      <div className="vp-head"><b>VOICE ALERT</b><span className={`vp-state vp-${st.tone}`} role="status">{st.text}</span></div>
      {error && <p className="error" role="alert">{error}</p>}
      {voice.pending.map((n) => (
        <div key={n.id} className="vp-item">
          <p className="vp-text" lang="so">{somaliMessage(n, { names })}</p>
          {n.person && <p className="vp-person">Registered person: <b>{n.person}</b></p>}
          <p className="vp-meta">{n.camera} · {n.site} · {fmtTime(n.ts)}</p>
          {hint(n) && <p className="vp-miss" role="note">{hint(n)}</p>}
          <div className="row">
            <button className="primary" onClick={() => onApprove(n.id)}>Approve</button>
            <button className="ghost" onClick={() => onDismiss(n.id)}>Dismiss</button>
          </div>
        </div>
      ))}
      <label className="vp-interval">Pause between repeats
        <select value={intervalS} onChange={(e) => onInterval(Number(e.target.value))}>
          {[2, 4, 8, 15, 30].map((s) => <option key={s} value={s}>{s} s</option>)}
        </select>
      </label>
      <p className="vp-note"><small>A candidate match is not proof. "Approve" records that a person has seen the alert; it does not confirm an identity.</small></p>
    </section>
  );
}

/** The result of the Test voice button: what was found, what happened, and the facts behind it. */
export function VoiceTestReport({ report, onClose }: { report: VoiceReport; onClose: () => void }) {
  const tone = report.status === "speaking" || report.status === "finished" ? "ok" : report.status === "checking" ? "warn" : "bad";
  return (
    <section className={`voice-report vr-${tone}`} role="status" aria-live="polite" aria-label="Voice test result">
      <div className="vr-head"><b>Voice test</b><button className="ap-x" onClick={onClose} aria-label="Close voice test result">&times;</button></div>
      <p className="vr-main">{report.headline}</p>
      {report.details.length > 0 && <details><summary>What the browser reports</summary><ul>{report.details.map((d) => <li key={d}>{d}</li>)}</ul></details>}
    </section>
  );
}
