import { useCallback, useEffect, useState } from "react";
import { Camera, EventRec, OUTCOME_LABEL, api, fmtTime, qs } from "../api";
import { Badge, FilterBar, Filters, Similarity, emptyFilters, useBranches } from "../components/ui";

const PAGE = 25;

export default function History({ tick }: { tick: number }) {
  const branches = useBranches();
  const [f, setF] = useState<Filters>(emptyFilters);
  const [q, setQ] = useState("");
  const [outcome, setOutcome] = useState("");
  const [cameraId, setCameraId] = useState("");
  const [alertStatus, setAlertStatus] = useState("");
  const [cams, setCams] = useState<Camera[]>([]);
  const [rows, setRows] = useState<EventRec[]>([]);
  const [offset, setOffset] = useState(0);
  const [sel, setSel] = useState<EventRec | null>(null);

  useEffect(() => { api<Camera[]>("/cameras").then(setCams).catch(() => {}); }, []);
  useEffect(() => { setOffset(0); }, [f, q, outcome, cameraId, alertStatus]);
  const load = useCallback(() => {
    api<EventRec[]>(`/events${qs({ ...f, q, outcome, camera_id: cameraId, alert_status: alertStatus, limit: PAGE, offset })}`).then(setRows).catch(() => {});
  }, [f, q, outcome, cameraId, alertStatus, offset]);
  useEffect(() => { load(); }, [load, tick]);

  return (
    <>
      <h2>Recognition history</h2>
      <p className="muted">Every recognition event is stored. Search by person ID or name, camera, outcome, review status and date.</p>
      <FilterBar value={f} onChange={setF} branches={branches} />
      <div className="filters">
        <label>Search person / camera<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. DEMO-1001, Ava, CAM-02" /></label>
        <label>Outcome<select value={outcome} onChange={(e) => setOutcome(e.target.value)}><option value="">All</option>
          {Object.entries(OUTCOME_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <label>Camera<select value={cameraId} onChange={(e) => setCameraId(e.target.value)}><option value="">All</option>
          {cams.map((c) => <option key={c.id} value={c.id}>{c.code} {c.name}</option>)}</select></label>
        <label>Review status<select value={alertStatus} onChange={(e) => setAlertStatus(e.target.value)}><option value="">All</option>
          {["pending", "acknowledged", "reviewed", "confirmed", "dismissed", "escalated", "resolved", "false_positive"].map((s) => <option key={s}>{s}</option>)}</select></label>
      </div>
      <div className="split">
        <div>
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Outcome</th><th>Person</th><th>Camera / site</th><th>Score</th><th>Review</th></tr></thead>
            <tbody>
              {rows.map((e) => (
                <tr key={e.id} className={sel?.id === e.id ? "sel" : ""} tabIndex={0} onClick={() => setSel(e)} onKeyDown={(k) => k.key === "Enter" && setSel(e)}>
                  <td>{fmtTime(e.ts)}</td><td><Badge kind={e.outcome}>{OUTCOME_LABEL[e.outcome]}</Badge></td>
                  <td>{e.student ? `${e.student.full_name} (${e.student.student_code})` : "-"}</td>
                  <td>{e.camera.code}{e.camera.district && ` (${e.camera.district})`} / {e.observed_branch.name}</td><td><Similarity s={e.similarity} /></td>
                  <td>{e.alert ? <Badge kind={e.alert.status}>{e.alert.status}</Badge> : e.input_source === "sample" ? <Badge kind="muted">sample</Badge> : "-"}</td>
                </tr>))}
              {!rows.length && <tr><td colSpan={6}>No matching events.</td></tr>}
            </tbody>
          </table></div>
          <div className="row" style={{ marginTop: 8 }}>
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
            <button disabled={rows.length < PAGE} onClick={() => setOffset(offset + PAGE)}>Next</button>
            <small className="muted">Rows {rows.length ? offset + 1 : 0}-{offset + rows.length}</small>
          </div>
        </div>
        {sel ? (
          <div className="panel detail">
            <h3>Event #{sel.id} <Badge kind={sel.outcome}>{OUTCOME_LABEL[sel.outcome]}</Badge></h3>
            <dl>
              <dt>Person</dt><dd>{sel.student ? `${sel.student.full_name} (${sel.student.student_code})` : "Not identified"}</dd>
              <dt>Registered site</dt><dd>{sel.registered_branch?.name ?? "-"}</dd>
              <dt>Camera / site</dt><dd>{sel.camera.code} {sel.camera.name} / {sel.observed_branch.name}{sel.camera.district && ` - district ${sel.camera.district} (configured)`}</dd>
              <dt>Time</dt><dd>{fmtTime(sel.ts)}</dd>
              <dt>Match score</dt><dd><Similarity s={sel.similarity} /></dd>
              <dt>Rule</dt><dd>{sel.rule_name ?? "-"}</dd>
              <dt>Source</dt><dd>{sel.input_source}</dd>
              <dt>Detail</dt><dd>{sel.detail}</dd>
            </dl>
            {sel.has_evidence && <img className="evidence" src={`/api/events/${sel.id}/evidence`} alt="Evidence frame" />}
          </div>
        ) : <div className="panel muted">Select an event for details.</div>}
      </div>
    </>
  );
}

