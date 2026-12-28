import { useState } from "react";
import { Icon, IconName } from "./icons";
import { Leaf, NavView, NavState, SECTIONS, visibleSections } from "../navModel";

export type { NavView, NavState };

export function SideNav({ items, page, state, onNavigate, pending, rail }: {
  items: [string, string, boolean, IconName][]; page: string; state: NavState; onNavigate: (page: string, view?: NavView) => void; pending: number; rail: boolean;
}) {
  const allowed = new Set(items.map(([k]) => k));
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const isActive = (l: Leaf): boolean => {
    if (page !== l.page) return false;
    if (l.page === "live") return l.view === "recorders" ? state.devicesOpen : l.view === "single" ? state.liveSingle && !state.devicesOpen : !state.liveSingle && !state.devicesOpen;
    if (l.page === "playback") return l.view === "export" ? state.playbackTab === "local" : state.playbackTab === "device";
    return true;
  };
  const top = (sec: (typeof SECTIONS)[number]) => {
    const s = sec;
    return <button key={s.id} className={`sn-item ${page === s.page ? "active" : ""}`} aria-current={page === s.page ? "page" : undefined} title={rail ? s.label : undefined}
      onClick={() => onNavigate(s.page!)}><Icon name={s.icon as IconName} size={22} /><span>{s.label}</span></button>;
  };
  return (
    <>
      {visibleSections(allowed).map((s) => {
        if (s.page) return top(s);
        const leaves = s.leaves ?? [];
        const inside = leaves.some(isActive);
        const isOpen = !rail && (open[s.id] ?? inside);
        const pend = s.badge && pending > 0;
        return (
          <div key={s.id} className={`sn-group ${inside ? "has-active" : ""}`}>
            <button className={`sn-item sn-head ${rail && inside ? "active" : ""}`} aria-expanded={isOpen} aria-controls={`sn-${s.id}`} title={rail ? s.label : undefined}
              onClick={() => (rail ? onNavigate(leaves[0].page, leaves[0].view) : setOpen((o) => ({ ...o, [s.id]: !(o[s.id] ?? inside) })))}>
              <Icon name={s.icon as IconName} size={22} /><span>{s.label}</span>
              {pend && <em className="sn-badge" aria-label={`${pending} pending`}>{pending > 99 ? "99+" : pending}</em>}
              <Icon name="down" size={16} className={`sn-chev ${isOpen ? "open" : ""}`} />
            </button>
            {isOpen && <div id={`sn-${s.id}`} className="sn-kids">{leaves.map((l) => (
              <button key={l.label} className={`sn-sub ${isActive(l) ? "active" : ""}`} aria-current={isActive(l) ? "page" : undefined} onClick={() => onNavigate(l.page, l.view)}>
                <span>{l.label}</span>{l.page === "alerts" && pending > 0 && <em className="sn-badge sn-badge-sm" aria-label={`${pending} pending`}>{pending > 99 ? "99+" : pending}</em>}
              </button>))}</div>}
          </div>);
      })}
    </>
  );
}
