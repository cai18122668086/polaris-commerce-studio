import assert from "node:assert/strict";
import test from "node:test";
import {
  acceptImages, busyNote, cardStatus, chainReady, chainedShot, missingInput, modelFor, nearest, optionsWithCurrent,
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
  assert.match(stageLabel(shot({ video_status: "running", video_stage: "generating" })), /视频生成中/);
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

test("创作框：模型按 catalog 顺序取第一个支持该时长的", () => {
  const models = [
    { id: "muse-video", seconds: [4, 5, 8, 10], local_frames: true },
    { id: "Muse-15秒", seconds: [15], local_frames: false },
    { id: "Muse-30秒", seconds: [30], local_frames: false },
  ];
  assert.equal(modelFor(models, 5).id, "muse-video");
  assert.equal(modelFor(models, 15).id, "Muse-15秒");
  assert.equal(modelFor(models, 7).id, "muse-video", "没有合适的就退回 catalog 第一个（默认模型）");
  assert.equal(modelFor([{ id: "b", seconds: [5] }, { id: "a", seconds: [5], local_frames: true }], 5).id, "b", "不再绕过 catalog 顺序");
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
  assert.equal(stageLabel(video, 0), "视频生成中，通常 2–4 分钟");
  assert.equal(stageLabel(queued, 30_000), "排队中");
  assert.equal(stageLabel(video, 2 * MINUTE + 5000), "视频生成中，通常 2–4 分钟 · 已等 2 分钟");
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
