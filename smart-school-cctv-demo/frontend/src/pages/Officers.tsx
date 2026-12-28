import { useCallback, useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { Badge } from "../components/ui";
import { CameraGroup, LEGAL_LOCK_NOTE, OfficerHistory, OfficerRec, permissionSummary, roleLabels, validMobile } from "../groupsView";

/** Officer Management: who is responsible for which camera groups. The mobile number is stored encrypted and shown masked. Nothing here sends a message. */
export default function Officers() {
  const [rows, setRows] = useState<OfficerRec[]>([]);
  const [groups, setGroups] = useState<CameraGroup[]>([]);
  const [users, setUsers] = useState<{ id: number; email: string }[]>([]);
  const [sel, setSel] = useState<number | null>(null);
  const [hist, setHist] = useState<OfficerHistory[]>([]);
  const [form, setForm] = useState({ full_name: "", designation: "", mobile: "", user_id: "", is_senior: false, is_it_team: false, sms_consent: false });
  const [edit, setEdit] = useState({ full_name: "", designation: "", mobile: "", user_id: "", is_senior: false, is_it_team: false, sms_consent: false });
  const [addGroup, setAddGroup] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => {
    api<OfficerRec[]>("/officers").then(setRows).catch((e) => setMsg({ ok: false, text: e.message }));
    api<CameraGroup[]>("/camera-groups").then(setGroups).catch(() => {});
    api<{ id: number; email: string }[]>("/officers/users").then(setUsers).catch(() => {});
  }, []);
  useEffect(load, [load]);
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); setMsg({ ok: true, text: ok }); load(); return true; } catch (e) { setMsg({ ok: false, text: (e as Error).message }); return false; }
  };
  const o = rows.find((x) => x.id === sel) ?? null;
  useEffect(() => {
    if (!o) { setHist([]); return; }
    setEdit({ full_name: o.full_name, designation: o.designation, mobile: "", user_id: o.user ? String(o.user.id) : "", is_senior: !!o.is_senior, is_it_team: !!o.is_it_team, sms_consent: !!o.sms_consent });
    api<OfficerHistory[]>(`/officers/${o.id}/history`).then(setHist).catch(() => setHist([]));
  }, [sel, rows]);  // eslint-disable-line react-hooks/exhaustive-deps
  const uid = (s: string) => (s ? Number(s) : null);
  const UserSelect = ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <label>Linked system user (optional)<select value={value} onChange={(e) => onChange(e.target.value)}><option value="">None</option>{users.map((u) => <option key={u.id} value={u.id}>{u.email}</option>)}</select></label>
  );
  const setAsg = (gid: number, body: { receive_fault: boolean; receive_investigation: boolean; view_evidence: boolean }) =>
    run(() => api(`/officers/${o!.id}/assignments/${gid}`, { method: "PUT", json: body }), "Permissions saved.");
  const free = groups.filter((x) => x.active && !o?.assignments.some((a) => a.group_id === x.id));

  return (
    <>
      <h2>Officers</h2>
      <p className="muted">Officers responsible for camera groups. The mobile number is stored encrypted and shown masked. An inactive officer is never notified. <b>No message is sent from this page</b>; notifications are switched on separately.</p>
      {msg && <p className={msg.ok ? "notice" : "error"} role="status">{msg.text}</p>}
      <div className="panel form" style={{ maxWidth: 520 }}>
        <h3>Add officer</h3>
        <label>Full name<input value={form.full_name} maxLength={120} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></label>
        <label>Official designation<input value={form.designation} maxLength={120} onChange={(e) => setForm({ ...form, designation: e.target.value })} placeholder="e.g. Security Supervisor" /></label>
        <label>Mobile number (international format)<input value={form.mobile} inputMode="tel" onChange={(e) => setForm({ ...form, mobile: e.target.value })} placeholder="+252612345678" /></label>
        {form.mobile && !validMobile(form.mobile) && <small className="error">Use international format: + then country code and number.</small>}
        <UserSelect value={form.user_id} onChange={(v) => setForm({ ...form, user_id: v })} />
        <div><small className="muted">Organisation-wide roles (who is told about recorder outages and long-unresolved incidents)</small><div className="check-list">
          <label><input type="checkbox" checked={form.is_senior} onChange={(e) => setForm({ ...form, is_senior: e.target.checked })} />Senior Officer</label>
          <label><input type="checkbox" checked={form.is_it_team} onChange={(e) => setForm({ ...form, is_it_team: e.target.checked })} />IT Team</label></div></div>
        <label><input type="checkbox" checked={form.sms_consent} onChange={(e) => setForm({ ...form, sms_consent: e.target.checked })} />This officer has agreed to receive SMS (record only if it is true)</label>
        <div className="row"><button className="primary" disabled={!form.full_name.trim() || !form.designation.trim() || !validMobile(form.mobile)}
          onClick={async () => { if (await run(() => api("/officers", { method: "POST", json: { full_name: form.full_name, designation: form.designation, mobile: form.mobile.trim(), user_id: uid(form.user_id), is_senior: form.is_senior, is_it_team: form.is_it_team, sms_consent: form.sms_consent } }), "Officer added.")) setForm({ full_name: "", designation: "", mobile: "", user_id: "", is_senior: false, is_it_team: false, sms_consent: false }); }}>Add officer</button></div>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Name</th><th>Designation</th><th>Mobile</th><th>Groups</th><th>Status</th><th>Actions</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className={r.id === sel ? "sel" : undefined}>
              <td><b>{r.full_name}</b>{r.user && <><br /><small className="muted">{r.user.email}</small></>}{roleLabels(r).map((l) => <span key={l}> <Badge kind="escalated">{l}</Badge></span>)}</td><td>{r.designation}</td><td>{r.mobile}</td>
              <td>{r.assignments.length ? r.assignments.map((a) => a.group_name).join(", ") : <span className="muted">none</span>}</td>
              <td><Badge kind={r.active ? "online" : "muted"}>{r.active ? "Active" : "Inactive"}</Badge></td>
              <td className="actions"><button className="ghost" onClick={() => setSel(r.id === sel ? null : r.id)}>{r.id === sel ? "Close" : "Manage"}</button></td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={6}>No officers yet.</td></tr>}
        </tbody>
      </table></div>
      {o && (
        <section className="panel" aria-label={`Manage ${o.full_name}`}>
          <h3>{o.full_name}</h3>
          <div className="form" style={{ maxWidth: 520 }}>
            <label>Full name<input value={edit.full_name} maxLength={120} onChange={(e) => setEdit({ ...edit, full_name: e.target.value })} /></label>
            <label>Official designation<input value={edit.designation} maxLength={120} onChange={(e) => setEdit({ ...edit, designation: e.target.value })} /></label>
            <label>New mobile number (leave blank to keep {o.mobile})<input value={edit.mobile} inputMode="tel" onChange={(e) => setEdit({ ...edit, mobile: e.target.value })} placeholder="+252..." /></label>
            {edit.mobile && !validMobile(edit.mobile) && <small className="error">Use international format.</small>}
            <UserSelect value={edit.user_id} onChange={(v) => setEdit({ ...edit, user_id: v })} />
            <div className="check-list">
              <label><input type="checkbox" checked={edit.is_senior} onChange={(e) => setEdit({ ...edit, is_senior: e.target.checked })} />Senior Officer</label>
              <label><input type="checkbox" checked={edit.is_it_team} onChange={(e) => setEdit({ ...edit, is_it_team: e.target.checked })} />IT Team</label></div>
            <label><input type="checkbox" checked={edit.sms_consent} onChange={(e) => setEdit({ ...edit, sms_consent: e.target.checked })} />SMS consent recorded{o.sms_consent_at ? ` (${fmtTime(o.sms_consent_at)})` : ""}</label>
            <div className="row">
              <button className="primary" disabled={!edit.full_name.trim() || !edit.designation.trim() || (!!edit.mobile && !validMobile(edit.mobile))}
                onClick={() => run(() => api(`/officers/${o.id}`, { method: "PUT", json: { full_name: edit.full_name, designation: edit.designation, mobile: edit.mobile.trim() || null, active: o.active, user_id: uid(edit.user_id), is_senior: edit.is_senior, is_it_team: edit.is_it_team, sms_consent: edit.sms_consent } }), "Saved.")}>Save</button>
              <button className={o.active ? "danger" : "ghost"} onClick={() => (!o.active || window.confirm(`Make ${o.full_name} inactive? They will not be notified.`)) &&
                run(() => api(`/officers/${o.id}`, { method: "PUT", json: { full_name: o.full_name, designation: o.designation, mobile: null, active: !o.active, user_id: o.user?.id ?? null } }), o.active ? "Officer deactivated." : "Officer reactivated.")}>{o.active ? "Make inactive" : "Reactivate"}</button>
            </div>
          </div>
          <h4>Groups and permissions</h4>
          <div className="table-wrap"><table>
            <thead><tr><th>Group</th><th>Camera fault notifications</th><th>Investigation notifications</th><th>View authorised evidence</th><th /></tr></thead>
            <tbody>
              {o.assignments.map((a) => (
                <tr key={a.group_id}>
                  <td>{a.group_name}{!a.group_active && <> <Badge kind="muted">Deactivated</Badge></>}<br /><small className="muted">Gets {permissionSummary(a)}</small></td>
                  <td><input type="checkbox" aria-label={`Camera fault notifications for ${a.group_name}`} checked={a.receive_fault} onChange={(e) => setAsg(a.group_id, { receive_fault: e.target.checked, receive_investigation: false, view_evidence: false })} /></td>
                  <td><input type="checkbox" disabled title={LEGAL_LOCK_NOTE} aria-label={`Investigation notifications for ${a.group_name}. ${LEGAL_LOCK_NOTE}`} checked={a.receive_investigation} readOnly /> <small className="muted">{LEGAL_LOCK_NOTE}</small></td>
                  <td><input type="checkbox" disabled title={LEGAL_LOCK_NOTE} aria-label={`View authorised evidence for ${a.group_name}. ${LEGAL_LOCK_NOTE}`} checked={a.view_evidence} readOnly /> <small className="muted">{LEGAL_LOCK_NOTE}</small></td>
                  <td className="actions"><button className="ghost" onClick={() => window.confirm(`Remove ${o.full_name} from "${a.group_name}"?`) && run(() => api(`/officers/${o.id}/assignments/${a.group_id}`, { method: "DELETE" }), "Removed from the group.")}>Remove</button></td>
                </tr>
              ))}
              {!o.assignments.length && <tr><td colSpan={5}>Not assigned to any group.</td></tr>}
            </tbody>
          </table></div>
          {free.length > 0 && <div className="row">
            <select value={addGroup} aria-label="Group to assign" onChange={(e) => setAddGroup(e.target.value)}><option value="">Choose a group...</option>{free.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select>
            <button className="primary" disabled={!addGroup} onClick={async () => { if (await run(() => api(`/officers/${o.id}/assignments/${addGroup}`, { method: "PUT", json: { receive_fault: false, receive_investigation: false, view_evidence: false } }), "Assigned. Tick the permission to allow notifications.")) setAddGroup(""); }}>Assign to group</button>
          </div>}
          <h4>History</h4>
          <div className="table-wrap"><table><thead><tr><th>Time</th><th>By</th><th>What</th></tr></thead><tbody>
            {hist.map((h, i) => <tr key={i}><td>{fmtTime(h.ts)}</td><td>{h.actor}</td><td>{h.action}{h.detail && <><br /><small className="muted">{h.detail}</small></>}</td></tr>)}
            {!hist.length && <tr><td colSpan={3}>No history.</td></tr>}
          </tbody></table></div>
        </section>
      )}
    </>
  );
}
