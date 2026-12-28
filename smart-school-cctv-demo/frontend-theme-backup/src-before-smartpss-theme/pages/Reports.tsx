import { useState } from "react";
import { AiResult, api } from "../api";
import { FilterBar, Filters, emptyFilters, useBranches, useConfig } from "../components/ui";

export default function Reports() {
  const branches = useBranches();
  const cfg = useConfig();
  const [f, setF] = useState<Filters>(emptyFilters);
  const [out, setOut] = useState<AiResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const run = async (kind: "daily-summary" | "report") => {
    setBusy(true); setErr("");
    try {
      setOut(await api<AiResult>(`/ai/${kind}`, { method: "POST", json: { branch_id: f.branch_id ? Number(f.branch_id) : null, date_from: f.date_from || null, date_to: f.date_to || null } }));
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };

  return (
    <>
      <h2>Reports</h2>
      <p className="muted">Reports are drafted from aggregate counts only. No images, face data or student names are sent to the AI service. Drafts must be checked before use.</p>
      {cfg && !cfg.ai_configured && <p className="notice">Anthropic is not configured (no API key in .env). Template summaries are shown instead.</p>}
      <FilterBar value={f} onChange={setF} branches={branches} />
      <div className="row">
        <button className="primary" disabled={busy} onClick={() => run("daily-summary")}>Daily operations summary</button>
        <button disabled={busy} onClick={() => run("report")}>Draft management report</button>
      </div>
      {err && <p className="error">{err}</p>}
      {out && <div className={`panel ai ${out.source}`}><pre>{out.text}</pre><small>{out.source === "anthropic" ? "AI-generated draft" : "Template fallback"} - {out.note}</small></div>}
    </>
  );
}
