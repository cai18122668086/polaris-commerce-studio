"use client";

import { apiClient } from "@/lib/api/client";
import { mediaUrl } from "@/lib/api/base-url";
import { errorMessage, unwrapApiResponse, type ApiResult } from "@/lib/api/request";
import type {
  AudioChoice, EcomProject, RefAnalysis, RefAnalysisSummary, RefCatalog, RefProject, RefProjectSummary,
  RemakeInput, ReplicateInput,
} from "./types";

/* 对标做同款的接口不在生成的 openapi 里（集成时由总控统一生成），这里用同一个
   apiClient 发请求（带上同样的鉴权与请求编号中间件），只是不做路径类型检查。 */
type Init = { params?: { path?: Record<string, string> }; body?: unknown; bodySerializer?: (body: unknown) => BodyInit; signal?: AbortSignal; cache?: RequestCache };
type Method = (path: string, init?: Init) => Promise<ApiResult<unknown>>;
const loose = apiClient as unknown as { GET: Method; POST: Method; PATCH: Method; DELETE: Method };

const REF = "/api/v1/ecom-video/workspaces/{workspace_id}/reference";
const VIDEO = "/api/v1/ecom-video/workspaces/{workspace_id}";

export function failureText(reason: unknown) {
  return errorMessage(reason);
}

/** 对标做同款的全部接口。复刻/重拍项目的出图、出片沿用电商视频的接口。 */
export function referenceApi(workspaceId: string) {
  const base = (extra: Record<string, string> = {}, timeout = 30000): Init => ({
    params: { path: { workspace_id: workspaceId, ...extra } }, signal: AbortSignal.timeout(timeout), cache: "no-store",
  });
  const call = async <T>(method: Method, path: string, init: Init) => unwrapApiResponse(await method(path, init) as ApiResult<T>);
  const form = (data: FormData, extra: Record<string, string> = {}): Init => ({
    ...base(extra, 600000), body: {}, bodySerializer: () => data,
  });
  const project = (id: string) => base({ project_id: id });
  const shot = (id: string, shotId: string) => base({ project_id: id, shot_id: shotId });
  const root = `/api/v1/ecom-video/workspaces/${workspaceId}`;
  return {
    catalog: () => call<RefCatalog>(loose.GET, `${REF}/catalog`, base()),
    // 拆解
    upload: (video: File, consent: boolean, title = "") => {
      const data = new FormData();
      data.append("video", video); data.append("consent", consent ? "true" : "false"); data.append("title", title);
      return call<RefAnalysis>(loose.POST, `${REF}/analyses`, form(data));
    },
    analyses: () => call<RefAnalysisSummary[]>(loose.GET, `${REF}/analyses`, base()),
    analysis: (id: string) => call<RefAnalysis>(loose.GET, `${REF}/analyses/{analysis_id}`, base({ analysis_id: id })),
    retry: (id: string) => call<RefAnalysis>(loose.POST, `${REF}/analyses/{analysis_id}/retry`, base({ analysis_id: id })),
    removeAnalysis: async (id: string) => {
      const result = await loose.DELETE(`${REF}/analyses/{analysis_id}`, base({ analysis_id: id }));
      if (!result.response.ok) unwrapApiResponse(result);
    },
    writePrompts: (id: string) => call<RefAnalysis>(loose.POST, `${REF}/analyses/{analysis_id}/prompts`, base({ analysis_id: id })),
    savePrompts: (id: string, overall: string, shots: string[]) =>
      call<RefAnalysis>(loose.PATCH, `${REF}/analyses/{analysis_id}/prompts`, { ...base({ analysis_id: id }), body: { overall, shots } }),
    // 复刻与重拍
    replicate: (input: ReplicateInput) => {
      const data = new FormData();
      data.append("analysis_id", input.analysisId);
      input.images.forEach(file => data.append("images", file));
      data.append("requirement", input.requirement); data.append("market", input.market);
      data.append("seconds", String(input.seconds)); data.append("aspect", input.aspect); data.append("video_model", input.videoModel);
      return call<RefProject>(loose.POST, `${REF}/replicate`, form(data));
    },
    remake: (input: RemakeInput) => {
      const data = new FormData();
      data.append("analysis_id", input.analysisId); data.append("kind", input.kind);
      data.append("note", input.note); data.append("audio", input.audio); data.append("auto", "true");
      for (const [slot, file] of Object.entries(input.files)) if (file) data.append(slot, file);
      return call<RefProject>(loose.POST, `${REF}/remake`, form(data));
    },
    projects: () => call<RefProjectSummary[]>(loose.GET, `${REF}/projects`, base()),
    project: (id: string) => call<RefProject>(loose.GET, `${REF}/projects/{project_id}`, project(id)),
    line: (id: string, shotId: string, line: string) =>
      call<RefProject>(loose.PATCH, `${REF}/projects/{project_id}/lines/{shot_id}`, { ...shot(id, shotId), body: { line } }),
    /** 出首帧（复刻=分镜图，重拍=改原片首帧）：第一镜先出，其余以它为人物参考。 */
    frames: (id: string, shotIds: string[] | null, startVideos: boolean) =>
      call<RefProject>(loose.POST, `${REF}/projects/{project_id}/frames`, { ...project(id), body: { shot_ids: shotIds, start_videos: startVideos } }),
    compose: (id: string, subtitles: boolean, audio: AudioChoice | null) =>
      call<RefProject>(loose.POST, `${REF}/projects/{project_id}/compose`, { ...project(id), body: { subtitles, audio } }),
    // 沿用电商视频的项目接口
    updateShot: (id: string, shotId: string, body: { image_prompt?: string; video_prompt?: string }) =>
      call<EcomProject>(loose.PATCH, `${VIDEO}/projects/{project_id}/shots/{shot_id}`, { ...shot(id, shotId), body }),
    video: (id: string, shotId: string) => call<EcomProject>(loose.POST, `${VIDEO}/projects/{project_id}/shots/{shot_id}/video`, shot(id, shotId)),
    videos: (id: string) => call<EcomProject>(loose.POST, `${VIDEO}/projects/{project_id}/videos`, project(id)),
    removeProject: async (id: string) => {
      const result = await loose.DELETE(`${VIDEO}/projects/{project_id}`, project(id));
      if (!result.response.ok) unwrapApiResponse(result);
    },
    // 文件地址
    refFile: (analysisId: string, name: string | null | undefined) =>
      name ? mediaUrl(`${root}/reference/analyses/${analysisId}/files/${encodeURIComponent(name)}`) : undefined,
    projectFile: (id: string, name: string | null | undefined, download = false) =>
      name ? mediaUrl(`${root}/projects/${id}/files/${encodeURIComponent(name)}${download ? "?download=true" : ""}`) : undefined,
  };
}
export type ReferenceApi = ReturnType<typeof referenceApi>;

export const analysisBusy = (item: { status: string }) => item.status === "queued" || item.status === "running";

export const projectBusy = (ref: RefProject) => {
  const project = ref.project;
  return project.plan_status === "planning" || project.final_status === "running" ||
    project.shots.some(item => item.image_status === "running" || item.video_status === "running") ||
    (ref.analysis ? analysisBusy(ref.analysis) : false);
};

export const STAGE_LABEL: Record<string, string> = {
  queued: "排队中", cutting: "切镜", transcribing: "识别台词", describing: "逐镜看画面", summarizing: "归纳结构",
};

/** 秒 → 「0:07.6」 */
export function clock(seconds: number) {
  const whole = Math.max(0, seconds);
  const minutes = Math.floor(whole / 60);
  return `${minutes}:${(whole - minutes * 60).toFixed(1).padStart(4, "0")}`;
}

/** 浏览器里读视频时长（上传前定成片时长、检查重拍上限用）。 */
export function readDuration(file: File): Promise<number> {
  return new Promise(resolve => {
    const url = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.preload = "metadata";
    const done = (value: number) => { URL.revokeObjectURL(url); resolve(value); };
    video.onloadedmetadata = () => done(Number.isFinite(video.duration) ? video.duration : 0);
    video.onerror = () => done(0);
    video.src = url;
  });
}

/** 「用它做一条视频」：把提示词带到电商视频的创作框（E3 的创作框读这个键，见交接文档）。 */
export const DRAFT_KEY = "ecom-video:draft";
export const CREATE_WITH_DRAFT = "/ecom-video?f=free&draft=reference";
export function stashDraft(text: string) {
  window.sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ text, from: "reference", at: Date.now() }));
}
