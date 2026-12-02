import assert from "node:assert/strict";
import test from "node:test";
import {
  acceptImages, busyNote, cardStatus, chainReady, chainedShot, missingInput, modelFor, nearest, optionsWithCurrent,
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
