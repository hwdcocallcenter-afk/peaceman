import { useCallback, useEffect, useState } from "react";
import { ApiError, Camera, Rule, Student, api, fmtDate, imageForm } from "../api";
import { PhotoStage } from "../components/PhotoStage";
import { Badge, useBranches, useConfig } from "../components/ui";

interface Form {
  id?: number; student_code: string; full_name: string; branch_id: number; monitoring_reason: string;
  authorization_ref: string; review_status: string; consent_status: string; registered_district: string; valid_from: string; expires_at: string; applicable_branch_ids: number[];
}
interface RuleForm {
  id?: number; name: string; kind: "cross_site" | "watch_site"; branch_id: string; camera_id: string;
  exempt_branch_ids: number[]; priority: "normal" | "high"; enabled: boolean; starts_at: string; expires_at: string;
}
const newRule = (): RuleForm => ({ name: "", kind: "cross_site", branch_id: "", camera_id: "", exempt_branch_ids: [], priority: "normal", enabled: true, starts_at: "", expires_at: "" });
const toggle = (arr: number[], v: number) => (arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);
const STATE_KIND: Record<string, string> = { Active: "online", "Review pending": "pending", "Not yet valid": "pending", Expired: "offline", Rejected: "offline", Disabled: "offline" };

function RulesPanel({ s, cams, onDone, onClose }: { s: Student; cams: Camera[]; onDone: () => void; onClose: () => void }) {
  const branches = useBranches();
  const [f, setF] = useState<RuleForm | null>(null);
  const [err, setErr] = useState("");
  const bname = (id: number | null) => branches.find((b) => b.id === id)?.name ?? "any site";
  const save = async () => {
    if (!f) return;
    const { id, ...rest } = f;
    const body = { ...rest, branch_id: f.branch_id ? Number(f.branch_id) : null, camera_id: f.camera_id ? Number(f.camera_id) : null,
      starts_at: f.starts_at || null, expires_at: f.expires_at || null };
    try { await api(id ? `/rules/${id}` : `/students/${s.id}/rules`, { method: id ? "PUT" : "POST", json: body }); setF(null); setErr(""); onDone(); }
    catch (e) { setErr((e as Error).message); }
  };
  const edit = (r: Rule) => setF({ id: r.id, name: r.name, kind: r.kind, branch_id: r.branch_id ? String(r.branch_id) : "", camera_id: r.camera_id ? String(r.camera_id) : "",
    exempt_branch_ids: r.exempt_branch_ids, priority: r.priority, enabled: r.enabled, starts_at: r.starts_at ?? "", expires_at: r.expires_at ?? "" });
  return (
    <div className="panel">
      <div className="row spread"><h3>Alert rules: {s.student_code} {s.full_name}</h3><button className="ghost" onClick={onClose}>Close</button></div>
      <p className="muted">Rules decide when a reliable <i>provisional</i> match raises an alert. A registered person is not labelled a threat by being in the registry. With no rules, a default cross-site check applies.</p>
      <div className="table-wrap"><table>
        <thead><tr><th>Name</th><th>Type</th><th>Applies at</th><th>Priority</th><th>Valid</th><th /></tr></thead>
        <tbody>
          {s.rules.map((r) => (
            <tr key={r.id}>
              <td>{r.name} {!r.enabled && <Badge kind="offline">disabled</Badge>}</td>
              <td>{r.kind === "cross_site" ? `Seen outside ${s.branch.name}` : "Seen at site"}</td>
              <td>{r.kind === "watch_site" ? bname(r.branch_id) : r.exempt_branch_ids.length ? `except ${r.exempt_branch_ids.map(bname).join(", ")}` : "all other sites"}{r.camera_id && ` / ${cams.find((c) => c.id === r.camera_id)?.code}`}</td>
              <td>{r.priority === "high" ? <Badge kind="escalated">High</Badge> : "Normal"}</td>
              <td>{r.starts_at ?? "-"} to {r.expires_at ?? "open"}</td>
              <td className="actions"><button className="ghost" onClick={() => edit(r)}>Edit</button>
                <button className="danger" onClick={() => window.confirm("Delete rule?") && api(`/rules/${r.id}`, { method: "DELETE" }).then(onDone)}>Delete</button></td>
            </tr>))}
          {!s.rules.length && <tr><td colSpan={6}>No rules: default cross-site check applies.</td></tr>}
        </tbody>
      </table></div>
      {!f && <p><button className="primary" onClick={() => setF(newRule())}>Add rule</button></p>}
      {f && (
        <div className="form" style={{ maxWidth: 560 }}>
          <label>Rule name <input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
          <div className="two">
            <label>Type<select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value as RuleForm["kind"] })}>
              <option value="cross_site">Alert when seen at another site</option><option value="watch_site">Alert when seen at a site/camera</option></select></label>
            <label>Priority<select value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value as RuleForm["priority"] })}>
              <option value="normal">Normal</option><option value="high">High</option></select></label>
          </div>
          {f.kind === "watch_site" && <label>Site<select value={f.branch_id} onChange={(e) => setF({ ...f, branch_id: e.target.value })}>
            <option value="">Any site</option>{branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>}
          <label>Only on camera<select value={f.camera_id} onChange={(e) => setF({ ...f, camera_id: e.target.value })}>
            <option value="">Any camera</option>{cams.map((c) => <option key={c.id} value={c.id}>{c.code} {c.name}</option>)}</select></label>
          {f.kind === "cross_site" && <div><small className="muted">Exceptions (no alert at these sites)</small><div className="check-list">
            {branches.filter((b) => b.id !== s.branch.id).map((b) => <label key={b.id}><input type="checkbox" checked={f.exempt_branch_ids.includes(b.id)}
              onChange={() => setF({ ...f, exempt_branch_ids: toggle(f.exempt_branch_ids, b.id) })} />{b.name}</label>)}</div></div>}
          <div className="two">
            <label>Starts <input type="date" value={f.starts_at} onChange={(e) => setF({ ...f, starts_at: e.target.value })} /></label>
            <label>Expires <input type="date" value={f.expires_at} onChange={(e) => setF({ ...f, expires_at: e.target.value })} /></label>
          </div>
          <label className="check"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /> Enabled</label>
          {err && <p className="error">{err}</p>}
          <div className="row"><button className="primary" onClick={save}>Save rule</button><button className="ghost" onClick={() => setF(null)}>Cancel</button></div>
        </div>
      )}
    </div>
  );
}

export default function Students() {
  const branches = useBranches();
  const maxMb = useConfig()?.max_upload_mb ?? 20;
  const [list, setList] = useState<Student[]>([]);
  const [cams, setCams] = useState<Camera[]>([]);
  const [form, setForm] = useState<Form | null>(null);
  const [enrolling, setEnrolling] = useState<number | null>(null);
  const [rulesFor, setRulesFor] = useState<number | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [photo, setPhoto] = useState<File | null>(null);  // optional photo chosen in the "New record" form
  const [photoUrl, setPhotoUrl] = useState("");
  const [photoKey, setPhotoKey] = useState(0);  // changing it clears the file input
  const pick = (f: File | null) => {
    if (photoUrl) URL.revokeObjectURL(photoUrl);
    setPhoto(f); setPhotoUrl(f ? URL.createObjectURL(f) : "");
    if (!f) setPhotoKey((k) => k + 1);
  };

  const load = useCallback(() => { api<Student[]>("/students").then(setList).catch(() => {}); }, []);
  useEffect(() => { load(); api<Camera[]>("/cameras").then(setCams).catch(() => {}); }, [load]);
  const enrollingS = list.find((s) => s.id === enrolling);
  const rulesS = list.find((s) => s.id === rulesFor);

  const run = async (fn: () => Promise<unknown>, okText: string) => {
    try { await fn(); setMsg({ ok: true, text: okText }); load(); }
    catch (e) { setMsg({ ok: false, text: e instanceof Error ? e.message : "Failed" }); }
  };

  const blank = (): Form => ({ student_code: "", full_name: "", branch_id: branches[0]?.id ?? 1, monitoring_reason: "", authorization_ref: "",
    review_status: "pending", consent_status: "unrecorded", registered_district: "", valid_from: "", expires_at: "", applicable_branch_ids: [] });
  const save = async () => {
    if (!form) return;
    if (!form.id && photo) {  // refuse before saving anything, so a record is never half-created by a photo mistake we can predict
      if (photo.size > maxMb * 1024 * 1024) { setMsg({ ok: false, text: `The photo is larger than ${maxMb} MB.` }); return; }
      if (!/^image\/(jpeg|png|webp)$/.test(photo.type)) { setMsg({ ok: false, text: "Only JPG, JPEG, PNG or WebP photos are accepted." }); return; }
      if (form.consent_status !== "granted") { setMsg({ ok: false, text: 'To save a photo, set "Consent record" to "Consent granted" first, or remove the photo.' }); return; }
    }
    try {
      const { id, ...body } = form;
      const saved = await api<Student>(id ? `/students/${id}` : "/students", { method: id ? "PUT" : "POST", json: { ...body, valid_from: body.valid_from || null, expires_at: body.expires_at || null } });
      const pic = id ? null : photo;
      setForm(null); pick(null);
      if (!pic) setMsg({ ok: true, text: "Record saved." });
      else {
        try {  // the server checks format, size, lighting, sharpness, face count and duplicates before storing anything
          await api(`/students/${saved.id}/enroll`, { method: "POST", body: imageForm(pic) });
          setMsg({ ok: true, text: `Record and photo saved for ${saved.student_code}.` });
        } catch (e) {
          const d = e instanceof ApiError ? (e.body as { message?: string } | undefined) : undefined;
          setMsg({ ok: false, text: `Record saved, but the photo was not accepted: ${d?.message ?? (e as Error).message}. Choose another photo below.` });
          setEnrolling(saved.id);
        }
      }
      load();
    } catch (e) { setMsg({ ok: false, text: e instanceof Error ? e.message : "Failed" }); }
  };

  const editing = form?.id ? list.find((x) => x.id === form.id) : undefined;
  const confirmDo = (text: string, fn: () => Promise<unknown>, ok: string) => { if (window.confirm(text)) run(fn, ok); };

  return (
    <>
      <div className="row spread"><h2>Enrolled person registry</h2>
        <button className="primary" onClick={() => { pick(null); setForm(blank()); }}>Add person</button></div>
      <p className="muted">Fictional, consenting test participants only. Each record documents why and under whose authority the person is monitored, where, and until when. Face templates and reference photos are encrypted at rest.</p>
      {msg && <p className={msg.ok ? "notice" : "error"} role="status">{msg.text}</p>}

      {form && (
        <div className="panel form" style={{ maxWidth: 640 }}>
          <h3>{form.id ? "Edit record" : "New record"}</h3>
          <div className="two">
            <label>Person ID <input value={form.student_code} onChange={(e) => setForm({ ...form, student_code: e.target.value })} /></label>
            <label>Display name <input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></label>
          </div>
          <label>Registered (home) site <select value={form.branch_id} onChange={(e) => setForm({ ...form, branch_id: Number(e.target.value) })}>
            {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
          <label>Registered district (optional label, shown apart from camera districts)<input value={form.registered_district} maxLength={80} onChange={(e) => setForm({ ...form, registered_district: e.target.value })} /></label>
          <label>Documented reason for monitoring <textarea rows={2} value={form.monitoring_reason} onChange={(e) => setForm({ ...form, monitoring_reason: e.target.value })} placeholder="e.g. Consenting demo participant for the management presentation" /></label>
          <div className="two">
            <label>Authorization reference <input value={form.authorization_ref} onChange={(e) => setForm({ ...form, authorization_ref: e.target.value })} placeholder="e.g. consent form DEMO-C-014" /></label>
            <label>Review status <select value={form.review_status} onChange={(e) => setForm({ ...form, review_status: e.target.value })}>
              <option value="pending">Pending review</option><option value="approved">Approved</option><option value="rejected">Rejected</option></select></label>
          </div>
          <label>Consent record <select value={form.consent_status} onChange={(e) => setForm({ ...form, consent_status: e.target.value })}>
            <option value="unrecorded">Not recorded (person is not matched)</option><option value="granted">Consent granted</option><option value="withdrawn">Consent withdrawn (erases face data)</option></select></label>
          <div className="reg-date">
            <small className="muted">Taariikhda Diiwaangelinta</small>
            <b>{editing?.created_at ? fmtDate(editing.created_at) : "Waxaa si toos ah loo dejinayaa marka la kaydiyo (set automatically when saved)"}</b>
          </div>
          {(form.valid_from || form.expires_at) && (
            <p className="notice"><small>This record has an older authorisation period ({form.valid_from || "open"} to {form.expires_at || "open"}). It is kept and still enforced: the person is not matched outside it.{" "}
              <button type="button" className="ghost" onClick={() => { if (window.confirm("Remove the authorisation period? The person will then have no expiry. Consent and approval are still required. This is recorded in the audit log.")) setForm({ ...form, valid_from: "", expires_at: "" }); }}>Clear authorisation dates (no expiry)</button> then Save.</small></p>
          )}
          <div><small className="muted">Sites where this person is expected (a note only). Enrolled, eligible people are recognised at every site of the organisation; a match away from the registered site is a cross-site warning for review.</small><div className="check-list">
            {branches.map((b) => <label key={b.id}><input type="checkbox" checked={form.applicable_branch_ids.includes(b.id)}
              onChange={() => setForm({ ...form, applicable_branch_ids: toggle(form.applicable_branch_ids, b.id) })} />{b.name}</label>)}</div></div>
          {form.id ? (
            <div className="row">
              <button disabled={list.find((x) => x.id === form.id)?.consent_status !== "granted"} onClick={() => { setEnrolling(form.id!); window.scrollTo({ top: 0, behavior: "smooth" }); }}>
                Upload / replace photo...</button>
              {list.find((x) => x.id === form.id)?.consent_status !== "granted" && <small className="muted">Save with consent "granted" first.</small>}
            </div>
          ) : (
            <div>
              <label>Photo (optional) <input key={photoKey} type="file" accept="image/jpeg,image/png,image/webp" onChange={(e) => pick(e.target.files?.[0] ?? null)} /></label>
              {photoUrl && <div className="row"><img className="evidence" src={photoUrl} alt="Selected photo preview" style={{ maxHeight: 140 }} />
                <button type="button" className="ghost" onClick={() => pick(null)}>Remove photo</button></div>}
              <small className="muted">JPG, PNG or WebP, up to {maxMb} MB, ideally exactly one clear, well-lit, front-facing face. Saved only when "Consent record" is "Consent granted"; the server checks the photo and stores it encrypted.</small>
            </div>
          )}
          <p className="muted"><small>Only <b>approved</b>, enabled, in-date records are matched. Others are treated like unknown faces.</small></p>
          <div className="row"><button className="primary" onClick={save}>Save</button><button className="ghost" onClick={() => { setForm(null); pick(null); }}>Cancel</button></div>
        </div>
      )}

      {enrollingS && (
        <div className="panel">
          <div className="row spread"><h3>Enroll face: {enrollingS.student_code} {enrollingS.full_name}</h3>
            <button className="ghost" onClick={() => setEnrolling(null)}>Done</button></div>
          <p className="notice">Consent is recorded for this person{enrollingS.consent_recorded_by ? ` (by ${enrollingS.consent_recorded_by})` : ""}. Capture with the webcam or upload a JPG/PNG/WebP photo (up to {maxMb} MB; large photos are shrunk automatically); a valid photo is always kept, but for recognition it needs exactly one clear, well-lit, front-facing face. You will see a preview and can cancel before anything is saved. Stored only as an encrypted template plus an encrypted reference photo.</p>
          <PhotoStage s={enrollingS} onSaved={(ok, text) => { setMsg({ ok, text }); load(); }} />
          <div className="thumbs">{enrollingS.photo_ids.map((p) => <img key={p} src={`/api/students/${enrollingS.id}/photos/${p}`} alt="Reference" />)}</div>
        </div>
      )}

      {rulesS && <RulesPanel s={rulesS} cams={cams} onDone={load} onClose={() => setRulesFor(null)} />}

      <div className="table-wrap"><table>
        <thead><tr><th>Person ID</th><th>Name</th><th>Home site</th><th>Monitoring</th><th>Taariikhda Diiwaangelinta</th><th>Templates</th><th>Rules</th><th>Actions</th></tr></thead>
        <tbody>{list.map((s) => (
          <tr key={s.id}>
            <td>{s.student_code}<div className="thumbs">{s.photo_ids.slice(0, 1).map((p) => <img key={p} src={`/api/students/${s.id}/photos/${p}`} alt="" style={{ width: 36, height: 36 }} />)}</div></td>
            <td>{s.full_name}{s.monitoring_reason && <div><small className="muted" title={s.monitoring_reason}>{s.authorization_ref || "reason on file"}</small></div>}</td>
            <td>{s.branch.name}</td>
            <td><Badge kind={STATE_KIND[s.monitoring] ?? "muted"}>{s.monitoring}</Badge>{s.expires_at && <div><small className="muted">until {s.expires_at}</small></div>}</td>
            <td>{s.created_at ? fmtDate(s.created_at) : "-"}</td>
            <td><Badge kind={s.templates ? "online" : "muted"}>{s.templates ? `${s.templates} enrolled` : s.photo_ids.length ? "Photo stored - not ready" : "Not enrolled"}</Badge></td>
            <td>{s.rules.length || "default"}</td>
            <td className="actions">
              <button disabled={s.status !== "active" || s.consent_status !== "granted"} title={s.consent_status !== "granted" ? "Record consent first" : ""} onClick={() => setEnrolling(s.id)}>Enroll face</button>
              <button className="ghost" onClick={() => setRulesFor(s.id)}>Rules</button>
              <button className="ghost" onClick={() => setForm({ id: s.id, student_code: s.student_code, full_name: s.full_name, branch_id: s.branch.id, monitoring_reason: s.monitoring_reason,
                authorization_ref: s.authorization_ref, review_status: s.review_status, consent_status: s.consent_status, registered_district: s.registered_district ?? "", valid_from: s.valid_from ?? "", expires_at: s.expires_at ?? "", applicable_branch_ids: s.applicable_branch_ids })}>Edit</button>
              <button className="ghost" onClick={() => run(() => api(`/students/${s.id}/status`, { method: "POST", json: { status: s.status === "active" ? "inactive" : "active" } }), "Status updated.")}>
                {s.status === "active" ? "Disable" : "Enable"}</button>
              <button className="ghost" disabled={!s.templates} onClick={() => confirmDo(`Delete face templates and photos for ${s.student_code}?`, () => api(`/students/${s.id}/templates`, { method: "DELETE" }), "Biometric data deleted.")}>Delete face</button>
              <button className="danger" onClick={() => confirmDo(`Delete ${s.student_code}, their biometrics, rules and related events/alerts?`, () => api(`/students/${s.id}`, { method: "DELETE" }), "Record deleted.")}>Delete</button>
            </td>
          </tr>))}</tbody>
      </table></div>

      <div className="panel">
        <h3>Data controls</h3>
        <div className="row">
          <button className="danger" onClick={() => confirmDo("Delete ALL enrolled face templates and reference photos?", () => api("/biometrics", { method: "DELETE" }), "All biometric data deleted.")}>Delete all face data</button>
          <button className="danger" onClick={() => confirmDo("Delete ALL events and alerts (including evidence frames)?", () => api("/admin/purge-events", { method: "POST" }), "Events and alerts deleted.")}>Delete all events & alerts</button>
          <button className="danger" onClick={() => confirmDo("Wipe everything (including biometrics) and reload the fictional seed data?", () => api("/admin/reset-demo", { method: "POST" }), "Demo data reset.")}>Reset demo data</button>
        </div>
      </div>
    </>
  );
}



