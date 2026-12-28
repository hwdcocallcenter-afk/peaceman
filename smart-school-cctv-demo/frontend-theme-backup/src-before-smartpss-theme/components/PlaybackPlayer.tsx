import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api } from "../api";
import { Icon } from "./icons";
import { dateFromMs, fileStamp, msOf, stampInZone } from "../timefmt";
import { PLAY_STATE_TEXT, Period, SPEEDS, bars, dayFraction, fractionTime } from "../playbackView";
import { mediaName } from "../liveView";

export interface PlayerInfo { id: string; channel: number; label: string; state: string; message: string; speed: number; position: string; frames: number; has_picture: boolean }
interface Group { group: string; players: PlayerInfo[]; note?: string }
export type WallLayout = 1 | 4 | 9 | 16;
export const WALL_LAYOUTS: WallLayout[] = [1, 4, 9, 16];

const errText = (e: unknown) => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : "Failed");
const HOURS = [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22];  // the labels SmartPSS draws on its playback timeline (plus 00:00 at the right end)

function Picture({ gid, pid, alt }: { gid: string; pid: string; alt: string }) {
  const [n, setN] = useState(0);
  const [ok, setOk] = useState(false);
  useEffect(() => { const t = setInterval(() => setN((x) => x + 1), 500); return () => clearInterval(t); }, []);
  return <img src={`/api/nvr/playback/${gid}/${pid}/frame?t=${n}`} alt={alt} onLoad={() => setOk(true)} onError={() => setOk(false)} style={{ visibility: ok ? "visible" : "hidden" }} />;
}

/** The SmartPSS Lite playback area: a grid of windows (each with the channel name bottom-left and the recording's time stamp top-right), a 24-hour timeline
 *  with green recorded stretches and a playhead, and one control bar (export list, clip, snapshot | slower, play/pause, stop, faster, speed | splits, full screen).
 *  Several windows play together; the server opens the recorder, the browser only receives pictures (never the recorder's login). */
export function PlaybackWall({ rid, channels, labels, layout, onLayout, day, tz, periods, kind, initialHead, resetKey, selected, onSelect, onClip, onExports, onMessage }: {
  rid: number; channels: number[]; labels: Record<number, string>; layout: WallLayout; onLayout: (l: WallLayout) => void; day: { start: Date; end: Date }; tz: string;
  periods: Record<number, Period[] | undefined>; kind: string; initialHead: Date | null; resetKey: number; selected: number; onSelect: (i: number) => void;
  onClip: () => void; onExports: () => void; onMessage: (text: string, ok?: boolean) => void;
}) {
  const [g, setG] = useState<Group | null>(null);
  const [err, setErr] = useState("");
  const [head, setHead] = useState<Date | null>(initialHead);
  const [speed, setSpeed] = useState(1);
  const [maxed, setMaxed] = useState<number | null>(null);
  const gid = useRef("");
  const box = useRef<HTMLDivElement>(null);

  const close = useCallback((keepHead = true) => {
    const id = gid.current;
    gid.current = "";
    if (id) api(`/nvr/playback/${id}`, { method: "DELETE" }).catch(() => {});
    setG((cur) => { if (cur && keepHead) { const p = cur.players[0]; if (p) setHead(dateFromMs(msOf(p.position))); } return null; });
  }, []);
  useEffect(() => { close(false); setHead(initialHead); setErr(""); }, [resetKey]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { close(); }, [channels.join(",")]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {  // leaving the page, reloading or closing the tab frees the recorder's streams at once (otherwise they wait for the idle timeout)
    const bye = () => { if (gid.current) api(`/nvr/playback/${gid.current}`, { method: "DELETE", keepalive: true }).catch(() => {}); };
    window.addEventListener("pagehide", bye);
    return () => { window.removeEventListener("pagehide", bye); bye(); };
  }, []);

  useEffect(() => {  // the server closes players nobody polls, so keep asking while this is open
    if (!g) return;
    const t = setInterval(() => api<Group>(`/nvr/playback/${g.group}`).then((x) => setG((p) => (p ? { ...p, players: x.players } : p))).catch((e) => setErr(errText(e))), 1000);
    return () => clearInterval(t);
  }, [g?.group]);  // eslint-disable-line react-hooks/exhaustive-deps

  const send = useCallback((body: object) => {
    if (!gid.current) return;
    api<Group>(`/nvr/playback/${gid.current}/control`, { method: "POST", json: body }).then((x) => setG((p) => (p ? { ...p, players: x.players } : p))).catch((e) => setErr(errText(e)));
  }, []);

  const start = (at: Date) => {
    if (!channels.length) { onMessage("Tick at least one channel on the left, then press Search.", false); return; }
    setErr("");
    api<Group>(`/nvr/devices/${rid}/playback`, { method: "POST", json: { channels, start: at.toISOString(), speed } })
      .then((x) => { gid.current = x.group; setG(x); })
      .catch((e) => { setErr(errText(e)); onMessage(errText(e), false); });
  };

  const sel = g?.players.find((p) => p.channel === channels[selected]) ?? g?.players[0];
  const headNow = sel ? dateFromMs(msOf(sel.position)) : head;
  const state = sel?.state;
  const paused = !g || state === "paused" || state === "ended";
  const chan = channels[selected];
  const shown = (periods[chan] ?? []).filter((p) => kind === "all" || p.kind === kind);

  const seekTo = (t: Date) => { setHead(t); if (g) send({ action: "seek", position: t.toISOString() }); };
  const onTimeline = (e: React.MouseEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    seekTo(fractionTime((e.clientX - r.left) / r.width, day));
  };
  const toggle = () => { if (!g) start(head ?? day.start); else send({ action: paused ? "play" : "pause" }); };
  const faster = (dir: 1 | -1) => {
    const i = Math.max(0, Math.min(SPEEDS.length - 1, SPEEDS.indexOf(speed) + dir));
    setSpeed(SPEEDS[i]);
    if (g) send({ action: "speed", speed: SPEEDS[i] });
  };
  const snapshot = () => {
    const img = box.current?.querySelector<HTMLImageElement>(`[data-win="${selected}"] img`);
    if (!img || !img.naturalWidth) { onMessage("Select a window that is showing a picture, then press Snapshot.", false); return; }
    const c = document.createElement("canvas");
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    c.getContext("2d")!.drawImage(img, 0, 0);
    c.toBlob((b) => {
      if (!b) return;
      const a = document.createElement("a");
      a.href = URL.createObjectURL(b); a.download = mediaName(`playback-ch${chan}`, fileStamp(), "jpg"); document.body.appendChild(a); a.click(); a.remove();
      onMessage(`Snapshot of channel ${chan} saved to this computer's downloads.`);
    }, "image/jpeg", 0.92);
  };
  const fullscreen = () => { const el = box.current; if (!el) return; if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); else el.requestFullscreen?.().catch(() => {}); };

  const cols = Math.round(Math.sqrt(layout));
  const wins = useMemo(() => Array.from({ length: layout }, (_, i) => i), [layout]);
  const playhead = headNow ? dayFraction(headNow.toISOString(), day) * 100 : null;
  const clockFor = (p: PlayerInfo | undefined) => (p ? stampInZone(dateFromMs(msOf(p.position)), tz) : "");

  return (
    <div className="pbx-main" ref={box}>
      <div className="pbx-wall" style={{ gridTemplateColumns: `repeat(${maxed != null ? 1 : cols}, minmax(0, 1fr))` }}>
        {(maxed != null ? [maxed] : wins).map((i) => {
          const ch = channels[i];
          const p = ch != null ? g?.players.find((x) => x.channel === ch) : undefined;
          const none = ch != null && periods[ch] !== undefined && (periods[ch] ?? []).length === 0;
          return (
            <div key={i} data-win={i} className={`pbx-win ${selected === i ? "sel" : ""}`} onClick={() => onSelect(i)} onDoubleClick={() => setMaxed(maxed == null ? i : null)}>
              {p && g && <Picture gid={g.group} pid={p.id} alt={p.label} />}
              {p?.has_picture && <span className="pbx-stamp">{clockFor(p)}</span>}
              {!p?.has_picture && <div className="pbx-empty">
                <Icon name={ch != null && none ? "reel" : "camera"} size={44} />
                <span>{ch == null ? "" : p?.state === "error" ? "Could not play" : none ? "No recording" : p ? PLAY_STATE_TEXT[p.state] ?? p.state : "Press Search, then Play"}</span>
                {p?.message && <small>{p.message}</small>}
              </div>}
              {ch != null && <span className="pbx-name">{labels[ch] ?? `Channel ${ch}`}</span>}
            </div>);
        })}
      </div>

      {err && <p className="error pbx-err" role="alert">{err}</p>}

      <div className="pbx-timeline" aria-label="Recording timeline">
        <div className="pbx-ticks">{HOURS.map((h) => <span key={h} style={{ left: `${(h / 24) * 100}%` }}>{String(h).padStart(2, "0")}:00</span>)}<span style={{ left: "100%" }} className="end">00:00</span></div>
        <div className="pbx-track" onClick={onTimeline} title="Click to jump there">
          {bars(shown, day).map((b, i) => <i key={i} className={`k-${b.kind}`} style={{ left: `${b.left}%`, width: `${Math.max(b.width, 0.25)}%` }} />)}
          {playhead != null && <b className="pbx-head" style={{ left: `${playhead}%` }} />}
        </div>
      </div>

      <div className="pbx-controls">
        <div className="pbx-grp">
          <button title="Exported clips (Local)" aria-label="Exported clips" onClick={onExports}><Icon name="download" size={20} /></button>
          <button title="Time clip: cut and export a period" aria-label="Time clip" onClick={onClip}><Icon name="scissors" size={20} /></button>
          <button title="Snapshot of the selected window" aria-label="Snapshot" onClick={snapshot}><Icon name="camera" size={20} /></button>
        </div>
        <div className="pbx-grp pbx-center">
          <button title="Slower" aria-label="Slower" onClick={() => faster(-1)}><Icon name="prev" size={18} /></button>
          <button className="pbx-play" title={paused ? "Play" : "Pause"} aria-label={paused ? "Play" : "Pause"} onClick={toggle}><Icon name={paused ? "play" : "pause"} size={22} /></button>
          <button title="Stop" aria-label="Stop" disabled={!g} onClick={() => close()}><Icon name="stop" size={18} /></button>
          <button title="Faster (speeds above 1X jump forward in steps)" aria-label="Faster" onClick={() => faster(1)}><Icon name="next" size={18} /></button>
          <span className="pbx-speed" aria-label="Playback speed">{speed}X</span>
        </div>
        <div className="pbx-grp">
          {WALL_LAYOUTS.map((l) => <button key={l} className={layout === l ? "on" : ""} aria-pressed={layout === l} title={`${l} window${l > 1 ? "s" : ""}`} aria-label={`${l} windows`}
            onClick={() => { onLayout(l); setMaxed(null); }}>{l}</button>)}
          <button title="Full screen" aria-label="Full screen" onClick={fullscreen}><Icon name="expand" size={20} /></button>
        </div>
      </div>
    </div>
  );
}
