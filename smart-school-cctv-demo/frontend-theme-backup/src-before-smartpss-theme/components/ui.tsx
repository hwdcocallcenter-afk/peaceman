import { useEffect, useState } from "react";
import { AppConfig, Branch, EventRec, OUTCOME_LABEL, RecognizeResult, api, fmtTime } from "../api";
import { summarizeScan } from "../recognitionOutcome";

export const Badge = ({ kind, children }: { kind: string; children: React.ReactNode }) => (
  <span className={`badge b-${kind}`}>{children}</span>
);

export const score = (s: number | null) => (s == null ? "-" : s.toFixed(3));

export function Similarity({ s, threshold }: { s: number | null; threshold?: number }) {
  if (s == null) return <>-</>;
  return <span title="Cosine similarity of face embeddings (SFace). Not a probability.">
    similarity {s.toFixed(3)}{threshold != null && <small> / threshold {threshold}</small>}
  </span>;
}

export function useBranches() {
  const [branches, setBranches] = useState<Branch[]>([]);
  useEffect(() => { api<Branch[]>("/branches").then(setBranches).catch(() => {}); }, []);
  return branches;
}

export function useConfig() {
  const [cfg, setCfg] = useState<AppConfig | null>(null);
  useEffect(() => { api<AppConfig>("/config").then(setCfg).catch(() => {}); }, []);
  return cfg;
}

export interface Filters { branch_id: string; date_from: string; date_to: string }
export const emptyFilters: Filters = { branch_id: "", date_from: "", date_to: "" };

export function FilterBar({ value, onChange, branches }: { value: Filters; onChange: (f: Filters) => void; branches: Branch[] }) {
  return (
    <div className="filters">
      <label>Branch
        <select value={value.branch_id} onChange={(e) => onChange({ ...value, branch_id: e.target.value })}>
          <option value="">All branches</option>
          {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
        </select>
      </label>
      <label>From <input type="date" value={value.date_from} onChange={(e) => onChange({ ...value, date_from: e.target.value })} /></label>
      <label>To <input type="date" value={value.date_to} onChange={(e) => onChange({ ...value, date_to: e.target.value })} /></label>
      <button className="ghost" onClick={() => onChange(emptyFilters)}>Clear</button>
    </div>
  );
}

export function EventLine({ e }: { e: EventRec }) {
  return <>
    <Badge kind={e.outcome}>{OUTCOME_LABEL[e.outcome]}</Badge>{" "}
    {e.student ? <>provisional match {e.student.student_code}</> : e.outcome === "technical" ? "no recognition" : "no identity assigned"}
    {" "}<small>{fmtTime(e.ts)}</small>
  </>;
}

/** Why a face was not identified. Counts and reasons only: no names, photos or face data. */
function WhyUnidentified({ r }: { r: RecognizeResult }) {
  const d = r.diagnostics;
  if (!d) return null;
  const skipped = Object.entries(d.skipped_records);
  return (
    <p><small>
      {d.enrolled_templates === 0 && "No face has been enrolled yet. "}
      {d.enrolled_templates > 0 && d.eligible_templates === 0 &&
        <b>Enrolled face data exists, but none of it is eligible for matching ({skipped.map(([k, n]) => `${n} record${n > 1 ? "s" : ""}: ${k}`).join("; ")}). Fix the record in Registry (consent, approval, dates, sites). </b>}
      {d.eligible_templates > 0 && d.best_similarity != null && `Closest registered face similarity ${d.best_similarity.toFixed(3)}, below the matching threshold ${d.threshold}. `}
      {d.eligible_templates > 0 && skipped.length > 0 && `(${skipped.map(([k, n]) => `${n} skipped: ${k}`).join("; ")}) `}
    </small></p>
  );
}

export function ResultCard({ r, onClose }: { r: RecognizeResult; onClose?: () => void }) {
  const e = r.event;
  const cls = r.outcome === "normal" ? "ok" : r.outcome === "cross_branch" ? "warn" : r.outcome === "rejected" ? "muted" : "bad";
  return (
    <div className={`result ${cls}`}>
      {onClose && <button className="x ghost" onClick={onClose} aria-label="Dismiss">x</button>}
      {r.outcome === "pending" && <><h4>Possible match - confirming</h4><p>{r.message}</p><p><small>Seen in {r.tracking?.frames_matched} of {r.tracking?.frames_needed} consecutive frames. Nobody is named until the match holds.</small></p></>}
      {r.outcome === "rejected" && <><h4>{summarizeScan(r).title}</h4><p>{summarizeScan(r).detail}</p><p><small>No event recorded; nothing was identified.</small></p></>}
      {r.outcome !== "rejected" && e && <>
        <h4>{OUTCOME_LABEL[r.outcome]}{r.deduplicated && " (duplicate suppressed)"}</h4>
        {r.outcome === "technical" && <p>{e.detail} No identity was determined.</p>}
        {r.outcome === "normal" && <p>Provisional match: <b>{e.student?.student_code}</b> {e.student?.full_name} at registered branch ({e.observed_branch.name}).</p>}
        {r.outcome === "cross_branch" && <p>Provisional match: <b>{e.student?.student_code}</b> {e.student?.full_name} is registered at <b>{e.registered_branch?.name}</b> but observed at <b>{e.observed_branch.name}</b> ({e.camera.code}).</p>}
        {r.outcome === "unrecognized" && <><p>{e.detail}</p><WhyUnidentified r={r} /></>}
        {e.similarity != null && <p><Similarity s={e.similarity} threshold={r.threshold} /></p>}
        {r.deduplicated && <p><small>{(r as unknown as { message: string }).message}</small></p>}
        {r.outcome !== "technical" && <p><small>Provisional - requires review by an authorised administrator.</small></p>}
      </>}
    </div>
  );
}


