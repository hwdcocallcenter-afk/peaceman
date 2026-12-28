import { useCallback, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, api, fmtTime } from "../api";
import { NvrDeviceInfo } from "../nvrMapping";
import { recorderDetail, recorderLabel } from "../recorderStatus";
import { ScanStatus, fmtBytes, indexLine } from "../playbackView";
import { nowMs } from "../timefmt";
import { CRITICAL_AT, DAY_NAMES, LEVEL_TEXT, MODE_TEXT, RecordingStatus, WARN_AT, availableText, dayText, scheduleSummary, storageBar } from "../recorderDetails";

type Tab = "storage" | "schedule" | "recordings";
const errText = (e: unknown) => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : "That did not work.");

/** Recorder details, in the style of SmartPSS Lite's device configuration dialogs: a title bar with the device name and a close mark, sections inside, and the
 *  buttons at the bottom right (blue action, grey Close). Storage, Schedule and Recordings are READ ONLY: settings are changed on the recorder's own web page,
 *  which "Configure on the recorder" opens (SmartPSS: "Device Configuration"). Every part says honestly whether it is loading, unsupported, partial or failed. */
export function RecorderDetails({ device, isAdmin, onClose, onChanged }: { device: NvrDeviceInfo; isAdmin: boolean; onClose: () => void; onChanged: () => void }) {
  const [tab, setTab] = useState<Tab>("storage");
  const [data, setData] = useState<RecordingStatus | null>(null);
  const [scan, setScan] = useState<ScanStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setLoading(true); setErr("");
    Promise.allSettled([api<RecordingStatus>(`/nvr/devices/${device.id}/recording-status`), api<ScanStatus>(`/nvr/devices/${device.id}/scan-status`)]).then(([a, b]) => {
      if (a.status === "fulfilled") setData(a.value); else { setData(null); setErr(errText(a.reason)); }
      setScan(b.status === "fulfilled" ? b.value : null);
      setLoading(false);
    });
  }, [device.id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [busy, onClose]);

  const configure = async () => {
    setBusy(true); setNote(null);
    try {
      const r = await api<{ url: string; note: string }>(`/nvr/devices/${device.id}/configure-url`);
      window.open(r.url, "_blank", "noopener,noreferrer");
      setNote({ ok: true, text: `Opened ${r.url} in a new tab. ${r.note}` });
    } catch (e) { setNote({ ok: false, text: errText(e) }); }
    setBusy(false);
  };
  const toggleScan = async () => {
    if (!scan) return;
    setBusy(true); setNote(null);
    try {
      await api(`/nvr/devices/${device.id}`, { method: "PUT", json: { scan_enabled: !scan.scan_enabled } });
      setNote({ ok: true, text: scan.scan_enabled ? "Automatic recording discovery is off." : "Automatic recording discovery is on. The recording list will be read in the background." });
      onChanged(); load();
    } catch (e) { setNote({ ok: false, text: errText(e) }); }
    setBusy(false);
  };
  const refresh = async () => {
    setBusy(true); setNote(null);
    try { const r = await api<{ message: string }>(`/nvr/devices/${device.id}/scan`, { method: "POST", json: {} }); setNote({ ok: true, text: r.message }); setTimeout(load, 1500); }
    catch (e) { setNote({ ok: false, text: errText(e) }); }
    setBusy(false);
  };

  const title = (c: number) => device.channels.find((x) => x.channel === c)?.title || "";
  const cam = (c: number) => device.cameras[String(c)];
  const label = (c: number) => `${c}${cam(c) ? ` ${cam(c).code}` : title(c) ? ` ${title(c)}` : ""}`;
  const st = data?.storage;
  const bar = st && !st.error ? storageBar(st) : null;

  return createPortal(
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div className="modal rd" role="dialog" aria-modal="true" aria-label={`Details of ${device.name}`}>
        <div className="rd-title"><b>Device Details - {device.name}</b><button className="rd-x" aria-label="Close" onClick={onClose}>×</button></div>
        <div className="rd-sub muted"><small>{device.host}:{device.port} · web {device.http_port} · <span title={recorderDetail(device)}>{recorderLabel(device)}</span>{data ? ` · recorder clock zone ${data.recorder_timezone}` : ""}</small></div>

        <div className="rd-tabs" role="tablist">
          {(["storage", "schedule", "recordings"] as Tab[]).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>{t[0].toUpperCase() + t.slice(1)}</button>))}
          <button className="ghost rd-reload" onClick={load} disabled={loading || busy} aria-label="Read the recorder again">{loading ? "Reading..." : "Refresh"}</button>
        </div>

        <div className="rd-body">
          {loading && <p className="rd-state" role="status">Reading the recorder...</p>}
          {!loading && err && <p className="error" role="alert">{err}</p>}

          {!loading && data && tab === "storage" && (st ? (st.error ? (
            <p className="rd-state bad" role="alert">{st.skipped ? st.error : <>Storage is not available: {st.error}{st.status_code === 501 ? " (this recorder type does not report storage)" : ""}</>}</p>
          ) : (
            <section aria-label="Storage">
              <div className="row spread"><b>{fmtBytes(st.used_bytes)} used of {fmtBytes(st.total_bytes)}</b><span className={`rd-badge ${bar!.tone}`}>{LEVEL_TEXT[st.level ?? "unknown"]}</span></div>
              <div className="rd-meter" role="img" aria-label={`${st.used_percent ?? "?"} percent used`}>
                <i className={bar!.tone} style={{ width: `${bar!.pct}%` }} /><s style={{ left: `${WARN_AT}%` }} title={`Warning at ${WARN_AT}%`} /><s className="crit" style={{ left: `${CRITICAL_AT}%` }} title={`Critical at ${CRITICAL_AT}%`} />
              </div>
              <table className="rd-table"><tbody>
                <tr><td>Disks</td><td>{st.disks ?? "?"}</td></tr><tr><td>Used</td><td>{fmtBytes(st.used_bytes)} ({st.used_percent ?? "?"}%)</td></tr>
                <tr><td>Free</td><td>{fmtBytes(st.free_bytes)}</td></tr><tr><td>Total</td><td>{fmtBytes(st.total_bytes)}</td></tr>
              </tbody></table>
              <small className="muted">The recorder reports the total of all its disks; a single disk cannot be shown yet. {st.note}</small>
            </section>
          )) : <p className="rd-state">The recorder reported nothing about its storage.</p>)}

          {!loading && data && tab === "schedule" && (
            <section aria-label="Recording schedule">
              <p className="rd-readonly"><b>Read only.</b> The schedule is shown as the recorder reports it. It is changed on the recorder's own web page (Configure on the recorder), not here.</p>
              {data.schedules.length === 0 && <p className="rd-state">No channels are known yet: discover the recorder's channels first.</p>}
              {data.schedules.length > 0 && data.schedules.every((s) => s.error) && <p className="rd-state bad" role="alert">{data.schedules[0].skipped ? data.schedules[0].error : <>The recorder's schedule could not be read: {data.schedules[0].error}</>}</p>}
              {data.schedules.some((s) => !s.error) && <div className="rd-scroll"><table className="rd-table rd-sched"><thead><tr><th>Channel</th><th>Mode</th>{DAY_NAMES.map((d) => <th key={d}>{d}</th>)}</tr></thead>
                <tbody>{data.schedules.map((s) => {
                  const sum = scheduleSummary(s);
                  return s.error ? <tr key={s.channel}><td>{label(s.channel)}</td><td colSpan={8} className="rd-cellbad">Not available: {s.error}</td></tr> : (
                    <tr key={s.channel}><td>{label(s.channel)}</td><td title={sum.text}>{MODE_TEXT[s.mode ?? "unknown"]}{s.always ? " · all day" : ""}</td>
                      {DAY_NAMES.map((_d, i) => <td key={i} className={s.days?.[String(i)] ? "" : "rd-cellmuted"}>{dayText(s.days?.[String(i)])}</td>)}</tr>);
                })}</tbody></table></div>}
              <small className="muted">Day order follows the recorder's documentation (Sunday first); not yet confirmed on a real recorder. A cell reads "Not scheduled" only when the recorder listed nothing for that day.</small>
            </section>
          )}

          {!loading && data && tab === "recordings" && (
            <section aria-label="Recordings">
              {isAdmin && scan && <div className="rd-switch">
                <label><input type="checkbox" checked={scan.scan_enabled} disabled={busy} onChange={toggleScan} /> Discover recordings automatically (metadata only; no video is copied)</label>
                {scan.scan_enabled && <button className="ghost" disabled={busy} onClick={refresh}>Refresh the list</button>}
              </div>}
              {!data.scan_enabled && <p className="rd-state">Automatic discovery is off for this recorder, so nothing is listed here. Days and periods are read from the recorder when you open Playback. Not verified on a real recorder yet.</p>}
              {scan?.note && <p className="rd-state">{scan.note}</p>}
              {data.scan_enabled && data.retention.length > 0 && <div className="rd-scroll"><table className="rd-table"><thead><tr><th>Channel</th><th>Status</th><th>Oldest</th><th>Newest</th><th>Available</th></tr></thead>
                <tbody>{data.retention.map((r) => {
                  const line = indexLine(r.index, true, nowMs());
                  return <tr key={r.channel}><td>{label(r.channel)}</td>
                    <td className={`rd-cell${line.tone}`} title={r.index.message}>{line.text}{r.index.partial_days.length ? ` · ${r.index.partial_days.length} day(s) incomplete` : ""}{r.index.clock_warning ? " · clock differs" : ""}</td>
                    <td>{r.oldest ? fmtTime(r.oldest) : "-"}</td><td>{r.newest ? fmtTime(r.newest) : "-"}</td><td>{availableText(r)}</td></tr>;
                })}</tbody></table></div>}
              <small className="muted">{data.note}</small>
            </section>
          )}
          {note && <p className={note.ok ? "notice" : "error"} role="status">{note.text}</p>}
        </div>

        <div className="rd-foot">
          {isAdmin && <button className="primary" disabled={busy} onClick={configure} title="Opens the recorder's own web page, where its recording schedule and other settings are changed">Configure on the recorder</button>}
          <button className="ghost" onClick={onClose} disabled={busy}>Close</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
