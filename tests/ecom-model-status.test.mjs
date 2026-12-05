import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { COMING_SOON, comingSoon, defaultModel, soonNote, staleSwitch } from "../features/ecom-video/model-status.ts";

const caps = (first_frame = true) => ({ text_only: true, first_frame, last_frame: false, max_ref_images: 0, max_ref_videos: 0, max_ref_audios: 0, audio_out: true });
const model = (id, label, over = {}) => ({ id, label, note: "", seconds: [4, 5, 6], resolutions: ["720p"], caps: caps(), availability: "available", availability_note: "", ...over });
const soon = (id, label, over = {}) => model(id, label, { availability: "coming_soon", availability_note: "即将上线，暂不可用", ...over });

// 正式站现在的清单：Seedance 五个即将上线
const catalog = [
  model("muse-video", "Muse"),
  model("minimax-h3", "MiniMax H3", { caps: caps(false) }),
  soon("seedance-2.0-mini", "Seedance 2.0 Mini"),
  soon("seedance-2.0", "Seedance 2.0"),
];

test("即将上线认 catalog 的 availability，不认型号名；没有这个字段 = 可用", () => {
  assert.equal(comingSoon(catalog[2]), true);
  assert.equal(comingSoon(catalog[0]), false);
  assert.equal(comingSoon(model("seedance-2.0-mini", "Seedance 2.0 Mini")), false, "覆盖文件切回可用后照常能选");
  assert.equal(comingSoon({ id: "old", label: "旧后端" }), false);
  assert.equal(comingSoon(undefined), false);
  assert.equal(COMING_SOON, "即将上线");
});

test("说明：后端给了就用，没给用通用的一句", () => {
  assert.equal(soonNote(soon("a", "A", { availability_note: "价格确认后开放" })), "价格确认后开放");
  assert.equal(soonNote(soon("a", "A", { availability_note: "" })), "即将上线，暂不可用");
});

test("默认模型不会是即将上线的", () => {
  assert.equal(defaultModel(catalog)?.id, "muse-video");
  // 即将上线的排在前面也跳过
  assert.equal(defaultModel([soon("s", "S"), model("muse-video", "Muse")])?.id, "muse-video");
  // 额外要求（要收首帧）：跳过只按文字出片的
  assert.equal(defaultModel([model("minimax-h3", "H3", { caps: caps(false) }), soon("s", "S"), model("muse-video", "Muse")], item => item.caps.first_frame)?.id, "muse-video");
  // 额外要求谁都不满足：退到第一个能用的，仍不选即将上线的
  assert.equal(defaultModel([soon("s", "S"), model("minimax-h3", "H3", { caps: caps(false) })], item => item.caps.first_frame)?.id, "minimax-h3");
  assert.equal(defaultModel([soon("s", "S")]), undefined);
});

test("旧项目存的是即将上线的型号：换成默认型号并提示一句", () => {
  const change = staleSwitch(catalog, ["seedance-2.0-mini", "seedance-2.0-mini", "muse-video"]);
  assert.equal(change?.to.id, "muse-video");
  assert.deepEqual(change?.from.map(item => item.id), ["seedance-2.0-mini"]);
  assert.equal(change?.notice, "Seedance 2.0 Mini 即将上线，暂不可用，已换成 Muse。");
  const two = staleSwitch(catalog, ["seedance-2.0", "seedance-2.0-mini"]);
  assert.equal(two?.notice, "Seedance 2.0 Mini、Seedance 2.0 即将上线，暂不可用，已换成 Muse。");
});

test("不用换：存的型号都能用、为空、已不在 catalog（另按已下线处理），或者没有能换的", () => {
  assert.equal(staleSwitch(catalog, ["muse-video", "minimax-h3"]), null);
  assert.equal(staleSwitch(catalog, [null, undefined, ""]), null);
  assert.equal(staleSwitch(catalog, ["retired-model"]), null);
  assert.equal(staleSwitch([soon("s", "S")], ["s"]), null);
});

test("页面接线：创作框和镜头设置都按即将上线置灰，项目页打开时自动换型号", () => {
  const box = readFileSync(new URL("../components/ecom-video/create-box.tsx", import.meta.url), "utf8");
  assert.match(box, /defaultModel\(models, usable\)/, "创作框默认型号跳过即将上线的");
  assert.match(box, /comingSoon\(item\) \? soonNote\(item\)/, "创作框的型号下拉里即将上线的不能点");
  assert.match(box, /<em>\{COMING_SOON\}<\/em>/, "名称后面写「即将上线」");
  const view = readFileSync(new URL("../components/ecom-video/project-view.tsx", import.meta.url), "utf8");
  assert.match(view, /comingSoon\(option\) \? COMING_SOON/, "镜头的型号下拉里即将上线的不能选");
  assert.match(view, /staleSwitch\(catalog\.video_models/, "项目页打开时换掉即将上线的型号");
});
