import { useEffect, useState } from "react";
import { Camera, RecognizeResult, api, imageForm } from "../api";
import { FaceCapture } from "../components/FaceCapture";
import { ResultCard, useConfig } from "../components/ui";

export default function Lab() {
  const cfg = useConfig();
  const [cams, setCams] = useState<Camera[]>([]);
  const [camId, setCamId] = useState<number | null>(null);
  const [result, setResult] = useState<RecognizeResult | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { api<Camera[]>("/cameras").then((c) => { setCams(c); setCamId(c[0]?.id ?? null); }); }, []);

  const run = async (blob: Blob) => {
    if (camId == null) return;
    setBusy(true); setErr("");
    try {
      setResult(await api<RecognizeResult>("/recognize", { method: "POST", body: imageForm(blob, { camera_id: String(camId), input_source: "lab-test" }) }));
    } catch (e) { setErr(e instanceof Error ? e.message : "Failed"); }
    finally { setBusy(false); }
  };

  const cam = cams.find((c) => c.id === camId);
  return (
    <>
      <h2>Recognition test lab</h2>
      <p className="muted">Submit a webcam frame (or photo) as if it were seen by the chosen camera. This is how you demonstrate a cross-branch warning without a real CCTV network; events are tagged <b>lab-test</b>.</p>
      {cfg && !cfg.face_engine_available && <p className="error">Face models unavailable: {cfg.face_engine_error}</p>}
      <div className="split">
        <div className="panel">
          <label>Treat this frame as seen by
            <select value={camId ?? ""} onChange={(e) => setCamId(Number(e.target.value))}>
              {cams.map((c) => <option key={c.id} value={c.id}>{c.code} {c.name} - {c.branch.name}{c.status === "offline" ? " (offline)" : ""}</option>)}
            </select>
          </label>
          {cam?.status === "offline" && <p className="notice">This camera is offline: the result will be a technical event, not a recognition.</p>}
          <FaceCapture onImage={run} busy={busy} label="Capture & identify" />
        </div>
        <div>
          {err && <p className="error">{err}</p>}
          {result ? <ResultCard r={result} onClose={() => setResult(null)} /> : <div className="panel muted">Results appear here. Threshold: {cfg?.similarity_threshold ?? "..."}; repeat results within {cfg?.cooldown_seconds ?? "..."}s are de-duplicated.</div>}
        </div>
      </div>
    </>
  );
}
