import assert from "node:assert/strict";
import test from "node:test";
import {
  acceptImages, busyNote, cardStatus, chainReady, chainedShot, missingInput, nearest, optionsWithCurrent,
  aspectBlock, aspectFor, aspectsText, audioBlock, frameless, modelBlock, modelLine, priceText, secondsBlock, secondsFor, secondsHint, secondsText, uploadFrameBlock,
  tickClock, waitKind, elapsedSince, MINUTE,
  projectProgress, shotCountFor, shotError, singleStatus, stageLabel,
} from "../features/ecom-video/rules.ts";

const shot = (over = {}) => ({
  id: "s", role: "", seconds: 5, image_prompt: "画面", video_prompt: "运动", image_status: "idle", video_status: "idle",
  video_stage: null, image_error: null, video_error: null, chain_previous: false, ...over,
});

test("接上一镜：第一镜开关无效；上一镜出片中或已出片才能排上", () => {
  assert.equal(chainedShot({ chain_previous: true }, 0), false);
  assert.equal(chainedShot({ chain_previous: true }, 1), true);
  assert.equal(chainReady(undefined), false);
  assert.equal(chainReady({ video_status: "idle" }), false);
  assert.equal(chainReady({ video_status: "failed" }), false);
  for (const status of ["ready", "running", "waiting"]) assert.equal(chainReady({ video_status: status }), true);
});

test("进度：接上一镜的镜头不计入分镜图，可出图/可出片判断正确", () => {
  const project = { shots: [
    shot({ image_status: "ready", video_status: "ready" }),
    shot({ chain_previous: true, video_status: "idle" }),
    shot({ image_status: "failed", image_error: "超时" }),
    shot({ image_status: "ready", video_status: "running", video_stage: "queued" }),
  ] };
  const progress = projectProgress(project);
  assert.equal(progress.imageTotal, 3);
  assert.equal(progress.images, 2);
  assert.equal(progress.clips, 1);
  assert.equal(progress.total, 4);
  assert.equal(progress.seconds, 20);
  assert.equal(progress.queued, 1);
  assert.equal(progress.failed, 1);
  assert.equal(progress.needImages, true);
  assert.equal(progress.needClips, true, "接上一镜的镜头不需要分镜图也能出片");
  assert.equal(busyNote(progress), "1 个排队，1 个失败");
});

test("进度：分镜图都没出、也没有接上一镜时不能出片", () => {
  const progress = projectProgress({ shots: [shot(), shot({ image_status: "running" })] });
  assert.equal(progress.needClips, false);
  assert.equal(progress.needImages, true);
  assert.equal(busyNote(progress), "");
});

test("镜头状态文案与失败原因", () => {
  assert.equal(stageLabel(shot({ video_status: "waiting" })), "等上一镜出片");
  assert.equal(stageLabel(shot({ video_status: "running", video_stage: "queued" })), "排队中");
  assert.equal(stageLabel(shot({ video_status: "running", video_stage: "generating" })), "视频生成中", "不写某个模型的分钟数");
  assert.equal(stageLabel(shot({ image_status: "running" })), "正在出分镜图");
  assert.equal(shotError(shot({ video_status: "failed", video_error: "积分不足，已退回" })), "积分不足，已退回");
  assert.match(shotError(shot({ video_status: "failed" })), /可以重试/);
  assert.match(shotError(shot({ image_status: "failed", image_error: "  " })), /分镜图没有出来/);
  assert.equal(shotError(shot()), "");
});

test("自由创作的状态一句话", () => {
  assert.equal(singleStatus({ shots: [] }), "没有镜头");
  assert.equal(singleStatus({ shots: [shot({ image_status: "running" })] }), "正在按描述出首帧，出好自动生成视频");
  assert.equal(singleStatus({ shots: [shot({ image_status: "ready", video_status: "running", video_stage: "queued" })] }), "排队中");
  assert.equal(singleStatus({ shots: [shot({ video_status: "ready" })] }), "已出片");
  assert.equal(singleStatus({ shots: [shot({ image_status: "failed" })] }), "首帧没有出来");
});

test("生成历史卡片：部分出片显示段数，自由创作不显示段数", () => {
  assert.deepEqual(cardStatus({ status: "planned", clips_ready: 2, shot_count: 4, mode: "auto" }), { status: "planned", label: "已出 2/4 段", spinning: false });
  assert.equal(cardStatus({ status: "planned", clips_ready: 1, shot_count: 1, mode: "single" }).label, "待生成");
  assert.equal(cardStatus({ status: "generating", mode: "auto" }).spinning, true);
  assert.equal(cardStatus({ final_status: "ready", plan_status: "planned", mode: "auto" }).label, "已出片", "旧接口没有 status 时按成片状态推断");
});

// 夹具里的模型名是任意的：规则只看 seconds / caps / local_frames / credits
const caps = (over = {}) => ({ text_only: true, first_frame: true, last_frame: false, max_ref_images: 0, max_ref_videos: 0, max_ref_audios: 0, audio_out: true, ...over });
const local = { id: "m-local", label: "甲", note: "约 2 分钟/条", seconds: [3, 4, 5, 6, 8, 10], local_frames: true, caps: caps(), credits: { base: 0, per_second: 2, per_item: 0 } };
const hosted = { id: "m-hosted", label: "乙", note: "", seconds: [15], local_frames: false, caps: caps(), credits: { base: 0, per_second: 1, per_item: 0 } };
const mute = { id: "m-mute", label: "丙", note: "", seconds: [5, 10], local_frames: true, caps: caps({ audio_out: false, last_frame: true }), credits: { base: 10, per_second: 3, per_item: 0 } };
const textOnly = { id: "m-text", label: "丁", note: "", seconds: [5], local_frames: true, caps: caps({ first_frame: false }) };
const legacy = { id: "m-old", label: "戊", note: "", seconds: [5], local_frames: false };

test("模型说明：时长与单价都来自 catalog", () => {
  assert.equal(secondsText([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]), "1–10 秒");
  assert.equal(secondsText([10, 4, 5, 6, 8]), "4、5、6、8、10 秒");
  assert.equal(secondsText([15]), "15 秒");
  assert.equal(priceText(local.credits), "2 积分/秒");
  assert.equal(priceText(mute.credits), "起步 10 积分 + 3 积分/秒");
  assert.equal(priceText({ base: 0, per_second: 0, per_item: 0 }), "", "还没定价不显示");
  assert.equal(priceText(undefined), "");
  assert.equal(modelLine(local), "约 2 分钟/条 · 可选 3、4、5、6、8、10 秒 · 2 积分/秒");
  assert.equal(modelLine(hosted), "可选 15 秒 · 1 积分/秒");
});

test("模型不支持的选项置灰并说明原因（按能力，不按名字）", () => {
  const models = [local, hosted, mute];
  assert.equal(secondsBlock(local, 5, models), "");
  assert.equal(secondsBlock(local, 15, models), "甲 没有 15 秒档，换成 乙 可选");
  assert.equal(secondsBlock(hosted, 7, models), "乙 没有 7 秒档");
  assert.equal(secondsHint(hosted, [5, 8, 15, 30], models), "乙 只有 15 秒；5、8 秒换成 甲；30 秒暂时没有模型可选。");
  assert.equal(secondsHint(local, [5, 8], models), "", "都有时不提示");
  assert.equal(audioBlock(local), "");
  assert.equal(audioBlock(mute), "丙 不出声音，只能静音");
  assert.equal(audioBlock(legacy), "", "登记表查不到的模型不置灰");
  assert.equal(uploadFrameBlock(local), "");
  assert.match(uploadFrameBlock(hosted), /乙 只收线上图片地址/);
  assert.equal(uploadFrameBlock(textOnly), "丁 不收首帧图");
  assert.equal(modelBlock(textOnly, { firstFrame: true }), "不收首帧图");
  assert.equal(modelBlock(textOnly, {}), "");
  assert.equal(modelBlock(hosted, { chained: true }), "不能接上一镜");
  assert.equal(modelBlock(hosted, { firstFrame: true }), "");
  assert.equal(modelBlock(legacy, { firstFrame: true }), "");
});

test("换模型：时长没有的档换到最接近的，候选档优先", () => {
  assert.equal(secondsFor(local, 5), 5);
  assert.equal(secondsFor(hosted, 5), 15);
  assert.equal(secondsFor(local, 15), 10);
  assert.equal(secondsFor(local, 7, [4, 5, 6, 8, 10, 15]), 6, "7 秒不在候选里，取候选里最近的");
  assert.equal(secondsFor(undefined, 9), 9);
  assert.equal(nearest([4, 5, 8, 10], 7), 8);
  assert.equal(shotCountFor(20, 5, 12), 4);
  assert.equal(shotCountFor(60, 4, 12), 12);
  assert.equal(shotCountFor(4, 15, 12), 1);
});

test("创作框：生成按钮的缺项提示", () => {
  assert.equal(missingInput({ free: true, images: 0, text: "x", reference: false, consent: false }), "先放一张图");
  assert.equal(missingInput({ free: false, images: 0, text: "x", reference: false, consent: false }), "先上传商品图");
  assert.equal(missingInput({ free: false, images: 1, text: "  ", reference: false, consent: false }), "写一句想要的画面");
  assert.equal(missingInput({ free: false, images: 1, text: "x", reference: true, consent: false }), "先勾选参考视频的授权确认");
  assert.equal(missingInput({ free: false, images: 1, text: "x", reference: true, consent: true }), "");
  assert.equal(missingInput({ free: true, images: 0, text: "x", reference: false, consent: false, noImage: true }), "", "只按文字出片的型号不用图");
  assert.equal(missingInput({ free: true, images: 0, text: " ", reference: false, consent: false, noImage: true }), "写一句想要的画面");
  assert.equal(missingInput({ free: false, images: 0, text: "x", reference: false, consent: false, noImage: true }), "先上传商品图", "分镜流程总要商品图");
});

test("模型选择：画幅、只按文字出片", () => {
  const wideOnly = { ...local, id: "m-wide", label: "己", aspects: ["16:9"] };
  const both = { ...local, aspects: ["9:16", "16:9"] };
  assert.equal(aspectsText(["9:16", "16:9"]), "竖屏、横屏");
  assert.equal(aspectsText(undefined), "");
  assert.equal(modelLine(both), "约 2 分钟/条 · 可选 3、4、5、6、8、10 秒 · 竖屏、横屏 · 2 积分/秒");
  assert.equal(aspectBlock(wideOnly, "9:16"), "己 不出这个画幅");
  assert.equal(aspectBlock(wideOnly, "16:9"), "");
  assert.equal(aspectBlock(local, "9:16"), "", "catalog 没给画幅时不限");
  assert.equal(aspectFor(wideOnly, "9:16"), "16:9");
  assert.equal(aspectFor(both, "9:16"), "9:16");
  assert.equal(frameless(textOnly), true);
  assert.equal(frameless(local), false);
  assert.equal(frameless(legacy), false, "登记表查不到的模型按收首帧处理");
  assert.equal(frameless(undefined), false);
});

test("创作框：加图只收 JPG/PNG/WebP，超出上限会说明", () => {
  const png = { type: "image/png" }, gif = { type: "image/gif" }, mp4 = { type: "video/mp4" };
  assert.deepEqual(acceptImages(0, [png, png], 9), { taken: [png, png], note: "" });
  const mixed = acceptImages(8, [png, gif, png, mp4], 9);
  assert.equal(mixed.taken.length, 1);
  assert.equal(mixed.note, "2 个文件不是 JPG/PNG/WebP 图片，没有放进来；最多 9 张，多出的 1 张没有放进来");
  assert.equal(acceptImages(9, [png], 9).taken.length, 0);
});

test("下拉框：老项目用过的下线模型补成「已下线」项", () => {
  const items = [{ id: "muse-video", label: "Muse Video" }, { id: "Muse-15秒", label: "Muse 15 秒" }];
  assert.equal(optionsWithCurrent(items, "muse-video").length, 2);
  assert.deepEqual(optionsWithCurrent(items, "seedance-1.5").at(-1), { id: "seedance-1.5", label: "seedance-1.5（已下线）", retired: true });
  assert.equal(optionsWithCurrent(items, "").length, 2);
});

test("等待文案随时长变化：自动重提期间不会一句话停 5 分钟", () => {
  const video = shot({ image_status: "ready", video_status: "running", video_stage: "generating" });
  const queued = shot({ image_status: "ready", video_status: "running", video_stage: "queued" });
  assert.equal(stageLabel(video, 0), "视频生成中");
  assert.equal(stageLabel(queued, 30_000), "排队中");
  assert.equal(stageLabel(video, 2 * MINUTE + 5000), "视频生成中 · 已等 2 分钟");
  assert.equal(stageLabel(queued, 4 * MINUTE), "线路繁忙，正在自动重试 · 已等 4 分钟", "重提时 stage 会回到 queued，文案仍按总时长");
  assert.match(stageLabel(video, 9 * MINUTE), /比平时慢，仍在自动重试 · 已等 9 分钟，可以先离开/);
  assert.equal(stageLabel(shot({ image_status: "running" }), 5 * MINUTE), "出图线路繁忙，仍在生成 · 已等 5 分钟");
  assert.equal(stageLabel(shot({ video_status: "waiting" }), 9 * MINUTE), "等上一镜出片");
  // 0–10 分钟每分钟至少有一处变化（「已等 N 分钟」或换句）
  const labels = Array.from({ length: 10 }, (_, minute) => stageLabel(video, (minute + 1) * MINUTE));
  assert.equal(new Set(labels).size, labels.length);
});

test("等待时钟：重提不归零、结束清掉、旧记录重新计时", () => {
  const start = 1_000_000;
  let map = tickClock({}, ["a:video"], start);
  assert.deepEqual(map, { "a:video": start });
  map = tickClock(map, ["a:video", "b:image"], start + 5 * MINUTE);
  assert.equal(map["a:video"], start, "同一段等待一直从第一次看到算");
  assert.equal(map["b:image"], start + 5 * MINUTE);
  map = tickClock(map, ["b:image"], start + 6 * MINUTE);
  assert.deepEqual(Object.keys(map), ["b:image"], "不再在跑的清掉");
  assert.equal(tickClock({ x: start }, ["x"], start + 31 * MINUTE).x, start + 31 * MINUTE, "超过 30 分钟的旧记录当成新的一次");
  assert.equal(tickClock({ x: start + MINUTE }, ["x"], start).x, start, "时间在未来的记录不信");
  assert.equal(waitKind(shot({ video_status: "waiting" })), "chain");
  assert.equal(waitKind(shot({ image_status: "running" })), "image");
  assert.equal(waitKind(shot({ image_status: "ready", video_status: "running" })), "video");
  assert.equal(waitKind(shot()), "");
});

test("历史卡片：生成中按等待时长换文案", () => {
  const card = { status: "generating", mode: "auto", shot_count: 4 };
  assert.equal(cardStatus(card, 30_000).label, "生成中");
  assert.equal(cardStatus(card, 2 * MINUTE).label, "生成中 · 已等 2 分钟");
  assert.equal(cardStatus(card, 5 * MINUTE).label, "线路繁忙，自动重试中 · 已等 5 分钟");
  assert.equal(cardStatus({ status: "ready", mode: "auto" }, 9 * MINUTE).label, "已出片");
});

test("等待时长优先用后端的开始时间，没有或解析不了时用本地时钟", () => {
  const now = Date.parse("2026-12-02T08:10:00Z");
  assert.equal(elapsedSince("2026-12-02T08:04:00Z", now - MINUTE, now), 6 * MINUTE, "后端时间优先");
  assert.equal(elapsedSince("2026-12-02T08:04:00+00:00", undefined, now), 6 * MINUTE);
  assert.equal(elapsedSince("2026-12-02T08:04:00", undefined, now), 6 * MINUTE, "不带时区按 UTC");
  assert.equal(elapsedSince("2026-12-02T16:04:00+08:00", undefined, now), 6 * MINUTE);
  assert.equal(elapsedSince(null, now - 2 * MINUTE, now), 2 * MINUTE, "字段为空用本地");
  assert.equal(elapsedSince("不是时间", now - 3 * MINUTE, now), 3 * MINUTE);
  assert.equal(elapsedSince(undefined, undefined, now), 0);
  assert.equal(elapsedSince("2026-12-02T08:11:00Z", undefined, now), 0, "钟差导致的未来时间按 0");
});

/* —— 自由创作：总时长、拆段预览、参考图 —— */
import { capsText, freeDurations, freePlanText, freeStatus, referenceHint, takesReferences } from "../features/ecom-video/rules.ts";

const muse = { id: "muse-video", label: "Muse", seconds: [3, 4, 5, 6, 8, 10], resolutions: ["720p"], local_frames: true,
  caps: { text_only: true, first_frame: true, last_frame: false, max_ref_images: 0, max_ref_videos: 0, max_ref_audios: 0, audio_out: true } };
const refs = { id: "seedance-2.0", label: "Seedance 2.0", seconds: [4, 5, 6, 8, 10], resolutions: ["720p"], local_frames: false, local_refs: true,
  caps: { text_only: true, first_frame: true, last_frame: false, max_ref_images: 9, max_ref_videos: 0, max_ref_audios: 0, audio_out: true, refs_with_frames: false } };

test("自由创作时长：模型自己的档 + 拆段的更长档", () => {
  assert.deepEqual(freeDurations(muse, [15, 20, 30, 45, 60]), [3, 4, 5, 6, 8, 10, 15, 20, 30, 45, 60]);
  assert.deepEqual(freeDurations({ ...muse, seconds: [15] }, [15, 20, 30]), [15, 20, 30]);
});

test("能力一句话：不支持的也写出来", () => {
  assert.equal(capsText(muse), "收首帧图 · 不收尾帧图 · 不收参考图 · 带声音 · 720p");
  assert.equal(capsText(refs), "收首帧图 · 不收尾帧图 · 参考图最多 9 张（和首帧二选一） · 带声音 · 720p");
});

test("多人物或要保持长相时建议能直接参考多张图的模型，不替用户换", () => {
  assert.equal(takesReferences(refs, 2), true);
  assert.equal(takesReferences({ ...refs, local_refs: false }, 2), false);
  assert.match(referenceHint([muse, refs], muse, 2, "两个人散步"), /建议选 Seedance 2.0/);
  assert.match(referenceHint([muse, refs], muse, 1, "人物长相保持一致"), /建议选/);
  assert.equal(referenceHint([muse, refs], muse, 1, "一只猫"), "");
  assert.equal(referenceHint([muse, refs], refs, 2, "两个人"), "", "已经选了能参考的模型");
  assert.equal(referenceHint([muse], muse, 2, "两个人"), "", "没有能参考的模型时不提示");
});

test("提交前的一句：分几段、共几秒、约多少积分", () => {
  const plan = { segments: [10, 10, 8].map((seconds, index) => ({ index, start: 0, end: 0, seconds, action: "" })), total_seconds: 28, wanted_seconds: 28,
    max_clip: 10, source: "timeline", inputs: "frame", frames: 3, credits: 65, notes: [] };
  assert.equal(freePlanText(plan, muse, 2),
    "按提示词里的时间线，将分 3 段生成，共 28 秒，约 65 积分（Muse一段最长 10 秒，每段按上限出，出好后自动拼成一条）。2 张图一起先合成每段的首帧（保持每个人的长相），再出视频。");
  assert.match(freePlanText({ ...plan, segments: plan.segments.slice(0, 1), source: "single", total_seconds: 8, inputs: "refs", frames: 0, credits: 80 }, refs, 2), /^整段生成，共 8 秒，约 80 积分。2 张图都作为参考图/);
  assert.equal(freePlanText({ ...plan, error: "太长了" }, muse, 0), "太长了");
});

test("分段项目的状态", () => {
  const seg = (video_status) => ({ image_status: "ready", video_status });
  assert.equal(freeStatus({ final_status: "idle", shots: [seg("ready"), seg("running")] }), "已出 1/2 段，全部出好后自动拼成一条");
  assert.equal(freeStatus({ final_status: "idle", shots: [seg("ready"), seg("failed")] }), "已出 1/2 段，有 1 段没出来，点开那一段重试");
  assert.equal(freeStatus({ final_status: "running", shots: [seg("ready"), seg("ready")] }), "正在拼接成片");
  assert.equal(freeStatus({ final_status: "ready", shots: [seg("ready"), seg("ready")] }), "已拼成成片");
});
