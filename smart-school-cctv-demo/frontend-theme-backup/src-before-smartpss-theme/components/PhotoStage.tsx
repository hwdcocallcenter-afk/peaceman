import { useEffect, useState } from "react";
import { ApiError, Student, api, imageForm } from "../api";
import { FaceCapture } from "./FaceCapture";
import { photoStatus } from "../photoStatus";
import { useConfig } from "./ui";

interface Check { ok: boolean; storable?: boolean; reason?: string; message?: string; checks?: Record<string, string | number> }
interface Pending { blob: Blob; url: string; check: Check | null }

/** Choose/capture a photo -> preview + full server-side validation (nothing stored) -> Confirm, Replace image or Cancel. */
export function PhotoStage({ s, onSaved }: { s: Student; onSaved: (ok: boolean, text: string) => void }) {
  const maxMb = useConfig()?.max_upload_mb ?? 20;
  const [pending, setPending] = useState<Pending | null>(null);
  const [mode, setMode] = useState<"add" | "replace">("add");
  const [busy, setBusy] = useState(false);
  const [localErr, setLocalErr] = useState("");

  const clear = () => setPending((p) => { if (p) URL.revokeObjectURL(p.url); return null; });
  useEffect(() => () => { if (pending) URL.revokeObjectURL(pending.url); }, [pending]);
  useEffect(clear, [s.id]);
  useEffect(() => { setMode(s.templates > 0 ? "replace" : "add"); }, [s.id, s.templates]);

  const stage = async (blob: Blob) => {
    setLocalErr("");
    if (blob.size > maxMb * 1024 * 1024) { setLocalErr(`File is larger than ${maxMb} MB.`); return; }
    if (!/^image\/(jpeg|png|webp)$/.test(blob.type)) { setLocalErr("Only JPG, JPEG, PNG or WebP photos are accepted."); return; }
    const url = URL.createObjectURL(blob);
    setPending((p) => { if (p) URL.revokeObjectURL(p.url); return { blob, url, check: null }; });
    try {
      const check = await api<Check>(`/students/${s.id}/photo/validate`, { method: "POST", body: imageForm(blob) });
      setPending((p) => (p && p.url === url ? { ...p, check } : p));
    } catch (e) {
      setPending((p) => (p && p.url === url ? { ...p, check: { ok: false, message: (e as Error).message } } : p));
    }
  };

  const confirm = async () => {
    if (!pending?.check?.ok && !pending?.check?.storable) return;
    setBusy(true);
    try {
      const useReplace = mode === "replace" && !!pending.check?.ok;
      const r = useReplace
        ? await api<{ templates: number; ready?: boolean; message?: string }>(`/students/${s.id}/photo`, { method: "PUT", body: imageForm(pending.blob) })
        : await api<{ templates: number; ready?: boolean; message?: string }>(`/students/${s.id}/enroll`, { method: "POST", body: imageForm(pending.blob) });
      const note = s.monitoring !== "Active" ? ` WARNING: this record is "${s.monitoring}", so it will NOT be matched by cameras until that is resolved in Edit.` : "";
      if (!useReplace && r.ready === false) { onSaved(false, `${r.message ?? "Photo stored, but not ready for recognition."} The person will not be recognised until a suitable photo is added.`); clear(); return; }
      onSaved(s.monitoring === "Active", (mode === "replace" ? `Reference photo and face template replaced for ${s.student_code}.`
        : `Face saved for ${s.student_code} (${r.templates} template${r.templates > 1 ? "s" : ""}).`) + note);
      clear();
    } catch (e) {
      const d = e instanceof ApiError ? (e.body as { message?: string } | undefined) : undefined;
      onSaved(false, `Not saved (existing data unchanged): ${d?.message ?? (e as Error).message}`);
    } finally { setBusy(false); }
  };

  if (!pending) return <>{localErr && <p className="error">{localErr}</p>}<FaceCapture onImage={stage} busy={busy} label="Capture & preview" /></>;
  const c = pending.check;
  return (
    <div className="panel">
      <h4>Preview - not saved yet</h4>
      <div className="two">
        <img className="evidence" src={pending.url} alt="Selected photo preview" style={{ maxHeight: 280 }} />
        <div>
          {!c && <p className="muted">Checking format, size, lighting, sharpness, face count and duplicates...</p>}
          {c && c.ok && <>
            <p className="notice" style={{ background: "var(--ok-bg)", color: "var(--ok)" }}><b>{photoStatus(c).label}:</b> exactly one usable face, all checks passed.</p>
            <ul className="muted">{Object.entries(c.checks ?? {}).map(([k, v]) => <li key={k}>{k.replace(/_/g, " ")}: {String(v)}</li>)}</ul>
          </>}
          {c && !c.ok && c.storable && <p className="notice" role="alert"><b>{photoStatus(c).label}</b> - not ready for recognition. {c.message} You can still save it as a photo; the person will not be recognised until a suitable photo is added.</p>}
          {c && !c.ok && !c.storable && <p className="error" role="alert"><b>Rejected:</b> {c.message}</p>}
          {c?.ok && s.templates > 0 && (
            <div className="check-list">
              <label><input type="radio" checked={mode === "replace"} onChange={() => setMode("replace")} />Replace existing photo and face template</label>
              <label><input type="radio" checked={mode === "add"} onChange={() => setMode("add")} />Add as an additional template</label>
            </div>
          )}
          {c?.ok && mode === "replace" && s.templates > 0 && <p className="muted"><small>The current photo and template are replaced only if saving succeeds; otherwise they are kept. The change is audited.</small></p>}
          {c?.ok && mode === "add" && s.templates > 0 && <p className="muted"><small>Tip: 2-3 photos of the same person with the head turned slightly left and right help recognise people while they walk. The photo must match this person's existing photos, or it is not added.</small></p>}
        </div>
      </div>
      <div className="row">
        <button className="primary" disabled={(!c?.ok && !c?.storable) || busy} onClick={confirm}>{c?.ok && mode === "replace" && s.templates > 0 ? "Confirm replacement" : c?.storable ? "Save photo (not ready for recognition)" : "Confirm and save"}</button>
        <button onClick={clear} disabled={busy}>Replace image</button>
        <button className="ghost" onClick={clear} disabled={busy}>Cancel</button>
      </div>
    </div>
  );
}

