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
};

export type EcomMode = "benchmark" | "auto" | "single";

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
};

export type EcomProject = Omit<Generated["EcomVideoProject"], "mode" | "shots"> & {
  mode: EcomMode;
  shots: EcomShot[];
  scenario?: string | null;
  scenario_title?: string;
  grids?: string[];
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
