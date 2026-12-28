import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { frameFreshness } from "../src/cameraState.ts";

const video = (over: Record<string, unknown> = {}) => ({ readyState: 4, paused: false, ended: false, currentTime: 5, videoWidth: 640, ...over });

test("a playing video with a moved picture is a fresh frame", () => {
  assert.equal(frameFreshness(video(), null), "ok");
  assert.equal(frameFreshness(video({ currentTime: 6 }), 5), "ok");
});

test("a frozen, paused, ended or not-yet-playing video is never uploaded as a fresh frame", () => {
  assert.equal(frameFreshness(video({ currentTime: 5 }), 5), "frozen");       // the picture has not moved since the last upload
  assert.equal(frameFreshness(video({ paused: true }), null), "not-ready");
  assert.equal(frameFreshness(video({ ended: true }), null), "not-ready");
  assert.equal(frameFreshness(video({ readyState: 1 }), null), "not-ready");  // no picture decoded yet
  assert.equal(frameFreshness(video({ videoWidth: 0 }), null), "not-ready");
});

const cameras = readFileSync(new URL("../src/pages/Cameras.tsx", import.meta.url), "utf8");
const capture = readFileSync(new URL("../src/components/FaceCapture.tsx", import.meta.url), "utf8");

test("the camera card keeps re-reading the server state, because frame delivery pushes no event", () => {
  assert.match(cameras, /setInterval\(load, 4000\)/);                                  // regression: the card stayed on a stale DISCONNECTED
  assert.match(cameras, /stateRef\.current !== "LIVE"[\s\S]{0,160}onChange\(\)/);     // refresh right after the first accepted frame
});

test("the upload timer does not restart on every render, and only fresh pictures are uploaded", () => {
  assert.match(cameras, /webRef\.current\.capture\(\{ requireFresh: true \}\)/);
  assert.doesNotMatch(cameras, /\[web, cam\.id\]/);                                    // useWebcam returns a new object each render
  assert.match(capture, /frameFreshness\(v, lastTime\.current\)/);
});

test("stopping, leaving the page and closing the tab tell the server; failures are shown, not swallowed", () => {
  assert.match(cameras, /addEventListener\("pagehide"/);
  assert.match(cameras, /sendWebcamOffline\(cam\.id\)/);
  assert.match(cameras, /could not be told that the webcam is/);                       // a failed Start/Stop request is visible
  assert.match(cameras, /could not be sent to the server/);                            // a failed upload is visible
  assert.doesNotMatch(cameras, /\.then\(onChange\)\.catch\(\(\) => \{\}\)/);          // the old silent catch
});
