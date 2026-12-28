import { useCallback, useEffect, useState } from "react";
import { Camera, SnapshotPage, api, cameraLabel, fmtTime, qs } from "../api";
import { ARCHIVE_STATUS, PAGE_LABEL, UI, sourceBadge } from "../alertText";
import { EventSnapshot } from "../components/EventSnapshot";
import { Badge, useBranches } from "../components/ui";
import { useLang } from "../lang";

type Item = SnapshotPage["items"][number];
const SRC_KIND: Record<string, string> = { live: "online", demo: "demo", manual: "pending" };

function Viewer({ e, onClose }: { e: Item; onClose: () => void }) {
  const lang = useLang();
  const msg = e.message[lang];
  const b = sourceBadge(e.evidence_info.source);
  useEffect(() => {
    const k = (ev: KeyboardEvent) => ev.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="modal-back" role="dialog" aria-modal="true" aria-label={`Sawirka dhacdada ${e.id}`} onClick={onClose}>
      <div className="modal" onClick={(x) => x.stopPropagation()}>
        <div className="row spread"><h3>Dhacdada #{e.id} {b.text && <Badge kind={SRC_KIND[e.evidence_info.source ?? ""]}>{b.text}</Badge>}</h3>
          <button className="ghost" onClick={onClose}>Xir / Close</button></div>
        {e.evidence_info.available ? (
          <>
            <img className="evidence big" src={`/api/events/${e.id}/evidence`} alt={`${UI.snapshot[lang]} - ${e.camera.code}`} />
            {!b.realCctv && <p className="notice"><b>{b.kind === "demo" ? "VIDEO DEMO" : "MANUAL"}:</b> {e.evidence_info.label?.[lang]}</p>}
            <p><a className="button" href={`/api/events/${e.id}/evidence?download=true`}>{UI.download[lang]}</a> <small className="muted">(lagu duubayaa diiwaanka hubinta / recorded in the audit log)</small></p>
          </>
        ) : <EventSnapshot e={e} lang={lang} />}
        <div lang={lang}>
          <p><b>{msg.headline}</b></p>
          {msg.status && msg.status !== msg.headline && <p>{msg.status}</p>}
          {msg.cross_site && <p><b>{msg.cross_site}</b></p>}
          {msg.registered && <p><small>{msg.registered}</small></p>}
        </div>
        <dl>
          <dt>ID</dt><dd>{e.id}</dd>
          <dt>{UI.time[lang]}</dt><dd>{fmtTime(e.ts)} <small className="muted">({e.message.timezone})</small></dd>
          <dt>{UI.camera[lang]}</dt><dd>{e.camera.code} {e.camera.name}</dd>
          <dt>{UI.district[lang]}</dt><dd>{e.camera.district ?? "-"} <small className="muted">(configured, not verified)</small></dd>
          <dt>{UI.site[lang]}</dt><dd>{e.observed_branch.name}</dd>
          <dt>{UI.status[lang]}</dt><dd>{e.match_status[lang]}</dd>
          {e.evidence_info.captured_at && <><dt>Sawirka waa la qaaday</dt><dd>{fmtTime(e.evidence_info.captured_at)}</dd></>}
        </dl>
        <p className="muted"><small>Aqoonsiga waa musharax; looma tixgelin inuu yahay caddayn ilaa qof xaqiijiyo. / A match is a candidate until a person confirms it.</small></p>
      </div>
    </div>
  );
}

export default function SnapshotArchive({ role }: { role: string }) {
  const lang = useLang();
  const branches = useBranches();
  const [cams, setCams] = useState<Camera[]>([]);
  const [f, setF] = useState({ date_from: "", date_to: "", camera_id: "", district: "", branch_id: "", status: "", source: "", q: "", availability: "saved" });
  const [page, setPage] = useState(1);
  const [data, setData] = useState<SnapshotPage | null>(null);
  const [open, setOpen] = useState<Item | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { api<Camera[]>("/cameras").then(setCams).catch(() => {}); }, []);
  useEffect(() => { setPage(1); }, [f]);
  const districts = [...new Set(cams.map((c) => c.district).filter(Boolean))] as string[];
  const load = useCallback(() => {
    api<SnapshotPage>(`/snapshots${qs({ ...f, page, page_size: 24 })}`).then((d) => { setData(d); setErr(""); }).catch((e) => setErr(e.message));
  }, [f, page]);
  useEffect(() => { load(); }, [load]);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });

  return (
    <>
      <h2>Kaydka Sawirrada <small className="muted">(Snapshot Archive)</small></h2>
      <p className="muted">Sawirada la qabtay marka dhacdo kaamiro la diiwaangeliyo. Halkan waa la fiiriyaa oo kaliya; sawir cusub looma qaado markii bogga la furo. / Snapshots captured with camera events. Viewing this page never captures anything.</p>
      <div className="filters">
        <label>Laga bilaabo / From<input type="date" value={f.date_from} onChange={set("date_from")} /></label>
        <label>Ilaa / To<input type="date" value={f.date_to} onChange={set("date_to")} /></label>
        <label>{UI.camera[lang]}<select value={f.camera_id} onChange={set("camera_id")}><option value="">{lang === "so" ? "Dhammaan" : "All"}</option>{cams.map((c) => <option key={c.id} value={c.id}>{cameraLabel(c)}</option>)}</select></label>
        <label>{UI.district[lang]}<select value={f.district} onChange={set("district")}><option value="">{lang === "so" ? "Dhammaan" : "All"}</option>{districts.map((d) => <option key={d}>{d}</option>)}</select></label>
        <label>{UI.site[lang]}<select value={f.branch_id} onChange={set("branch_id")}><option value="">{lang === "so" ? "Dhammaan" : "All"}</option>{branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
        <label>{UI.status[lang]}<select value={f.status} onChange={set("status")}>{ARCHIVE_STATUS.map((s) => <option key={s.value} value={s.value}>{s[lang]}</option>)}</select></label>
        <label>Isha / Source<select value={f.source} onChange={set("source")}><option value="">{lang === "so" ? "Dhammaan" : "All"}</option><option value="live">LIVE</option><option value="demo">VIDEO DEMO</option><option value="manual">MANUAL</option></select></label>
        <label>Sawirada / Snapshots<select value={f.availability} onChange={set("availability")}>
          <option value="saved">Sawirro la helay / Saved</option><option value="missing">Sawir lama helin / Missing</option><option value="all">Dhammaan / All</option></select></label>
        {role === "admin" && <label>Qofka (magac ama ID) / Person<input value={f.q} onChange={set("q")} placeholder="DEMO-1001" /></label>}
        <button className="ghost" onClick={() => setF({ date_from: "", date_to: "", camera_id: "", district: "", branch_id: "", status: "", source: "", q: "", availability: "saved" })}>Nadiifi / Clear</button>
      </div>
      {err && <p className="error">{err}</p>}
      {data && <p className="muted"><small>{PAGE_LABEL(data.page, data.pages, data.total)} · {data.timezone}. {data.notice}</small></p>}
      <div className="gallery">
        {data?.items.map((e) => {
          const b = sourceBadge(e.evidence_info.source);
          return (
            <button key={e.id} className="gcard" onClick={() => setOpen(e)} aria-label={`Dhacdada ${e.id}, ${e.camera.code}`}>
              {e.evidence_info.available
                ? <span className="thumbwrap"><img src={`/api/events/${e.id}/evidence/thumb`} alt="" loading="lazy" /><span className={`srcbadge sb-${b.kind}`}>{b.text}</span></span>
                : <span className="thumbwrap missing"><b>Sawir lama helin</b><small>{e.evidence_info.reason?.[lang]}</small></span>}
              <span className="gmeta">
                <small>{fmtTime(e.ts)}</small>
                <small><b>{e.camera.code}</b> {e.camera.name}</small>
                <small>{e.camera.district ?? "-"} · {e.observed_branch.name}</small>
                <small>ID {e.id} · <Badge kind={e.match_status.code === "confirmed" ? "online" : e.match_status.code === "rejected" ? "offline" : "pending"}>{e.match_status[lang]}</Badge></small>
              </span>
            </button>
          );
        })}
      </div>
      {data && !data.items.length && <p className="panel muted">{lang === "so" ? "Sawirro lama helin shaandhadan." : "No snapshots match these filters."}</p>}
      {data && data.pages > 1 && (
        <div className="row">
          <button disabled={page <= 1} onClick={() => setPage(page - 1)}>‹ Hore / Previous</button>
          <small>{page} / {data.pages}</small>
          <button disabled={page >= data.pages} onClick={() => setPage(page + 1)}>Xiga / Next ›</button>
        </div>
      )}
      {open && <Viewer e={open} onClose={() => setOpen(null)} />}
    </>
  );
}

