import { fmtTime } from "../api";
import { EvidenceInfo, evidenceCaption, UI } from "../alertText";
import { Lang } from "../lang";

/** The stored snapshot of the CAMERA frame that produced an event, or an honest "Sawir lama helin" with the reason.
 *  Never a registry profile photo, and never the live camera picture: those are separate things. */
export function EventSnapshot({ e, lang, small }: { e: { id: number; evidence_info: EvidenceInfo }; lang: Lang; small?: boolean }) {
  const cap = evidenceCaption(e.evidence_info, lang, fmtTime);
  if (cap.kind === "none") return null;
  if (cap.kind === "missing") {
    return <p className="muted snapshot-missing"><b>{cap.text}</b>{cap.detail && <> - <small>{cap.detail}</small></>}</p>;
  }
  return (
    <figure className={`snapshot snap-${cap.kind}`}>
      <img className="evidence" style={small ? { maxHeight: 90 } : undefined} src={`/api/events/${e.id}/evidence`}
        alt={`${UI.snapshot[lang]} - ${e.evidence_info.camera_code}`} />
      <figcaption>
        <small><b>{UI.snapshot[lang]}</b> - {e.evidence_info.camera_code} {e.evidence_info.camera_name}<br />
          {cap.text}<br />{cap.detail}</small>
        {!small && <><br /><a href={`/api/events/${e.id}/evidence?download=true`}><small>{UI.download[lang]}</small></a></>}
      </figcaption>
    </figure>
  );
}

