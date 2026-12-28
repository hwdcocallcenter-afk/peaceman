import { useCallback, useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { Badge } from "../components/ui";
import { CameraGroup, GroupCamera, GroupHistory, activeFaultRecipients, needsMove } from "../groupsView";

/** Camera Groups: named sets of cameras. One camera belongs to ONE group only; moving it is an explicit, confirmed choice. Nothing here changes a camera, its source or its recorder channel. */
export default function CameraGroups() {
  const [groups, setGroups] = useState<CameraGroup[]>([]);
  const [free, setFree] = useState<GroupCamera[]>([]);
  const [sel, setSel] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [pick, setPick] = useState<number[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => {
    api<CameraGroup[]>("/camera-groups").then(setGroups).catch((e) => setMsg({ ok: false, text: e.message }));
    api<GroupCamera[]>("/camera-groups/unassigned").then(setFree).catch(() => {});
  }, []);
  useEffect(load, [load]);
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); setMsg({ ok: true, text: ok }); load(); return true; } catch (e) { setMsg({ ok: false, text: (e as Error).message }); return false; }
  };
  const g = groups.find((x) => x.id === sel) ?? null;
  const [edit, setEdit] = useState({ name: "", description: "" });
  useEffect(() => { if (g) setEdit({ name: g.name, description: g.description }); setPick([]); }, [sel, g?.updated_at]);  // eslint-disable-line react-hooks/exhaustive-deps
  const [hist, setHist] = useState<GroupHistory[]>([]);
  useEffect(() => {  // reloaded with the groups, so a change just made appears at once
    if (sel == null) { setHist([]); return; }
    api<GroupHistory[]>(`/camera-groups/${sel}/history`).then(setHist).catch(() => setHist([]));
  }, [sel, groups]);
  const others = groups.flatMap((x) => (x.id === sel ? [] : x.cameras.map((c) => ({ ...c, group: x.name }))));

  const assign = async () => {
    if (!g || !pick.length) return;
    const moving = pick.filter((id) => needsMove(id, groups, g.id));
    if (moving.length) {
      const list = moving.map((id) => { const c = others.find((o) => o.id === id)!; return `${c.code} (now in "${c.group}")`; }).join(", ");
      if (!window.confirm(`A camera can belong to one group only. Move ${list} to "${g.name}"?`)) return;
    }
    await run(() => api(`/camera-groups/${g.id}/cameras`, { method: "POST", json: { camera_ids: pick, move: moving.length > 0 } }), moving.length ? "Cameras moved." : "Cameras assigned.");
    setPick([]);
  };
  const toggle = (id: number) => setPick(pick.includes(id) ? pick.filter((x) => x !== id) : [...pick, id]);

  return (
    <>
      <h2>Camera Groups</h2>
      <p className="muted">A group is a named set of cameras (for example a block or a gate). <b>A camera can belong to one group only.</b> Groups decide which officers are responsible for which cameras; nothing here changes a camera, its stream or its recorder channel. Groups are deactivated, never deleted.</p>
      {msg && <p className={msg.ok ? "notice" : "error"} role="status">{msg.text}</p>}
      <div className="panel form" style={{ maxWidth: 520 }}>
        <h3>New group</h3>
        <label>Name<input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} placeholder="e.g. Main gate" /></label>
        <label>Description (optional)<input value={desc} maxLength={300} onChange={(e) => setDesc(e.target.value)} /></label>
        <div className="row"><button className="primary" disabled={!name.trim()} onClick={async () => { if (await run(() => api("/camera-groups", { method: "POST", json: { name, description: desc } }), "Group created.")) { setName(""); setDesc(""); } }}>Create group</button></div>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Group</th><th>Cameras</th><th>Officers told of faults</th><th>Status</th><th>Actions</th></tr></thead>
        <tbody>
          {groups.map((x) => (
            <tr key={x.id} className={x.id === sel ? "sel" : undefined}>
              <td><b>{x.name}</b>{x.description && <><br /><small className="muted">{x.description}</small></>}</td>
              <td>{x.cameras.length ? x.cameras.map((c) => c.code).join(", ") : <span className="muted">none</span>}</td>
              <td>{activeFaultRecipients(x).length || <span className="muted">none</span>}</td>
              <td><Badge kind={x.active ? "online" : "muted"}>{x.active ? "Active" : "Deactivated"}</Badge></td>
              <td className="actions"><button className="ghost" onClick={() => setSel(x.id === sel ? null : x.id)}>{x.id === sel ? "Close" : "Manage"}</button></td>
            </tr>
          ))}
          {!groups.length && <tr><td colSpan={5}>No camera groups yet. {free.length} camera(s) have no group.</td></tr>}
        </tbody>
      </table></div>
      {g && (
        <section className="panel" aria-label={`Manage ${g.name}`}>
          <h3>{g.name}</h3>
          <div className="form" style={{ maxWidth: 520 }}>
            <label>Name<input value={edit.name} maxLength={80} onChange={(e) => setEdit({ ...edit, name: e.target.value })} /></label>
            <label>Description<input value={edit.description} maxLength={300} onChange={(e) => setEdit({ ...edit, description: e.target.value })} /></label>
            <div className="row">
              <button className="primary" disabled={!edit.name.trim()} onClick={() => run(() => api(`/camera-groups/${g.id}`, { method: "PUT", json: { name: edit.name, description: edit.description, active: g.active } }), "Saved.")}>Save</button>
              <button className={g.active ? "danger" : "ghost"} onClick={() => (!g.active || window.confirm(`Deactivate "${g.name}"? Its officers stop being notified for these cameras. Nothing is deleted.`)) &&
                run(() => api(`/camera-groups/${g.id}`, { method: "PUT", json: { name: g.name, description: g.description, active: !g.active } }), g.active ? "Group deactivated." : "Group reactivated.")}>{g.active ? "Deactivate" : "Reactivate"}</button>
            </div>
            {g.updated_at && <small className="muted">Last changed {fmtTime(g.updated_at)}</small>}
          </div>
          <h4>Cameras in this group ({g.cameras.length})</h4>
          <div className="table-wrap"><table><tbody>
            {g.cameras.map((c) => <tr key={c.id}><td>{c.code}</td><td>{c.name}</td>
              <td className="actions"><button className="ghost" onClick={() => window.confirm(`Remove ${c.code} from "${g.name}"? The camera itself is not changed.`) && run(() => api(`/camera-groups/${g.id}/cameras/${c.id}`, { method: "DELETE" }), "Camera removed from the group.")}>Remove</button></td></tr>)}
            {!g.cameras.length && <tr><td>No cameras yet.</td></tr>}
          </tbody></table></div>
          {g.active && <>
            <h4>Add cameras</h4>
            <p className="muted"><small>Cameras with no group are listed first. A camera already in another group shows that group; choosing it asks you to confirm the move.</small></p>
            <div className="check-list">
              {free.map((c) => <label key={c.id}><input type="checkbox" checked={pick.includes(c.id)} onChange={() => toggle(c.id)} />{c.code} {c.name}</label>)}
              {others.map((c) => <label key={c.id}><input type="checkbox" checked={pick.includes(c.id)} onChange={() => toggle(c.id)} />{c.code} {c.name} <small className="muted">(in "{c.group}")</small></label>)}
            </div>
            <div className="row"><button className="primary" disabled={!pick.length} onClick={assign}>Assign {pick.length || ""} selected</button></div>
          </>}
          <h4>Officers responsible</h4>
          <div className="table-wrap"><table>
            <thead><tr><th>Officer</th><th>Designation</th><th>Gets</th></tr></thead>
            <tbody>
              {g.officers.map((o) => <tr key={o.officer_id}><td>{o.full_name}{!o.officer_active && <> <Badge kind="muted">Inactive</Badge></>}</td><td>{o.designation}</td><td>{o.receive_fault ? "camera faults" : "no notifications"}</td></tr>)}
              {!g.officers.length && <tr><td colSpan={3}>No officers assigned. Assign them under Officers.</td></tr>}
            </tbody>
          </table></div>
          <h4>History</h4>
          <p className="muted"><small>From the audit log: who created or changed this group, and every camera assigned, removed or moved in or out, newest first.</small></p>
          <div className="table-wrap"><table><thead><tr><th>Time</th><th>By</th><th>What</th></tr></thead><tbody>
            {hist.map((h, i) => <tr key={i}><td>{fmtTime(h.ts)}</td><td>{h.actor}</td><td>{h.action}{h.detail && <><br /><small className="muted">{h.detail}</small></>}</td></tr>)}
            {!hist.length && <tr><td colSpan={3}>No history.</td></tr>}
          </tbody></table></div>
        </section>
      )}
    </>
  );
}
