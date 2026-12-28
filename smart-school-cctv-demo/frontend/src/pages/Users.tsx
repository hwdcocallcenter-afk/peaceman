import { useEffect, useState } from "react";
import { api } from "../api";
import { roleAccess } from "../adminViews";

/** Users of this organisation and what each role may open. Read-only: the server lists users (email only) but has no route to invite, edit or disable them yet. */
export default function Users({ nav, me }: { nav: [string, string, boolean, string][]; me: string }) {
  const [users, setUsers] = useState<{ id: number; email: string }[] | null>(null);
  const [err, setErr] = useState("");
  const load = () => api<{ id: number; email: string }[]>("/officers/users").then((u) => { setUsers(u); setErr(""); }).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); }, []);
  const access = roleAccess(nav);
  return (
    <div className="np">
      <header className="np-head"><div><h2>Users &amp; Roles</h2><p className="muted">Who can sign in to this organisation, and what each role can open. The server enforces these rules on every request.</p></div><button onClick={load}>Refresh</button></header>
      <p className="np-note">Inviting, disabling or changing users, custom roles and per-site access need new server functions that have not been approved yet. Today accounts come from the server configuration.</p>
      {err && <p className="error" role="alert">Users could not be loaded: {err}</p>}
      <section className="panel"><h3>Users ({users ? users.length : "-"})</h3>
        <div className="table-wrap"><table><thead><tr><th>#</th><th>User</th><th></th></tr></thead><tbody>
          {users === null && !err && <tr><td colSpan={3} className="muted">Loading...</td></tr>}
          {users?.map((u) => <tr key={u.id}><td>{u.id}</td><td>{u.email}</td><td>{u.email === me ? <span className="np-chip info">You</span> : null}</td></tr>)}
          {users !== null && !users.length && <tr><td colSpan={3} className="muted">No users.</td></tr>}
        </tbody></table></div>
        <p className="muted np-small">The list shows sign-in names only. Role, two-step verification and last sign-in are not returned by the server.</p>
      </section>
      <section className="panel"><h3>Roles and pages</h3>
        <p className="muted">Two roles exist: <b>Administrator</b> (organisation admin) and <b>Reviewer</b>. Pages marked administrator-only are hidden from reviewers and refused by the server.</p>
        <div className="table-wrap"><table><thead><tr><th>Page</th><th>Administrator</th><th>Reviewer</th></tr></thead><tbody>
          {access.map((a) => <tr key={a.page}><td>{a.label}</td><td><span className="np-chip ok">Allowed</span></td><td>{a.reviewer ? <span className="np-chip ok">Allowed</span> : <span className="np-chip mut">No access</span>}</td></tr>)}
        </tbody></table></div>
      </section>
    </div>
  );
}
