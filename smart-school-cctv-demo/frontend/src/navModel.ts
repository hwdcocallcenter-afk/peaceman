// The menu structure, as plain data so it can be tested without a browser. Icons are named here and drawn by components/SideNav.tsx.
export type NavIcon = "home" | "video" | "play" | "scan" | "bell" | "server" | "report" | "shield";
/** The main menu, organised like SmartPSS Lite's module list: a few sections, each with its pages. It only arranges pages that already exist. `items` are the entries the
 *  signed-in role may open (already filtered in App.tsx), so no page becomes reachable that was not before and none is lost: a section or a leaf whose page is not in
 *  `items` is simply not shown. A leaf may open a specific VIEW of an existing page (single-camera layout, Playback's Local tab, the recorder list); it never adds a screen. */
export type NavView = "wall" | "single" | "recorders" | "timeline" | "export";
export interface NavState { liveSingle: boolean; devicesOpen: boolean; playbackTab: "device" | "local" }

export interface Leaf { label: string; page: string; view?: NavView }
export interface Section { id: string; label: string; icon: NavIcon; page?: string; leaves?: Leaf[]; badge?: boolean }

/** Pages that are deliberately NOT in the sidebar. "lab" (Manual Test) is a diagnostic tool for administrators and developers: it stays reachable at #/lab, never in the menu. */
export const HIDDEN_FROM_MENU = ["lab", "account"];  // "account" (My account) opens from the user menu in the top bar

export const SECTIONS: Section[] = [
  { id: "dashboard", label: "Dashboard", icon: "home", page: "dashboard" },
  { id: "live", label: "Live View", icon: "video", leaves: [{ label: "Camera Wall", page: "live", view: "wall" }, { label: "Single Camera", page: "live", view: "single" }] },
  { id: "playback", label: "Playback & Investigation", icon: "play", leaves: [{ label: "Recordings & Timeline", page: "playback", view: "timeline" }, { label: "Video Investigation", page: "investigations" },
    { label: "Snapshots / Image Archive", page: "archive" }, { label: "Export Evidence", page: "playback", view: "export" }] },
  { id: "faces", label: "Face Recognition", icon: "scan", leaves: [{ label: "People / Enrollment", page: "students" }, { label: "Recognition History", page: "history" }, { label: "Person History", page: "sightings" }] },
  { id: "events", label: "Events & Alerts", icon: "bell", badge: true, leaves: [{ label: "Event Center", page: "events" }, { label: "Alerts", page: "alerts" }, { label: "Incidents", page: "incidents" }, { label: "Notification Settings", page: "notifications" }] },
  { id: "devices", label: "Devices", icon: "server", leaves: [{ label: "Sites", page: "sites" }, { label: "Cameras", page: "cameras" }, { label: "NVR / Recorders", page: "live", view: "recorders" }, { label: "Camera Groups", page: "groups" }] },
  { id: "reports", label: "Reports", icon: "report", page: "reports" },
  { id: "admin", label: "Administration & Settings", icon: "shield", leaves: [{ label: "Users & Roles", page: "users" }, { label: "Officers", page: "officers" }, { label: "Audit Logs", page: "audit" }, { label: "System Health", page: "health" }, { label: "Settings", page: "settings" }] },
];


/** What a role may see: sections with only the leaves whose page the role may open; a section with none left is dropped. Pure, used by the menu and by the tests. */
export function visibleSections(allowed: Set<string>): Section[] {
  return SECTIONS.flatMap((s) => {
    if (s.page) return allowed.has(s.page) ? [s] : [];
    const leaves = (s.leaves ?? []).filter((l) => allowed.has(l.page));
    return leaves.length ? [{ ...s, leaves }] : [];
  });
}
