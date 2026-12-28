// Pure helpers for the Connect Camera form and the camera card placeholders, so they are tested without a browser.
// Nothing here stores or logs a password: the form object lives only in the open dialog and the password is sent once, over the API.

export type SourceKind = "local_device" | "ip" | "nvr";
export type Vendor = "hikvision" | "dahua" | "custom";

export interface SetupForm {
  name: string; code: string; branchId: number;
  kind: SourceKind;
  deviceIndex: number | null;
  protocol: "rtsp" | "rtsps" | "http" | "https"; host: string; port: string; path: string; username: string; password: string;
  vendor: Vendor; channel: number; stream: "main" | "sub";
  advancedUrl: string;
}

export const VENDORS: { id: Vendor; label: string; hint: string }[] = [
  { id: "hikvision", label: "Hikvision recorder / camera", hint: "Uses /Streaming/Channels/<channel><stream>. Channel 1 main stream is 101." },
  { id: "dahua", label: "Dahua / Amcrest recorder / camera", hint: "Uses /cam/realmonitor?channel=<channel>&subtype=<stream>." },
  { id: "custom", label: "Other recorder (enter the stream path)", hint: "Copy the RTSP path from your recorder's manual." },
];

export const emptyForm = (branchId: number, name = "", code = ""): SetupForm => ({
  name, code, branchId, kind: "ip", deviceIndex: null, protocol: "rtsp", host: "", port: "", path: "", username: "", password: "",
  vendor: "hikvision", channel: 1, stream: "sub", advancedUrl: "",
});

const HOST = /^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/;
const CODE = /^[A-Za-z0-9][A-Za-z0-9-]{1,15}$/;

/** What is wrong with the form, in words an administrator can act on; null when it can be tested or saved. */
export function formProblem(f: SetupForm): string | null {
  if (!f.name.trim()) return "Give the camera a name.";
  if (!CODE.test(f.code.trim())) return "The camera ID must be 2-16 letters, digits or hyphens, such as CAM-01.";
  if (f.kind === "local_device") return f.deviceIndex === null ? "Choose the USB camera (press Detect cameras on this computer)." : null;
  if (f.advancedUrl.trim()) return /^(rtsps?|https?):\/\/\S+$/i.test(f.advancedUrl.trim()) ? null : "The address must start with rtsp://, rtsps://, http:// or https:// and have no spaces.";
  if (!f.host.trim()) return "Enter the camera or recorder address (an IP address or network name).";
  if (!HOST.test(f.host.trim())) return "The address may contain only letters, digits, dots and hyphens. Do not type rtsp://, a port or a path here.";
  if (f.port.trim() && !(Number.isInteger(Number(f.port)) && Number(f.port) >= 1 && Number(f.port) <= 65535)) return "The port must be a number from 1 to 65535.";
  if (f.kind === "nvr" && (!Number.isInteger(f.channel) || f.channel < 1 || f.channel > 256)) return "The channel must be a number from 1 to 256.";
  if ((f.kind === "ip" || (f.kind === "nvr" && f.vendor === "custom")) && /[\s\\]/.test(f.path)) return "The stream path must not contain spaces.";
  if (f.kind === "nvr" && f.vendor === "custom" && !f.path.trim()) return "Enter the stream path for this recorder.";
  return null;
}

/** The `source` object the server expects. A blank password is omitted so the server keeps the saved one. */
export function sourceBody(f: SetupForm): Record<string, unknown> {
  if (f.kind === "local_device") return { kind: "local_device", device_index: f.deviceIndex };
  if (f.advancedUrl.trim()) return { kind: "ip", url: f.advancedUrl.trim() };
  const b: Record<string, unknown> = { kind: f.kind, protocol: f.protocol, host: f.host.trim() };
  if (f.port.trim()) b.port = Number(f.port);
  if (f.username.trim()) b.username = f.username.trim();
  if (f.password) b.password = f.password;
  if (f.kind === "nvr") { b.vendor = f.vendor; b.channel = f.channel; b.stream = f.stream; if (f.vendor === "custom") b.path = f.path.trim(); }
  else if (f.path.trim()) b.path = f.path.trim();
  return b;
}

export interface TestResult { ok: boolean; stage: string; message: string; checked?: boolean; width?: number; height?: number }

export function testTone(r: TestResult | null): "idle" | "ok" | "fail" | "note" {
  if (!r) return "idle";
  if (!r.ok) return "fail";
  return r.checked === false ? "note" : "ok";
}

export interface Placeholder { title: string; text: string; action: "connect" | "edit" }
export interface CamLike { source_type: string; source_state: string; source_message?: string; last_error?: string | null }

/** What a camera card shows instead of a picture. Null when there is a picture to show (or the browser webcam owns the tile). */
export function placeholder(cam: CamLike): Placeholder | null {
  if (cam.source_type === "webcam" || cam.source_type === "simulated" || cam.source_type === "video_file") return null;
  if (cam.source_state === "UNCONFIGURED") return { title: "Camera Not Connected", text: "Ready to connect a camera", action: "connect" };
  if (cam.source_state === "DISCONNECTED") {
    return { title: "Camera Disconnected", text: cam.last_error ? `${cam.source_message ?? ""} Last error: ${cam.last_error}`.trim() : (cam.source_message ?? "Reconnecting automatically."), action: "edit" };
  }
  return null;
}

/** Label of the Connect Camera button for a channel. */
export const connectLabel = (cam: { source_type: string }): string => (cam.source_type === "none" ? "Connect Camera" : "Edit connection");
