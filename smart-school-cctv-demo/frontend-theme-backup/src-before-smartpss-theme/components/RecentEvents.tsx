import { useEffect, useState } from "react";
import { EventRec, api, fmtTime } from "../api";
import { UI } from "../alertText";
import { useLang } from "../lang";
import { Badge } from "./ui";
import { EventSnapshot } from "./EventSnapshot";

/** "Dhacdooyinkii u dambeeyey": a camera's latest events, each with its genuine snapshot or an honest "Sawir lama helin".
 *  Kept apart from the live picture above it and from any registry profile photo. */
export function RecentEvents({ cameraId, tick }: { cameraId: number; tick: number }) {
  const lang = useLang();
  const [rows, setRows] = useState<EventRec[]>([]);
  useEffect(() => { api<EventRec[]>(`/events?camera_id=${cameraId}&limit=3&real_only=true`).then(setRows).catch(() => {}); }, [cameraId, tick]);
  return (
    <div className="recent-events">
      <h4>{UI.latest[lang]}</h4>
      <p className="muted"><small>Recorded events only. A picture with no face, or with a face that is not a registered person, records no alert.</small></p>
      {!rows.length && <p className="muted"><small>{UI.none[lang]}</small></p>}
      {rows.map((e) => (
        <div key={e.id} className="recent-event" lang={lang}>
          <small>{fmtTime(e.ts)} <Badge kind={e.match_status.code === "confirmed" ? "online" : e.match_status.code === "rejected" ? "offline" : "pending"}>{e.match_status[lang]}</Badge></small>
          <p style={{ margin: ".2em 0" }}><small>{e.message[lang].headline}</small></p>
          <EventSnapshot e={e} lang={lang} small />
        </div>
      ))}
    </div>
  );
}

