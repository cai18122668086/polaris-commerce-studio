import type { EcomProject, EcomShot, EcomSummary, EcomVideoModel } from "./types";

/* 页面上的状态判断与文案：纯函数，不依赖 React 和接口，tests/ecom-video-rules.test.mjs 直接测。 */

/** 接上一镜：第一镜没有上一镜，开关无效。 */
export const chainedShot = (shot: Pick<EcomShot, "chain_previous">, index: number) => Boolean(shot.chain_previous && index > 0);

/** 上一镜这一轮会出片（或已出片），接上一镜的这一镜才能排上。 */
export const chainReady = (previous: Pick<EcomShot, "video_status"> | undefined) =>
  Boolean(previous && ["ready", "running", "waiting"].includes(previous.video_status));

export const shotWorking = (shot: Pick<EcomShot, "image_status" | "video_status">) =>
  shot.image_status === "running" || shot.video_status === "running" || shot.video_status === "waiting";

export const shotFailed = (shot: Pick<EcomShot, "image_status" | "video_status">) =>
  shot.video_status === "failed" || shot.image_status === "failed";

/** 失败原因：后端没给时也要告诉用户能做什么。 */
export function shotError(shot: Pick<EcomShot, "image_status" | "video_status" | "image_error" | "video_error">) {
  if (shot.video_status === "failed") return shot.video_error?.trim() || "视频没有生成出来，可以重试。";
  if (shot.image_status === "failed") return shot.image_error?.trim() || "分镜图没有出来，可以重试。";
  return "";
}

/* —— 等待时长 ——
   线路繁忙时后端会自动重提，镜头一直是 running（可能 5–10 分钟），文案要随等待时长变，
   不让人以为卡死。优先用后端的 video_waiting_since（重提不重置）；没有时用页面自己的时钟兜底。 */

export const MINUTE = 60_000;
export const BUSY_AFTER = 4 * MINUTE;
export const SLOW_AFTER = 8 * MINUTE;

/** 「已等 N 分钟」，不到 1 分钟不显示。 */
export const waited = (elapsed: number) => elapsed >= MINUTE ? `已等 ${Math.floor(elapsed / MINUTE)} 分钟` : "";

/** 这一镜在等什么：时钟按这个分段计（等上一镜 → 出图 → 出片各算各的）。 */
export function waitKind(shot: Pick<EcomShot, "image_status" | "video_status">): "chain" | "image" | "video" | "" {
  if (shot.video_status === "waiting") return "chain";
  if (shot.video_status === "running") return "video";
  if (shot.image_status === "running") return "image";
  return "";
}

/** 镜头格子上的进行中文案；elapsed = 这一段已经等了多久（毫秒）。 */
export function stageLabel(shot: Pick<EcomShot, "image_status" | "video_status" | "video_stage">, elapsed = 0) {
  if (shot.video_status === "waiting") return "等上一镜出片";
  if (shot.video_status === "running") {
    if (elapsed >= SLOW_AFTER) return `比平时慢，仍在自动重试 · ${waited(elapsed)}，可以先离开`;
    if (elapsed >= BUSY_AFTER) return `线路繁忙，正在自动重试 · ${waited(elapsed)}`;
    const base = shot.video_stage === "queued" ? "排队中" : "视频生成中";
    return elapsed >= MINUTE ? `${base} · ${waited(elapsed)}` : base;
  }
  if (shot.image_status === "running") {
    if (elapsed >= BUSY_AFTER) return `出图线路繁忙，仍在生成 · ${waited(elapsed)}`;
    return elapsed >= MINUTE ? `正在出分镜图 · ${waited(elapsed)}` : "正在出分镜图";
  }
  return "";
}

/**
 * 已经等了多久：后端时间能解析就用它（跨设备一致），否则用本地时钟；不会是负数。
 * 后端时间比本机时钟还晚（两边钟差）时按 0 算。
 */
export function elapsedSince(serverSince: string | null | undefined, localSince: number | undefined, now: number) {
  // 后端按 UTC 存；不带时区的字符串浏览器会当本地时间，补上 Z
  const text = serverSince && !/(?:[zZ]|[+-]\d\d:?\d\d)$/.test(serverSince) ? `${serverSince}Z` : serverSince;
  const server = text ? Date.parse(text) : Number.NaN;
  const since = Number.isFinite(server) ? server : localSince;
  return since === undefined ? 0 : Math.max(0, now - since);
}

/**
 * 等待时钟：记下每个 key 第一次被看到在跑的时间，不再在跑的 key 清掉。
 * 纯函数；页面把结果存在 localStorage，刷新、重提都不会让时钟归零。
 */
export function tickClock(stored: Record<string, number>, active: string[], now: number, maxAge = 30 * MINUTE): Record<string, number> {
  const next: Record<string, number> = {};
  for (const key of active) {
    const since = stored[key];
    // 超过 maxAge 的旧记录多半是上一次跑留下的（离开页面时没清掉），重新计时
    next[key] = typeof since === "number" && Number.isFinite(since) && since <= now && now - since <= maxAge ? since : now;
  }
  return next;
}

export type ProjectProgress = {
  images: number; imageTotal: number; clips: number; total: number; seconds: number;
  queued: number; generating: number; waiting: number; failed: number;
  /** 还有分镜图可出（未出或失败、提示词不空） */
  needImages: boolean;
  /** 还有视频可出（未出或失败、提示词不空、首帧已就绪或接上一镜） */
  needClips: boolean;
};

export function projectProgress(project: Pick<EcomProject, "shots">): ProjectProgress {
  const shots = project.shots;
  const imageShots = shots.filter((item, index) => !chainedShot(item, index));
  return {
    images: imageShots.filter(item => item.image_status === "ready").length,
    imageTotal: imageShots.length,
    clips: shots.filter(item => item.video_status === "ready").length,
    total: shots.length,
    seconds: shots.reduce((sum, item) => sum + item.seconds, 0),
    queued: shots.filter(item => item.video_status === "running" && item.video_stage === "queued").length,
    generating: shots.filter(item => item.video_status === "running" && item.video_stage !== "queued").length,
    waiting: shots.filter(item => item.video_status === "waiting").length,
    failed: shots.filter(shotFailed).length,
    needImages: imageShots.some(item => (item.image_status === "idle" || item.image_status === "failed") && item.image_prompt.trim() !== ""),
    needClips: shots.some((item, index) => (item.video_status === "idle" || item.video_status === "failed") && item.video_prompt.trim() !== ""
      && (chainedShot(item, index) || item.image_status === "ready")),
  };
}

/** 顶栏「视频」后面的小字：几个在生成、几个排队、几个等上一镜、几个失败。 */
export function busyNote(progress: ProjectProgress) {
  return [
    progress.generating > 0 ? `${progress.generating} 个生成中` : "",
    progress.queued > 0 ? `${progress.queued} 个排队` : "",
    progress.waiting > 0 ? `${progress.waiting} 个等上一镜` : "",
    progress.failed > 0 ? `${progress.failed} 个失败` : "",
  ].filter(Boolean).join("，");
}

/** 自由创作（一个镜头）的状态一句话。 */
export function singleStatus(project: Pick<EcomProject, "shots">, elapsed = 0) {
  const shot = project.shots[0];
  if (!shot) return "没有镜头";
  if (shot.video_status === "ready") return "已出片";
  if (shot.video_status === "failed") return "视频没有生成出来";
  if (shot.image_status === "failed") return "首帧没有出来";
  if (shot.video_status === "running") return stageLabel(shot, elapsed);
  if (shot.image_status === "running") return elapsed >= MINUTE ? `正在按描述出首帧 · ${waited(elapsed)}` : "正在按描述出首帧，出好自动生成视频";
  return "待生成";
}

const CARD_STATUS: Record<string, string> = { planning: "规划中", planned: "待生成", generating: "生成中", ready: "已出片", failed: "有失败" };

/** 生成历史卡片的状态；elapsed = 这张卡片「生成中」已经多久。 */
export function cardStatus(item: Pick<EcomSummary, "status" | "final_status" | "plan_status" | "clips_ready" | "shot_count" | "mode">, elapsed = 0) {
  const status = item.status ?? (item.final_status === "ready" ? "ready" : item.plan_status);
  const clips = item.clips_ready ?? 0;
  let label = status === "planned" && clips > 0 && item.mode !== "single" ? `已出 ${clips}/${item.shot_count} 段` : CARD_STATUS[status] ?? "";
  if (status === "generating" && elapsed >= BUSY_AFTER) label = `线路繁忙，自动重试中 · ${waited(elapsed)}`;
  else if (status === "generating" && elapsed >= MINUTE) label = `生成中 · ${waited(elapsed)}`;
  return { status, label, spinning: status === "generating" || status === "planning" };
}

/* —— 创作框 —— */

export const IMAGE_TYPES = /^image\/(jpeg|png|webp)$/;

/* —— 视频模型 ——
   只读 catalog 的字段（seconds / caps / local_frames / credits / note），不按模型名判断。
   catalog 里没有 caps 的模型（登记表查不到）按「只收首帧、出声音」处理，不置灰。 */

/** 可选时长写成一句：连续的写成区间，否则逐个列。 */
export function secondsText(list: number[]) {
  const sorted = [...new Set(list)].sort((a, b) => a - b);
  if (!sorted.length) return "";
  if (sorted.length === 1) return `${sorted[0]} 秒`;
  const continuous = sorted.every((item, index) => index === 0 || item - sorted[index - 1] === 1);
  return continuous ? `${sorted[0]}–${sorted.at(-1)} 秒` : `${sorted.join("、")} 秒`;
}

/** 单价：登记表的 base + per_second × 秒 + per_item × 条；都是 0（还没定价）时不显示。 */
export function priceText(credits: EcomVideoModel["credits"]) {
  if (!credits) return "";
  return [
    credits.base ? `起步 ${credits.base} 积分` : "",
    credits.per_second ? `${credits.per_second} 积分/秒` : "",
    credits.per_item ? `每条 ${credits.per_item} 积分` : "",
  ].filter(Boolean).join(" + ");
}

/** 模型下拉里每一项的第二行：备注 · 可选时长 · 单价。 */
export const modelLine = (model: EcomVideoModel) =>
  [model.note, `可选 ${secondsText(model.seconds)}`, priceText(model.credits)].filter(Boolean).join(" · ");

/** 这个时长所选模型有没有；没有时说明，并指出哪些模型有。 */
export function secondsBlock(model: EcomVideoModel | undefined, seconds: number, models: EcomVideoModel[]) {
  if (!model || model.seconds.includes(seconds)) return "";
  const others = models.filter(item => item.id !== model.id && item.seconds.includes(seconds)).map(item => item.label);
  return `${model.label} 没有 ${seconds} 秒档${others.length ? `，换成 ${others.join("、")} 可选` : ""}`;
}

/** 时长弹层下的一句话：所选模型有哪些档，其他档换哪个模型（按 catalog 顺序取第一个有的）。 */
export function secondsHint(model: EcomVideoModel | undefined, items: number[], models: EcomVideoModel[]) {
  if (!model) return "";
  const groups = new Map<string, number[]>();
  for (const seconds of items.filter(item => !model.seconds.includes(item))) {
    const other = models.find(item => item.id !== model.id && item.seconds.includes(seconds))?.label ?? "";
    groups.set(other, [...(groups.get(other) ?? []), seconds]);
  }
  if (!groups.size) return "";
  const parts = [...groups].map(([label, list]) => `${list.join("、")} 秒${label ? `换成 ${label}` : "暂时没有模型可选"}`);
  return `${model.label} 只有 ${secondsText(model.seconds)}；${parts.join("；")}。`;
}

/** 选「保留声音」行不行。 */
export const audioBlock = (model: EcomVideoModel | undefined) =>
  model?.caps && !model.caps.audio_out ? `${model.label} 不出声音，只能静音` : "";

/** 自由创作「直接用第一张图作首帧」行不行（不行时后端会先按描述出一张首帧）。 */
export function uploadFrameBlock(model: EcomVideoModel | undefined) {
  if (!model) return "";
  if (model.caps && !model.caps.first_frame) return `${model.label} 不收首帧图`;
  if (!model.local_frames) return `${model.label} 只收线上图片地址，会先按描述出一张首帧再出视频`;
  return "";
}

/**
 * 某个镜头 / 某种用法能不能选这个模型。
 * firstFrame：要用图作首帧（分镜图、上传的图）；chained：首帧取自上一镜尾帧（本机图片）。
 */
export function modelBlock(model: EcomVideoModel, use: { firstFrame?: boolean; chained?: boolean }) {
  const caps = model.caps;
  if ((use.firstFrame || use.chained) && caps && !caps.first_frame) return "不收首帧图";
  if (use.chained && !model.local_frames) return "不能接上一镜";
  return "";
}

/** 换模型后时长要不要跟着变：所选时长新模型没有时取最接近的（choices 是页面上的候选档）。 */
export function secondsFor(model: EcomVideoModel | undefined, current: number, choices?: number[]) {
  if (!model?.seconds.length || model.seconds.includes(current)) return current;
  const usable = choices?.filter(item => model.seconds.includes(item));
  return nearest(usable?.length ? usable : model.seconds, current);
}

/** 下拉框选项：当前值已不在 catalog 里（老项目用过的下线模型）时补一个「已下线」项，避免下拉框显示成别的模型。 */
export function optionsWithCurrent<T extends { id: string; label: string }>(items: T[], current: string | null | undefined) {
  const list = items.map(item => ({ id: item.id, label: item.label, retired: false }));
  if (current && !items.some(item => item.id === current)) list.push({ id: current, label: `${current}（已下线）`, retired: true });
  return list;
}

export function nearest(items: number[], wanted: number) {
  return items.reduce((best, item) => Math.abs(item - wanted) < Math.abs(best - wanted) ? item : best, items[0]);
}

/** 成片时长 ÷ 单段时长 → 镜头数（至少 1，至多 maxShots）。 */
export const shotCountFor = (target: number, segment: number, maxShots: number) => Math.max(1, Math.min(maxShots, Math.round(target / segment)));

/** 生成按钮为什么还不能点；空串表示可以提交。 */
export function missingInput({ free, images, text, reference, consent }: { free: boolean; images: number; text: string; reference: boolean; consent: boolean }) {
  if (!images) return free ? "先放一张图" : "先上传商品图";
  if (!text.trim()) return "写一句想要的画面";
  if (reference && !consent) return "先勾选参考视频的授权确认";
  return "";
}

/** 加图：只收 JPG/PNG/WebP，超出上限的不收；返回收下的和要告诉用户的话。 */
export function acceptImages<T extends { type: string }>(current: number, incoming: T[], max: number) {
  const valid = incoming.filter(file => IMAGE_TYPES.test(file.type));
  const room = Math.max(0, max - current);
  const taken = valid.slice(0, room);
  const notes = [
    valid.length < incoming.length ? `${incoming.length - valid.length} 个文件不是 JPG/PNG/WebP 图片，没有放进来` : "",
    valid.length > room ? `最多 ${max} 张，多出的 ${valid.length - room} 张没有放进来` : "",
  ].filter(Boolean);
  return { taken, note: notes.join("；") };
}
