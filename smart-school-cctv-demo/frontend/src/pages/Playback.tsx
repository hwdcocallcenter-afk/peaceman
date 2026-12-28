import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, api, fmtTime, getDisplayTimezone } from "../api";
import { Icon } from "../components/icons";
import { type Connection, type LastKnown, liveState, recorderDetail, recorderLabel } from "../recorderStatus";
import { PlaybackWall, WallLayout } from "../components/PlaybackPlayer";
import { clockInZone, currentMonth, dateFromMs, msOf, nowMs } from "../timefmt";
import { ChannelIndex, MAX_PLAY_CHANNELS, Period, ScanStatus, bars, clipProblem, dayRange, fmtBytes, indexLine, localToUtc, monthGrid, toggleChannel } from "../playbackView";

interface Recorder { id: number; name: string; status: string; enabled: boolean; channel_count: number | null; channels: { channel: number; title: string; state: string }[]; connection?: Connection; last_known?: LastKnown }
interface Caps { recorder: string; recorder_timezone: string; capabilities: Record<string, { supported: boolean; verified_on_hardware: boolean; note: string }>; note: string }
interface Search { periods: Period[]; covered_seconds: number; note: string; recorder_timezone: string; source?: string; truncated?: boolean; index?: ChannelIndex | null }
interface Storage { total_bytes: number; used_bytes: number; free_bytes: number; used_percent: number | null; disks: number; note: string }
interface Exp { id: number; recorder: string; channel: number; start: string; end: string; requested_by: string; created_at: string; status: string; message: string; size_bytes: number | null; sha256: string; extension: string; browser_playable: boolean; downloadable: boolean }

const errText = (e: unknown) => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : "Failed");
const pad = (n: number) => String(n).padStart(2, "0");
const KINDS: [string, string][] = [["all", "All Records"], ["continuous", "Continuous"], ["motion", "Motion"], ["alarm", "Alarm"]];

/** Recorder playback, laid out like SmartPSS Lite's Playback page: a Device / Local panel on the left (device tree with ticked channels, Record Type, Stream Type,
 *  Time, Search), the playback windows on the right, the 24-hour timeline under them and one control bar at the bottom. */
export default function Playback({ initialTab = "device", onTab }: { initialTab?: "device" | "local"; onTab?: (tab: "device" | "local") => void } = {}) {
  const [recs, setRecs] = useState<Recorder[]>([]);
  const [rid, setRid] = useState<number | "">("");
  const [tab, setTab] = useState<"device" | "local">(initialTab);
  useEffect(() => { onTab?.(tab); return () => onTab?.("device"); }, [tab]);  // eslint-disable-line react-hooks/exhaustive-deps  (the menu shows which tab is open)
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(true);
  const [pick, setPick] = useState<number[]>([]);
  const [kind, setKind] = useState("all");
  const [ym, setYm] = useState(() => currentMonth(getDisplayTimezone()));
  const [days, setDays] = useState<string[]>([]);
  const [day, setDay] = useState("");
  const [showCal, setShowCal] = useState(false);
  const [periods, setPeriods] = useState<Record<number, Period[] | undefined>>({});
  const [tz, setTz] = useState("UTC");
  const [caps, setCaps] = useState<Caps | null>(null);
  const [storage, setStorage] = useState<Storage | null>(null);
  const [layout, setLayout] = useState<WallLayout>(4);
  const [selected, setSelected] = useState(0);
  const [head0, setHead0] = useState<Date | null>(null);
  const [resetKey, setResetKey] = useState(0);
  const [exps, setExps] = useState<Exp[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [clip, setClip] = useState<{ from: string; to: string } | null>(null);
  const [playing, setPlaying] = useState<Exp | null>(null);
  const [scan, setScan] = useState<ScanStatus | null>(null);
  const [partial, setPartial] = useState<string[]>([]);
  const [, setTick] = useState(0);

  const loadExports = useCallback(() => { api<Exp[]>("/nvr/exports").then(setExps).catch(() => {}); }, []);
  useEffect(() => { api<Recorder[]>("/nvr/devices").then((r) => { setRecs(r); if (r[0]) setRid(r[0].id); }).catch((e) => setMsg({ ok: false, text: errText(e) })); loadExports(); }, [loadExports]);

  const rec = recs.find((r) => r.id === rid);
  useEffect(() => {  // what this recorder can honestly do, and its disks; an unsupported answer is shown, not hidden
    setCaps(null); setStorage(null); setPick([]); setPeriods({}); setDay("");
    if (!rid) return;
    api<Caps>(`/nvr/devices/${rid}/capabilities`).then((c) => { setCaps(c); setTz(c.recorder_timezone); }).catch((e) => setMsg({ ok: false, text: errText(e) }));
    api<Storage>(`/nvr/devices/${rid}/storage`).then(setStorage).catch(() => setStorage(null));
  }, [rid]);

  const loadScan = useCallback(() => { if (rid) api<ScanStatus>(`/nvr/devices/${rid}/scan-status`).then(setScan).catch(() => setScan(null)); setTick((t) => t + 1); }, [rid]);
  useEffect(() => { setScan(null); loadScan(); const t = setInterval(loadScan, 15000); return () => clearInterval(t); }, [loadScan]);  // the recording-list status; reads only this server's database

  const first = pick[0];
  const asOf = scan?.channels.find((c) => c.channel === first)?.as_of;
  useEffect(() => {  // days with recordings on the first ticked channel (SmartPSS marks them with a dot in the calendar); from the index when discovery covers the month
    setDays([]); setPartial([]);
    if (!rid || first == null) return;
    api<{ days: string[]; truncated?: boolean; index?: ChannelIndex | null }>(`/nvr/devices/${rid}/calendar?channel=${first}&year=${ym.y}&month=${ym.m}`)
      .then((r) => { setDays(r.days); setPartial(r.index?.partial_days ?? []); if (r.truncated) setMsg({ ok: false, text: "The recorder has more recordings than could be listed: some days may be missing from the calendar." }); })
      .catch((e) => setMsg({ ok: false, text: `Calendar: ${errText(e)}` }));
  }, [rid, first, ym, asOf]);

  const channels = useMemo(() => Array.from({ length: rec?.channel_count || 8 }, (_, i) => i + 1).map((c) => {
    const ch = rec?.channels.find((x) => x.channel === c);
    return { channel: c, title: ch?.title ?? "", state: ch?.state ?? "unknown" };
  }), [rec]);
  const labels = useMemo(() => Object.fromEntries(channels.map((c) => [c.channel, `${rec?.name ?? ""} ${c.channel}${c.title ? ` ${c.title}` : ""}`.trim()])), [channels, rec]);
  const visible = channels.filter((c) => !q.trim() || `${c.channel} ${c.title}`.toLowerCase().includes(q.trim().toLowerCase()));
  const dayR = useMemo(() => (day ? dayRange(day, tz) : null), [day, tz]);

  const search = async () => {
    if (!rid || !day || !pick.length || !dayR) { setMsg({ ok: false, text: !pick.length ? "Tick at least one channel." : "Choose a day with recordings first." }); return; }
    setBusy(true); setMsg(null);
    const got: Record<number, Period[] | undefined> = {};
    try {
      await Promise.all(pick.map(async (c) => {
        const s = await api<Search>(`/nvr/devices/${rid}/recordings?channel=${c}&start=${dayR.start.toISOString()}&end=${dayR.end.toISOString()}`);
        got[c] = s.periods;
      }));
      setPeriods(got);
      const starts = pick.flatMap((c) => got[c] ?? []).map((p) => msOf(p.start));
      setHead0(starts.length ? dateFromMs(Math.min(...starts)) : dayR.start);  // SmartPSS starts at the first recording found
      setSelected(0); setResetKey((k) => k + 1);
      if (!starts.length) setMsg({ ok: false, text: "The recorder reports no recording on the ticked channels that day." });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
    setBusy(false);
  };

  const chan = pick[selected];
  const clipRange = useMemo(() => {
    if (!clip || !day) return null;
    const [fh, fm] = clip.from.split(":").map(Number), [th, tm] = clip.to.split(":").map(Number);
    return { start: localToUtc(day, fh, fm, tz), end: localToUtc(day, th, tm, tz) };
  }, [clip, day, tz]);
  const clipIssue = clipRange ? clipProblem(clipRange.start, clipRange.end, periods[chan] ?? []) : "Choose a day and press Search first.";
  const openClip = () => {
    if (!day || chan == null || !dayR) { setMsg({ ok: false, text: "Press Search for a day and select a window first." }); return; }
    const start = head0 ?? dayR.start;
    setClip({ from: clockInZone(start, tz), to: clockInZone(dateFromMs(start.getTime() + 5 * 60000), tz) });
  };
  const doExport = async () => {
    if (!clipRange || clipIssue || !rid || chan == null) return;
    setBusy(true);
    try {
      const x = await api<Exp>(`/nvr/devices/${rid}/exports`, { method: "POST", json: { channel: chan, start: clipRange.start.toISOString(), end: clipRange.end.toISOString() } });
      setMsg({ ok: true, text: `Clip exported (${fmtBytes(x.size_bytes)}). SHA-256 ${x.sha256.slice(0, 16)}... See the Local tab.` });
      setClip(null); setTab("local");
    } catch (e) { setMsg({ ok: false, text: `Export failed: ${errText(e)}` }); }
    setBusy(false); loadExports();
  };
  const supported = (k: string) => caps?.capabilities[k]?.supported;
  const chIndex = scan?.channels.find((c) => c.channel === first);
  const line = indexLine(chIndex, !!scan?.scan_enabled, nowMs());
  const toggleScan = async () => {
    if (!rid || !scan) return;
    try {
      await api(`/nvr/devices/${rid}`, { method: "PUT", json: { scan_enabled: !scan.scan_enabled } });
      loadScan();
      setMsg({ ok: true, text: scan.scan_enabled ? "Automatic recording discovery is off." : "Automatic recording discovery is on. The recorder's recording list will be read in the background." });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
  };
  const refresh = async () => {
    if (!rid) return;
    try {
      const r = await api<{ message: string }>(`/nvr/devices/${rid}/scan`, { method: "POST", json: first != null ? { channel: first } : {} });
      setMsg({ ok: true, text: r.message });
      setTimeout(loadScan, 1500);
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
  };

  return (
    <div className="pbx">
      <aside className="pbx-side" aria-label="Playback search">
        <div className="pbx-tabs" role="tablist">
          <button role="tab" aria-selected={tab === "device"} className={tab === "device" ? "on" : ""} onClick={() => setTab("device")}><Icon name="monitor" size={16} /> Device</button>
          <button role="tab" aria-selected={tab === "local"} className={tab === "local" ? "on" : ""} onClick={() => setTab("local")}><Icon name="download" size={16} /> Local</button>
        </div>

        {tab === "device" && <div className="pbx-body">
          <div className="pbx-field"><select value={rid} aria-label="Recorder" onChange={(e) => setRid(Number(e.target.value))}>
            {recs.length === 0 && <option value="">No recorder registered</option>}{recs.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select></div>
          <div className="pbx-search"><input placeholder="Search.." value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search channels" /><Icon name="search" size={16} /></div>
          <ul className="pbx-tree">
            {rec && <li>
              <div className="pbx-node"><button className="pbx-tw" aria-label={open ? "Collapse" : "Expand"} onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}</button>
                <Icon name="video" size={16} /><span className="pbx-nl">{rec.name}</span><span className={`pbx-dot ${liveState(rec) === "online" ? "on" : ""}`} title={`${recorderLabel(rec)} · ${recorderDetail(rec)}`} /></div>
              {open && <ul>{visible.map((c) => {
                const empty = c.state === "empty" || c.state === "offline";
                return <li key={c.channel} className={`pbx-leaf ${empty ? "dim" : ""}`}>
                  <label title={empty ? `The recorder reports ${c.state === "empty" ? "no camera" : "the camera offline"} on this channel` : undefined}>
                    <input type="checkbox" checked={pick.includes(c.channel)} disabled={empty} onChange={() => { setPick(toggleChannel(pick, c.channel)); setPeriods({}); }} />
                    <span>{c.channel}{c.title ? ` ${c.title}` : ""}{empty ? ` (${c.state === "empty" ? "empty" : "offline"})` : ""}</span></label></li>;
              })}</ul>}
            </li>}
          </ul>
          <small className="muted pbx-hint">Up to {MAX_PLAY_CHANNELS} channels play together (a recorder limits its streams).</small>

          <div className="pbx-radio"><label><input type="radio" checked readOnly /> Record</label>
            <label title="Snapshots stored on the recorder are not available yet" className="dim"><input type="radio" disabled /> Picture</label></div>
          <label className="pbx-field">Record Type:
            <select value={kind} onChange={(e) => setKind(e.target.value)}>{KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label className="pbx-field">Stream Type:
            <select value="main" disabled title="Playback uses the recorder's recordings as stored; the stream type cannot be chosen yet"><option value="main">Main Stream</option></select></label>
          <div className="pbx-field">Time:
            <button className="pbx-time" onClick={() => setShowCal(!showCal)} aria-expanded={showCal}>{day ? `${day} 00:00 - 23:59` : "Choose a day"}<Icon name="calendarDot" size={16} /></button></div>
          {showCal && <div className="pbx-cal">
            <div className="row spread">
              <button className="ghost" aria-label="Previous month" onClick={() => setYm(ym.m === 1 ? { y: ym.y - 1, m: 12 } : { y: ym.y, m: ym.m - 1 })}>&lt;</button>
              <b>{ym.y}-{pad(ym.m)}</b>
              <button className="ghost" aria-label="Next month" onClick={() => setYm(ym.m === 12 ? { y: ym.y + 1, m: 1 } : { y: ym.y, m: ym.m + 1 })}>&gt;</button>
            </div>
            <div className="cal">{["M", "T", "W", "T", "F", "S", "S"].map((d, i) => <span key={i} className="cal-h">{d}</span>)}
              {monthGrid(ym.y, ym.m).map((d, i) => d ? (
                <button key={i} className={`cal-d ${days.includes(d) ? "has" : ""} ${partial.includes(d) ? "partial" : ""} ${d === day ? "sel" : ""}`} disabled={!days.includes(d)} onClick={() => { setDay(d); setShowCal(false); }}
                  title={partial.includes(d) ? "Recordings available, but the recorder's list for this day is incomplete" : days.includes(d) ? "Recordings available" : pick.length ? "No recordings" : "Tick a channel first"}>{Number(d.slice(8))}</button>) : <span key={i} />)}</div>
            <small className="muted">Highlighted days have recordings on the first ticked channel{partial.length ? "; a dot marks a day whose list is incomplete" : ""}.</small>
          </div>}
          <button className="primary pbx-searchbtn" disabled={busy || !rid || !pick.length || !day} onClick={search}>{busy ? "Searching..." : "Search"}</button>
          {msg && <p className={msg.ok ? "notice" : "error"} role="status">{msg.text}</p>}

          <div className={`pbx-index ${line.tone}`} role="status" aria-label="Recording list status">
            <div className="row spread"><b>Recordings</b>
              {scan?.scan_enabled && <button className="ghost" title="Read the recorder's recording list again now (limited to once every 30 seconds)" aria-label="Refresh the recording list" onClick={refresh}><Icon name="refresh" size={14} /></button>}</div>
            <small>{line.text}</small>
            {scan?.scan_enabled && chIndex && chIndex.message && chIndex.status !== "ok" && <small className="muted">{chIndex.message}</small>}
            {chIndex?.clock_warning && <small className="error">The recorder's clock differs from this server by {chIndex.clock_offset_s} s: times may be shifted.</small>}
            {scan && !scan.scan_enabled && <small className="muted">Days and periods are read from the recorder each time you look. Switch this on to read them ahead of time (metadata only; no video is copied). Not verified on a real recorder yet.</small>}
            {scan?.note && <small className="muted">{scan.note}</small>}
            {scan && <label className="pbx-switch"><input type="checkbox" checked={scan.scan_enabled} onChange={toggleScan} /> Discover recordings automatically</label>}
          </div>
          {storage && <div className="pbx-store"><b>Recorder storage</b>
            <div className="meter"><div style={{ width: `${storage.used_percent ?? 0}%` }} /></div>
            <small>{fmtBytes(storage.used_bytes)} of {fmtBytes(storage.total_bytes)} used ({storage.used_percent ?? "?"}%), {storage.disks} disk(s)</small></div>}
          {caps && <details className="pbx-caps"><summary>What this recorder supports</summary>
            <table><tbody>{Object.entries(caps.capabilities).map(([k, c]) => (
              <tr key={k}><td>{k.replace(/_/g, " ")}</td><td>{c.supported ? "implemented" : "not available"}, {c.verified_on_hardware ? "verified on hardware" : "not verified on real hardware"}</td></tr>))}</tbody></table>
            <small className="muted">Times are in the recorder's zone ({tz}). {caps.note}</small></details>}
        </div>}

        {tab === "local" && <div className="pbx-body">
          <b>Exported clips</b>
          <small className="muted">Clips cut from the recorder's recordings, kept with who, when and a SHA-256 so any copy can be checked.</small>
          <ul className="pbx-exps">
            {exps.map((x) => (
              <li key={x.id}><div><b>#{x.id}</b> {x.recorder} / ch {x.channel}</div>
                <small>{fmtTime(x.start)} - {fmtTime(x.end).slice(12)}</small>
                <small>by {x.requested_by} · {fmtTime(x.created_at)}</small>
                <small>{x.status === "done" ? `${fmtBytes(x.size_bytes)} · SHA-256 ${x.sha256.slice(0, 12)}` : <span className="error">failed: {x.message}</span>}</small>
                <div className="row">{x.downloadable && <a href={`/api/nvr/exports/${x.id}/download`}>Download</a>}
                  {x.downloadable && x.browser_playable && <button className="ghost" onClick={() => setPlaying(x)}>Play</button>}
                  {x.downloadable && !x.browser_playable && <small className="muted">{x.extension} needs the recorder's player</small>}</div></li>))}
            {exps.length === 0 && <li className="muted">No clips exported yet.</li>}
          </ul>
        </div>}
      </aside>

      <section className="pbx-stage">
        {playing ? (
          <div className="pbx-local">
            <div className="row spread"><b>Clip #{playing.id} - channel {playing.channel}</b><button className="ghost" onClick={() => setPlaying(null)}>Close</button></div>
            <video src={`/api/nvr/exports/${playing.id}/download`} controls />
          </div>
        ) : rid && supported("browser_playback") !== false ? (
          <PlaybackWall rid={Number(rid)} channels={pick} labels={labels} layout={layout} onLayout={setLayout} day={dayR ?? dayRange(`${ym.y}-${pad(ym.m)}-01`, tz)} tz={tz}
            periods={periods} kind={kind} initialHead={head0} resetKey={resetKey} selected={selected} onSelect={setSelected}
            onClip={openClip} onExports={() => setTab("local")} onMessage={(text, ok = true) => setMsg({ ok, text })} />
        ) : (
          <div className="pbx-none"><Icon name="reel" size={56} /><p>{!rid ? "Register a recorder in Live View > Devices first." : "This recorder cannot play recordings in the browser."}</p></div>
        )}
      </section>

      {clip && (
        <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) setClip(null); }}>
          <div className="modal" role="dialog" aria-modal="true" aria-label="Time clip">
            <h3>Time clip - channel {chan}</h3>
            <p className="muted">Cuts this period from the recorder's own recording and keeps it as evidence (who, when, SHA-256). Day {day}, recorder time.</p>
            <div className="row">
              <label>From <input type="time" value={clip.from} onChange={(e) => setClip({ ...clip, from: e.target.value })} /></label>
              <label>To <input type="time" value={clip.to} onChange={(e) => setClip({ ...clip, to: e.target.value })} /></label>
            </div>
            <div className="pbx-clipbar" aria-hidden="true">{dayR && bars((periods[chan] ?? []).filter((p) => kind === "all" || p.kind === kind), dayR).map((b, i) => <i key={i} style={{ left: `${b.left}%`, width: `${Math.max(b.width, 0.3)}%` }} />)}</div>
            {clipIssue && <p className="muted"><small>{clipIssue}</small></p>}
            <div className="row">
              <button className="primary" disabled={!!clipIssue || busy || supported("export") === false} onClick={doExport}>{busy ? "Exporting..." : "Export clip"}</button>
              <button className="ghost" onClick={() => setClip(null)} disabled={busy}>Cancel</button>
            </div>
          </div>
        </div>)}
    </div>
  );
}
