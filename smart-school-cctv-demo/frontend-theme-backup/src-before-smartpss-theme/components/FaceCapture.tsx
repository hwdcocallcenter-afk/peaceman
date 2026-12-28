import { useEffect, useRef, useState } from "react";
import { frameFreshness } from "../cameraState";

export function useWebcam(onLost?: () => void) {
  const lostRef = useRef(onLost);
  lostRef.current = onLost;
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const lastTime = useRef<number | null>(null);  // playback position at the last fresh capture
  const stats = useRef<{ width: number; height: number; brightness: number } | null>(null);  // size and brightness of the last picture drawn
  const [active, setActive] = useState(false);
  const [error, setError] = useState("");

  const stop = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    lastTime.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    setActive(false);
  };

  const start = async (): Promise<boolean> => {
    setError("");
    if (!navigator.mediaDevices?.getUserMedia) { setError("Webcam API unavailable (needs https or localhost)."); return false; }
    try {
      const s = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 }, audio: false });
      streamRef.current = s;
      s.getVideoTracks()[0]?.addEventListener("ended", () => { stop(); lostRef.current?.(); }); // unplugged / revoked
      if (videoRef.current) { videoRef.current.srcObject = s; await videoRef.current.play().catch(() => {}); }
      setActive(true);
      return true;
    } catch (e) {
      setError(e instanceof Error ? `${e.name}: ${e.message}` : "Webcam unavailable or permission denied.");
      setActive(false);
      return false;
    }
  };

  /** One JPEG of the current picture. With requireFresh (used for automatic uploads) a paused or frozen video yields null. */
  const capture = (opts: { requireFresh?: boolean } = {}): Promise<Blob | null> => new Promise((resolve) => {
    const v = videoRef.current;
    if (!v) return resolve(null);
    if (opts.requireFresh) {
      if (frameFreshness(v, lastTime.current) !== "ok") return resolve(null);
      lastTime.current = v.currentTime;
    } else if (!v.videoWidth) return resolve(null);
    const c = document.createElement("canvas");
    c.width = v.videoWidth; c.height = v.videoHeight;
    const g = c.getContext("2d")!;
    g.drawImage(v, 0, 0);
    try {  // what this browser drew, as three numbers; the server compares them with what it decoded (no pixels leave the page)
      const d = g.getImageData(0, 0, c.width, c.height, { colorSpace: "srgb" }).data;
      let sum = 0, n = 0;
      for (let i = 0; i < d.length; i += 4 * 97) { sum += 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]; n++; }
      stats.current = { width: c.width, height: c.height, brightness: Math.round(sum / Math.max(n, 1)) };
    } catch { stats.current = null; }
    c.toBlob((b) => resolve(b), "image/jpeg", 0.9);
  });

  useEffect(() => stop, []); // release camera on unmount
  return { videoRef, active, error, start, stop, capture, stats };
}

/** Webcam preview + capture, or upload a still image. Frames are sent once and never stored client-side. */
export function FaceCapture({ onImage, busy, label }: { onImage: (b: Blob) => void; busy?: boolean; label: string }) {
  const cam = useWebcam();
  const [uploadErr, setUploadErr] = useState("");
  return (
    <div className="capture">
      <div className="video-wrap">
        <video ref={cam.videoRef} muted playsInline className={cam.active ? "" : "hidden"} />
        {!cam.active && <div className="video-empty">Webcam is off</div>}
      </div>
      {cam.error && <p className="error">{cam.error}</p>}
      {uploadErr && <p className="error">{uploadErr}</p>}
      <div className="row">
        {!cam.active
          ? <button onClick={cam.start}>Start webcam</button>
          : <button className="ghost" onClick={cam.stop}>Stop webcam</button>}
        <button className="primary" disabled={!cam.active || busy} onClick={async () => { const b = await cam.capture(); if (b) onImage(b); }}>
          {label}
        </button>
        <label className="button ghost">
          Upload photo (JPG/PNG/WebP)
          <input type="file" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" hidden disabled={busy}
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (!f) return;
              if (!/\.(jpe?g|png|webp)$/i.test(f.name) || !/^image\/(jpeg|png|webp)$/.test(f.type)) { setUploadErr("Only JPG, JPEG, PNG or WebP photos are accepted."); return; }
              setUploadErr(""); onImage(f);
            }} />
        </label>
      </div>
    </div>
  );
}


