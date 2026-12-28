// What a camera card / dashboard row says about a camera. Pure, so it can be tested without a browser.
// Rule: only LIVE means a real source is delivering. Generated or prerecorded footage is VIDEO DEMO, never LIVE.
export type SourceState = "LIVE" | "VIDEO DEMO" | "DISCONNECTED" | "UNCONFIGURED";

export interface CameraLike {
  code: string; name: string; district: string | null; branch: { name: string };
  source_state: SourceState; source_message: string; source_type: string;
  last_frame_at: string | null; last_error: string | null; reconnecting: boolean; reconnect_attempts: number;
  last_event: { outcome: string; ts: string } | null;
}

export const STATE_BADGE: Record<SourceState, string> = { LIVE: "online", "VIDEO DEMO": "demo", DISCONNECTED: "offline", UNCONFIGURED: "muted" };

export function lastFrameText(c: CameraLike, fmt: (iso: string) => string): string {
  if (c.source_state === "VIDEO DEMO") return "n/a (generated or prerecorded footage)";
  if (c.source_state === "UNCONFIGURED") return "n/a (no source)";
  return c.last_frame_at ? fmt(c.last_frame_at) : "no frame observed yet";
}

export function connectionText(c: CameraLike): string {
  if (c.source_state === "LIVE") return "Connected";
  if (c.source_state === "VIDEO DEMO") return "Demo footage, no camera connection";
  if (c.source_state === "UNCONFIGURED") return c.source_message;
  const attempts = c.reconnecting ? ` Reconnecting (attempt ${c.reconnect_attempts}).` : "";
  return `${c.last_error ?? c.source_message}${attempts}`;
}

export function latestEventText(c: CameraLike, label: Record<string, string>, fmt: (iso: string) => string): string {
  return c.last_event ? `${label[c.last_event.outcome] ?? c.last_event.outcome} at ${fmt(c.last_event.ts)}` : "no event yet";
}

export function describeCamera(c: CameraLike, label: Record<string, string>, fmt: (iso: string) => string) {
  return {
    title: `${c.code} ${c.name}`, district: c.district ?? "district not set", site: c.branch.name,
    state: c.source_state, badge: STATE_BADGE[c.source_state], isLive: c.source_state === "LIVE",
    lastFrame: lastFrameText(c, fmt), connection: connectionText(c), latestEvent: latestEventText(c, label, fmt),
  };
}

/** Delay before the next camera-wall frame request. Frames are short requests, so no connection is held open. */
export const framePollDelay = (lastOk: boolean, tabHidden: boolean): number => (tabHidden ? 4000 : lastOk ? 600 : 3000);

/** Is the browser webcam handing us a NEW picture? A video that is not playing, or whose picture has not moved since the last
 *  capture, must never be uploaded as a fresh frame: the server counts every upload as proof that the camera is delivering. */
export function frameFreshness(v: { readyState: number; paused: boolean; ended: boolean; currentTime: number; videoWidth: number },
  lastTime: number | null): "ok" | "not-ready" | "frozen" {
  if (v.ended || v.paused || v.readyState < 2 || !v.videoWidth) return "not-ready";
  return lastTime !== null && v.currentTime === lastTime ? "frozen" : "ok";
}

/** What to tell the operator about the browser webcam (CAM-05). Never claims LIVE: the server state decides that. */
export function webcamHelp(o: { active: boolean; scanning: boolean; error: string; serverState: string; wasLost?: boolean }): { title: string; steps: string[] } {
  if (!o.active) {
    const steps = ["Press Start webcam below.", "Allow camera access when the browser asks.", "Keep this page open: the browser webcam is processed only while it is."];
    if (o.error) return { title: `Webcam is off - ${o.error}`, steps: ["Check that no other app is using the camera and that the browser is allowed to use it.", ...steps.slice(0, 1).map((s) => s.replace("Press", "Press Reconnect webcam /")), steps[2]] };
    return { title: o.wasLost ? "Webcam disconnected - reconnect it" : "Webcam is off", steps };
  }
  if (!o.scanning) return { title: "Preview is on, but nothing is sent to the server", steps: ["Tick Automatic recognition to start sending frames."] };
  if (o.serverState !== "LIVE") return { title: "Preview is on, but no frames have reached the server yet", steps: ["Wait a few seconds.", "If it stays like this, press Stop webcam then Start webcam again."] };
  return { title: "Webcam live", steps: [] };
}
