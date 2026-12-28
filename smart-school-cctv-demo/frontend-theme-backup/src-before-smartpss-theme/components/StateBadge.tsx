import type { Camera } from "../api";

export type SourceState = Camera["source_state"];
export const STATES: SourceState[] = ["LIVE", "VIDEO DEMO", "DISCONNECTED", "UNCONFIGURED"];
const GLYPH: Record<SourceState, string> = { LIVE: "●", "VIDEO DEMO": "▶", DISCONNECTED: "!", UNCONFIGURED: "○" };
export const slug = (s: string) => s.toLowerCase().replace(" ", "-");

/** State chip: colour + symbol + text, so a state is never conveyed by colour alone. */
export function StateBadge({ state }: { state: SourceState }) {
  return <span className={`cam-state cs-${slug(state)}`}><span className="cs-glyph" aria-hidden="true">{GLYPH[state]}</span>{state}</span>;
}
