import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, Camera, api } from "../api";
import { LiveImage } from "../components/LiveImage";
import { Icon } from "../components/icons";
import { NvrDiscovery } from "../components/NvrDiscovery";
import { RecorderDetails } from "../components/RecorderDetails";
import { NvrDeviceInfo } from "../nvrMapping";
import { liveState, recorderDetail, recorderLabel } from "../recorderStatus";
import { fileStamp, nowMs } from "../timefmt";
import {
  Dot, LV_LAYOUTS, LvLayout, LvState, Store, TreeCam, buildTree, camDot, channelOf, clear, columns, defaultOrder, arrange, loadState, mediaName, needsFill, open,
  openAll, pageCount, place, prune, saveState, setLayout, setPage, swap, visibleSlots,
} from "../liveView";

const store = (): Store | null => { try { return window.localStorage; } catch { return null; } };
const DOT_TEXT: Record<Dot, string> = { online: "online", offline: "offline", empty: "no camera", unknown: "status unknown" };
const message = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : "That did not work.");

/** SmartPSS-style Live View: the video grid uses the whole screen; recorders and cameras are in a temporary Devices panel opened from the header. */
export function LiveView({ role, tick, pageActive = true, devicesOpen = false, onDevicesOpen = () => {}, onLayout }:
  { role: string; tick: number; pageActive?: boolean; devicesOpen?: boolean; onDevicesOpen?: (open: boolean) => void; onLayout?: (layout: number) => void }) {
  const isAdmin = role === "admin";
  const [cams, setCams] = useState<Camera[]>([]);
  const [devices, setDevices] = useState<NvrDeviceInfo[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [s, setS] = useState<LvState>(() => loadState(store()));
  const fresh = useRef(needsFill(store()));  // first visit, or a remembered grid with no camera in it: fill the grid with every camera
  const [selected, setSelected] = useState<number | null>(null);
  const [maxed, setMaxed] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());
  const [devSel, setDevSel] = useState<number | null>(null);
  const [form, setForm] = useState<NvrDeviceInfo | "new" | null>(null);
  const [discover, setDiscover] = useState<NvrDeviceInfo | null>(null);
  const [details, setDetails] = useState<NvrDeviceInfo | null>(null);
  const [note, setNote] = useState<{ text: string; bad?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [rec, setRec] = useState<{ slot: number; code: string; started: number; stop: () => void } | null>(null);
  const [now, setNow] = useState(nowMs());
  const grid = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);

  const load = useCallback(() => {
    Promise.allSettled([api<Camera[]>("/cameras").then(setCams), api<NvrDeviceInfo[]>("/nvr/devices").then(setDevices)]).then(() => setLoaded(true));
  }, []);
  useEffect(() => { load(); }, [load, tick]);
  useEffect(() => { if (!pageActive) return; const t = setInterval(load, 5000); return () => clearInterval(t); }, [load, pageActive]);
  const update = (next: LvState) => { setS(next); saveState(store(), next); };
  useEffect(() => { onLayout?.(s.layout); }, [s.layout]);  // eslint-disable-line react-hooks/exhaustive-deps  (the menu shows whether one camera or the wall is open)
  /** After Apply: read the cameras again and show every camera of the recorders in the workspace, so the pictures appear on the big screen without dragging. */
  const fillWorkspace = () => {
    Promise.all([api<Camera[]>("/cameras"), api<NvrDeviceInfo[]>("/nvr/devices")]).then(([c, d]) => {
      setCams(c); setDevices(d);
      update(openAll(s, defaultOrder(d, c as unknown as TreeCam[])));
    }).catch(() => load());
  };
  useEffect(() => { if (cams.length) { const p = prune(s, new Set(cams.map((c) => c.id))); if (p !== s) update(p); } }, [cams]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {  // automatic order: the panels follow the camera numbers, and a new camera slips into its numeric place; a manual arrangement is left alone
    if (!loaded || !cams.length) return;
    const next = arrange(s, defaultOrder(devices, cams as unknown as TreeCam[]), fresh.current);
    fresh.current = false;
    if (next !== s) update(next);
  }, [loaded, cams, devices, s.order]);  // eslint-disable-line react-hooks/exhaustive-deps

  // the Devices panel is temporary: it closes on outside click and on Escape (the header button toggles it)
  useEffect(() => {
    if (!devicesOpen) return;
    const out = (e: MouseEvent) => {
      const t = e.target as Element;
      if (form || discover || panel.current?.contains(t) || t.closest?.("[data-devices-toggle]")) return;
      onDevicesOpen(false);
    };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape" && !form && !discover) onDevicesOpen(false); };
    document.addEventListener("mousedown", out); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", out); document.removeEventListener("keydown", esc); };
  }, [devicesOpen, form, discover, onDevicesOpen]);
  useEffect(() => { if (!rec) return; const t = setInterval(() => setNow(nowMs()), 1000); return () => clearInterval(t); }, [rec]);
  useEffect(() => () => rec?.stop(), []);  // eslint-disable-line react-hooks/exhaustive-deps

  const byId = useMemo(() => new Map(cams.map((c) => [c.id, c])), [cams]);
  const chOf = useMemo(() => channelOf(devices), [devices]);
  const tree = useMemo(() => buildTree(devices, cams as unknown as TreeCam[], query), [devices, cams, query]);
  const vis = visibleSlots(s);
  const pages = Math.max(pageCount(s), s.page + 1);
  const device = devices.find((d) => d.id === devSel) ?? null;
  const selCam = selected != null && s.slots[selected] != null ? byId.get(s.slots[selected]!) : undefined;

  const openCam = (id: number) => { const r = open(s, id, selected); update(r.state); setSelected(r.slot); setMaxed(null); };
  const drop = (slot: number, e: React.DragEvent) => {
    e.preventDefault();
    const cam = Number(e.dataTransfer.getData("text/cam-id"));
    const from = e.dataTransfer.getData("text/slot");
    if (cam) update(place(s, slot, cam));
    else if (from !== "") update(swap(s, Number(from), slot));
    setSelected(slot);
  };
  const fullscreen = () => {
    const el = grid.current;
    if (!el) return;
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else el.requestFullscreen?.().catch(() => setNote({ text: "This browser did not allow full screen.", bad: true }));
  };
  const picture = (slot: number) => grid.current?.querySelector<HTMLImageElement>(`[data-slot="${slot}"] img`) ?? null;
  const download = (blob: Blob, name: string) => {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  };
  const snapshot = () => {
    const img = selected != null ? picture(selected) : null;
    if (!selCam || !img || !img.naturalWidth || !selCam.is_live) { setNote({ text: "Select a panel that is showing a live picture, then press Snapshot.", bad: true }); return; }
    const c = document.createElement("canvas");
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    c.getContext("2d")!.drawImage(img, 0, 0);
    c.toBlob((b) => { if (b) { download(b, mediaName(selCam.code, fileStamp(), "jpg")); setNote({ text: `Snapshot of ${selCam.code} saved to this computer's downloads.` }); } }, "image/jpeg", 0.92);
  };
  const record = () => {
    if (rec) { rec.stop(); return; }
    const slot = selected;
    const img = slot != null ? picture(slot) : null;
    if (slot == null || !selCam || !img || !img.naturalWidth || !selCam.is_live) { setNote({ text: "Select a panel that is showing a live picture, then press Record.", bad: true }); return; }
    if (typeof MediaRecorder === "undefined") { setNote({ text: "This browser cannot record video.", bad: true }); return; }
    const c = document.createElement("canvas");
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    const ctx = c.getContext("2d")!;
    const draw = () => { const cur = picture(slot); if (cur?.naturalWidth) ctx.drawImage(cur, 0, 0, c.width, c.height); };
    draw();
    const mr = new MediaRecorder(c.captureStream(10), { mimeType: MediaRecorder.isTypeSupported("video/webm;codecs=vp9") ? "video/webm;codecs=vp9" : "video/webm" });
    const chunks: Blob[] = [];
    const timer = window.setInterval(draw, 100);
    const code = selCam.code;
    mr.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    mr.onstop = () => {
      window.clearInterval(timer);
      download(new Blob(chunks, { type: "video/webm" }), mediaName(code, fileStamp(), "webm"));
      setRec(null); setNote({ text: `Recording of ${code} saved to this computer's downloads.` });
    };
    mr.start(1000);
    setRec({ slot, code, started: nowMs(), stop: () => { if (mr.state !== "inactive") mr.stop(); } });
    setNow(nowMs());
    setNote({ text: `Recording ${code} in this browser. Press Record again to stop and save.` });
  };
  const act = async (label: string, fn: () => Promise<string>) => {
    setBusy(true); setNote(null);
    try { setNote({ text: await fn() }); } catch (e) { setNote({ text: `${label}: ${message(e)}`, bad: true }); }
    finally { setBusy(false); load(); }
  };
  const openWeb = (d: NvrDeviceInfo) => act("Open web page", async () => {  // SmartPSS "jump to the device web client": the recorder's page opens in a new tab and asks for its own login
    const r = await api<{ url: string }>(`/nvr/devices/${d.id}/configure-url`);
    window.open(r.url, "_blank", "noopener,noreferrer");
    return `Opened ${r.url} in a new tab. The recorder asks for its own login.`;
  });
  const check = (d: NvrDeviceInfo) => act("Status", async () => (await api<{ message: string }>(`/nvr/devices/${d.id}/check`, { method: "POST" })).message);
  const toggle = (d: NvrDeviceInfo) => act(d.enabled ? "Disconnect" : "Connect", async () => {
    await api(`/nvr/devices/${d.id}`, { method: "PUT", json: { enabled: !d.enabled } });
    if (d.enabled) return `${d.name} is disconnected: it is not contacted for status or discovery. Its cameras keep their settings.`;
    return (await api<{ message: string }>(`/nvr/devices/${d.id}/check`, { method: "POST" })).message;
  });
  const remove = (d: NvrDeviceInfo) => {
    if (!window.confirm(`Remove the recorder "${d.name}" (${d.host})?\n\nIts saved login is erased. Its cameras, their names, sites and history are kept; disconnect them on the Cameras page if they should stop.`)) return;
    act("Remove", async () => { await api(`/nvr/devices/${d.id}`, { method: "DELETE" }); setDevSel(null); return `${d.name} was removed. Its cameras were kept.`; });
  };
  const shownIds = (t: { channels: { camera: TreeCam | null }[] }) => t.channels.flatMap((c) => (c.camera ? [c.camera.id] : []));
  const elapsed = rec ? Math.max(0, Math.floor((now - rec.started) / 1000)) : 0;

  const item = (c: TreeCam, label: string, dot: Dot, key: string, extra?: string) => (
    <li key={key} className={`lv-item ${s.slots.includes(c.id) ? "shown" : ""}`} draggable onDragStart={(e) => e.dataTransfer.setData("text/cam-id", String(c.id))}
      onDoubleClick={() => openCam(c.id)} title={`${label} · ${DOT_TEXT[dot]} · ${c.branch.name}${c.district ? ` · ${c.district}` : ""}. Double-click or drag to a panel.`}>
      <span className={`lv-dot ${dot}`} aria-label={DOT_TEXT[dot]} /><span className="lv-label">{label}</span>{extra && <small>{extra}</small>}
    </li>);

  return (
    <div className="lv">
      {devicesOpen && <div ref={panel} id="lv-devices" className="lv-devices" role="dialog" aria-label="Devices">
        <div className="lv-side-head"><b>Devices</b>
          {isAdmin && <button className="lv-add" title="Add recorder (NVR)" aria-label="Add recorder" onClick={() => setForm("new")}>+ Add Recorder</button>}
          <button className="lv-close" aria-label="Close the Devices panel" onClick={() => onDevicesOpen(false)}>×</button>
        </div>
        <input className="lv-search" placeholder="Search cameras..." value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Search cameras" autoFocus />
        <ul className="lv-tree">
          {tree.devices.map((t) => {
            const d = t.device;
            const open_ = !collapsed.has(d.id) || !!query;
            return <li key={d.id}>
              <div className={`lv-dev ${devSel === d.id ? "sel" : ""}`} onClick={() => setDevSel(d.id)} onDoubleClick={() => { const ids = shownIds(t); if (ids.length) update(openAll(s, ids)); }}
                title={`${d.name} · ${d.host}:${d.port} · ${recorderLabel(d)} · ${recorderDetail(d)}. Double-click to open all its cameras.`}>
                <button className="lv-tw" aria-label={open_ ? "Collapse" : "Expand"} onClick={(e) => { e.stopPropagation(); setCollapsed((p) => { const n = new Set(p); if (n.has(d.id)) n.delete(d.id); else n.add(d.id); return n; }); }}>{open_ ? "▾" : "▸"}</button>
                <span className={`lv-dot ${liveState(d) === "online" ? "online" : liveState(d) === "unknown" ? "unknown" : "offline"}`} aria-label={recorderLabel(d)} />
                <span className="lv-label">{d.name}</span><small>{d.channel_count != null ? `${d.channel_count} ch` : d.host}</small>
              </div>
              {open_ && <ul>{t.channels.length === 0 && <li className="lv-hint">{d.channel_count == null ? "Channels not discovered yet." : "No match."}</li>}
                {t.channels.map((c) => c.camera ? item(c.camera, c.label, c.dot, `${d.id}-${c.channel}`, `CH ${c.channel}`)
                  : <li key={`${d.id}-${c.channel}`} className="lv-item unmapped" title={`${DOT_TEXT[c.dot]}. Not mapped to a camera yet${isAdmin ? ": use Discover / map" : ""}.`}>
                    <span className={`lv-dot ${c.dot}`} aria-label={DOT_TEXT[c.dot]} /><span className="lv-label">{c.label}</span><small>{DOT_TEXT[c.dot]}</small></li>)}
              </ul>}
            </li>;
          })}
          {tree.others.length > 0 && <li>
            <div className="lv-dev other"><span className="lv-tw" /><span className="lv-label">Other cameras</span><small>{tree.others.length}</small></div>
            <ul>{tree.others.map((c) => item(c, `${c.code} ${c.name}`, camDot(c), `o-${c.id}`, c.source_type === "webcam" ? "webcam" : undefined))}</ul>
          </li>}
        </ul>
        {isAdmin && device && <div className="lv-devbar" aria-label={`Actions for ${device.name}`}>
          <div className="lv-devinfo"><b>{device.name}</b><small>{device.host}:{device.port} · {recorderLabel(device)} · {recorderDetail(device)}{device.channel_count != null ? ` · ${device.channel_count} channels` : ""}</small></div>
          <div className="lv-devbtns">
            <button className="primary" disabled={busy || !device.enabled} onClick={() => setDiscover(device)}>Discover / map</button>
            <button disabled={busy || !device.enabled} onClick={() => check(device)}>Refresh status</button>
            <button disabled={busy} onClick={() => setForm(device)}>Edit</button>
            <button disabled={busy} onClick={() => setDetails(device)} title="Device details: storage, recording schedule and recordings"><Icon name="settings" size={14} /> Details</button>
            <button disabled={busy} onClick={() => openWeb(device)} title="Open the recorder's own web page (where its settings are changed)" aria-label="Open the recorder's web page"><Icon name="external" size={14} /></button>
            <button disabled={busy} onClick={() => toggle(device)}>{device.enabled ? "Disconnect" : "Connect"}</button>
            <button className="danger" disabled={busy} onClick={() => remove(device)}>Remove</button>
          </div>
        </div>}
        {devices.length === 0 && isAdmin && <p className="lv-hint">Add a recorder with <b>+ Add Recorder</b>: its address and login are entered once, and all its channels are discovered.</p>}
        <p className="lv-hint">Double-click a camera, or drag it onto a panel.</p>
      </div>}

      <div ref={grid} className={`lv-grid fit-${s.fit}`} style={{ gridTemplateColumns: `repeat(${maxed != null ? 1 : columns(s.layout)}, minmax(0, 1fr))` }}>
        {(maxed != null ? [maxed] : vis).map((slot) => {
          const cam = s.slots[slot] != null ? byId.get(s.slots[slot]!) : undefined;
          const ch = cam ? chOf.get(cam.id) : undefined;
          return <div key={slot} data-slot={slot} className={`lv-panel ${selected === slot ? "sel" : ""} ${cam ? "" : "free"}`} onClick={() => setSelected(slot)}
            onDoubleClick={() => setMaxed(maxed == null ? slot : null)} onDragOver={(e) => e.preventDefault()} onDrop={(e) => drop(slot, e)}
            draggable={!!cam} onDragStart={(e) => e.dataTransfer.setData("text/slot", String(slot))}>
            <div className="lv-view">
              {cam ? (cam.source_type === "webcam"
                ? <div className="lv-empty">{cam.code} is the browser webcam. Its picture is captured by the browser on the Camera wall and shown there.</div>
                : <div className={`lv-pic ${cam.is_live ? "" : "off"}`}>
                  <LiveImage key={cam.id} cameraId={cam.id} alt="" paused={!pageActive} />
                  {!cam.is_live && <div className="lv-empty">No picture: {cam.source_type === "none" ? "no source connected" : cam.source_state.toLowerCase()}.</div>}
                </div>)
                : <div className="lv-empty">Drag a camera here, or double-click one in Devices</div>}
              {cam && <button className="lv-max" aria-label={maxed === slot ? `Restore the grid` : `Maximise ${cam.code}`} title={maxed === slot ? "Restore the grid" : "Maximise"}
                onClick={(e) => { e.stopPropagation(); setMaxed(maxed == null ? slot : null); }}><Icon name="expand" size={16} /></button>}
              {cam && <button className="lv-x" aria-label={`Close ${cam.code}`} title="Remove from this panel" onClick={(e) => { e.stopPropagation(); if (rec?.slot === slot) rec.stop(); update(clear(s, slot)); if (maxed === slot) setMaxed(null); }}>×</button>}
              {rec?.slot === slot && <span className="lv-rec" role="status">● REC {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")}</span>}
            </div>
            {cam && <div className="lv-foot"><span className={`lv-dot ${camDot(cam as unknown as TreeCam)}`} aria-label={DOT_TEXT[camDot(cam as unknown as TreeCam)]} />
              <span className="lv-label">{cam.code} {cam.name}</span>{ch != null && <span className="lv-ch">CH {ch}</span>}</div>}
          </div>;
        })}
      </div>

      <div className="lv-bar">
        <div className="lv-tools">
          <select value={s.fit === "stretch" ? "stretch" : "original"} onChange={(e) => update({ ...s, fit: e.target.value as LvState["fit"] })} aria-label="Picture scale">
            <option value="original">Original Scale</option><option value="stretch">Stretch</option>
          </select>
          <button className={`lv-tool ${s.fit === "crop" ? "on" : ""}`} aria-pressed={s.fit === "crop"} title="Fill each panel (crops the edges)" aria-label="Fill and crop"
            onClick={() => update({ ...s, fit: s.fit === "crop" ? "original" : "crop" })}><Icon name="crop" size={20} /></button>
          <button className="lv-tool" title="Snapshot of the selected panel" aria-label="Snapshot" onClick={snapshot}><Icon name="camera" size={20} /></button>
          <button className={`lv-tool ${rec ? "rec" : ""}`} aria-pressed={!!rec} title={rec ? `Stop recording ${rec.code} and save` : "Record the selected panel in this browser"}
            aria-label={rec ? "Stop recording" : "Record"} onClick={record}><Icon name="video" size={20} /></button>
          <button className={`lv-tool lv-sort ${s.order === "auto" ? "on" : ""}`} aria-pressed={s.order === "auto"} aria-label="Sort by camera number"
            title={s.order === "auto" ? "The panels follow the camera numbers (CAM-01, CAM-02, ...). Moving a camera by hand switches this off." : "You arranged the panels by hand. Press to sort them by camera number again."}
            onClick={() => update(openAll(s, defaultOrder(devices, cams as unknown as TreeCam[])))}><Icon name="list2" size={20} /><span className="lv-sorttxt">{s.order === "auto" ? "Auto order" : "Manual order"}</span></button>
          {note && <span className={`lv-note ${note.bad ? "bad" : ""}`} role="status">{note.text}</span>}
        </div>
        <div className="lv-tools">
          {pages > 1 || s.page > 0 ? <div className="lv-pager">
            <button aria-label="Previous page" disabled={s.page === 0} onClick={() => update(setPage(s, s.page - 1))}>◀</button>
            <span>{s.page + 1}/{pages}</span>
            <button aria-label="Next page" disabled={s.page + 1 >= Math.ceil(64 / s.layout)} onClick={() => update(setPage(s, s.page + 1))}>▶</button>
          </div> : null}
          {LV_LAYOUTS.map((l) => <button key={l} className={`lv-lay ${s.layout === l && maxed == null ? "on" : ""}`} aria-pressed={s.layout === l} title={`${l} panel${l > 1 ? "s" : ""}`}
            aria-label={`${l} panel${l > 1 ? "s" : ""}`} onClick={() => { update(setLayout(s, l as LvLayout)); setMaxed(null); }}>{l === 1 ? <Icon name="square" size={16} /> : l}</button>)}
          <button className="lv-tool" onClick={fullscreen} title="Full screen" aria-label="Full screen"><Icon name="expand" size={20} /></button>
        </div>
      </div>

      {form && <DeviceForm device={form === "new" ? null : form} onClose={() => setForm(null)} onSaved={(d, created) => {
        setForm(null); load(); setDevSel(d.id);
        if (created) setDiscover(d);  // a new recorder: go straight to discovering its channels
      }} />}
      {discover && <NvrDiscovery cams={cams} device={discover} onClose={() => { setDiscover(null); load(); }} onChange={fillWorkspace} />}
      {details && <RecorderDetails device={details} isAdmin={isAdmin} onClose={() => { setDetails(null); load(); }} onChanged={load} />}
    </div>
  );
}

/** Add or edit a recorder. The password is typed once; it is never shown again (blank keeps the saved one). */
function DeviceForm({ device, onClose, onSaved }: { device: NvrDeviceInfo | null; onClose: () => void; onSaved: (d: NvrDeviceInfo, created: boolean) => void }) {
  const [f, setF] = useState({ name: device?.name ?? "", host: device?.host ?? "", port: String(device?.port ?? 554), http_port: String(device?.http_port ?? 80),
    username: device?.username ?? "", password: "" });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f, v: string) => setF((p) => ({ ...p, [k]: v }));
  const ready = f.name.trim() && f.host.trim() && f.username.trim() && (device || f.password);
  const save = async () => {
    setBusy(true); setErr("");
    const body = { name: f.name.trim(), host: f.host.trim(), port: Number(f.port) || 554, http_port: Number(f.http_port) || 80, username: f.username.trim(), ...(f.password ? { password: f.password } : {}) };
    try {
      const d = device ? await api<NvrDeviceInfo>(`/nvr/devices/${device.id}`, { method: "PUT", json: body }) : await api<NvrDeviceInfo>("/nvr/devices", { method: "POST", json: body });
      onSaved(d, !device);
    } catch (e) { setErr(message(e)); }
    finally { setBusy(false); }
  };
  return createPortal(
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <form className="modal" role="dialog" aria-modal="true" aria-label={device ? "Edit recorder" : "Add recorder"} autoComplete="off" onSubmit={(e) => { e.preventDefault(); if (ready) save(); }}>
        <h3>{device ? `Edit ${device.name}` : "Add recorder (NVR)"}</h3>
        <fieldset disabled={busy} className="inv-fields">
          <div className="grid-form">
            <label>Name<input value={f.name} maxLength={80} onChange={(e) => set("name", e.target.value)} placeholder="e.g. Main NVR" /></label>
            <label>IP address<input value={f.host} onChange={(e) => set("host", e.target.value)} inputMode="url" placeholder="e.g. 192.168.1.108" /></label>
            <label>RTSP port<input value={f.port} inputMode="numeric" onChange={(e) => set("port", e.target.value.replace(/\D/g, "").slice(0, 5))} /></label>
            <label>Web (HTTP) port<input value={f.http_port} inputMode="numeric" onChange={(e) => set("http_port", e.target.value.replace(/\D/g, "").slice(0, 5))} /></label>
            <label>User name<input value={f.username} maxLength={100} onChange={(e) => set("username", e.target.value)} /></label>
            <label>Password<input type="password" value={f.password} autoComplete="new-password" onChange={(e) => set("password", e.target.value)} placeholder={device ? "saved - leave blank to keep it" : ""} /></label>
          </div>
        </fieldset>
        <p className="muted"><small>Entered once for the whole recorder and reused for every channel. Stored encrypted; never shown again, logged or sent back to this page.
          {device ? " Changing the address or login also moves the cameras that show this recorder's channels (each keeps its channel and stream)." : " After saving, the recorder is asked for all its channels."}</small></p>
        <div className="row">
          <button type="submit" className="primary" disabled={busy || !ready}>{busy ? "Saving..." : device ? "Save" : "Save and discover channels"}</button>
          <button type="button" className="ghost" onClick={onClose} disabled={busy}>Cancel</button>
        </div>
        {err && <p className="error" role="alert">{err}</p>}
      </form>
    </div>,
    document.body,
  );
}
