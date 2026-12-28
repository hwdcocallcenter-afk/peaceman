import { useCallback, useEffect, useMemo, useState } from "react";
import { describeAlert } from "../alertView";
import { AiResult, AlertRec, Camera, Student, api, cameraLabel, fmtDate, fmtTime, getDisplayTimezone, qs } from "../api";
import { EventSnapshot } from "../components/EventSnapshot";
import { Icon, IconName } from "../components/icons";
import { UI, evidenceCaption } from "../alertText";
import { useLang } from "../lang";
import { Badge, Filters, Similarity, emptyFilters, useBranches, useConfig } from "../components/ui";
import { PAGE_SIZES, countText, matchesSearch, pageButtons, paginate, resolveSelection, searchText, statusText, statusTone, summaryCounts } from "../alertCenterView";

interface Delivery { recipient: string; channel: string; status: string; detail: string; ts: string }

/** What was actually done to notify people about this alert. Never shows phone numbers. */
function Deliveries({ alertId }: { alertId: number }) {
  const [d, setD] = useState<{ sms_configured: boolean; deliveries: Delivery[] } | null>(null);
  useEffect(() => { api<{ sms_configured: boolean; deliveries: Delivery[] }>(`/alerts/${alertId}/notifications`).then(setD).catch(() => setD(null)); }, [alertId]);
  if (!d) return null;
  return (
    <div>
      <h4>Notifications</h4>
      {!d.deliveries.length && <p className="muted"><small>No notification was sent for this alert (no eligible recipient, or not an identity match).</small></p>}
      {d.deliveries.map((x, i) => (
        <p key={i}><Badge kind={x.status === "sent" ? "online" : x.status === "failed" ? "offline" : "muted"}>{x.status}</Badge>{" "}
          {x.recipient} ({x.channel}) <small className="muted">{x.detail} - {fmtTime(x.ts)}</small></p>
      ))}
      {!d.sms_configured && d.deliveries.length > 0 && !d.deliveries.some((x) => x.status === "sent") && <p className="muted"><small>SMS is not configured, so no text message was sent. The alert is visible on this dashboard only.</small></p>}
    </div>
  );
}

const KIND = { recognition: "Registered person recognised", cross_branch: "Cross-site warning", rule_match: "Rule triggered", unrecognized: "Unidentified face (no match)" } as Record<string, string>;

function StatusPill({ s }: { s: string }) {
  return <span className={`ac-status ac-${statusTone(s)}`}>{statusText(s)}</span>;
}

function Fact({ icon, label, children }: { icon: IconName; label: string; children: React.ReactNode }) {
  return <div className="ac-fact"><span className="ac-fact-ic" aria-hidden="true"><Icon name={icon} size={16} /></span><span className="ac-fact-l">{label}:</span><span className="ac-fact-v">{children}</span></div>;
}

function Detail({ a, onDone, onInvestigate }: { a: AlertRec; onDone: () => void; onInvestigate?: () => void }) {
  const cfg = useConfig();
  const [notes, setNotes] = useState(a.notes);
  const [ai, setAi] = useState<AiResult | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  const [err, setErr] = useState("");
  const [more, setMore] = useState(false);
  useEffect(() => { setNotes(a.notes); setAi(null); setErr(""); setMore(false); }, [a.id, a.notes]);
  const e = a.event;
  const v = describeAlert(a, fmtTime);
  const lang = useLang();
  const msg = e.message[lang];
  const noEvidence = evidenceCaption(e.evidence_info, lang, fmtTime).kind === "none";

  const act = async (action: string) => {
    setErr("");
    try { await api(`/alerts/${a.id}/review`, { method: "POST", json: { action, notes } }); onDone(); }
    catch (x) { setErr((x as Error).message); }
  };
  const askAi = async (mode: "summary" | "explain") => {
    setAiBusy(true);
    try { setAi(await api<AiResult>(`/ai/alerts/${a.id}`, { method: "POST", json: { mode } })); }
    catch (x) { setErr((x as Error).message); } finally { setAiBusy(false); }
  };

  return (
    <aside className="ac-detail" aria-label={`Alert ${a.id} details`}>
      <div className="ac-detail-head"><h3>Alert details</h3><StatusPill s={a.status} /></div>
      <div className="ac-facts">
        <Fact icon="calendar" label="Date & time">{fmtTime(e.ts)}</Fact>
        <Fact icon="alert" label="Type">{KIND[a.kind]}{e.priority === "high" && <> <Badge kind="escalated">PRIORITY</Badge></>}</Fact>
        <Fact icon="users" label="Person">{v.registered ? `${v.registered.name} (${v.registered.id})` : "No registered person named"}</Fact>
        <Fact icon="sitemap" label="Registered site">{v.registered ? v.registered.site : "-"}</Fact>
        <Fact icon="video" label="Camera">{v.observed.camera}</Fact>
        <Fact icon="sitemap" label="District / Site">{v.observed.district} / {v.observed.site}{v.crossSite && <> <Badge kind="cross_branch">different from registered site</Badge></>}</Fact>
        <Fact icon="gauge" label="Score">{v.score ? <Similarity s={e.similarity} threshold={cfg?.similarity_threshold} /> : "-"}</Fact>
      </div>

      <h4 className="ac-h">Evidence (camera snapshot)</h4>
      {noEvidence
        ? <div className="ac-empty"><Icon name="image" size={22} /><b>No evidence snapshot</b><small>No camera picture was stored for this alert. Nothing is shown in its place.</small></div>
        : <EventSnapshot e={e} lang={lang} />}

      <label className="ac-notes">{UI.reasonLabel[lang]}<textarea rows={2} value={notes} onChange={(x) => setNotes(x.target.value)} /></label>
      <div className="ac-actions">
        <button className="ac-btn ac-ok" onClick={() => act("reviewed")}><Icon name="check" size={16} /> Mark reviewed</button>
        <button className="ac-btn ac-inv" onClick={onInvestigate} disabled={!onInvestigate} title="Opens Person history, where this person's sightings can be searched"><Icon name="search" size={16} /> Open Investigation</button>
        <button className="ac-btn ac-more" aria-label="More actions" aria-expanded={more} onClick={() => setMore(!more)}><Icon name="more" size={18} /></button>
      </div>
      {more && <div className="ac-actions ac-actions-more" role="group" aria-label="More review actions">
        <button onClick={() => act("acknowledge")}>Acknowledge</button>
        <button className="primary" onClick={() => act("confirm")}>{UI.confirm[lang]}</button>
        <button className="danger" onClick={() => act("false_positive")}>{UI.reject[lang]}</button>
        <button className="ghost" onClick={() => act("dismiss")}>Dismiss</button>
        <button className="danger" onClick={() => act("escalate")}>Escalate</button>
        <button onClick={() => act("resolve")}>Resolve</button>
      </div>}
      {err && <p className="error" role="alert">{err}</p>}

      <details className="ac-more-details" open>
        <summary>Full alert information</summary>
        <h3 className="ac-title">Alert #{a.id} <Badge kind={a.kind}>{KIND[a.kind]}</Badge></h3>
        <div className={v.status === "confirmed" ? "notice ok-note" : "notice"} role="status" lang={lang}>
          <p style={{ margin: 0 }}><b>{msg.headline}</b></p>
          {msg.status && msg.status !== msg.headline && <p style={{ margin: ".3em 0 0" }}>{msg.status}</p>}
          {msg.cross_site && <p style={{ margin: ".3em 0 0" }}><b>{msg.cross_site}</b></p>}
          <p style={{ margin: ".3em 0 0" }}><small>{UI.status[lang]}: <Badge kind={e.match_status.code === "confirmed" ? "online" : e.match_status.code === "rejected" ? "offline" : "pending"}>{e.match_status[lang]}</Badge></small></p>
        </div>
        <h4>{UI.registered[lang]}</h4>
        {v.registered ? (
          <dl>
            <dt>Full name</dt><dd>{v.registered.name}</dd>
            <dt>Registry ID</dt><dd>{v.registered.id}</dd>
            {v.registered.registeredAt && <><dt>Taariikhda Diiwaangelinta</dt><dd>{fmtDate(v.registered.registeredAt)} <small className="muted">(not the detection time)</small></dd></>}
            <dt>Registered site</dt><dd>{v.registered.site}</dd>
            <dt>Registered district</dt><dd>{v.registered.district}</dd>
          </dl>
        ) : <p className="muted">{lang === "so" ? "Qof diiwaangashan lama magacaabin: wejiga si ku filan looma aqoonsan." : "No registered person is named: the face was not matched reliably."}</p>}
        {msg.registered && <p><small>{msg.registered}</small></p>}
        <h4>{UI.seen[lang]}</h4>
        <p><small>{msg.location}<br />{msg.time}</small></p>
        <dl>
          <dt>Camera</dt><dd>{v.observed.camera}</dd>
          <dt>Camera district</dt><dd>{v.observed.district} <small className="muted">(configured label, not verified)</small></dd>
          <dt>Site</dt><dd>{v.observed.site}{v.crossSite && <> <Badge kind="cross_branch">different from registered site</Badge></>}</dd>
          <dt>Time</dt><dd>{v.observed.time} <small className="muted">({getDisplayTimezone()})</small></dd>
          {v.score && <><dt>Match score</dt><dd><Similarity s={e.similarity} threshold={cfg?.similarity_threshold} /> <small className="muted">(a model score, not proof)</small></dd></>}
          {v.rule && <><dt>Rule triggered</dt><dd>{v.rule}</dd></>}
          <dt>Source</dt><dd>{e.input_source === "sample" ? "Sample data (not a real detection)" : e.input_source}</dd>
          <dt>Reviewed by</dt><dd>{a.reviewer ? `${a.reviewer} at ${fmtTime(a.reviewed_at!)}` : "-"}</dd>
        </dl>
        <Deliveries alertId={a.id} />
        <h4>AI assistance</h4>
        <div className="row">
          <button disabled={aiBusy} onClick={() => askAi("summary")}>Summarize incident</button>
          <button disabled={aiBusy} onClick={() => askAi("explain")}>Explain context</button>
        </div>
        {ai && <div className={`ai ${ai.source}`}><p>{ai.text}</p><small>{ai.source === "anthropic" ? "AI-generated" : "Template fallback"} - {ai.note}</small></div>}
      </details>
    </aside>
  );
}

function SummaryCard({ icon, tone, value, label, hint }: { icon: IconName; tone: string; value: string; label: string; hint: string }) {
  return (
    <div className={`ac-card ac-card-${tone}`} title={hint}>
      <span className="ac-card-ic" aria-hidden="true"><Icon name={icon} size={22} /></span>
      <div><b>{value}</b><small>{label}</small></div>
    </div>
  );
}

export default function Alerts({ tick, onInvestigate }: { tick: number; onInvestigate?: () => void }) {
  const branches = useBranches();
  const lang = useLang();
  const [f, setF] = useState<Filters>(emptyFilters);
  const [status, setStatus] = useState("");
  const [cameraId, setCameraId] = useState("");
  const [district, setDistrict] = useState("");
  const [personId, setPersonId] = useState("");
  const [kind, setKind] = useState("");
  const [search, setSearch] = useState("");
  const [size, setSize] = useState<number>(10);
  const [page, setPage] = useState(1);
  const [cams, setCams] = useState<Camera[]>([]);
  const [people, setPeople] = useState<Student[]>([]);
  const [loadErr, setLoadErr] = useState("");
  useEffect(() => { api<Camera[]>("/cameras").then(setCams).catch(() => {}); api<Student[]>("/students").then(setPeople).catch(() => {}); }, []);
  const districts = [...new Set(cams.map((c) => c.district).filter(Boolean))] as string[];
  const [list, setList] = useState<AlertRec[]>([]);
  const [scope, setScope] = useState<AlertRec[]>([]);  // the same filters but any status: what the summary cards count
  const [sel, setSel] = useState<number | null>(null);
  const load = useCallback(() => {
    const base = { ...f, camera_id: cameraId, district, student_id: personId, kind };
    api<AlertRec[]>(`/alerts${qs({ ...base, status })}`).then((r) => { setList(r); setLoadErr(""); if (!status) setScope(r); })
      .catch((e) => setLoadErr(e instanceof Error ? e.message : "The alerts could not be loaded."));
    if (status) api<AlertRec[]>(`/alerts${qs(base)}`).then(setScope).catch(() => {});
  }, [f, status, cameraId, district, personId, kind]);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load, tick]);

  const shown = useMemo(() => (search.trim() ? list.filter((a) => matchesSearch(searchText(a, KIND[a.kind] ?? a.kind, a.event.message[lang].headline), search)) : list), [list, search, lang]);
  const pager = paginate(shown, page, size);
  useEffect(() => { setPage(1); }, [f, status, cameraId, district, personId, kind, search, size]);
  const activeId = resolveSelection(sel, pager.items.map((a) => a.id));  // the first displayed alert unless the user picked one that is still displayed
  useEffect(() => { if (activeId !== sel) setSel(activeId); }, [activeId, sel]);
  const selected = pager.items.find((a) => a.id === activeId);
  const sum = summaryCounts(scope);
  const clear = () => { setStatus(""); setKind(""); setCameraId(""); setDistrict(""); setPersonId(""); setSearch(""); setF(emptyFilters); };

  return (
    <div className="alertcenter">
      <div className="ac-top">
        <div className="ac-title-block">
          <span className="ac-title-ic" aria-hidden="true"><Icon name="bell" size={28} /></span>
          <div><h2>Alert Center</h2><p>Review and manage detection alerts from all cameras</p></div>
        </div>
        <div className="ac-cards" aria-label="Alert summary">
          <SummaryCard icon="alert" tone="pending" value={countText(sum.pending, sum.total)} label="Pending" hint="Alerts nobody has taken up yet" />
          <SummaryCard icon="refresh" tone="review" value={countText(sum.inReview, sum.total)} label="In review" hint="Acknowledged or escalated, not yet closed" />
          <SummaryCard icon="check" tone="done" value={countText(sum.reviewed, sum.total)} label="Reviewed" hint="Reviewed, confirmed, dismissed, resolved or marked false positive" />
          <SummaryCard icon="video" tone="cams" value={String(cams.length)} label="Cameras" hint="Camera channels configured" />
        </div>
      </div>

      <div className="ac-filters" role="search" aria-label="Alert filters">
        <label>Branch<select value={f.branch_id} onChange={(e) => setF({ ...f, branch_id: e.target.value })}><option value="">All branches</option>
          {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
        <label>From<input type="date" value={f.date_from} onChange={(e) => setF({ ...f, date_from: e.target.value })} /></label>
        <label>To<input type="date" value={f.date_to} onChange={(e) => setF({ ...f, date_to: e.target.value })} /></label>
        <label>Status<select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All</option>
          {["pending", "acknowledged", "reviewed", "confirmed", "dismissed", "escalated", "resolved", "false_positive"].map((s) => <option key={s} value={s}>{statusText(s)}</option>)}
        </select></label>
        <label>Alert type<select value={kind} onChange={(e) => setKind(e.target.value)}><option value="">All</option>
          {Object.entries(KIND).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <label>Camera<select value={cameraId} onChange={(e) => setCameraId(e.target.value)}><option value="">All</option>
          {cams.map((c) => <option key={c.id} value={c.id}>{cameraLabel(c)}</option>)}</select></label>
        <label>District<select value={district} onChange={(e) => setDistrict(e.target.value)}><option value="">All</option>
          {districts.map((d) => <option key={d}>{d}</option>)}</select></label>
        <label>Registered person<select value={personId} onChange={(e) => setPersonId(e.target.value)}><option value="">Anyone</option>
          {people.map((p) => <option key={p.id} value={p.id}>{p.full_name} ({p.student_code})</option>)}</select></label>
        <button className="ac-clear" onClick={clear}>Clear all</button>
      </div>

      {loadErr && <p className="error" role="alert">The alerts could not be loaded: {loadErr}</p>}
      <div className="ac-main">
        <section className="ac-list" aria-label="Alerts">
          <div className="ac-listbar">
            <label className="ac-search"><span className="sr-only">Search alerts</span><Icon name="search" size={16} />
              <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search alerts (message, person, camera, site...)" /></label>
            <span className="ac-count" aria-live="polite">{shown.length} alert{shown.length === 1 ? "" : "s"}</span>
          </div>
          <div className="table-wrap ac-table"><table>
            <thead><tr><th>Date and time</th><th>Fariin / Message</th><th>Type</th><th>Person</th><th>Registered site</th><th>Camera / district / site</th><th>Score</th><th>Status</th></tr></thead>
            <tbody>{pager.items.map((a) => (
              <tr key={a.id} className={a.id === activeId ? "sel" : ""} aria-selected={a.id === activeId} onClick={() => setSel(a.id)} tabIndex={0} onKeyDown={(k) => k.key === "Enter" && setSel(a.id)}>
                <td className="ac-when">{fmtTime(a.event.ts)}</td>
                <td className="ac-msg"><small>{a.event.message[lang].headline}</small></td>
                <td>{a.event.priority === "high" && <Badge kind="escalated">PRIORITY</Badge>} <span className="ac-kind"><Icon name="alert" size={14} />{KIND[a.kind]}</span> {a.event.input_source === "sample" && <Badge kind="muted">sample data</Badge>}</td>
                <td className="ac-person">{a.event.student ? `${a.event.student.full_name} (${a.event.student.student_code})` : "-"}</td>
                <td className="ac-site">{a.event.registered_branch?.name ?? "-"}</td>
                <td className="ac-cam"><Icon name="video" size={14} /> {a.event.camera.code} {a.event.camera.name}{a.event.camera.district && ` - ${a.event.camera.district}`} / {a.event.observed_branch.name}</td>
                <td className="ac-score"><Similarity s={a.event.similarity} /></td>
                <td><StatusPill s={a.status} /></td>
              </tr>))}
              {!shown.length && <tr><td colSpan={8} className="ac-none">{list.length ? "No alerts match the search." : "No alerts match."}</td></tr>}</tbody>
          </table></div>
          <div className="ac-pager">
            <label className="ac-size">Show
              <select value={size} onChange={(e) => setSize(Number(e.target.value))} aria-label="Alerts per page">{PAGE_SIZES.map((n) => <option key={n} value={n}>{n}</option>)}</select> per page</label>
            <span className="ac-range muted">{pager.from}-{pager.to} of {pager.total}</span>
            <nav className="ac-pages" aria-label="Pages">
              <button aria-label="Previous page" disabled={pager.page <= 1} onClick={() => setPage(pager.page - 1)}><Icon name="left" size={16} /></button>
              {pageButtons(pager.page, pager.pages).map((n, i) => n === null ? <span key={`g${i}`} className="ac-gap">...</span>
                : <button key={n} className={n === pager.page ? "on" : ""} aria-current={n === pager.page ? "page" : undefined} onClick={() => setPage(n)}>{n}</button>)}
              <button aria-label="Next page" disabled={pager.page >= pager.pages} onClick={() => setPage(pager.page + 1)}><Icon name="right" size={16} /></button>
            </nav>
          </div>
        </section>
        {selected ? <Detail a={selected} onDone={load} onInvestigate={onInvestigate} /> : <aside className="ac-detail ac-detail-empty"><Icon name="bell" size={28} /><b>Select an alert</b><small>Choose a row to see its details, evidence and review actions.</small></aside>}
      </div>
    </div>
  );
}
