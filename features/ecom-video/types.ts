import type { components } from "@/lib/api/generated/openapi";

/* 设定功能新增的接口字段。openapi 由总控集成时统一重新生成，在那之前这里手写，
   生成后可以直接换成 components["schemas"][…]。 */

type Generated = components["schemas"];

export type EcomScenario = {
  id: string;
  group: string;
  group_title: string;
  title: string;
  summary: string;
  goal: string;
  voiceover: boolean;
  /** 建议成片时长 [最短, 最长]（秒） */
  seconds: [number, number] | number[];
  shots: number;
  pace: "fast" | "normal" | string;
  roles: string[];
  placeholder: string;
};

/** 登记表（合同 3）里的模型能力；页面只按这些判断选项能不能用。 */
export type EcomVideoCaps = {
  text_only: boolean;
  first_frame: boolean;
  last_frame: boolean;
  max_ref_images: number;
  max_ref_videos: number;
  max_ref_audios: number;
  audio_out: boolean;
};

export type EcomVideoCredits = { base: number; per_second: number; per_item: number };

export type EcomVideoModel = Omit<Generated["EcomVideoModelOption"], "caps" | "credits"> & {
  /** 本机图片可直接作首帧（宫格分镜图、上一镜尾帧、上传的图） */
  local_frames?: boolean;
  /** 登记表查不到的模型没有 caps，按只收首帧处理 */
  caps?: EcomVideoCaps | null;
  credits?: EcomVideoCredits | null;
};

export type EcomCatalog = Omit<Generated["EcomVideoCatalog"], "video_models"> & {
  video_models: EcomVideoModel[];
  scenarios?: EcomScenario[];
  /** 电商视频的功能（第一期只有手持讲解）；后端还没接时没有这个字段 */
  features?: EcomFeature[];
  /** 手持讲解可选的配音音色，第一个是默认 */
  voices?: EcomVoice[];
};

export type EcomMode = "benchmark" | "auto" | "single" | "talk";

export type EcomShot = Omit<Generated["EcomVideoShot"], "video_status" | "video_stage"> & {
  /** idle | waiting（接上一镜，等上一镜出片）| running | ready | failed */
  video_status: string;
  video_stage?: "queued" | "generating" | "waiting" | null;
  voiceover?: string;
  chain_previous?: boolean;
  /** 「接上一镜」为什么不能打开（null = 可以；已开的总能关） */
  chain_block?: string | null;
  /** running / waiting 时开始等的时间（ISO）；自动重提不重置，手动重试重新计时 */
  video_waiting_since?: string | null;
  /** 手持讲解：景别（近景 / 特写 / 中景） */
  scale?: string;
  /** 手持讲解：镜头用途（手持展示 / 细节特写 / 使用场景） */
  kind?: string;
  /** 手持讲解：这一镜对应的口播句子下标 */
  lines?: number[];
};

export type EcomProject = Omit<Generated["EcomVideoProject"], "mode" | "shots"> & {
  mode: EcomMode;
  shots: EcomShot[];
  scenario?: string | null;
  scenario_title?: string;
  grids?: string[];
  /** 手持讲解（mode = "talk"）才有下面三个字段 */
  feature?: string | null;
  script?: TalkScript | null;
  produce?: TalkProduce | null;
};

export type EcomCardStatus = "planning" | "planned" | "generating" | "ready" | "failed";

export type EcomSummary = Omit<Generated["EcomVideoProjectSummary"], "mode"> & {
  mode: EcomMode;
  scenario_title?: string;
  status?: EcomCardStatus;
  clips_ready?: number;
};

export type EcomShotUpdate = Generated["EcomVideoShotUpdate"] & {
  voiceover?: string;
  chain_previous?: boolean;
};

export type EcomSettingsUpdate = Generated["EcomVideoSettingsUpdate"];

export type PolishKind = Generated["EcomVideoPolishRequest"]["kind"] | "free";

/* —— 第一期 · 手持讲解 ——
   按《第一期技术设计-12-02》3.1、3.2 手写；后端并行开发中，字段以集成时总控核对的为准。 */

/** GET /catalog 的 features[]：一个电商视频功能。 */
export type EcomFeature = {
  id: string;
  title: string;
  summary: string;
  /** 可选成片时长（秒）；第一期只有 [30] */
  seconds: number[];
  default_seconds: number;
  max_images: number;
  enabled: boolean;
};

/** GET /catalog 的 voices[]：一个配音音色。 */
export type EcomVoice = {
  id: string;
  name: string;
  gender?: string;
  /** 现成的试听文件地址，不调配音、不花钱 */
  preview_url?: string | null;
};

/** 一句口播。start / end 在配音完成前为空。 */
export type TalkLine = {
  index: number;
  /** 属于第几个镜头（从 0 起） */
  shot: number;
  text: string;
  /** 这一句对应的画面动作 */
  action: string;
  tag: string;
  start?: number | null;
  end?: number | null;
};

export type TalkScene = { key: string; name: string; text: string; can_change: boolean };

export type TalkScript = {
  /** 识别出的品类（只读，第一期不能改） */
  category: string;
  /** 满版文字包装：小字可能走样 */
  dense_text: boolean;
  target_seconds: number;
  chars: number;
  chars_min: number;
  chars_max: number;
  scene: TalkScene;
  use_scene?: string;
  light?: string;
  hand?: string;
  product_word?: string;
  /** 音色 id */
  voice: string;
  subtitles: boolean;
  warnings: string[];
  lines: TalkLine[];
  /** 设计里没有：还能重写几次（上限 10）。后端不给时，超限只看接口返回的中文提示 */
  rewrites_left?: number | null;
};

export type TalkStage = "idle" | "voice" | "frames" | "videos" | "compose" | "ready" | "failed";

export type TalkProduce = {
  stage: TalkStage | string;
  error: string | null;
  started_at: string | null;
  /** 取自登记表，页面按它们换等待文案 */
  typical_seconds: number;
  slow_seconds: number;
  /** 设计里没有：失败在哪一步。后端不给时页面按配音时间、镜头和成片的状态推断 */
  failed_stage?: "voice" | "frames" | "videos" | "compose" | null;
};

/** GET /projects/{id}/quote */
export type TalkQuote = { credits: number; parts: { voice: number; images: number; videos: number } };

/** PATCH /projects/{id}/talk */
export type TalkSettingsUpdate = { voice?: string; subtitles?: boolean };

/** POST /projects/{id}/script */
export type TalkScriptChange = "rewrite" | "scene";
