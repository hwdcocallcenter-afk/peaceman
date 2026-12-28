// Writes public/voice/manifest.json: which Somali recordings the school should supply, and which of them are installed right now.
// Run by `npm run build` (prebuild) and by hand with `npm run voice:manifest`. It only reads the folder; it never touches an audio file.
import { readdirSync, writeFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { EXPECTED_CAMERAS, VOICE_KINDS, expectedClips } from "../src/voiceAlert.ts";

const dir = fileURLToPath(new URL("../public/voice/", import.meta.url));
mkdirSync(dir, { recursive: true });
const expected = expectedClips().map((c) => c.file);
const present = readdirSync(dir).filter((f) => /^alert-so[\w-]*\.mp3$/.test(f)).sort();
const manifest = {
  version: 1,
  voice: "male Somali. Installed 2026-10-30: Microsoft 'Muuse' synthetic voice (so-SO-MuuseNeural, generated with edge-tts); replace with the school's own recordings at any time (see README.txt)",
  types: [...VOICE_KINDS],
  cameras: EXPECTED_CAMERAS,
  lookup: "alert-so-<CAMERA>.mp3, then alert-so.mp3",
  expected,
  present,
  missing: expected.filter((f) => !present.includes(f)),
};
writeFileSync(dir + "manifest.json", JSON.stringify(manifest, null, 2) + "\n");
console.log(`voice manifest: ${present.length} recording(s) installed, ${manifest.missing.length} of ${expected.length} expected file(s) missing`);

// The recording script: exactly what to record, and under which file name.
const rows = expectedClips().filter((c) => c.text).map((c) => `| ${c.file} | ${c.text} |`);
const md = [
  "# Somali alert recordings: what to record", "",
  "Record each sentence exactly as written, in a calm, clear male voice, 3-8 seconds, and save it as an MP3 with the file name shown.",
  "Put the files in `frontend/public/voice/`, then run `npm run build` (it refreshes `manifest.json`). A missing file is simply skipped.",
  "These recordings are the fall-back for browsers without a Somali voice (Chrome, Firefox). A recording cannot contain the person's name or the",
  "district (they change with every alert); both are shown on screen. Microsoft Edge speaks the full announcement live instead:",
  "\"Fiiro gaar ah! [NAME] ayaa lagu arkay kaamirada degmada [DISTRICT], [CAMERA]. Fadlan hubi goobta.\"",
  "Never record a person's name.", "",
  "Only alerts made by a security rule are spoken: `cross_branch` (the cross-site rule) and `rule_match` (a rule set up for a registered person).", "",
  "The app looks for `alert-so-<CAMERA>.mp3` first, then the optional one-for-everything `alert-so.mp3` (it cannot name the camera).", "",
  "| File | Sentence |", "|---|---|", ...rows, "",
].join("\n");
writeFileSync(fileURLToPath(new URL("../voice-script.md", import.meta.url)), md);
