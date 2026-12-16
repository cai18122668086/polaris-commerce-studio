import assert from "node:assert/strict";
import test from "node:test";
import { batchFinished, batchPlan, candidateKey, durationLabel, finishAction, generationSummary, itemMinutes, itemStatus, minutesRange, shortCaptionHint, templateNeeds } from "../features/video-studio/editing-batch.ts";

const talking = (id, extra = {}) => ({ key: candidateKey("talking", id), kind: "talking", refId: `gen-${id}`, itemId: id, batchId: "b1", projectId: "p", title: `稿${id}`, videoUrl: null, ready: true, ...extra });
const library = (id, extra = {}) => ({ key: candidateKey("library", id), kind: "library", refId: id, projectId: "p", title: `库${id}`, videoUrl: null, ready: true, ...extra });

test("a talking batch is edited as it is; anything else becomes a direct-editing batch", () => {
  assert.deepEqual(batchPlan([talking("i1"), talking("i2")]), { kind: "existing", batchId: "b1", itemIds: ["i1", "i2"] });
  // Unfinished talking items are never sent.
  assert.deepEqual(batchPlan([talking("i1"), talking("i2", { ready: false })]), { kind: "existing", batchId: "b1", itemIds: ["i1"] });
  const direct = batchPlan([library("s1"), { ...library("u1"), kind: "upload", key: "upload:u1" }]);
  assert.equal(direct.kind, "create");
  assert.deepEqual(direct.items.map(item => item.source_video_ref), [{ kind: "library", id: "s1" }, { kind: "upload", id: "u1" }]);
  assert.ok(direct.items.every(item => item.drive_mode === "uploaded_video"));
  // A talking result keeps its own work item (title, body, script): never mixed into a copy batch.
  assert.equal(batchPlan([talking("i1"), library("s1")]).kind, "conflict");
  assert.equal(batchPlan([talking("i1"), talking("i9", { batchId: "b2" })]).kind, "conflict");
  assert.deepEqual(batchPlan([]), { kind: "empty" });
  assert.deepEqual(batchPlan([talking("i1", { ready: false })]), { kind: "empty" });
});

test("result boxes tell the truth about the shared queue", () => {
  const queued = itemStatus({ item_id: "a", position: 0, phase: "queued", queue_position: 2, estimate_minutes: 18 });
  assert.equal(queued.label, "排队中 · 第 2 位");
  assert.match(queued.detail, /全站按顺序处理，预计约 14–24 分钟完成/);
  assert.deepEqual(itemStatus({ item_id: "a", position: 0, phase: "planning" }).done, 2);
  assert.equal(itemStatus({ item_id: "a", position: 0, phase: "rendering" }).label, "生成视频中");
  assert.equal(itemStatus({ item_id: "a", position: 0, phase: "done" }).tone, "ok");
  assert.equal(itemStatus({ item_id: "a", position: 0, phase: "failed", error: "积分不足，充值后点重试。" }).detail, "积分不足，充值后点重试。");
  assert.equal(itemStatus({ item_id: "a", position: 0, waiting_for_source: true }).label, "口播未完成");
  for (const phase of ["queued", "transcribing", "preparing", "planning", "rendering", "done", "failed"]) {
    const status = itemStatus({ item_id: "a", position: 0, phase });
    assert.doesNotMatch(`${status.label}${status.detail}`, /[A-Z]{3,}|planning|bundle|task/i);
  }
});

test("go to finishing only when nothing is still running and something finished", () => {
  const row = (phase) => ({ item_id: phase, position: 0, phase });
  assert.equal(batchFinished([row("done"), row("rendering")]).finished, false);
  assert.deepEqual(batchFinished([row("done"), row("failed"), { item_id: "x", position: 2 }]), { finished: true, canFinish: true, done: 1, failed: 1, active: 0 });
  assert.equal(batchFinished([row("failed")]).finished, false);
  assert.equal(batchFinished([]).finished, false);
});

test("summary and template needs in plain words", () => {
  assert.equal(generationSummary([null, null, null], 20).credits, "预计 60 积分（每条 20）");
  // Unknown lengths: about 6 minutes each, said as a range.
  assert.match(generationSummary([null, null, null], 20).time, /约 14–24 分钟（逐条处理/);
  // Other people's videos ahead on the shared worker are part of the honest estimate.
  assert.match(generationSummary([null, null], 20, { tasks_ahead: 3, minutes_ahead: 11 }).time, /约 18–30 分钟（剪辑服务全站共用，前面还有 3 个任务/);
  assert.match(itemStatus({ item_id: "a", position: 0, phase: "queued", queue_position: 1, queue_ahead: 4, estimate_minutes: 26 }).detail, /前面还有 4 个任务，预计约 20–34 分钟完成/);
  assert.equal(itemStatus({ item_id: "a", position: 0, phase: "rendering", queue_ahead: 2, estimate_minutes: 16 }).label, "等待生成视频");
  assert.match(itemStatus({ item_id: "a", position: 0, phase: "transcribing", queue_ahead: 0, estimate_minutes: 6 }).detail, /^前面没有其他任务，马上开始，预计约 4–8 分钟完成$/);
  assert.match(itemStatus({ item_id: "a", position: 0, phase: "rendering", estimate_minutes: 4 }).detail, /自动导出高清，还需约 3–6 分钟/);
  // No configured price: the page shows the shared gray-test line (credit-notes).
  assert.equal(generationSummary([null], null).credits, null);
  assert.equal(durationLabel(21040), "21秒");
  assert.equal(durationLabel(95000), "1分35秒");
  // C11：只有后端 MG 白名单里的模板才写「支持 MG 动效」；白名单没读到时不声称支持。
  assert.match(templateNeeds({ id: "bihuo-36-v1", capabilities: ["images", "music"], engine: "bihuo-full-suite" }, ["bihuo-36-v1"]), /支持配图.*支持 MG 动效/);
  // E3：苹果极简也开放 MG；动效原库模板不写。
  assert.match(templateNeeds({ id: "apple-minimal-v1", capabilities: [], engine: "apple-minimal-suite" }, ["apple-minimal-v1"]), /支持 MG 动效/);
  assert.doesNotMatch(templateNeeds({ id: "rotation-cards-v1", capabilities: ["images"], engine: "motion-original" }, ["apple-minimal-v1"]), /MG/);
  assert.doesNotMatch(templateNeeds({ id: "bihuo-14-v1", capabilities: ["images"], engine: "bihuo-full-suite" }, ["bihuo-36-v1"]), /MG/);
  assert.doesNotMatch(templateNeeds({ id: "bihuo-36-v1", capabilities: ["images"], engine: "bihuo-full-suite" }), /MG/);
  assert.match(templateNeeds({ capabilities: ["music"], material_mode: "speech" }), /画中画/);
});

// C3：黑底黄字适合短句；长句口播稿选它时给一句轻提示，其它模板和短句稿不提示。
test("黑底黄字 warns lightly about long sentences only", () => {
  const long = "家具不是天天买。我建议你先量好尺寸再去门店慢慢挑，所以挑家具这件事。";
  assert.match(shortCaptionHint("bihuo-34-v1", [long]), /适合短句：口播稿里有 1 句超过 9 个字/);
  assert.equal(shortCaptionHint("bihuo-34-v1", ["家具不是天天买，但你天天用。"]), null);
  assert.equal(shortCaptionHint("bihuo-36-v1", [long]), null);
  assert.equal(shortCaptionHint(undefined, [long]), null);
  assert.equal(shortCaptionHint("bihuo-34-v1", []), null);
});

test("C7: the estimate follows each video's length and is said as a range", () => {
  assert.equal(itemMinutes(null), 6);
  assert.equal(Math.round(itemMinutes(13000) * 10) / 10, 4.5);
  assert.equal(Math.round(itemMinutes(180000) * 10) / 10, 36.5);
  // Server coefficients win over the defaults.
  assert.equal(itemMinutes(60000, { minutes_base: 1, minutes_per_source_minute: 10 }), 11);
  assert.equal(minutesRange(10), "约 8–13 分钟");
  assert.equal(minutesRange(1), "约 1–2 分钟");
  // A 13-second and a 3-minute video are no longer estimated the same.
  assert.notEqual(generationSummary([13000], null).time, generationSummary([180000], null).time);
});

test("B4: go to finishing as soon as one item is done, saying where the rest go", () => {
  const row = (phase) => ({ item_id: phase + Math.random(), position: 0, phase });
  const first = batchFinished([row("done"), row("rendering"), row("queued")]);
  assert.equal(first.canFinish, true);
  assert.equal(first.finished, false);
  assert.deepEqual(finishAction(first), { label: "去成片（已完成 1 条）", note: "其余 2 条剪完会出现在成片页，不用等全部完成" });
  assert.equal(batchFinished([row("rendering")]).canFinish, false);
  assert.equal(finishAction(batchFinished([row("done"), row("failed")])).note, "1 条未完成，可在上面单独重试");
});

test("R4: while the platform re-plans for free, the item says so (not a failure)", () => {
  const retried = itemStatus({ item_id: "a", position: 0, phase: "preparing", platform_retried: true });
  assert.equal(retried.tone, "work");
  assert.match(retried.detail, /免费重新编排/);
  const rendering = itemStatus({ item_id: "a", position: 0, phase: "rendering", platform_retried: true });
  assert.doesNotMatch(rendering.detail, /重新编排/);
});

test("R4: a template short of product images reads as 需要补图, not a failure", () => {
  const short = itemStatus({ item_id: "a", position: 0, phase: "failed", needs_images: 3, error: "产品讲解需要至少 3 张产品图（这条现在 0 张），可以补图后重试，或换个模板。" });
  assert.equal(short.label, "需要补图");
  assert.equal(short.tone, "wait");
  assert.match(short.detail, /至少 3 张产品图/);
  assert.equal(itemStatus({ item_id: "a", position: 0, phase: "failed", error: "x" }).tone, "bad");
  assert.match(templateNeeds({ id: "product-explainer-v1", material_mode: "images", required_images: 3 }), /需要至少 3 张产品图/);
  assert.match(templateNeeds({ id: "knowledge-talk-v1", material_mode: "speech" }), /可在第 3 步加图片或视频/);
});
