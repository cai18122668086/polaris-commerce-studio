import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../components/video-studio/editing-workspace.tsx", import.meta.url), "utf8");

test("finished editing plays the light preview in the page and keeps HD for download", () => {
  const player = source.match(/<video id=\{`editing-film-\$\{task\.id\}`\}[^>]*>/);
  assert.ok(player, "finished-film player not found");
  assert.match(player[0], /src=\{mediaUrl\(\(preview \?\? final\)\.url\)\}/);
  assert.match(source, /\{final && <a href=\{mediaUrl\(final\.url\)\} download>下载高清视频<\/a>\}/);
});
