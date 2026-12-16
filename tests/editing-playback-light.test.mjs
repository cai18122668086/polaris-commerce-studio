import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../components/video-studio/editing-workspace.tsx", import.meta.url), "utf8");
const player = source.match(/<video key=\{`\$\{task\.id\}:[^\n]*?id=\{`editing-film-\$\{task\.id\}`\}[^\n]*?\/>/)?.[0] ?? "";

test("finished editing plays the smooth preview by default and keeps HD for download", () => {
  assert.ok(player, "finished-film player not found");
  assert.match(player, /src=\{mediaUrl\(\(hdFilms\.includes\(task\.id\) \|\| !preview \? final : preview\)\.url\)\}/);
  assert.match(source, /\{final && <a href=\{mediaUrl\(final\.url\)\} download>下载高清视频<\/a>\}/);
});

test("viewers can switch between smooth and HD, and slow buffering explains what to do", () => {
  assert.match(source, /播放画质：<button type="button" aria-pressed=\{!hdFilms\.includes\(task\.id\)\} onClick=\{\(\) => switchFilm\(task\.id, false\)\}>流畅<\/button>/);
  assert.match(source, /onClick=\{\(\) => switchFilm\(task\.id, true\)\}>高清<\/button>/);
  assert.match(player, /onWaiting=\{\(\) => filmWaiting\(task\.id\)\}/);
  assert.match(player, /onPlaying=\{\(\) => filmPlaying\(task\.id\)\}/);
  assert.match(source, /setTimeout\(\(\) => setSlowFilms\([^\n]*\), 5000\)/);
  assert.match(source, /网络较慢，正在缓冲。/);
  assert.match(player, /key=\{`\$\{task\.id\}:\$\{hdFilms\.includes\(task\.id\) \? "hd" : "smooth"\}`\}/);
});
