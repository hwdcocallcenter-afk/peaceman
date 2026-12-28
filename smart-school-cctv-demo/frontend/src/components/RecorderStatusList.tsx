import { useEffect, useState } from "react";
import { api } from "../api";
import type { NvrDeviceInfo } from "../nvrMapping";
import { liveState, recorderDetail, recorderLabel, recorderTone } from "../recorderStatus";

const CHIP = { ok: "ok", bad: "bad", warn: "warn", muted: "mut" } as const;

/** Live recorder status (the same helper as the Dashboard and Live View). `onlyProblems` shows only recorders that are not live-online,
 *  with how many cameras depend on each (used as a banner on the Cameras page). Reads /api/nvr/devices only; changes nothing. */
export function RecorderStatusList({ tick, onlyProblems = false }: { tick?: number; onlyProblems?: boolean }) {
  const [devs, setDevs] = useState<NvrDeviceInfo[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    const load = () => api<NvrDeviceInfo[]>("/nvr/devices").then((d) => { setDevs(d); setErr(""); }).catch((e) => setErr((e as Error).message));
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [tick]);
  if (err) return onlyProblems ? null : <p className="error" role="alert">Recorder status could not be loaded: {err}</p>;
  if (!devs) return onlyProblems ? null : <p className="muted">Loading recorder status...</p>;
  const shown = onlyProblems ? devs.filter((d) => liveState(d) !== "online" && liveState(d) !== "disabled") : devs;
  if (onlyProblems && !shown.length) return null;
  if (!shown.length) return <p className="muted">No recorder is registered.</p>;
  return (
    <ul className={`rs-list${onlyProblems ? " rs-banner" : ""}`} aria-label="Recorder status">
      {shown.map((d) => {
        const cams = Object.keys(d.cameras ?? {}).length;
        return (
          <li key={d.id}>
            <span className={`np-chip ${CHIP[recorderTone(d)]}`}>{recorderLabel(d)}</span> <b>{d.name}</b> <small className="muted">{d.host}:{d.port}</small>
            {onlyProblems && cams > 0 && <span> · {cams} camera{cams === 1 ? "" : "s"} on this recorder cannot connect while it is {recorderLabel(d).toLowerCase()}</span>}
            <div className="muted rs-detail">{recorderDetail(d)}</div>
          </li>);
      })}
    </ul>
  );
}
