import assert from "node:assert/strict";
import test from "node:test";
import {
  actionBlock, fitNotice, speakOnlyNote, TALK_TITLE_BARS, titleBarName, genderName, lineBlock, narrationName, QUOTE_NOTE, TALK_NARRATIONS, TALK_SILENT_NOTE, TALK_SILENT_SECONDS, talkSilent, pickFeature, quoteDetail, quoteLabel, rewriteBlock, scriptNotes, talkBusy, talkCopy, talkFailure, talkGroups, talkLength, talkMissing, TALK_GENDERS,
  AI_CONTENT_NOTE, ctaName, lipNote, personFrom, personLabel, personNote, talkLengthLabel,
  redoConfirm, cardStatus, QUEUED_LABEL, QUEUED_NOTE, talkClipMuted, finalLength, talkSecondsLabel, shotSkipped, talkShotNote, talkShotQueue, talkShotStatus, talkSteps, talkView, talkWait, voiceName, MINUTE, ecomVoices, voiceCloneEntry, VOICE_LIBRARY_PATH,
} from "../features/ecom-video/rules.ts";

const shot = (over = {}) => ({
  id: "s", role: "手持展示", kind: "手持展示", scale: "近景", seconds: 8, image_status: "idle", video_status: "idle",
  video_stage: null, image_error: null, video_error: null, ...over,
});
const line = (index, shotIndex, over = {}) => ({ index, shot: shotIndex, text: `第 ${index + 1} 句`, action: `动作 ${index + 1}`, tag: "亮相", start: null, end: null, ...over });
const script = (over = {}) => ({
  category: "身体护理", dense_text: false, target_seconds: 30, chars: 164, chars_min: 156, chars_max: 171,
  scene: { key: "fabric", name: "织物铺底俯拍", text: "", can_change: true }, voice: "v1", subtitles: true, warnings: [],
  lines: [line(0, 0), line(1, 0), line(2, 1), line(3, 2), line(4, 3)], ...over,
});
const produce = (stage, over = {}) => ({ stage, error: null, started_at: null, typical_seconds: 600, slow_seconds: 1020, ...over });
const project = (over = {}) => ({
  plan_status: "planned", final_status: "idle", final_error: null, plan_error: null,
  shots: [shot({ id: "a" }), shot({ id: "b" }), shot({ id: "c" }), shot({ id: "d" })], script: script(), produce: produce("idle"), ...over,
});
const voiced = () => script({ lines: script().lines.map((item, index) => ({ ...item, start: index * 3, end: index * 3 + 2.8 })) });

test("选功能：没开的回到手持讲解，手持讲解也没开回到自由创作", () => {
  const features = [{ id: "handheld", enabled: true }, { id: "koubo", enabled: false }];
  assert.equal(pickFeature("handheld", features), "handheld");
  assert.equal(pickFeature("free", features), "free");
  assert.equal(pickFeature("koubo", features), "handheld");
  assert.equal(pickFeature("promo", features), "handheld");
  assert.equal(pickFeature(null, features), "handheld");
  assert.equal(pickFeature("handheld", undefined), "free");
  assert.equal(pickFeature("handheld", [{ id: "handheld", enabled: false }]), "free");
});

test("创建页：商品图、商品名、卖点必填，价格可空", () => {
  assert.equal(talkMissing({ images: 0, name: "身体乳", points: "轻" }), "先上传商品图");
  assert.equal(talkMissing({ images: 1, name: "  ", points: "轻" }), "写上商品名");
  assert.equal(talkMissing({ images: 1, name: "身体乳", points: "" }), "写几条卖点");
  assert.equal(talkMissing({ images: 5, name: "身体乳", points: "轻" }), "");
});

test("音色名：没选取第一个，目录里没有的照实说", () => {
  const voices = [{ id: "v1", name: "年轻女声" }, { id: "v2", name: "沉稳男声" }];
  assert.equal(voiceName(voices, "v2"), "沉稳男声");
  assert.equal(voiceName(voices, ""), "年轻女声");
  assert.equal(voiceName(voices, "gone"), "已下线的音色");
  assert.equal(voiceName(undefined, ""), "默认音色");
});

test("项目页状态：写稿中 → 确认 → 生成中 → 成片 / 失败", () => {
  assert.equal(talkView(project({ plan_status: "planning" })), "writing");
  assert.equal(talkView(project({ plan_status: "failed" })), "script_failed");
  assert.equal(talkView(project({ script: null })), "script_failed");
  assert.equal(talkView(project()), "confirm");
  assert.equal(talkView(project({ produce: undefined })), "confirm");
  for (const stage of ["voice", "frames", "videos", "compose"]) assert.equal(talkView(project({ produce: produce(stage) })), "producing");
  assert.equal(talkView(project({ produce: produce("ready"), final_status: "ready" })), "ready");
  assert.equal(talkView(project({ produce: produce("failed") })), "failed");
  // 成片后单镜重做或重新合成：阶段还写着 ready 也算生成中
  assert.equal(talkView(project({ produce: produce("ready"), final_status: "running" })), "producing");
  assert.equal(talkView(project({ produce: produce("ready"), final_status: "ready", shots: [shot({ video_status: "running" })] })), "producing");
  assert.equal(talkBusy(project({ plan_status: "planning" })), true);
  assert.equal(talkBusy(project({ produce: produce("videos") })), true);
  assert.equal(talkBusy(project()), false);
  assert.equal(talkBusy(project({ produce: produce("failed") })), false);
});

test("口播稿长度：按字数区间估时长，超出和不足各给一句话", () => {
  assert.deepEqual(talkLength(script()), { seconds: 30, over: "", note: "和 30 秒相符" });
  const long = talkLength(script({ chars: 190 }));
  assert.equal(long.over, "long");
  assert.equal(long.seconds, 35);
  assert.match(long.note, /多 19 个字/);
  const short = talkLength(script({ chars: 120 }));
  assert.equal(short.over, "short");
  assert.equal(short.seconds, 22);
  assert.match(short.note, /少 36 个字/);
  assert.equal(talkLength(script({ chars_min: 0, chars_max: 0, chars: 0 })).seconds, 30);
});

test("改一句：不能空，最多 60 个字", () => {
  assert.equal(lineBlock("  "), "这一句不能是空的");
  assert.equal(lineBlock("好".repeat(60)), "");
  assert.match(lineBlock("好".repeat(61)), /最多 60 个字，现在 61 个字/);
});

test("重写：后端给了剩余 0 次才拦，不给时不拦", () => {
  assert.equal(rewriteBlock(script()), "");
  assert.equal(rewriteBlock(script({ rewrites_left: 3 })), "");
  assert.match(rewriteBlock(script({ rewrites_left: 0 })), /已经重写 10 次/);
  // 不加配音的片子按钮叫「重新设计」，改的是画面说明
  assert.match(rewriteBlock(script({ rewrites_left: 0, silent: true })), /已经重新设计 10 次.*画面说明/);
  assert.doesNotMatch(rewriteBlock(script({ rewrites_left: 0, silent: true })), /句子/);
  assert.equal(rewriteBlock(null), "");
});

test("按镜头分组：镜头行还没建也能分，景别和用途取自镜头", () => {
  const groups = talkGroups(script().lines, project().shots);
  assert.deepEqual(groups.map(group => group.lines.map(item => item.index)), [[0, 1], [2], [3], [4]]);
  assert.equal(groups[0].kind, "手持展示");
  assert.equal(groups[0].scale, "近景");
  const bare = talkGroups(script().lines, []);
  assert.equal(bare.length, 4);
  assert.equal(bare[0].shot, undefined);
  assert.equal(bare[0].kind, "");
  assert.equal(talkGroups([], [shot(), shot()]).length, 2);
});

test("进度四格：配音 → 首帧图 → 视频 → 合成", () => {
  const states = value => talkSteps(value).map(step => step.state);
  const values = value => talkSteps(value).map(step => step.value);
  assert.deepEqual(talkSteps(project()).map(step => step.label), ["配音", "首帧图", "视频", "合成"]);
  assert.deepEqual(states(project()), ["todo", "todo", "todo", "todo"]);
  assert.deepEqual(values(project()), ["—", "0/4", "0/4", "—"]);
  assert.deepEqual(states(project({ produce: produce("voice") })), ["doing", "todo", "todo", "todo"]);
  const frames = project({ produce: produce("frames"), script: voiced(), shots: [shot({ image_status: "ready", video_status: "running" }), shot({ image_status: "running" }), shot(), shot()] });
  assert.deepEqual(states(frames), ["done", "doing", "doing", "todo"]);
  assert.deepEqual(values(frames), ["已配好", "1/4", "0/4", "—"]);
  const ready = shot({ image_status: "ready", video_status: "ready" });
  assert.deepEqual(states(project({ produce: produce("compose"), script: voiced(), final_status: "running", shots: [ready, ready, ready, ready] })), ["done", "done", "done", "doing"]);
  const done = project({ produce: produce("ready"), script: voiced(), final_status: "ready", shots: [ready, ready, ready, ready] });
  assert.deepEqual(states(done), ["done", "done", "done", "done"]);
  assert.deepEqual(values(done), ["已配好", "4/4", "4/4", "已合成"]);
  // 成片后重做一镜：旧成片还在，但合成这一格回到未完成
  const redo = project({ produce: produce("videos"), script: voiced(), final_status: "ready", shots: [ready, shot({ image_status: "ready", video_status: "running" }), ready, ready] });
  assert.deepEqual(states(redo), ["done", "done", "doing", "todo"]);
  // 一镜失败
  const broken = project({ produce: produce("failed"), script: voiced(), shots: [ready, shot({ image_status: "ready", video_status: "failed" }), ready, ready] });
  assert.deepEqual(states(broken), ["done", "done", "failed", "todo"]);
  assert.deepEqual(states(project({ produce: produce("failed") })), ["failed", "todo", "todo", "todo"]);
});

test("失败在哪一步：后端给了就用，否则按镜头、成片、配音时间推断", () => {
  assert.equal(talkFailure(project()), null);
  assert.equal(talkFailure(project({ produce: produce("videos") })), null);
  const voice = talkFailure(project({ produce: produce("failed", { error: "配音校不进 30 秒" }) }));
  assert.deepEqual(voice, { step: "voice", title: "配音没有完成", reason: "配音校不进 30 秒" });
  assert.equal(talkFailure(project({ produce: produce("failed"), script: voiced(), shots: [shot({ image_status: "failed" })] })).step, "frames");
  assert.equal(talkFailure(project({ produce: produce("failed"), script: voiced(), shots: [shot({ image_status: "failed" }), shot({ video_status: "failed" })] })).step, "videos");
  const compose = talkFailure(project({ produce: produce("failed"), script: voiced(), final_status: "failed", final_error: "片段太短" }));
  assert.equal(compose.step, "compose");
  assert.equal(compose.reason, "片段太短");
  assert.equal(talkFailure(project({ produce: produce("failed"), script: voiced() })).step, "produce");
  assert.equal(talkFailure(project({ produce: produce("failed", { failed_stage: "compose" }) })).step, "compose");
  assert.match(talkFailure(project({ produce: produce("failed") })).reason, /可以重试/);
  // 首帧和视频各有镜头失败：标题不单说其中一种；只有一种失败时照旧
  const both = [shot({ image_status: "failed" }), shot({ image_status: "ready", video_status: "failed" })];
  assert.equal(talkFailure(project({ produce: produce("failed", { failed_stage: "frames" }), script: voiced(), shots: both })).title, "有镜头没有做出来");
  assert.equal(talkFailure(project({ produce: produce("failed", { failed_stage: "frames" }), script: voiced(), shots: [shot({ image_status: "failed" })] })).title, "有首帧图没出来");
});

test("镜头卡片状态", () => {
  assert.equal(talkShotStatus(shot(), "confirm"), "确认后生成");
  assert.equal(talkShotStatus(shot(), "producing"), "排队中");
  assert.equal(talkShotStatus(shot(), "failed"), "待生成");
  assert.equal(talkShotStatus(shot({ image_status: "running" }), "producing"), "正在出首帧图");
  // 配音阶段 4 个镜头的首帧都被标成进行中，实际在配音；第 1 镜出图时其余镜头在等它
  assert.equal(talkShotStatus(shot({ image_status: "running" }), "producing", "voice"), "正在配音");
  assert.equal(talkShotStatus(shot({ image_status: "running" }), "producing", "first"), "等第 1 镜的首帧图");
  assert.equal(talkShotStatus(shot({ image_status: "ready" }), "producing", "first"), "首帧图已出，等出视频");
  const running = [0, 1, 2, 3].map(() => shot({ image_status: "running" }));
  assert.deepEqual([0, 1, 2, 3].map(i => talkShotQueue({ produce: produce("voice"), shots: running }, i)), [null, "first", "first", "first"]);
  assert.deepEqual([0, 1, 2, 3].map(i => talkShotQueue({ produce: produce("frames"), shots: running }, i)), [null, "first", "first", "first"]);
  const firstDone = [shot({ image_status: "ready" }), ...running.slice(1)];
  assert.deepEqual([0, 1, 2, 3].map(i => talkShotQueue({ produce: produce("frames"), shots: firstDone }, i)), [null, null, null, null]);
  assert.equal(talkShotStatus(shot({ image_status: "ready" }), "producing"), "首帧图已出，等出视频");
  assert.equal(talkShotStatus(shot({ image_status: "ready" }), "failed"), "首帧图已出");
  assert.equal(talkShotStatus(shot({ image_status: "ready", video_status: "running", video_stage: "queued" }), "producing"), "视频排队中");
  assert.equal(talkShotStatus(shot({ image_status: "ready", video_status: "running" }), "producing"), "视频生成中");
  assert.equal(talkShotStatus(shot({ image_status: "ready", video_status: "ready" }), "ready"), "视频已出 · 8 秒");
  assert.equal(talkShotStatus(shot({ image_status: "failed" }), "producing"), "首帧图没出来");
  assert.equal(talkShotStatus(shot({ image_status: "ready", video_status: "failed" }), "failed"), "视频没出来");
  // 跳过的镜头（12-06）：首帧图出了也写「已跳过」，卡片灰态
  assert.equal(talkShotStatus(shot({ image_status: "ready", video_status: "skipped" }), "ready"), "已跳过");
  assert.equal(talkShotStatus(shot({ image_status: "skipped", video_status: "skipped" }), "producing"), "已跳过");
  assert.equal(shotSkipped(shot({ image_status: "ready", video_status: "skipped" })), true);
  assert.equal(shotSkipped(shot({ image_status: "ready", video_status: "ready" })), false);
  assert.equal(shotSkipped(undefined), false);
});

test("页头和成片卡片的时长：成片出好写实际时长，否则写约多少秒", () => {
  assert.equal(finalLength({ target_seconds: 25, final_seconds: 21.3 }, true), "21 秒");
  assert.equal(finalLength({ target_seconds: 25, final_seconds: 21.3 }, false), "约 25 秒");
  assert.equal(finalLength({ target_seconds: 25, final_seconds: null }, true), "约 25 秒");
  assert.equal(finalLength({ target_seconds: 25 }, true), "约 25 秒");
});

test("等待文案：不报预计时间，按登记表的两个时长换说法，始终说可以先离开", () => {
  const p = produce("videos");
  const early = talkWait(p, 30_000);
  assert.match(early, /可以先离开/);
  assert.doesNotMatch(early, /已等/);
  assert.match(talkWait(p, 3 * MINUTE), /^已等 3 分钟。.*可以先离开/);
  assert.match(talkWait(p, 11 * MINUTE), /比平时久一些/);
  assert.match(talkWait(p, 18 * MINUTE), /线路比较忙.*不用守着/);
  for (const elapsed of [0, 3 * MINUTE, 11 * MINUTE, 18 * MINUTE]) assert.doesNotMatch(talkWait(p, elapsed), /约|预计|还要|通常/);
  // 后端没给时长时用登记表现在的数兜底
  assert.match(talkWait(null, 11 * MINUTE), /比平时久一些/);
  assert.match(talkWait({ typical_seconds: 60, slow_seconds: 120 }, 90_000), /比平时久一些/);
});

test("生成按钮：带总积分；报价没到不写数字", () => {
  const quote = { credits: 186, parts: { voice: 2, images: 24, videos: 160 } };
  assert.equal(quoteLabel(quote), "生成视频 · 186 积分");
  assert.equal(quoteLabel(undefined), "生成视频");
  assert.equal(quoteLabel(quote, "重新生成"), "重新生成 · 186 积分");
  assert.match(quoteDetail(quote), /配音 2 \+ 首帧图 24 \+ 视频 160 积分/);
  assert.equal(quoteDetail(undefined), "");
});

test("穿搭上身：和手持讲解同一个创作框，按功能换文案和输入提示", () => {
  const features = [{ id: "handheld", enabled: true }, { id: "wear", enabled: true }, { id: "koubo", enabled: false }];
  assert.equal(pickFeature("wear", features), "wear");
  assert.equal(pickFeature("koubo", features), "handheld");
  const wear = talkCopy("wear");
  const hand = talkCopy("handheld");
  assert.match(wear.slot, /服装或鞋/);
  assert.match(wear.imageHint, /这个功能适合衣服、鞋、包这类穿戴的商品/);
  assert.match(wear.imageHint, /白底图或平铺图/);
  assert.equal(wear.gender, true);
  // 「模特是不是虚构的」不再写死在文案里，按有没有上传模特照说（ecom-talk-refs.test.mjs）
  assert.doesNotMatch(wear.note, /虚构/);
  assert.deepEqual(wear.refs, { product: "服装或鞋", person: "模特", scene: "场景" });
  assert.equal(hand.refs, undefined);
  assert.equal(hand.slot, "商品图");
  assert.equal(hand.imageHint, "");
  assert.equal(hand.gender, false);
  // 没登记文案的功能用手持讲解的
  assert.equal(talkCopy("demo"), hand);
  assert.equal(talkCopy(undefined), hand);
  assert.equal(talkMissing({ images: 0, name: "开衫", points: "软", feature: "wear" }), "先上传服装或鞋的图片");
  assert.equal(talkMissing({ images: 0, name: "开衫", points: "软", feature: "handheld" }), "先上传商品图");
  assert.equal(talkMissing({ images: 1, name: "开衫", points: "软", feature: "wear" }), "");
});

test("口播带货：同一个创作框，只多一个出镜人物（女 / 男）", () => {
  const features = [{ id: "handheld", enabled: true }, { id: "koubo", enabled: true }, { id: "wear", enabled: true }];
  assert.equal(pickFeature("koubo", features), "koubo");
  const koubo = talkCopy("koubo");
  assert.notEqual(koubo, talkCopy("handheld"));
  assert.match(koubo.lead, /对着镜头讲/);
  assert.equal(koubo.slot, "商品图");
  assert.match(koubo.imageHint, /正面/);
  assert.equal(koubo.gender, true);
  assert.equal(koubo.genderLabel, "出镜人物");
  // 不加多余的选项：没有「配音：加 / 不加」
  assert.equal(koubo.narration, false);
  // 虚构不虚构按有没有上传 / 选形象来说，不写死在说明里
  assert.doesNotMatch(koubo.note, /虚构|25 秒/);
  assert.deepEqual(koubo.refs, { product: "商品图", person: "出镜人物", scene: "场景" });
  assert.equal(koubo.library, true);
  assert.equal(koubo.aiNotice, true);
  assert.equal(talkCopy("handheld").library, undefined);
  assert.equal(talkCopy("wear").genderLabel, "模特");
  assert.equal(talkMissing({ images: 0, name: "保温杯", points: "轻", feature: "koubo" }), "先上传商品图");
  assert.equal(talkMissing({ images: 1, name: "保温杯", points: "轻", feature: "koubo" }), "");
});

test("成片页：个别镜头上的一句提示，只在成片后、这一镜没在重做时显示", () => {
  const script = { shot_notes: ["", "这一镜口型可能没对上，可单独重做", " "] };
  assert.equal(talkShotNote(script, 1, "ready"), "这一镜口型可能没对上，可单独重做");
  assert.equal(talkShotNote(script, 0, "ready"), "");
  assert.equal(talkShotNote(script, 2, "ready"), "");
  assert.equal(talkShotNote(script, 5, "ready"), "");
  assert.equal(talkShotNote(script, 1, "producing"), "");
  assert.equal(talkShotNote(script, 1, "ready", true), "");
  // 别的功能没有这个字段
  assert.equal(talkShotNote({}, 1, "ready"), "");
  assert.equal(talkShotNote(null, 1, "ready"), "");
});

test("左栏：手持讲解、功能演示、开箱合成一个桌拍带货，旧地址都打开桌拍带货；口播带货、穿搭上身不动", async () => {
  const { ECOM_SECTIONS, SOON_FEATURES, currentFeature } = await import("../components/ecom-video/sections.ts");
  assert.deepEqual(ECOM_SECTIONS.map(section => section.id), ["ecom", "free", "canvas"]);
  assert.ok(ECOM_SECTIONS.every(section => section.items.every(item => item.route !== "/ecom-video/reference")));
  const items = ECOM_SECTIONS.find(section => section.id === "ecom").items;
  assert.deepEqual(items.map(item => item.id), ["desk", "koubo", "wear"]);
  assert.equal(items[0].title, "桌拍带货");
  assert.equal(items[0].route, "/ecom-video?f=desk");
  const koubo = items.find(item => item.id === "koubo");
  assert.equal(koubo.soon, undefined);
  assert.equal(koubo.route, "/ecom-video?f=koubo");
  assert.deepEqual(items.filter(item => item.soon), []);
  assert.ok(!SOON_FEATURES.includes("koubo"));
  for (const old of ["handheld", "demo", "unbox"]) assert.equal(currentFeature(old), "desk");
  assert.equal(currentFeature("wear"), "wear");
});

test("桌拍带货：默认功能；旧的手持讲解（legacy）不再有创作框", () => {
  const features = [{ id: "desk", enabled: true }, { id: "koubo", enabled: true }, { id: "handheld", enabled: true, legacy: true }];
  assert.equal(pickFeature(null, features), "desk");
  assert.equal(pickFeature("handheld", features), "desk");
  assert.equal(pickFeature("koubo", features), "koubo");
  const copy = talkCopy("desk");
  assert.deepEqual(copy.refs, { product: "商品图", package: "包装照" });
  assert.equal(copy.titleBar, true);
  assert.equal(copy.aiNotice, true);
  assert.equal(copy.gender, false);
  assert.equal(talkCopy("handheld").titleBar, undefined);
  assert.deepEqual([...TALK_TITLE_BARS], ["on", "off"]);
  assert.equal(titleBarName("off"), "不加");
});

test("桌拍带货：只能讲的卖点写明；降级成短版时先说一句", () => {
  assert.equal(speakOnlyNote({ mode: "standard", speak_only: [] }), "");
  assert.equal(speakOnlyNote({}), "");
  assert.equal(speakOnlyNote({ mode: "standard", speak_only: ["抗菌"] }), "这几条卖点只能讲，无法演示：「抗菌」。");
  assert.equal(speakOnlyNote({ mode: "short", speak_only: ["抗菌", "可水洗"] }),
    "能在画面里演示的卖点不多，这条改成了约 25 秒的短版。这几条卖点只能讲，无法演示：「抗菌」、「可水洗」。");
});

test("穿搭上身：模特只有女、男，默认女", () => {
  assert.deepEqual([...TALK_GENDERS], ["female", "male"]);
  assert.equal(genderName(TALK_GENDERS[0]), "女");
  assert.equal(genderName("male"), "男");
});

test("确认稿页：不太适合这个功能的提醒单独拿出来，其余提醒照常", () => {
  const fit = "这个功能适合衣服、鞋、包这类穿戴的商品，这件商品看起来不是，效果可能不好。";
  const other = "第 3 句有 28 个字，建议不超过 24 个字";
  assert.equal(fitNotice([fit, other]), fit);
  assert.deepEqual(scriptNotes([fit, other]), [other]);
  assert.equal(fitNotice([other]), "");
  assert.equal(fitNotice(undefined), "");
  assert.deepEqual(scriptNotes(null), []);
});

test("穿搭上身：配音可以选加或不加，默认加；手持讲解没有这个选项", () => {
  assert.deepEqual([...TALK_NARRATIONS], ["on", "off"]);
  assert.equal(narrationName(TALK_NARRATIONS[0]), "加");
  assert.equal(narrationName("off"), "不加");
  assert.equal(talkCopy("wear").narration, true);
  assert.equal(talkCopy("handheld").narration, false);
  assert.equal(talkCopy("koubo").narration, false);
  assert.equal(TALK_SILENT_SECONDS, 22);
  assert.match(TALK_SILENT_NOTE, /约 22 秒/);
  assert.match(TALK_SILENT_NOTE, /没有口播和字幕/);
});

test("不加配音的项目：写稿中看设置，有稿子看稿子", () => {
  assert.equal(talkSilent({ script: null, settings: { narration: false } }), true);
  assert.equal(talkSilent({ script: null, settings: { narration: true } }), false);
  assert.equal(talkSilent({ script: null, settings: {} }), false);
  assert.equal(talkSilent({ script: script({ silent: true }), settings: {} }), true);
  assert.equal(talkSilent({ script: script(), settings: { narration: false } }), false);
});

test("不加配音：进度只有首帧图、视频、合成三格；报价明细不列配音", () => {
  const silent = script({ silent: true, chars: 0, lines: script().lines.map(item => ({ ...item, text: "" })) });
  assert.deepEqual(talkSteps(project({ script: silent })).map(step => step.key), ["frames", "videos", "compose"]);
  assert.deepEqual(talkSteps(project()).map(step => step.key), ["voice", "frames", "videos", "compose"]);
  const ready = project({ script: silent, produce: produce("ready"), final_status: "ready",
    shots: [shot({ image_status: "ready", video_status: "ready" })] });
  assert.deepEqual(talkSteps(ready).map(step => step.state), ["done", "done", "done"]);
  assert.equal(quoteDetail({ credits: 88, parts: { voice: 0, images: 40, videos: 48 } }), "首帧图 40 + 视频 48 积分；失败的部分自动退回");
  assert.match(quoteDetail({ credits: 90, parts: { voice: 2, images: 40, videos: 48 } }), /^配音 2 \+ 首帧图 40/);
});

test("不加配音：改画面说明不能空，最多 40 个字", () => {
  assert.equal(actionBlock("  "), "画面说明不能是空的");
  assert.equal(actionBlock("手插进口袋再拿出来"), "");
  assert.match(actionBlock("字".repeat(41)), /最多 40 个字，现在 41 个字/);
});

test("生成按钮旁边说明：按钮上的积分是上限，按实际用量结算", () => {
  assert.equal(QUOTE_NOTE, "按实际用量结算，多扣的会退回");
  assert.ok([...QUOTE_NOTE].length <= 16);
});

test("镜头卡片：人对镜头说话的片段默认静音，别的镜头照常有声", () => {
  assert.equal(talkClipMuted("人物口播"), true);
  for (const kind of ["手持特写", "手持展示", "细节特写", "使用场景", "", undefined, null]) assert.equal(talkClipMuted(kind), false);
});

test("创建页时长：口播带货写「约 25 秒」，别的功能照写", () => {
  assert.equal(talkSecondsLabel({ about_seconds: true }, 25), "约 25 秒");
  assert.equal(talkSecondsLabel({ about_seconds: false }, 30), "30 秒");
  assert.equal(talkSecondsLabel({}, 30), "30 秒");
});

test("配音阶段第 1 镜已经在出首帧：第 1 镜不写「正在配音」", () => {
  const running = [0, 1, 2, 3].map(i => shot({ id: String(i), image_status: "running" }));
  const p = { produce: produce("voice"), shots: running };
  assert.equal(talkShotStatus(running[0], "producing", talkShotQueue(p, 0)), "正在出首帧图");
  assert.equal(talkShotStatus(running[1], "producing", talkShotQueue(p, 1)), "等第 1 镜的首帧图");
});

test("重出画面、重做视频先确认：写明这一镜扣多少积分", () => {
  const ready = [0, 1, 2, 3].map(i => shot({ id: String(i), image_status: "ready", image_file: `f${i}.jpg`, video_status: "ready", image_credits: 5, video_credits: 16 }));
  assert.equal(redoConfirm("image", ready, "3"), "重出第 4 镜的画面？会重出首帧图和这一镜的视频，做完自动重新合成，扣 21 积分（首帧图 5 + 视频 16）；没做成的部分会退回。");
  assert.equal(redoConfirm("video", ready, "1"), "重做第 2 镜的视频？首帧图不变，做完自动重新合成，扣 16 积分；没做成的部分会退回。");
  // 后端没给出价格（模型已停用等）：不写数字
  const unpriced = ready.map(item => ({ ...item, image_credits: null, video_credits: null }));
  assert.match(redoConfirm("image", unpriced, "0"), /按这一镜的首帧图和视频扣积分/);
  assert.match(redoConfirm("video", unpriced, "0"), /按这一镜的视频扣积分/);
  // 第 1 镜首帧失败、其余镜头还没开始：重试会把没做的一起接着做
  const stalled = [shot({ id: "0", image_status: "failed", image_credits: 5, video_credits: 16 }), ...[1, 2, 3].map(i => shot({ id: String(i), image_credits: 5, video_credits: 16 }))];
  assert.match(redoConfirm("image", stalled, "0"), /没做完的镜头会一起接着做，按实际做的首帧图和视频扣积分/);
});

test("音色来源和数字人口播同一套：系统音色库的普通话音色 + 我的克隆音色", () => {
  const list = [
    { id: "qy-voice-1", name: "数字人自带", language: undefined },
    { id: "mm-voice-a", name: "温暖女声", language: "中文 (普通话)" },
    { id: "mm-voice-b", name: "粤语女声", language: "中文 (粤语)" },
    { id: "mm-voice-c", name: "English", language: "英文" },
    { id: "mm-voice-d", name: "停用的", language: "中文 (普通话)", available: false },
    { id: "cv-voice-1", name: "我的声音", source: "own", available: true },
    { id: "cv-voice-2", name: "账号变了的", source: "own", available: false },
  ];
  assert.deepEqual(ecomVoices(list).map(item => item.id), ["mm-voice-a", "cv-voice-1"]);
  // 原来固定的几个音色一直保留
  assert.deepEqual(ecomVoices(list, ["mm-voice-b"]).map(item => item.id), ["mm-voice-a", "mm-voice-b", "cv-voice-1"]);
  // 没有克隆音色：「我的声音」是空的，系统音色照常
  const none = ecomVoices(list.filter(item => item.source !== "own"));
  assert.equal(none.some(item => item.source === "own"), false);
  assert.equal(none.length, 1);
});

test("没有克隆音色时的入口：开通了去声音库克隆，没开通照实说", () => {
  assert.equal(VOICE_LIBRARY_PATH, "/video-studio/voices");
  assert.deepEqual(voiceCloneEntry(true), { label: "去声音库克隆", hint: "" });
  const closed = voiceCloneEntry(false);
  assert.match(closed.label, /暂未开通/);
  assert.match(closed.hint, /先用系统声音/);
});

test("排在后面还没轮到的项目：项目页、镜头、步骤条、历史卡片都说排队中", () => {
  const held = project({ produce: { stage: "voice", queued: true, started_at: new Date().toISOString() }, shots: [0, 1, 2, 3].map(i => shot({ id: String(i), image_status: "running" })) });
  assert.equal(QUEUED_LABEL, "排队中，前面还有任务在做");
  assert.equal(talkWait(held.produce, 5 * MINUTE), QUEUED_NOTE);
  assert.equal(talkShotQueue(held, 0), "held");
  assert.equal(talkShotStatus(held.shots[0], "producing", talkShotQueue(held, 0)), "排队中");
  assert.equal(talkSteps(held).find(step => step.key === "voice").value, "排队中");
  assert.deepEqual(cardStatus({ status: "generating", queued: true, final_status: "idle", plan_status: "planned", clips_ready: 0, shot_count: 4, mode: "talk" }, 20 * MINUTE),
    { status: "generating", label: QUEUED_LABEL, spinning: false });
  // 轮到之后回到平常的说法
  const going = { ...held, produce: { ...held.produce, queued: false } };
  assert.equal(talkShotQueue(going, 0), null);
  assert.notEqual(talkWait(going.produce, 0), QUEUED_NOTE);
  assert.equal(talkSteps(going).find(step => step.key === "voice").value, "配音中");
  assert.equal(cardStatus({ status: "generating", queued: false, final_status: "idle", plan_status: "planned", clips_ready: 0, shot_count: 4, mode: "talk" }).label, "生成中");
});

test("口播带货：时长带镜头数，出镜人物、下单引导、口型精修、AI 生成标注", () => {
  const koubo = talkCopy("koubo");
  const feature = { about_seconds: true };
  assert.equal(talkLengthLabel(feature, 35, koubo.shotsBySeconds), "约 35 秒 · 7 镜");
  assert.equal(talkLengthLabel(feature, 18, koubo.shotsBySeconds), "约 18 秒 · 4 镜");
  assert.equal(talkLengthLabel({}, 30), talkSecondsLabel({}, 30));

  const fiction = { kind: "fiction" };
  const persona = { kind: "persona", id: "p1", name: "小林", voice: "v1" };
  assert.equal(personLabel(fiction, "male", false), "虚构 · 男");
  assert.equal(personLabel(persona, "female", false), "小林");
  assert.equal(personLabel(persona, "female", true), "上传的照片");
  assert.equal(personFrom(persona, false), "persona:p1");
  assert.equal(personFrom(persona, true), "");
  assert.equal(personFrom(fiction, false), "");
  assert.match(personNote(persona), /固定形象「小林」/);
  assert.equal(personNote(fiction), "");

  assert.equal(ctaName("off"), "不带");
  assert.equal(ctaName("on"), "带");
  assert.match(lipNote({ credits: 120, shots: 4, minutes: 3 }), /4 个人物镜头，多 120 积分，多等约 3 分钟/);
  assert.match(lipNote(null), /按实际精修的镜头另算积分/);
  assert.equal(AI_CONTENT_NOTE, "发布时按平台规则标注 AI 生成内容");
  const quote = { credits: 300, parts: { voice: 10, images: 70, videos: 100, lip: 120 } };
  assert.match(quoteDetail(quote), /口型精修 120/);
  assert.doesNotMatch(quoteDetail({ ...quote, parts: { ...quote.parts, lip: 0 } }), /口型精修/);
});
