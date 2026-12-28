import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

const walk = (dir: string): string[] => readdirSync(dir).flatMap((f) => {
  const p = join(dir, f);
  return statSync(p).isDirectory() ? walk(p) : p.endsWith(".ts") || p.endsWith(".tsx") ? [p] : [];
});
const files = walk("src");
const read = (f: string) => readFileSync(f, "utf8");

test("only timefmt.ts formats dates: no page uses the browser's own time zone or builds its own clock", () => {
  const banned = /toLocale(Date|Time)?String\(|new Date\(|Date\.now\(|getTimezoneOffset|Intl\.DateTimeFormat|\.getHours\(/;
  const offenders = files.filter((f) => !f.endsWith("timefmt.ts") && banned.test(read(f)));
  assert.deepEqual(offenders, []);
});

test("every page that shows an event time uses the shared Mogadishu-aware formatter", () => {
  for (const page of ["Cameras.tsx", "Alerts.tsx", "PersonHistory.tsx", "SnapshotArchive.tsx"]) {
    const src = read(join("src", "pages", page));
    assert.match(src, /\b(fmtTime|fullTime)\b/, `${page} must format times with fmtTime/fullTime`);
  }
  assert.match(read(join("src", "components", "RecentEvents.tsx")), /fmtTime/); // the camera wall's per-camera events
  assert.match(read(join("src", "pages", "Cameras.tsx")), /lastFrameText\(cam, fmtTime\)/); // last frame time on each camera card
});

test("the frontend never sends or lets a user type an event date or time", () => {
  const sources = files.filter((f) => f.includes("pages") || f.includes("components")).map(read).join("\n");
  assert.doesNotMatch(sources, /["']?(event_time|detected_at|event_ts)["']?\s*[:=]/);
  assert.doesNotMatch(read(join("src", "pages", "Lab.tsx")), /type="(datetime-local|time)"/);
  const camerasForm = read(join("src", "pages", "Cameras.tsx")) + read(join("src", "components", "PhotoStage.tsx"));
  assert.doesNotMatch(camerasForm, /type="(datetime-local|time)"/);
});
