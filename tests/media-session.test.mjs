import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { installMediaSessionKeeper, MEDIA_SESSION_CHECK_MS, MEDIA_RETRY_GAP_MS } from "../lib/auth/media-session.ts";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

function setup({ exp } = {}) {
  let now = 1_000_000;
  const handlers = {};
  const doc = {
    location: { href: "https://www.jgshai.cn/video-studio/editing", origin: "https://www.jgshai.cn" },
    addEventListener(type, fn, capture) { assert.equal(capture, true); (handlers[type] ||= []).push(fn); },
    removeEventListener(type, fn) { handlers[type] = (handlers[type] || []).filter(x => x !== fn); },
  };
  const calls = { payload: 0, refresh: 0 };
  const session = {
    async getAccessTokenPayloadSecurely() { calls.payload++; return { exp: (exp ?? (now / 1000 + 3600)) }; },
    async attemptRefreshingSession() { calls.refresh++; return true; },
  };
  const stop = installMediaSessionKeeper(doc, session, () => now);
  const fire = (type, target) => (handlers[type] || []).forEach(fn => fn({ target }));
  const media = (src) => {
    const listeners = {};
    return { currentSrc: src, src, currentTime: 0, loads: 0, plays: 0,
      load() { this.loads++; (listeners.loadedmetadata || []).splice(0).forEach(fn => fn()); },
      play() { this.plays++; return Promise.resolve(); },
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); } };
  };
  return { fire, media, calls, stop, advance: ms => { now += ms; }, setExp: v => { exp = v; }, now: () => now };
}

const FILM = "https://www.jgshai.cn/api/v1/video-studio/workspaces/ws/editing-tasks/t/artifacts/a";

test("playing protected media checks the session at most every 30 s", async () => {
  const s = setup();
  const film = s.media(FILM);
  s.fire("play", film); await flush();
  s.fire("timeupdate", film); await flush();
  assert.equal(s.calls.payload, 1);
  s.advance(MEDIA_SESSION_CHECK_MS); s.fire("timeupdate", film); await flush();
  assert.equal(s.calls.payload, 2);
  assert.equal(s.calls.refresh, 0, "token far from expiry is left alone");
});

test("a token close to expiry is refreshed before media requests start failing", async () => {
  const s = setup();
  s.setExp(s.now() / 1000 + 120);
  s.fire("waiting", s.media(FILM)); await flush();
  assert.equal(s.calls.refresh, 1);
});

test("public or third-party media never touches the session", async () => {
  const s = setup();
  s.fire("play", s.media("https://www.jgshai.cn/_polaris-static/hero.mp4"));
  s.fire("play", s.media("https://cdn.example.com/api/clip.mp4"));
  await flush();
  assert.deepEqual(s.calls, { payload: 0, refresh: 0 });
});

test("a failed protected player refreshes once and resumes where it was", async () => {
  const s = setup();
  const film = s.media(FILM);
  film.currentTime = 42;
  s.fire("error", film); await flush(); await flush();
  assert.equal(s.calls.refresh, 1);
  assert.equal(film.loads, 1);
  assert.equal(film.currentTime, 42);
  assert.equal(film.plays, 1);
  s.fire("error", film); await flush();
  assert.equal(film.loads, 1, "no retry loop within the gap");
  s.advance(MEDIA_RETRY_GAP_MS); s.fire("error", film); await flush(); await flush();
  assert.equal(film.loads, 2);
});

test("stop removes every listener", async () => {
  const s = setup();
  s.stop();
  s.fire("play", s.media(FILM)); s.fire("error", s.media(FILM)); await flush();
  assert.deepEqual(s.calls, { payload: 0, refresh: 0 });
});

test("the production auth client installs the keeper", () => {
  const client = readFileSync(new URL("../lib/auth/client.ts", import.meta.url), "utf8");
  assert.match(client, /installMediaSessionKeeper\(document, Session\)/);
});
