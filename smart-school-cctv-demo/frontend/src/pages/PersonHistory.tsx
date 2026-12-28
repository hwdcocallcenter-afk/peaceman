import { useCallback, useEffect, useMemo, useState } from "react";
import { Camera, PersonHistory as PH, Sighting, Student, api, cameraLabel, fullTime, qs } from "../api";
import { Badge, Similarity, useBranches } from "../components/ui";
import { EventSnapshot } from "../components/EventSnapshot";
import { useLang } from "../lang";

const VERIFY: Record<Sighting["verification"], [string, string]> = {
  provisional: ["Provisional - needs human verification", "pending"],
  confirmed: ["Confirmed by an authorised reviewer", "online"],
  rejected: ["Rejected by a reviewer", "offline"],
};

export default function PersonHistory() {
  const branches = useBranches();
  const lang = useLang();
  const [people, setPeople] = useState<Student[]>([]);
  const [cams, setCams] = useState<Camera[]>([]);
  const [personId, setPersonId] = useState("");
  const [q, setQ] = useState("");
  const [district, setDistrict] = useState("");
  const [cameraId, setCameraId] = useState("");
  const [branchId, setBranchId] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [order, setOrder] = useState<"asc" | "desc">("asc");
  const [data, setData] = useState<PH | null>(null);
  const [sel, setSel] = useState<Sighting | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    api<Student[]>("/students").then(setPeople).catch(() => {});
    api<Camera[]>("/cameras").then(setCams).catch(() => {});
  }, []);
  const districts = useMemo(() => [...new Set(cams.map((c) => c.district).filter(Boolean))] as string[], [cams]);

  const search = useCallback(() => {
    api<PH>(`/person-history${qs({ student_id: personId, q, district, camera_id: cameraId, branch_id: branchId, date_from: from, date_to: to, order, limit: 200 })}`)
      .then((d) => { setData(d); setErr(""); setSel(null); }).catch((e) => setErr(e.message));
  }, [personId, q, district, cameraId, branchId, from, to, order]);
  useEffect(() => { search(); }, [search]);

  return (
    <>
      <h2>Person history</h2>
      <p className="notice">Administrators only; every search is recorded in the audit log. Each entry is a <b>provisional match candidate</b> that needs human verification: not proof of identity, location or wrongdoing. District names are <b>configured labels</b>, not verified locations.</p>
      <div className="filters">
        <label>Registered person<select value={personId} onChange={(e) => setPersonId(e.target.value)}>
          <option value="">Anyone eligible</option>{people.map((p) => <option key={p.id} value={p.id}>{p.full_name} ({p.student_code})</option>)}</select></label>
        <label>Name or ID contains<input value={q} onChange={(e) => setQ(e.target.value)} /></label>
        <label>District<select value={district} onChange={(e) => setDistrict(e.target.value)}><option value="">All</option>
          {districts.map((d) => <option key={d}>{d}</option>)}</select></label>
        <label>Camera<select value={cameraId} onChange={(e) => setCameraId(e.target.value)}><option value="">All</option>
          {cams.map((c) => <option key={c.id} value={c.id}>{cameraLabel(c)}</option>)}</select></label>
        <label>Site<select value={branchId} onChange={(e) => setBranchId(e.target.value)}><option value="">All</option>
          {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
        <label>From<input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label>To<input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <label>Order<select value={order} onChange={(e) => setOrder(e.target.value as "asc" | "desc")}>
          <option value="asc">Oldest first</option><option value="desc">Newest first</option></select></label>
      </div>
      {err && <p className="error">{err}</p>}
      {data?.restricted && <p className="notice" role="alert">History is not available for this person right now: <b>{data.restricted}</b>. History is only shown while consent is granted and the record is approved, active and in date.</p>}
      {data && <p className="muted"><small>{data.count} sighting{data.count === 1 ? "" : "s"} from stored live recognition events. Times are shown in your local time with the UTC value. {data.sources.note}</small></p>}
      <div className="split">
        <div className="table-wrap"><table>
          <thead><tr><th>Date and time</th><th>Person</th><th>Camera / district</th><th>Site</th><th>Match</th><th>Score</th></tr></thead>
          <tbody>
            {data?.items.map((s) => (
              <tr key={s.event_id} className={sel?.event_id === s.event_id ? "sel" : ""} tabIndex={0} onClick={() => setSel(s)} onKeyDown={(k) => k.key === "Enter" && setSel(s)}>
                <td>{fullTime(s.ts)}</td>
                <td>{s.person ? `${s.person.full_name} (${s.person.student_code})` : "-"}</td>
                <td>{cameraLabel(s.camera)}</td><td>{s.site.name}</td>
                <td><Badge kind={VERIFY[s.verification][1]}>{s.verification}</Badge></td>
                <td><Similarity s={s.similarity} /></td>
              </tr>
            ))}
            {data && !data.items.length && !data.restricted && <tr><td colSpan={6}>No eligible sightings match these filters.</td></tr>}
          </tbody>
        </table></div>
        {sel ? (
          <div className="panel detail">
            <h3>Sighting #{sel.event_id}</h3>
            <dl>
              <dt>Registered person</dt><dd>{sel.person ? `${sel.person.full_name} (${sel.person.student_code})` : "-"}</dd>
              <dt>Registered district</dt><dd>{sel.person?.registered_district ?? "not recorded"}</dd>
              <dt>Registered site</dt><dd>{sel.registered_site?.name ?? "not recorded"}</dd>
              <dt>Seen by camera</dt><dd>{sel.camera.code} {sel.camera.name}</dd>
              <dt>District</dt><dd>{sel.camera.district ?? "not set"} <small className="muted">(configured label, not verified)</small></dd>
              <dt>Site seen at</dt><dd>{sel.site.name}{sel.registered_site && sel.registered_site.id !== sel.site.id && <> <Badge kind="cross_branch">different from registered site</Badge></>}</dd>
              <dt>Date and time</dt><dd>{fullTime(sel.ts)}</dd>
              <dt>Status</dt><dd><Badge kind={VERIFY[sel.verification][1]}>{VERIFY[sel.verification][0]}</Badge>
                {sel.verified_by && <><br /><small className="muted">by {sel.verified_by}{sel.verified_at && `, ${fullTime(sel.verified_at)}`}</small></>}</dd>
              <dt>Similarity</dt><dd><Similarity s={sel.similarity} /> <small className="muted">(a model score, not a probability)</small></dd>
              {sel.rule_name && <><dt>Rule</dt><dd>{sel.rule_name}</dd></>}
            </dl>
            <p lang={lang}><b>{sel.message[lang].headline}</b><br /><small>{sel.message[lang].time}</small></p>
            <EventSnapshot e={{ id: sel.event_id, evidence_info: sel.evidence_info }} lang={lang} />
            <p className="muted"><small>Confirmation happens on the alert. Nothing here should lead to action before a person has verified it.</small></p>
          </div>
        ) : <div className="panel muted">Select a sighting for details.</div>}
      </div>
      {data && !data.sources.recorded_video_search && <p className="muted"><small>Video search is not available: no camera recordings are kept or analysed, so past footage cannot be searched.</small></p>}
    </>
  );
}


