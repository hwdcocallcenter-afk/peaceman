import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import type { AlertNotice } from "../src/alertNotice.ts";
import { APPROVE_ACTION, DISMISS_ACTION, MAX_FAILURES, START_DEADLINE_MS, START_DELAY_MS, TEST_MESSAGE, VoiceLoop, WATCHDOG_MS, EXPECTED_CAMERAS, VOICE_KINDS, clipCandidates, districtNote, expectedClips, isVoiceKind, pickSomaliVoice, somaliClipText, somaliMessage, spokenText } from "../src/voiceAlert.ts";
import { diagnose, testOutcome } from "../src/voiceDiag.ts";
import type { VoiceInfo } from "../src/voiceDiag.ts";
import type { SpeakError, Speaker } from "../src/voiceAlert.ts";

const say = (n: Parameters<typeof somaliMessage>[0]) => somaliMessage(n, { names: true });
const note = (id: number, camera = "CAM-01 Main Gate", kind = "cross_branch"): AlertNotice =>
  ({ id, kind, severity: "medium", title: "t", camera, site: "North", ts: "2026-10-29T10:00:00Z", person: "Saale Cali", personId: 7, district: "Howlwadaag", districtVerified: true });

/** A scripted clock and a fake speech engine: nothing real is spoken, and every overlap is counted. */
function rig(opts: { somali?: boolean; clip?: boolean; clipToo?: boolean; toneOk?: boolean; mayName?: boolean } = {}) {
  let now = 0, nextId = 1;
  const timers = new Map<number, { at: number; fn: () => void }>();
  const tm = { set: (fn: () => void, ms: number) => { const id = nextId++; timers.set(id, { at: now + ms, fn }); return id; }, clear: (id: number) => void timers.delete(id) };
  const spoken: string[] = [];
  let live = 0, maxLive = 0, cancels = 0, tones = 0;
  let handlers: { onStart(): void; onEnd(): void; onError(k: SpeakError): void } | null = null;
  const state = { kind: ((opts.somali ?? true) ? "voice" : opts.clip ? "clip" : "tone") as "voice" | "clip" | "tone", toneOk: opts.toneOk ?? true, clipToo: opts.clipToo ?? false, mayName: opts.mayName ?? true };
  const sp: Speaker = {
    kind: (_n, noVoice) => (noVoice && state.kind === "voice" ? (state.clipToo ? "clip" : "tone") : state.kind),
    speak: (text, h) => { spoken.push(text); live += 1; maxLive = Math.max(maxLive, live); handlers = h; },
    cancel: () => { if (live > 0) { live -= 1; cancels += 1; } handlers = null; },
    tone: () => { tones += 1; return state.toneOk; },
    mayNameAloud: () => state.mayName,
  };
  const loop = new VoiceLoop(sp, tm, () => {}, 4000);
  const advance = (ms: number) => {
    const end = now + ms;
    for (;;) {
      const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      now = due[1].at; timers.delete(due[0]); due[1].fn();
    }
    now = end;
  };
  const start = () => handlers?.onStart();
  const end = () => { const h = handlers; if (h) { live -= 1; handlers = null; h.onEnd(); } };
  const err = (k: SpeakError) => { const h = handlers; if (h) { live -= 1; handlers = null; h.onError(k); } };
  return { loop, advance, start, end, err, state, spoken, stats: () => ({ maxLive, cancels, tones, live, timers: timers.size }) };
}

test("the announcement is exactly: name, verified district, camera, and nothing about a crime", () => {
  assert.equal(say(note(5, "CAM-05 Local Webcam")), "Fiiro gaar ah! Saale Cali ayaa lagu arkay kaamirada degmada Howlwadaag, CAM-05. Fadlan hubi goobta.");
  assert.equal(spokenText("kaamirada degmada Howlwadaag, CAM-05."), "kaamirada degmada Howlwadaag, CAM 05.");
  for (const kind of ["cross_branch", "rule_match"]) assert.match(say(note(1, "CAM-02 East", kind)), /kaamirada degmada Howlwadaag, CAM-02\. Fadlan hubi goobta\.$/);
  assert.doesNotMatch(say(note(1)), /dambi|tuugo|shaki|North|crime|thief/i);
  assert.doesNotMatch(somaliClipText({ camera: "CAM-01 x" }), /Saale|Howlwadaag|North/, "a recording never contains a name, district or site");
  assert.equal(somaliClipText({ camera: "CAM-05 x" }), "Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-05. Fadlan hubi goobta.");
});

test("each camera uses its own district; an unconfirmed or missing district is never spoken or invented", () => {
  const a = { ...note(1, "CAM-01 Gate"), district: "Hodan" }, b = { ...note(2, "CAM-02 East"), district: "Cabdicasiis" };
  assert.match(say(a), /degmada Hodan, CAM-01/);
  assert.match(say(b), /degmada Cabdicasiis, CAM-02/);
  const unconfirmed = { ...note(3, "CAM-03 Lib"), district: "Wadajir", districtVerified: false };
  assert.equal(say(unconfirmed), "Fiiro gaar ah! Saale Cali ayaa lagu arkay kaamirada CAM-03. Fadlan hubi goobta.");
  assert.match(districtNote(unconfirmed)!, /"Wadajir" for CAM-03 is not confirmed, so it is not spoken/);
  const none = { ...note(4, "CAM-04 Field"), district: null, districtVerified: true };
  assert.doesNotMatch(say(none), /degmada/);
  assert.match(districtNote(none)!, /No district is saved for CAM-04/);
  assert.equal(districtNote(a), null);
});

test("a name is only ever the matched registered person; there is no name to speak without one", () => {
  const noName = { ...note(9, "CAM-01 x"), person: null };
  const m = say(noName);
  assert.match(m, /^Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay/);
  assert.doesNotMatch(m, /Saale|Cali/);
});

test("a Somali voice is found by language code only", () => {
  const v = [{ lang: "en-US" }, { lang: "so-SO", name: "Ubax" }, { lang: "sw-KE" }];
  assert.equal(pickSomaliVoice(v)?.name, "Ubax");
  assert.equal(pickSomaliVoice([{ lang: "en-US" }, { lang: "sw-KE" }]), null);
});

test("a new alert is spoken automatically, once at a time", () => {
  const r = rig();
  assert.equal(r.loop.add(note(1)), true);
  assert.equal(r.spoken.length, 0);
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.spoken.length, 1);
  assert.match(r.spoken[0], /Saale Cali ayaa lagu arkay kaamirada degmada Howlwadaag, CAM 01./);
  assert.equal(r.loop.snapshot().phase, "speaking");
  assert.equal(r.loop.snapshot().started, false, "not reported as speaking until the engine says it started");
  r.start();
  assert.equal(r.loop.snapshot().started, true);
});

test("the full message repeats after the pause, never overlapping, until approved or dismissed", () => {
  const r = rig();
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1); r.start();
  r.advance(20000);                         // the message is still playing (under the 25 s limit): nothing else may start
  assert.equal(r.spoken.length, 1);
  r.end();
  r.advance(3999);
  assert.equal(r.spoken.length, 1, "waits the whole pause first");
  r.advance(2);
  assert.equal(r.spoken.length, 2);
  for (let i = 0; i < 5; i++) { r.start(); r.end(); r.advance(4001); }
  assert.equal(r.spoken.length, 7);
  assert.equal(r.stats().maxLive, 1, "two messages were never playing together");
  assert.ok(r.spoken.every((s) => s === r.spoken[0]));
});

test("Approve or Dismiss silences the alert immediately and ends the loop", () => {
  for (const id of [APPROVE_ACTION, DISMISS_ACTION]) {
    const r = rig();
    r.loop.add(note(7));
    r.advance(START_DELAY_MS + 1); r.start();
    assert.equal(r.loop.resolve(7), true, id);
    assert.equal(r.stats().cancels, 1, "the speech was cancelled at once");
    assert.equal(r.stats().live, 0);
    assert.equal(r.loop.snapshot().pending.length, 0);
    assert.equal(r.loop.snapshot().phase, "idle");
    r.end();                                 // a late callback from the engine changes nothing
    r.advance(120000);
    assert.equal(r.spoken.length, 1, "nothing is spoken afterwards");
    assert.equal(r.stats().timers, 0, "no timer is left running");
  }
  assert.equal(APPROVE_ACTION, "acknowledge");
  assert.equal(DISMISS_ACTION, "dismiss");
});

test("several alerts share ONE loop in turn; the same alert id never starts a second loop", () => {
  const r = rig();
  assert.equal(r.loop.add(note(1, "CAM-01 A")), true);
  assert.equal(r.loop.add(note(1, "CAM-01 A")), false);
  assert.equal(r.loop.add(note(2, "CAM-02 B")), true);
  assert.equal(r.loop.add(note(3, "CAM-03 C")), true);
  r.advance(START_DELAY_MS + 1);
  const heard: string[] = [];
  for (let i = 0; i < 6; i++) { heard.push(r.spoken[r.spoken.length - 1]); r.start(); r.end(); r.advance(4001); }
  assert.deepEqual(heard.map((s) => s.match(/CAM \d+/)![0]), ["CAM 01", "CAM 02", "CAM 03", "CAM 01", "CAM 02", "CAM 03"]);
  assert.equal(r.stats().maxLive, 1);
  r.loop.resolve(2);                         // the others carry on
  r.advance(4001); r.start(); r.end();
  r.advance(4001);
  const tail = r.spoken.slice(-2).map((s) => s.match(/CAM \d+/)![0]);
  assert.ok(!tail.includes("CAM 02"));
  r.loop.resolve(1); r.loop.resolve(3);
  assert.equal(r.loop.snapshot().phase, "idle");
  const n = r.spoken.length;
  r.advance(100000);
  assert.equal(r.spoken.length, n);
  assert.equal(r.loop.add(note(1, "CAM-01 A")), false, "an alert that was handled is not announced again");
});

test("a flood of alerts stays bounded", () => {
  const r = rig();
  for (let i = 1; i <= 100; i++) r.loop.add(note(i));
  assert.ok(r.loop.snapshot().pending.length <= 20);
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.spoken.length, 1);
  assert.equal(r.stats().maxLive, 1);
});

test("if the browser blocks audio nothing is claimed; a click lets the loop continue", () => {
  const r = rig();
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1);
  r.err("blocked");
  assert.equal(r.loop.snapshot().phase, "blocked");
  assert.equal(r.loop.snapshot().started, false);
  r.advance(60000);
  assert.equal(r.spoken.length, 1, "no retry loop while blocked");
  r.loop.unlock();
  r.advance(200);
  assert.equal(r.spoken.length, 2);
  r.start();
  assert.equal(r.loop.snapshot().started, true);
});

test("speech that never starts is treated as blocked, not as speaking", () => {
  const r = rig();
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1);
  r.advance(START_DEADLINE_MS + 1);
  assert.equal(r.loop.snapshot().phase, "blocked");
  assert.equal(r.loop.snapshot().started, false);
  assert.equal(r.stats().live, 0, "the stuck request was cancelled");
});

test("a message that never ends is abandoned and the loop moves on", () => {
  const r = rig();
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1); r.start();
  r.advance(WATCHDOG_MS + 1);
  assert.equal(r.loop.snapshot().phase, "gap");
  r.advance(4001);
  assert.equal(r.spoken.length, 2);
  assert.equal(r.stats().maxLive, 1);
});

test("without a Somali voice the alert tone repeats and the state says so; it still stops on Approve", () => {
  const r = rig({ somali: false });
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.loop.snapshot().mode, "tone");
  assert.equal(r.spoken.length, 0, "no speech is attempted or claimed");
  assert.equal(r.stats().tones, 1);
  r.advance(4001);
  assert.equal(r.stats().tones, 2);
  r.loop.resolve(1);
  r.advance(60000);
  assert.equal(r.stats().tones, 2);
});

test("repeated speech failures fall back to the tone", () => {
  const r = rig();
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1);
  for (let i = 0; i < MAX_FAILURES; i++) { r.err("failed"); r.advance(4001); }
  assert.equal(r.loop.snapshot().mode, "tone");
  assert.ok(r.stats().tones >= 1);
});

test("a blocked tone is also reported as blocked", () => {
  const r = rig({ somali: false, toneOk: false });
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.loop.snapshot().phase, "blocked");
});

test("muting silences the voice at once; unmuting resumes it", () => {
  const r = rig();
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1); r.start();
  r.loop.setEnabled(false);
  assert.equal(r.stats().live, 0);
  assert.equal(r.loop.snapshot().phase, "muted");
  r.advance(60000);
  assert.equal(r.spoken.length, 1);
  assert.equal(r.loop.snapshot().pending.length, 1, "the alert is still waiting for a person");
  r.loop.setEnabled(true);
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.spoken.length, 2);
});

test("if saving Approve/Dismiss fails the alert is announced again", () => {
  const r = rig();
  const n = note(5);
  r.loop.add(n);
  r.advance(START_DELAY_MS + 1); r.start();
  r.loop.resolve(5);
  r.loop.restore(n);
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.loop.snapshot().pending.length, 1);
  assert.equal(r.spoken.length, 2);
});

test("the pause between repeats is configurable", () => {
  const r = rig();
  r.loop.setIntervalMs(10000);
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1); r.start(); r.end();
  r.advance(9999);
  assert.equal(r.spoken.length, 1);
  r.advance(2);
  assert.equal(r.spoken.length, 2);
});

test("signing out forgets every pending alert and stops the voice", () => {
  const r = rig();
  r.loop.add(note(1)); r.loop.add(note(2));
  r.advance(START_DELAY_MS + 1); r.start();
  r.loop.reset();
  assert.equal(r.stats().live, 0);
  assert.equal(r.loop.snapshot().pending.length, 0);
  r.advance(100000);
  assert.equal(r.spoken.length, 1);
});

test("the app wires voice alerts into the existing review workflow and live stream", () => {
  const hook = readFileSync(new URL("../src/useAlerts.ts", import.meta.url), "utf8");
  assert.match(hook, /loop\.current!\.add\(n\)/);
  assert.match(hook, /\/alerts\/\$\{id\}\/review/);
  assert.match(hook, /msg\.type === "alert_update"[^\n]*loop\.current!\.resolve/);
  assert.match(hook, /loop\.current!\.restore\(n\)/);
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /<VoiceAlerts [^>]*onApprove=\{alerts\.approve\}[^>]*onDismiss=\{alerts\.dismissVoice\}/);
  const speaker = readFileSync(new URL("../src/voiceSpeaker.ts", import.meta.url), "utf8");
  assert.doesNotMatch(speaker, /https?:\/\//);  // no outside voice service is named anywhere
  assert.doesNotMatch(speaker, /XMLHttpRequest|sendBeacon/);
  assert.deepEqual(speaker.match(/fetch\([^)]*\)/g)?.map((x) => x.split(",")[0]), ["fetch(\"/voice/manifest.json\"", "fetch(url"]);  // the only request is the HEAD check for the school's own recordings: a relative path on this server
  assert.match(speaker, /method: "HEAD", credentials: "same-origin"/);
  assert.doesNotMatch(speaker, /apiKey|api_key|subscription|Ocp-Apim|azure|cognitive/i);  // no cloud key or service is used
});

test("a supplied Somali recording is played (and reported as a recording) when the browser has no Somali voice", () => {
  const r = rig({ somali: false, clip: true });
  r.loop.add(note(1));
  r.advance(START_DELAY_MS + 1);
  assert.equal(r.loop.snapshot().mode, "clip");
  assert.equal(r.spoken.length, 1, "played through the same one-at-a-time path");
  assert.equal(r.stats().tones, 0, "the tone is not used while a recording exists");
  r.start(); r.end(); r.advance(4001);
  assert.equal(r.spoken.length, 2);
  r.loop.resolve(1);
  assert.equal(r.stats().live, 0);
});

test("the test message is Somali and never claims anything about a person", () => {
  assert.match(TEST_MESSAGE, /^Tijaabo codka\./);
  assert.doesNotMatch(TEST_MESSAGE, /dambi|tuugo/i);
});

const info = (o: Partial<VoiceInfo> = {}): VoiceInfo => ({ supported: true, voices: [{ lang: "en-US", name: "David" }, { lang: "sw-KE", name: "Zuri" }], interacted: true, soundOn: true, volume: 80, clips: 0, ...o });

test("diagnosis names the real reason and only reports a Somali voice the browser lists", () => {
  assert.equal(diagnose(info({ supported: false })).code, "unsupported");
  assert.equal(diagnose(info({ soundOn: false })).code, "muted");
  assert.equal(diagnose(info({ volume: 0 })).code, "volume0");
  assert.equal(diagnose(info({ voices: [] })).code, "no_voices");
  const none = diagnose(info());
  assert.equal(none.code, "no_somali");
  assert.match(none.text, /2 voices but none is Somali/);
  assert.match(none.text, /alert tone instead \(a tone, not speech\)/);
  assert.ok(none.details.some((d) => /Somali voices \(so \/ so-SO\): none/.test(d)));
  const ok = diagnose(info({ voices: [{ lang: "en-US", name: "David" }, { lang: "so-SO", name: "Ubax Online" }] }));
  assert.equal(ok.code, "ok");
  assert.match(ok.text, /Ubax Online \[so-SO\]/);
  assert.equal(diagnose(info({ voices: [{ lang: "es-SO", name: "Not Somali" }] })).code, "no_somali");  // only the language code "so" counts
  assert.match(diagnose(info({ clips: 2 })).text, /recorded Somali messages/);
  assert.match(diagnose(info({ interacted: false })).details.join(" "), /NO - browsers keep audio blocked/);
});

test("the test outcome only claims what the engine reported", () => {
  assert.equal(testOutcome({ t: "started", voice: "Ubax" }).status, "speaking");
  assert.equal(testOutcome({ t: "ended", ms: 3000 }).status, "finished");
  assert.equal(testOutcome({ t: "ended", ms: 50 }).status, "failed");        // finished instantly: probably silent
  assert.equal(testOutcome({ t: "error", kind: "blocked" }).status, "blocked");
  assert.equal(testOutcome({ t: "error", kind: "failed" }).status, "failed");
  assert.equal(testOutcome({ t: "silent" }).status, "silent");
  assert.match(testOutcome({ t: "silent" }).text, /never started speaking/);
});

test("rule alerts use the same neutral announcement: nobody is called suspicious and no crime is claimed", () => {
  const m = somaliMessage(note(1, "CAM-05 Local Webcam", "rule_match"));
  assert.doesNotMatch(m, /shaki|dambi|tuugo|khatar/i);
  for (const kind of ["recognition", "cross_branch", "rule_match"]) assert.doesNotMatch(somaliMessage(note(1, "CAM-02 East", kind)), /shaki|dambi|tuugo/i);
});

test("the male Somali voice (Muuse) is preferred, and an English voice is never chosen", () => {
  const voices = [{ lang: "en-US", name: "David" }, { lang: "so-SO", name: "Microsoft Ubax Online (Natural) - Somali (Somalia)" }, { lang: "so-SO", name: "Microsoft Muuse Online (Natural) - Somali (Somalia)" }];
  assert.match(pickSomaliVoice(voices)!.name, /Muuse/);
  assert.match(pickSomaliVoice(voices.slice(0, 2))!.name, /Ubax/, "a female Somali voice is still Somali");
  assert.equal(pickSomaliVoice([{ lang: "en-US", name: "Muuse" }]), null, "the language decides, not the name");
});

test("recordings are looked up per camera first, then the generic one, and cannot escape the voice folder", () => {
  assert.deepEqual(clipCandidates({ camera: "CAM-05 Local Webcam" }), ["/voice/alert-so-CAM-05.mp3", "/voice/alert-so.mp3"]);
  const evil = clipCandidates({ camera: "../../x y" });
  assert.ok(evil.every((u) => u.startsWith("/voice/alert-so") && !u.includes("..") && !u.slice(1).includes("//")), JSON.stringify(evil));
});

test("repeated live-voice failures fall back to a recording when there is one, else to the tone", () => {
  const withClip = rig({ clipToo: true });
  withClip.loop.add(note(1));
  withClip.advance(START_DELAY_MS + 1);
  for (let i = 0; i < MAX_FAILURES; i++) { withClip.err("failed"); withClip.advance(4001); }
  assert.equal(withClip.loop.snapshot().mode, "clip");
  assert.equal(withClip.stats().tones, 0);
});

test("the recording script lists exactly the sentences the app uses", () => {
  const md = readFileSync(new URL("../voice-script.md", import.meta.url), "utf8");
  const rows = md.split("\n").filter((l) => /^\| alert-so-/.test(l)).map((l) => l.split("|").map((x) => x.trim()));
  assert.equal(rows.length, 9);
  for (const [, file, text] of rows) {
    const [, cam] = file.match(/^alert-so-(CAM-\d+)\.mp3$/)!;
    assert.equal(text, somaliClipText({ camera: `${cam} x` }), file);
    assert.equal(clipCandidates({ camera: cam })[0], `/voice/${file}`);
  }
  assert.doesNotMatch(md, /North|South|Hodan|Saale/i, "no site, district or person name in the script");
});

test("only alerts made by an approved security rule are spoken; routine and unknown-face events never are", () => {
  assert.deepEqual([...VOICE_KINDS], ["cross_branch", "rule_match"]);
  assert.equal(isVoiceKind("cross_branch"), true);
  assert.equal(isVoiceKind("rule_match"), true);
  for (const kind of ["recognition", "unrecognized", "technical", "normal", "unknown", ""]) assert.equal(isVoiceKind(kind), false, kind);
  const hook = readFileSync(new URL("../src/useAlerts.ts", import.meta.url), "utf8");
  assert.match(hook, /if \(isVoiceKind\(n\.kind\)\) prepareClips\(n\)/);
});

test("the recording list covers CAM-01 to CAM-09, plus one optional generic file", () => {
  assert.deepEqual(EXPECTED_CAMERAS, ["CAM-01", "CAM-02", "CAM-03", "CAM-04", "CAM-05", "CAM-06", "CAM-07", "CAM-08", "CAM-09"]);
  const all = expectedClips();
  assert.equal(all.length, 9 + 1);
  assert.ok(all.some((c) => c.file === "alert-so-CAM-09.mp3" && c.text));
  assert.deepEqual(all.filter((c) => !c.text).map((c) => c.file), ["alert-so.mp3"]);
  for (const c of all) assert.match(c.file, /^alert-so[\w-]*\.mp3$/);
  assert.ok(all.every((c) => !c.text || !/shaki|dambi|tuugo/i.test(c.text)), "no recording sentence calls anyone suspicious or claims a crime");
});

test("the installed manifest is consistent with the expected recordings, and no fake recording ships", () => {
  const m = JSON.parse(readFileSync(new URL("../public/voice/manifest.json", import.meta.url), "utf8"));
  assert.equal(m.version, 1);
  assert.deepEqual(m.expected, expectedClips().map((c) => c.file));
  assert.deepEqual(m.cameras, EXPECTED_CAMERAS);
  assert.deepEqual([...m.expected].sort(), [...m.missing, ...m.expected.filter((f: string) => m.present.includes(f))].sort());
  assert.ok(m.present.every((f: string) => m.expected.includes(f)), "present files are all expected names");
});

test("a missing recording gives a clear diagnostic that never calls the tone speech", () => {
  const src = readFileSync(new URL("../src/voiceSpeaker.ts", import.meta.url), "utf8");
  assert.match(src, /only the alert TONE \(not speech\) plays/);
  assert.match(src, /Install \$\{want\[0\]\}/);
  const panel = readFileSync(new URL("../src/components/VoiceAlerts.tsx", import.meta.url), "utf8");
  assert.match(panel, /\{hint\(n\) && <p className="vp-miss"/);
  assert.match(panel, /repeating an alert TONE \(not speech\)/);
});

// ---------------------------------------------------------------- names come from the registered-person record, only with approval
const people = [
  { id: 11, full_name: "Fatima Nur Warsame" },
  { id: 12, full_name: "Abdirahman Yusuf Hersi" },
  { id: 13, full_name: "Hodan Ismail Aden" },
];
const liveMsg = (alert_id: number, p: { id: number; full_name: string } | null, camera = { code: "CAM-02", name: "East", district: "Cabdicasiis", district_verified: true }) => ({
  type: "event" as const, alert_id, event: { id: alert_id, outcome: "rule_match", input_source: "live", ts: "2026-10-29T10:00:00Z", camera, observed_branch: { name: "North" },
    student: p ? { id: p.id, student_code: "S" + p.id, full_name: p.full_name } : null, priority: "normal" },
});

test("different registered people produce their OWN names, taken from the alert's record", async () => {
  const { noticeFromLive } = await import("../src/alertNotice.ts");
  const spoken = people.map((p, i) => { const n = noticeFromLive(liveMsg(100 + i, p) as never)!; return [n, somaliMessage(n, { names: true })] as const; });
  assert.equal(new Set(spoken.map(([, m]) => m)).size, 3, "three people, three different announcements");
  spoken.forEach(([n, m], i) => {
    assert.equal(n.personId, people[i].id);
    assert.equal(n.person, people[i].full_name);
    assert.ok(m.startsWith(`Fiiro gaar ah! ${people[i].full_name} ayaa lagu arkay kaamirada degmada Cabdicasiis, CAM-02.`), m);
    for (const other of people.filter((_, j) => j !== i)) assert.ok(!m.includes(other.full_name), "never another person's name");
  });
});

test("an unknown face never reaches the voice: no registered person means no notice and no name", async () => {
  const { noticeFromLive } = await import("../src/alertNotice.ts");
  assert.equal(noticeFromLive(liveMsg(200, null) as never), null);
  assert.equal(noticeFromLive({ ...liveMsg(201, people[0]), alert_id: null } as never), null, "no alert, no announcement");
  const sample = { ...note(1), person: "Typed By Mistake", personId: null };
  assert.doesNotMatch(somaliMessage(sample, { names: true }), /Typed By Mistake/, "a name without a registered-person id is never spoken");
});

test("names are NOT spoken by an online voice unless an administrator allowed it; they are always shown on screen", () => {
  assert.doesNotMatch(somaliMessage(note(1)), /Saale Cali/, "default: no name");
  assert.doesNotMatch(somaliMessage(note(1), {}), /Saale Cali/);
  assert.match(somaliMessage(note(1), { names: true }), /^Fiiro gaar ah! Saale Cali ayaa lagu arkay/);
  const off = rig({ mayName: false });
  off.loop.add(note(1));
  off.advance(START_DELAY_MS + 1);
  assert.doesNotMatch(off.spoken[0], /Saale|Cali/);
  assert.match(off.spoken[0], /^Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada degmada Howlwadaag, CAM 01\./);
  const on = rig({ mayName: true });
  on.loop.add(note(1));
  on.advance(START_DELAY_MS + 1);
  assert.match(on.spoken[0], /^Fiiro gaar ah! Saale Cali ayaa lagu arkay/);
  const panel = readFileSync(new URL("../src/components/VoiceAlerts.tsx", import.meta.url), "utf8");
  assert.match(panel, /Registered person: <b>\{n\.person\}<\/b>/, "the name is shown on screen");
});

test("the approval switch is off by default, asks before sending names to an online voice, and a local voice needs no approval", () => {
  const hook = readFileSync(new URL("../src/useAlerts.ts", import.meta.url), "utf8");
  assert.match(hook, /localStorage\.getItem\(NAMES\) === "on"/);
  assert.match(hook, /window\.confirm\("Speaking registered people's NAMES with this online voice sends each name to Microsoft/);
  const sp = readFileSync(new URL("../src/voiceSpeaker.ts", import.meta.url), "utf8");
  assert.match(sp, /mayNameAloud: \(\) => \{ const v = somaliVoice\(\); return !!v && \(v\.localService \|\| namesApproved\(\)\); \}/);
  assert.match(sp, /namesApproved: \(\) => boolean = \(\) => false/, "approval defaults to off");
});

test("no registered person's name is written into the program: names only ever come from the alert's own record", () => {
  for (const f of ["voiceAlert.ts", "voiceSpeaker.ts", "alertNotice.ts", "useAlerts.ts", "components/VoiceAlerts.tsx", "App.tsx"]) {
    const src = readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
    assert.doesNotMatch(src, /Saale|Cali\b|Fatima|Abdirahman|Hodan Ismail/, f);
  }
  const script = readFileSync(new URL("../voice-script.md", import.meta.url), "utf8");
  assert.doesNotMatch(script, /Saale|Cali\b|Fatima/);
});
