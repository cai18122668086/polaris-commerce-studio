import type { RefLabels } from "./refs";
import type { EcomFeature, EcomFreePlan, EcomProject, EcomShot, EcomSummary, EcomVideoModel, EcomVoice, TalkLine, TalkProduce, TalkQuote, TalkScript } from "./types";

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
/** 同一用户同时在做的项目有上限，超出的排在后面：历史卡片和项目页都用这句，免得用户以为卡住了。 */
export const QUEUED_LABEL = "排队中，前面还有任务在做";
export const QUEUED_NOTE = `${QUEUED_LABEL}。轮到后自动开始，可以先离开。`;

export function cardStatus(item: Pick<EcomSummary, "status" | "final_status" | "plan_status" | "clips_ready" | "shot_count" | "mode" | "queued">, elapsed = 0) {
  const status = item.status ?? (item.final_status === "ready" ? "ready" : item.plan_status);
  const clips = item.clips_ready ?? 0;
  let label = status === "planned" && clips > 0 && item.mode !== "single" ? `已出 ${clips}/${item.shot_count} 段` : CARD_STATUS[status] ?? "";
  if (status === "generating" && item.queued) return { status, label: QUEUED_LABEL, spinning: false };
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

/** 画幅写成一句：竖屏 / 横屏；catalog 没给画幅时不写。 */
export function aspectsText(aspects: string[] | undefined) {
  const names: Record<string, string> = { "9:16": "竖屏", "16:9": "横屏", "1:1": "方形" };
  return (aspects ?? []).map(item => names[item] ?? item).join("、");
}

/** 模型下拉里每一项的第二行：备注 · 可选时长 · 画幅 · 单价。 */
export const modelLine = (model: EcomVideoModel) =>
  [model.note, `可选 ${secondsText(model.seconds)}`, aspectsText(model.aspects), priceText(model.credits)].filter(Boolean).join(" · ");

/**
 * 模型能力写成一句（只读登记表 caps）：首帧、尾帧、参考图、声音、清晰度。
 * 不支持的也写出来，用户一眼看出这个模型能做什么、不能做什么。
 */
export function capsText(model: EcomVideoModel) {
  const caps = model.caps;
  if (!caps) return "";
  return [
    caps.first_frame ? "收首帧图" : "不收首帧图",
    caps.last_frame ? "收尾帧图" : "不收尾帧图",
    caps.max_ref_images ? `参考图最多 ${caps.max_ref_images} 张${caps.refs_with_frames === false ? "（和首帧二选一）" : ""}` : "不收参考图",
    caps.audio_out ? "带声音" : "无声",
    model.resolutions?.length ? model.resolutions.join("/") : "",
  ].filter(Boolean).join(" · ");
}

/** 自由创作的图能不能整组作参考图直接交给这个模型（张数在上限内）。 */
export const takesReferences = (model: EcomVideoModel | undefined, images: number) =>
  Boolean(model?.caps && model.local_refs !== false && images > 0 && images <= model.caps.max_ref_images);

const KEEP_LOOKS = /保持|一致|同一个人|长相|五官|相貌|脸|人物不变/;

/**
 * 多张人物图、或描述里要求保持长相，而当前模型只能用图合成首帧时：建议换一个能直接
 * 参考多张图的模型。只是建议，不替用户换。没有这样的模型时不提示。
 */
export function referenceHint(models: EcomVideoModel[], current: EcomVideoModel | undefined, images: number, text: string) {
  if (!current || images < 1 || takesReferences(current, images)) return "";
  if (images < 2 && !KEEP_LOOKS.test(text)) return "";
  const better = models.filter(item => item.id !== current.id && takesReferences(item, images));
  if (!better.length) return "";
  return `多个人物或要保持长相，建议选 ${better.map(item => item.label).slice(0, 2).join(" 或 ")}：可以把 ${images} 张图直接作人物参考，${current.label} 只能先用图合成首帧。`;
}

/** 自由创作「时长」的候选：模型单段能出的档 + 拆段拼接的更长档（不超过 maxTotal）。 */
export function freeDurations(model: EcomVideoModel | undefined, longer: number[], maxTotal = 60) {
  const own = model?.seconds ?? [];
  const top = own.length ? Math.max(...own) : 0;
  return [...new Set([...own, ...longer.filter(item => item > top && item <= maxTotal)])].sort((a, b) => a - b);
}

/** 提交前那一句：分几段、共几秒、约多少积分；按时间线拆时说明来源。 */
export function freePlanText(plan: EcomFreePlan | null | undefined, model: EcomVideoModel | undefined, images: number) {
  if (!plan) return "";
  if (plan.error) return plan.error;
  const count = plan.segments.length;
  if (!count) return "";
  const from = plan.source === "timeline" ? "按提示词里的时间线，" : "";
  const head = count > 1
    ? `${from}将分 ${count} 段生成，共 ${plan.total_seconds} 秒，约 ${plan.credits} 积分（${model?.label ?? "所选模型"}一段最长 ${plan.max_clip} 秒，每段按上限出，出好后自动拼成一条）。`
    : `${from}整段生成，共 ${plan.total_seconds} 秒，约 ${plan.credits} 积分。`;
  const uses = plan.inputs === "refs"
    ? `${images} 张图都作为参考图直接交给模型（提示词里可以叫它们图片1、图片2…）。`
    : plan.inputs === "frame" && plan.frames > 0
      ? `${images > 1 ? `${images} 张图一起` : "按图和描述"}先合成${count > 1 ? "每段的" : ""}首帧（保持每个人的长相），再出视频。`
      : plan.inputs === "frame" ? "这张图就是视频首帧，比例不同会补边。" : images ? "" : "没有图，画面完全按描述生成。";
  return [head, uses, ...(plan.notes ?? [])].filter(Boolean).join("");
}

/** 自由创作分了段的项目在标题栏说的状态。 */
export function freeStatus(project: Pick<EcomProject, "shots" | "final_status">) {
  const total = project.shots.length;
  const ready = project.shots.filter(item => item.video_status === "ready").length;
  const failed = project.shots.filter(item => shotFailed(item) && !shotWorking(item)).length;
  if (project.final_status === "ready") return "已拼成成片";
  if (project.final_status === "running") return "正在拼接成片";
  if (project.final_status === "failed") return "成片没有拼好，可以重新拼接";
  if (failed) return `已出 ${ready}/${total} 段，有 ${failed} 段没出来，点开那一段重试`;
  return ready === total ? "各段已出好，等待拼接" : `已出 ${ready}/${total} 段，全部出好后自动拼成一条`;
}

/** 只按文字出片的型号（登记表标了不收首帧图）：自由创作里不用放图。 */
export const frameless = (model: EcomVideoModel | undefined) => Boolean(model?.caps && !model.caps.first_frame);

/** 这个画幅所选模型出不出；不出时说明。 */
export const aspectBlock = (model: EcomVideoModel | undefined, aspect: string) =>
  model?.aspects?.length && !model.aspects.includes(aspect) ? `${model.label} 不出这个画幅` : "";

/** 换模型后画幅要不要跟着变：所选画幅新模型不出时取它的第一个。 */
export const aspectFor = (model: EcomVideoModel | undefined, current: string) =>
  aspectBlock(model, current) ? model!.aspects![0] : current;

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
export function missingInput({ free, images, text, reference, consent, noImage }: { free: boolean; images: number; text: string; reference: boolean; consent: boolean; /** 所选模型只按文字出片，不用图 */ noImage?: boolean }) {
  if (!images && !(free && noImage)) return free ? "先放一张图" : "先上传商品图";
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

/* ======================================================================
   第一期 · 手持讲解（mode = "talk"）
   字段按《第一期技术设计-12-02》3.2；页面只按这些字段判断，不自己算积分和镜头。
   ====================================================================== */

export const TALK_NAME_MAX = 80;
export const TALK_POINTS_MAX = 1500;
export const TALK_PRICE_MAX = 20;
export const TALK_LINE_MAX = 60;
export const TALK_REWRITE_LIMIT = 10;

/** 左栏和地址栏要的功能 → 实际显示哪个创作框：没开的功能回到桌拍带货，桌拍带货也没开时回到自由创作。
    旧功能（legacy：手持讲解）不再有创作框。 */
export function pickFeature(wanted: string | null | undefined, features: Pick<EcomFeature, "id" | "enabled" | "legacy">[] | undefined) {
  const open = (features ?? []).filter(item => item.enabled && !item.legacy).map(item => item.id);
  if (wanted === "free") return "free";
  if (wanted && open.includes(wanted)) return wanted;
  return open.includes("desk") ? "desk" : open[0] ?? "free";
}

/** 创建页、项目页按功能换的文案和输入提示（流程和页面是同一套）。没登记的功能用手持讲解的。 */
export type TalkCopy = {
  /** 标题下面的一句话 */
  lead: string;
  /** 图片槽位上的字、图片的替代文字 */
  slot: string;
  /** 槽位下面的输入提示；空串不显示 */
  imageHint: string;
  namePlaceholder: string;
  pointsPlaceholder: string;
  missingImages: string;
  /** 框下面那行小字 */
  note: string;
  /** 创建页要不要选出镜的人是女是男 */
  gender: boolean;
  /** 这个选项叫什么（穿搭上身是「模特」，口播带货是「出镜人物」） */
  genderLabel: string;
  /** 创建页要不要「配音：加 / 不加」选项 */
  narration: boolean;
  /** 收不收出镜人物照、场景照、包装照（都可选，refs.ts）；收的话各个位置叫什么 */
  refs?: RefLabels;
  /** 口播带货：出镜人物也能从形象库（我的形象、固定形象）选；有「下单引导」「口型精修」两个开关 */
  library?: boolean;
  /** 时长选项后面的镜头数（例如 35 → "7 镜"）；不写就不显示 */
  shotsBySeconds?: Record<number, number>;
  /** 创建页要不要「标题条：加 / 不加」（桌拍带货） */
  titleBar?: boolean;
  /** 创建页和成片旁边放「发布时按平台规则标注 AI 生成内容」（ai-notice.tsx） */
  aiNotice?: boolean;
};

const HANDHELD_COPY: TalkCopy = {
  lead: "一只手拿着商品，在桌面上边展示边讲。全程配音，逐句字幕，像在家里用手机拍的。",
  slot: "商品图",
  imageHint: "",
  namePlaceholder: "例如：OLAY 烟酰胺身体乳 260ml",
  pointsPlaceholder: "写几条卖点，大白话就行。\n例如：按压泵头单手能用；质地轻、吸收快、不粘衣服；香味淡。",
  missingImages: "先上传商品图",
  note: "系统先写一份口播稿，这一步不扣费；确认后再出片。竖屏，镜头数由系统定。",
  gender: false,
  genderLabel: "模特",
  narration: false,
};

const DESK_COPY: TalkCopy = {
  lead: "不露脸，两只手在桌上把商品用给人看：上手、演示功能，放了包装照还会从开箱开始。全程配音，逐句字幕，像在家里用手机拍的。",
  slot: "商品图",
  imageHint: "",
  namePlaceholder: "例如：奶油白桌面分格收纳盒",
  pointsPlaceholder: "一行写一条卖点，大白话就行。\n例如：格子大小不一，笔、胶带、便利贴都能分开放\n格子够深，笔放进去不会倒\n底部有防滑垫",
  missingImages: "先上传商品图",
  note: "系统先看商品图，判断哪些卖点能演示、哪些只能讲，再写一份口播稿，这一步不扣费；确认后再出片。竖屏，镜头数由系统定。",
  gender: false,
  genderLabel: "模特",
  narration: false,
  refs: { product: "商品图", package: "包装照" },
  titleBar: true,
  aiNotice: true,
};

const TALK_COPY: Record<string, TalkCopy> = {
  desk: DESK_COPY,
  handheld: HANDHELD_COPY,
  wear: {
    lead: "模特把衣服或鞋穿上身：全身亮相、细节、侧身走两步、回到正面。可以配画外音讲解和字幕，也可以不加配音。",
    slot: "服装或鞋",
    imageHint: "上传服装或鞋的图片，白底图或平铺图都可以。这个功能适合衣服、鞋、包这类穿戴的商品。",
    namePlaceholder: "例如：燕麦色粗针织开衫",
    pointsPlaceholder: "写几条卖点，大白话就行。\n例如：粗针织，软糯不扎；V 领五颗扣，敞着穿、扣上都行；下摆两个贴袋。\n面料成分和尺码写了才会讲，没写的不会编。",
    missingImages: "先上传服装或鞋的图片",
    // 「模特是不是虚构的」按有没有上传模特照来说（refs.ts 的 refNote），不写在这里
    note: "系统先写一份口播稿，这一步不扣费；确认后再出片。竖屏，镜头数由系统定。",
    gender: true,
    genderLabel: "模特",
    narration: true,
    refs: { product: "服装或鞋", person: "模特", scene: "场景" },
  },
  koubo: {
    lead: "真人出镜拿着商品对着镜头讲，中间插不出脸的镜头演示卖点：特写、上手、用起来的样子。全程配音，逐句字幕。",
    slot: "商品图",
    imageHint: "上传商品正面的图，品牌字清楚的最好：出镜的人会把这一面朝着镜头拿在手里。",
    namePlaceholder: "例如：OLAY 烟酰胺身体乳 260ml",
    pointsPlaceholder: "写几条卖点，大白话就行。\n例如：按压泵头单手能用；质地轻、吸收快、不粘衣服；香味淡。",
    missingImages: "先上传商品图",
    // 「出镜的人是不是虚构的」按有没有上传或选形象来说（refs.ts 的 refNote、personNote），不写在这里
    note: "系统先写一份口播稿，这一步不扣费；确认后再出片。竖屏，声音是你选的配音。",
    gender: true,
    genderLabel: "出镜人物",
    narration: false,
    refs: { product: "商品图", person: "出镜人物", scene: "场景" },
    library: true,
    shotsBySeconds: { 35: 7, 18: 4 },
    aiNotice: true,
  },
};

export const talkCopy = (feature: string | null | undefined): TalkCopy => TALK_COPY[feature ?? ""] ?? HANDHELD_COPY;

/** 发布提醒：各功能成片旁边共用（ai-notice.tsx）。 */
export const AI_CONTENT_NOTE = "发布时按平台规则标注 AI 生成内容";

/** 桌拍带货加不加顶部标题条：默认加。 */
export const TALK_TITLE_BARS = ["on", "off"] as const;
export type TalkTitleBar = typeof TALK_TITLE_BARS[number];
export const titleBarName = (value: string) => value === "off" ? "不加" : "加";

/** 桌拍带货的稿子降级成短版时页面上的那句话：哪几条卖点只能讲、画面里演示不了。没有返回空串。 */
export function speakOnlyNote(script: Pick<TalkScript, "mode" | "speak_only">) {
  const items = (script.speak_only ?? []).filter(Boolean);
  if (!items.length) return "";
  const head = script.mode === "short" ? "能在画面里演示的卖点不多，这条改成了约 25 秒的短版。" : "";
  return `${head}这几条卖点只能讲，无法演示：${items.map(item => `「${item}」`).join("、")}。`;
}

/** 穿搭上身的模特、口播带货的出镜人物：只有女、男两个选项，默认女。 */
export const TALK_GENDERS = ["female", "male"] as const;
export type TalkGender = typeof TALK_GENDERS[number];
export const genderName = (value: string) => value === "male" ? "男" : "女";

/** 穿搭上身加不加配音：默认加。不加 = 不写口播、不配音、不带字幕，四个镜头固定时长，保留片段自带的环境声。 */
export const TALK_NARRATIONS = ["on", "off"] as const;
export type TalkNarration = typeof TALK_NARRATIONS[number];
export const narrationName = (value: string) => value === "off" ? "不加" : "加";
/** 不加配音的成片大约多长（后端：4 镜 × 5.5 秒） */
export const TALK_SILENT_SECONDS = 22;
export const TALK_SILENT_NOTE = `系统先设计镜头，这一步不扣费；确认后再出片。不加配音的成片约 ${TALK_SILENT_SECONDS} 秒，没有口播和字幕，保留现场的环境声。`;
export const TALK_ACTION_MAX = 40;

/** 这个项目是不是不加配音：有稿子看稿子，写稿中看建项目时存的设置。 */
export const talkSilent = (project: { script?: Pick<TalkScript, "silent"> | null; settings?: Record<string, unknown> | null }) =>
  project.script ? Boolean(project.script.silent) : project.settings?.narration === false;

/** 改一条画面说明能不能保存；空串表示可以。 */
export function actionBlock(text: string) {
  const size = [...text.trim()].length;
  if (!size) return "画面说明不能是空的";
  if (size > TALK_ACTION_MAX) return `一条最多 ${TALK_ACTION_MAX} 个字，现在 ${size} 个字`;
  return "";
}

/** 口播稿的提醒里，「这件商品不太适合这个功能」那一条（后端认完品类后给的）；没有返回空串。 */
const FIT_NOTE_HEAD = "这个功能适合";
export const fitNotice = (warnings: string[] | null | undefined) => (warnings ?? []).find(item => item.startsWith(FIT_NOTE_HEAD)) ?? "";
export const scriptNotes = (warnings: string[] | null | undefined) => (warnings ?? []).filter(item => !item.startsWith(FIT_NOTE_HEAD));

/** 「写口播稿」为什么还不能点；空串表示可以提交。价格选填。 */
export function talkMissing({ images, name, points, feature }: { images: number; name: string; points: string; feature?: string }) {
  if (!images) return talkCopy(feature).missingImages;
  if (!name.trim()) return "写上商品名";
  if (!points.trim()) return "写几条卖点";
  return "";
}

/** 音色显示名；目录里找不到（下线了）时照实说。 */
export function voiceName(voices: Pick<EcomVoice, "id" | "name">[] | undefined, id: string | null | undefined) {
  const list = voices ?? [];
  if (!id) return list[0]?.name ?? "默认音色";
  return list.find(item => item.id === id)?.name ?? "已下线的音色";
}

/** 声音库页面（视频创作里的「声音」）：克隆在那里做，电商视频不另做一套。 */
export const VOICE_LIBRARY_PATH = "/video-studio/voices";

const MANDARIN = "中文 (普通话)";

/**
 * 电商视频能选的音色，从数字人口播的音色列表里取：系统音色库的普通话音色（口播稿是中文）和自己的克隆音色。
 * 数字人通道自带的公共音色（qy-voice-）只能跟着数字人用，不能单独配音，不列；legacy 是原来固定的几个音色，一直保留。
 */
export function ecomVoices<T extends { id: string; source?: string; available?: boolean; language?: string }>(voices: T[], legacy: string[] = []): T[] {
  return voices.filter(item => item.available !== false && (item.source === "own"
    ? item.id.startsWith("cv-voice-")
    : item.id.startsWith("mm-voice-") && (item.language === MANDARIN || legacy.includes(item.id))));
}

/** 「我的声音」还没有克隆音色时的入口：开通了就去声音库克隆；没开通照实说，按钮不可点。 */
export function voiceCloneEntry(open: boolean) {
  return open
    ? { label: "去声音库克隆", hint: "" }
    : { label: "去声音库克隆（暂未开通）", hint: "声音克隆暂未开通，可以先用系统声音。" };
}

type TalkProject = Pick<EcomProject, "plan_status" | "final_status" | "shots"> & Partial<Pick<EcomProject, "produce" | "script" | "final_error" | "plan_error">>;

/** 手持讲解项目页现在该显示哪个状态。 */
export type TalkView = "writing" | "script_failed" | "confirm" | "producing" | "ready" | "failed";

export function talkView(project: TalkProject): TalkView {
  if (project.plan_status === "planning") return "writing";
  if (project.plan_status === "failed" || !project.script) return "script_failed";
  const stage = project.produce?.stage ?? "idle";
  if (stage === "failed") return "failed";
  if (stage === "idle") return "confirm";
  // 成片后单镜重做、换音色、改字幕：后端回到对应阶段；万一阶段还写着 ready，也按在跑的镜头和合成判断
  if (stage === "ready") return project.final_status === "running" || project.shots.some(shotWorking) ? "producing" : "ready";
  return "producing";
}

/** 要不要轮询：写稿中、生成中。 */
export const talkBusy = (project: TalkProject) => { const view = talkView(project); return view === "writing" || view === "producing"; };

/** 口播稿长度：按字数区间估时长；超出或不足时给一句话。 */
export function talkLength(script: Pick<TalkScript, "chars" | "chars_min" | "chars_max" | "target_seconds">) {
  const middle = (script.chars_min + script.chars_max) / 2;
  const seconds = middle > 0 ? Math.round(script.chars / middle * script.target_seconds) : script.target_seconds;
  if (script.chars > script.chars_max) return { seconds, over: "long" as const, note: `比 ${script.target_seconds} 秒的稿子多 ${script.chars - script.chars_max} 个字，建议删短` };
  if (script.chars < script.chars_min) return { seconds, over: "short" as const, note: `比 ${script.target_seconds} 秒的稿子少 ${script.chars_min - script.chars} 个字，建议补一两句` };
  return { seconds, over: "" as const, note: `和 ${script.target_seconds} 秒相符` };
}

/** 改一句口播能不能保存；空串表示可以。 */
export function lineBlock(text: string) {
  const size = [...text.trim()].length;
  if (!size) return "这一句不能是空的";
  if (size > TALK_LINE_MAX) return `一句最多 ${TALK_LINE_MAX} 个字，现在 ${size} 个字`;
  return "";
}

/** 还能不能重写：后端给了剩余次数且为 0 时不能（后端不给时，超限由接口返回中文提示）。 */
export const rewriteBlock = (script: Pick<TalkScript, "rewrites_left" | "silent"> | null | undefined) =>
  script?.rewrites_left !== 0 ? "" : script.silent
    ? `这个项目已经重新设计 ${TALK_REWRITE_LIMIT} 次，不能再重新设计了。可以直接改画面说明。`
    : `这个项目已经重写 ${TALK_REWRITE_LIMIT} 次，不能再重写了。可以直接改句子。`;

export type TalkGroup = { index: number; shot?: EcomShot; kind: string; scale: string; lines: TalkLine[] };

/** 口播稿按镜头分组（镜头行还没建时也能分：只看句子上的 shot 下标）。 */
export function talkGroups(lines: TalkLine[], shots: EcomShot[]): TalkGroup[] {
  const indexes = [...new Set([...lines.map(item => item.shot), ...shots.map((_, index) => index)])].sort((a, b) => a - b);
  return indexes.map(index => {
    const shot = shots[index];
    return { index, shot, kind: shot?.kind || shot?.role || "", scale: shot?.scale || "", lines: lines.filter(item => item.shot === index) };
  });
}

export type TalkStepKey = "voice" | "frames" | "videos" | "compose";
export type TalkStep = { key: TalkStepKey; label: string; value: string; state: "todo" | "doing" | "done" | "failed" };

const TALK_ORDER = ["idle", "voice", "frames", "videos", "compose", "ready"];

/** 进度四格：配音 → 首帧图 → 视频 → 合成。只报数和状态，不估时间。 */
export function talkSteps(project: TalkProject): TalkStep[] {
  const stage = project.produce?.stage ?? "idle";
  const rank = TALK_ORDER.indexOf(stage);
  const failed = stage === "failed" ? talkFailure(project)?.step : undefined;
  const shots = project.shots;
  const lines = project.script?.lines ?? [];
  const voiced = lines.length > 0 && lines.every(item => typeof item.start === "number" && typeof item.end === "number");
  const images = shots.filter(item => item.image_status === "ready").length;
  const clips = shots.filter(item => item.video_status === "ready").length;
  const total = shots.length;
  const count = (done: number) => total ? `${done}/${total}` : "—";
  const voice: TalkStep["state"] = failed === "voice" ? "failed" : stage === "voice" ? "doing" : voiced || rank > 1 ? "done" : "todo";
  const frames: TalkStep["state"] = shots.some(item => item.image_status === "failed") ? "failed"
    : total > 0 && images === total ? "done" : stage === "frames" || shots.some(item => item.image_status === "running") ? "doing" : "todo";
  const videos: TalkStep["state"] = shots.some(item => item.video_status === "failed") ? "failed"
    : total > 0 && clips === total ? "done" : stage === "videos" || shots.some(item => item.video_status === "running" || item.video_status === "waiting") ? "doing" : "todo";
  const compose: TalkStep["state"] = project.final_status === "failed" || failed === "compose" ? "failed"
    : project.final_status === "running" || stage === "compose" ? "doing" : project.final_status === "ready" && (stage === "ready" || rank < 0) ? "done" : "todo";
  const steps: TalkStep[] = [
    { key: "voice", label: "配音", state: voice, value: voice === "done" ? "已配好" : voice === "doing" ? (project.produce?.queued ? "排队中" : "配音中") : voice === "failed" ? "失败" : "—" },
    { key: "frames", label: "首帧图", state: frames, value: count(images) },
    { key: "videos", label: "视频", state: videos, value: count(clips) },
    { key: "compose", label: "合成", state: compose, value: compose === "done" ? "已合成" : compose === "doing" ? "合成中" : compose === "failed" ? "失败" : "—" },
  ];
  // 不加配音的片子没有配音这一步
  return project.script?.silent ? steps.slice(1) : steps;
}

export type TalkFailure = { step: TalkStepKey | "produce"; title: string; reason: string };

const TALK_FAIL_TITLE: Record<TalkFailure["step"], string> = {
  voice: "配音没有完成", frames: "有首帧图没出来", videos: "有镜头的视频没出来", compose: "成片没有合成出来", produce: "这次生成没有完成",
};

/** 生成失败在哪一步、原因是什么。后端给了 failed_stage 就用它，否则按镜头、成片、配音时间推断。 */
export function talkFailure(project: TalkProject): TalkFailure | null {
  const produce = project.produce;
  if (produce?.stage !== "failed") return null;
  const lines = project.script?.lines ?? [];
  const voiced = lines.length > 0 && lines.every(item => typeof item.start === "number");
  const step: TalkFailure["step"] = produce.failed_stage
    ?? (project.final_status === "failed" ? "compose"
      : project.shots.some(item => item.video_status === "failed") ? "videos"
        : project.shots.some(item => item.image_status === "failed") ? "frames"
          : !voiced ? "voice" : "produce");
  const reason = produce.error?.trim() || (step === "compose" ? project.final_error?.trim() : "") || "这一步没有拿到结果，可以重试。";
  // 首帧和视频各有镜头失败时，标题不单说其中一种
  const mixed = (step === "frames" || step === "videos")
    && project.shots.some(item => item.image_status === "failed") && project.shots.some(item => item.video_status === "failed");
  return { step, title: mixed ? "有镜头没有做出来" : TALK_FAIL_TITLE[step], reason };
}

/**
 * 镜头卡片下面的一句状态；还没轮到的镜头按项目所处的状态说话。
 * 点生成后 4 个镜头的首帧都会被后端标成「进行中」，实际是配音和第 1 镜同时开始、第 1 镜好了才出其余镜头，
 * 所以要看 queue：first = 在等第 1 镜的首帧图（voice = 在等配音，现在的流程不会出现，留着兼容）。
 */
export function talkShotStatus(shot: Pick<EcomShot, "image_status" | "video_status" | "video_stage" | "seconds">, view: TalkView, queue?: "voice" | "first" | "held" | null) {
  const producing = view === "producing";
  if (shot.video_status === "skipped" || shot.image_status === "skipped") return "已跳过";
  if (shot.video_status === "failed") return "视频没出来";
  if (shot.image_status === "failed") return "首帧图没出来";
  if (shot.video_status === "running" || shot.video_status === "waiting") return shot.video_stage === "queued" ? "视频排队中" : "视频生成中";
  if (shot.image_status === "running") return queue === "held" ? "排队中" : queue === "voice" ? "正在配音" : queue === "first" ? "等第 1 镜的首帧图" : "正在出首帧图";
  if (shot.video_status === "ready") return `视频已出 · ${shot.seconds} 秒`;
  if (shot.image_status === "ready") return producing ? "首帧图已出，等出视频" : "首帧图已出";
  return producing ? "排队中" : view === "confirm" ? "确认后生成" : "待生成";
}

/**
 * 生成中的等待文案：不报预计时间，只按登记表的两个时长换说法，并始终告诉用户可以先离开。
 * elapsed = 从点「生成」到现在（毫秒）。
 */
export function talkWait(produce: Pick<TalkProduce, "typical_seconds" | "slow_seconds" | "queued"> | null | undefined, elapsed: number) {
  if (produce?.queued) return QUEUED_NOTE;
  const typical = (produce?.typical_seconds || 600) * 1000;
  const slow = Math.max(typical, (produce?.slow_seconds || 1020) * 1000);
  const body = elapsed >= slow ? "线路比较忙，还在自动处理，不用守着。做好了在生成历史里。"
    : elapsed >= typical ? "比平时久一些，仍在生成。可以先离开，做好了在生成历史里。"
      : "耗时随线路忙闲变化。可以先离开，做好了在生成历史里。";
  const head = waited(elapsed);
  return head ? `${head}。${body}` : body;
}

/** 成片后这一镜上要不要给一句提示（例如「这一镜口型可能没对上，可单独重做」）；只在成片页、这一镜没在重做时显示。 */
export function talkShotNote(script: Pick<TalkScript, "shot_notes"> | null | undefined, index: number, view: TalkView, busy = false) {
  return view === "ready" && !busy ? (script?.shot_notes?.[index] ?? "").trim() : "";
}

/** 这个镜头的首帧在排什么队（给 talkShotStatus 用）：第 1 镜的首帧和配音同时开始，不用等配音；第 1 镜首帧没好时，其余镜头在等它。 */
export function talkShotQueue(project: Pick<TalkProject, "produce" | "shots">, index: number): "voice" | "first" | "held" | null {
  if (project.produce?.queued) return "held";
  const first = project.shots[0];
  return index > 0 && first && first.image_status === "running" ? "first" : null;
}

/** 镜头卡片里的原始片段要不要默认静音：人对镜头说话的镜头，片段里是视频模型自己的声音，成片里已经换成配音。 */
export const talkClipMuted = (kind: string | null | undefined) => kind === "人物口播";

/** 创建页「时长」上的字：人对镜头说话的功能成片长度由说话快慢定，写「约 N 秒」。 */
export const talkSecondsLabel = (feature: { about_seconds?: boolean }, seconds: number) =>
  feature.about_seconds ? `约 ${seconds} 秒` : `${seconds} 秒`;

/** 页头和成片卡片上的时长：成片出好了写实际时长（跳过镜头后会比预估短），否则写预估的「约 N 秒」。 */
export const finalLength = (script: { target_seconds: number; final_seconds?: number | null }, finalReady: boolean) =>
  finalReady && script.final_seconds ? `${Math.round(script.final_seconds)} 秒` : `约 ${script.target_seconds} 秒`;

/** 被跳过的镜头（不进成片）：卡片按灰态显示 */
export const shotSkipped = (shot: { image_status?: string; video_status?: string } | null | undefined) =>
  shot?.video_status === "skipped" || shot?.image_status === "skipped";

/** 单镜重做的确认（和「换配音」一样先问一句）：写明这一镜要扣多少积分。
    积分取镜头上的 image_credits / video_credits（后端和预扣同一套算法）；没有时不写数字。 */
export function redoConfirm(kind: "image" | "video", shots: Pick<EcomShot, "id" | "image_status" | "image_file" | "image_credits" | "video_credits">[], shotId: string) {
  const index = shots.findIndex(item => item.id === shotId);
  const shot = shots[index];
  const number = index + 1;
  const image = shot?.image_credits ?? null;
  const video = shot?.video_credits ?? null;
  const refund = "没做成的部分会退回。";
  if (kind === "video") {
    const cost = video === null ? "按这一镜的视频扣积分" : `扣 ${video} 积分`;
    return `重做第 ${number} 镜的视频？首帧图不变，做完自动重新合成，${cost}；${refund}`;
  }
  // 别的镜头还从没出过首帧图（上次在第 1 镜就停了）：在这一镜上重试会把没做的一起接着做完
  const others = shots.some(item => item.id !== shotId && item.image_status === "idle" && !item.image_file);
  if (others) return `重出第 ${number} 镜的画面？没做完的镜头会一起接着做，按实际做的首帧图和视频扣积分；${refund}`;
  const cost = image === null || video === null ? "按这一镜的首帧图和视频扣积分" : `扣 ${image + video} 积分（首帧图 ${image} + 视频 ${video}）`;
  return `重出第 ${number} 镜的画面？会重出首帧图和这一镜的视频，做完自动重新合成，${cost}；${refund}`;
}

/** 生成按钮上的字：带总积分；报价还没拿到时不写数字。 */
export const quoteLabel = (quote: Pick<TalkQuote, "credits"> | null | undefined, verb = "生成视频") =>
  quote ? `${verb} · ${quote.credits} 积分` : verb;

/** 报价明细（悬停提示）。没有配音这一项时（不加配音的片子、配音已经配好）不列它；口型精修开着才列。 */
export const quoteDetail = (quote: TalkQuote | null | undefined) =>
  quote ? `${quote.parts.voice > 0 ? `配音 ${quote.parts.voice} + ` : ""}首帧图 ${quote.parts.images} + 视频 ${quote.parts.videos}${quote.parts.lip ? ` + 口型精修 ${quote.parts.lip}` : ""} 积分；失败的部分自动退回` : "";

/** 生成按钮旁边的一句话：按钮上的数是上限（每镜的秒数先按上限预扣，配音出来后按实际取档位）。 */
export const QUOTE_NOTE = "按实际用量结算，多扣的会退回";

/* ======================================================================
   口播带货（真人出镜）：出镜人物来源、下单引导、口型精修（AI 生成标注见上面的 AI_CONTENT_NOTE）
   ====================================================================== */

/** 创建页「时长」：带上镜头数（口播带货 35 秒 7 镜、约 18 秒 4 镜）。 */
export const talkLengthLabel = (feature: { about_seconds?: boolean }, seconds: number, shots?: Record<number, number>) =>
  talkSecondsLabel(feature, seconds) + (shots?.[seconds] ? ` · ${shots[seconds]} 镜` : "");

/** 出镜人物：虚构的普通人（按性别），或者形象库里选的一个（我的形象 / 固定形象）。上传的人物照另算（ref-slots）。 */
export type PersonChoice = { kind: "fiction" } | { kind: "avatar" | "persona"; id: string; name: string; voice?: string | null };
export const PERSON_KIND_NAMES = { avatar: "我的形象", persona: "固定形象" } as const;

/** 胶囊上的字 */
export function personLabel(choice: PersonChoice, gender: string, uploaded: boolean) {
  if (uploaded) return "上传的照片";
  if (choice.kind === "fiction") return `虚构 · ${genderName(gender)}`;
  return choice.name;
}

/** 建项目表单的 person_from：avatar:<id> / persona:<id>；虚构或上传了照片时不传。 */
export const personFrom = (choice: PersonChoice, uploaded: boolean) =>
  uploaded || choice.kind === "fiction" ? "" : `${choice.kind}:${choice.id}`;

/** 框下面那句「出镜的人从哪来」（口播带货从形象库选了时；别的情况用 refs.ts 的 refNote）。 */
export const personNote = (choice: PersonChoice) =>
  choice.kind === "fiction" ? "" : `出镜人物用${PERSON_KIND_NAMES[choice.kind]}「${choice.name}」的照片。`;

/** 下单引导：默认不带 */
export const CTA_CHOICES = ["off", "on"] as const;
export type TalkCta = typeof CTA_CHOICES[number];
export const ctaName = (value: string) => value === "on" ? "带" : "不带";

/** 口型精修开关下面的一句话：开它多花多少、多等多久（数字来自报价接口，没有就不写数）。 */
export function lipNote(lip: TalkQuote["lip"]) {
  const base = "人物镜头的嘴型按配音重画，口型更准。";
  if (!lip || !lip.shots) return base + "按实际精修的镜头另算积分，没做成的不收。";
  return `${base}${lip.shots} 个人物镜头，多 ${lip.credits} 积分，多等约 ${lip.minutes} 分钟；没做成的镜头不收。`;
}
