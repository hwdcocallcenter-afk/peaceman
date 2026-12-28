import { fmtTime } from "../api";
import { AlertNotice } from "../alertNotice";
import { Icon } from "./icons";

/** Red, pulsing notice for each new alert about a registered person. It stays until dismissed, so it cannot be missed. */
export function AlertBanners({ notices, onDismiss, onDismissAll, onOpen }: {
  notices: AlertNotice[]; onDismiss: (id: number) => void; onDismissAll: () => void; onOpen: () => void;
}) {
  if (!notices.length) return null;
  return (
    <div className="alert-stack" role="region" aria-label="New alerts" aria-live="assertive">
      {notices.map((n) => (
        <div key={n.id} className={`alert-pop sev-${n.severity}`} role="alert">
          <div className="ap-head">
            <span className="ap-dot" aria-hidden="true" /><b>NEW ALERT</b><span className="ap-sev">{n.severity.toUpperCase()}</span>
            <button className="ap-x" onClick={() => onDismiss(n.id)} aria-label={`Dismiss alert ${n.id}`}>&times;</button>
          </div>
          <div className="ap-title"><Icon name="alert" size={20} />{n.title}</div>
          <dl className="ap-dl">
            <dt>Camera</dt><dd>{n.camera}</dd>
            <dt>Site</dt><dd>{n.site}</dd>
            <dt>Time</dt><dd>{fmtTime(n.ts)}</dd>
          </dl>
          <p className="ap-note">A candidate match, not proof of identity. A person must verify it.</p>
          <div className="row">
            <button className="ap-open" onClick={() => { onOpen(); onDismiss(n.id); }}>Open alerts</button>
            {notices.length > 1 && <button className="ap-all" onClick={onDismissAll}>Dismiss all ({notices.length})</button>}
          </div>
        </div>
      ))}
    </div>
  );
}
