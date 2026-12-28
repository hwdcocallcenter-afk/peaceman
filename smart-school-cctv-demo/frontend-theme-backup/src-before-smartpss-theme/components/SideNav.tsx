import { useState } from "react";
import { Icon, IconName } from "./icons";

/** The main menu in the Smart CCTV layout: one flat list of main sections and three expandable groups. It only arranges the entries it is given (already
 *  filtered by the user's role in App.tsx), so no page becomes reachable that was not before, and none is lost. */
interface Entry { key: string; label: string; icon: IconName }
const TOP_BEFORE = ["dashboard", "live", "playback", "cameras"];
const TOP_AFTER = ["health", "students", "reports"];
const SHOWN: Record<string, { label: string; icon: IconName }> = {
  dashboard: { label: "Dashboard", icon: "home" }, live: { label: "Live View", icon: "video" }, playback: { label: "Playback", icon: "play" }, cameras: { label: "Devices", icon: "server" },
  health: { label: "System Health", icon: "pulse" }, students: { label: "People (Enrollment)", icon: "users" }, reports: { label: "Reports", icon: "report" },
};
const GROUPS: { id: string; label: string; icon: IconName; keys: string[]; badge?: boolean }[] = [
  { id: "events", label: "Events & Alarms", icon: "bell", keys: ["events", "alerts", "history", "archive"], badge: true },
  { id: "faces", label: "Face Recognition", icon: "scan", keys: ["sightings", "investigations", "lab"] },
  { id: "admin", label: "Administration", icon: "shield", keys: ["audit", "notifications"] },
];

export function SideNav({ items, page, onPage, pending }: { items: [string, string, boolean, IconName][]; page: string; onPage: (k: never) => void; pending: number }) {
  const by = new Map<string, Entry>(items.map(([key, label, , icon]) => [key, { key, label, icon }]));
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const go = (k: string) => onPage(k as never);
  const item = (k: string) => {
    const e = by.get(k);
    if (!e) return null;
    const s = SHOWN[k];
    return <button key={k} className={`sn-item ${page === k ? "active" : ""}`} aria-current={page === k ? "page" : undefined} onClick={() => go(k)}><Icon name={s?.icon ?? e.icon} size={22} /><span>{s?.label ?? e.label}</span></button>;
  };
  return (
    <>
      {TOP_BEFORE.map(item)}
      {GROUPS.map((g) => {
        const kids = g.keys.filter((k) => by.has(k));
        if (!kids.length) return null;
        const inside = kids.includes(page);
        const isOpen = open[g.id] ?? inside;
        return (
          <div key={g.id} className={`sn-group ${inside ? "has-active" : ""}`}>
            <button className="sn-item sn-head" aria-expanded={isOpen} aria-controls={`sn-${g.id}`} onClick={() => setOpen((o) => ({ ...o, [g.id]: !(o[g.id] ?? inside) }))}>
              <Icon name={g.icon} size={22} /><span>{g.label}</span>
              {g.badge && pending > 0 && <em className="sn-badge" aria-label={`${pending} pending`}>{pending > 99 ? "99+" : pending}</em>}
              <Icon name="down" size={16} className={`sn-chev ${isOpen ? "open" : ""}`} />
            </button>
            {isOpen && <div id={`sn-${g.id}`} className="sn-kids">{kids.map((k) => <button key={k} className={`sn-sub ${page === k ? "active" : ""}`} aria-current={page === k ? "page" : undefined} onClick={() => go(k)}>{by.get(k)!.label}</button>)}</div>}
          </div>);
      })}
      {TOP_AFTER.map(item)}
    </>
  );
}
