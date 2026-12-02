"use client";

import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import { mediaUrl } from "@/lib/api/base-url";
import type { EcomCatalog, EcomMode, EcomProject, EcomSettingsUpdate, EcomShotUpdate, EcomSummary, PolishKind } from "./types";

export type { EcomCatalog, EcomMode, EcomProject, EcomScenario, EcomSettingsUpdate, EcomShot, EcomShotUpdate, EcomSummary, EcomVideoModel, PolishKind } from "./types";

const root = "/api/v1/ecom-video/workspaces/{workspace_id}" as const;

export type CreateInput = {
  mode: EcomMode; images: File[]; reference?: File; name: string; info: string; extra: string;
  aspect: string; shotCount: number; shotSeconds: number; videoModel: string; imageModel?: string;
  scenario?: string; firstFrame?: "upload" | "generate"; audio?: boolean;
};

/* 新增字段的请求/返回在 openapi 重新生成前没有类型：这里按手写类型收发。 */
const asProject = (value: unknown) => value as EcomProject;

/** 电商视频生成的全部接口；每个调用都返回最新的项目，页面直接替换状态。 */
export function ecomVideoApi(workspaceId: string) {
  const path = { workspace_id: workspaceId };
  const base = () => ({ signal: AbortSignal.timeout(30000), cache: "no-store" as const });
  const project = (id: string) => ({ ...base(), params: { path: { ...path, project_id: id } } });
  const shot = (id: string, shotId: string) => ({ ...base(), params: { path: { ...path, project_id: id, shot_id: shotId } } });
  return {
    catalog: async () => unwrapApiResponse(await apiClient.GET(`${root}/catalog`, { ...base(), params: { path } })) as EcomCatalog,
    list: async () => unwrapApiResponse(await apiClient.GET(`${root}/projects`, { ...base(), params: { path } })) as EcomSummary[],
    get: async (id: string) => asProject(unwrapApiResponse(await apiClient.GET(`${root}/projects/{project_id}`, project(id)))),
    create: async (input: CreateInput) => {
      const data = new FormData();
      data.append("mode", input.mode);
      input.images.forEach(file => data.append("images", file));
      if (input.mode === "benchmark" && input.reference) data.append("reference", input.reference);
      data.append("name", input.name); data.append("info", input.info); data.append("extra", input.extra);
      data.append("aspect", input.aspect); data.append("shot_count", String(input.shotCount)); data.append("shot_seconds", String(input.shotSeconds));
      data.append("video_model", input.videoModel);
      if (input.imageModel) data.append("image_model", input.imageModel);
      if (input.scenario) data.append("scenario", input.scenario);
      if (input.firstFrame) data.append("first_frame", input.firstFrame);
      if (input.audio !== undefined) data.append("audio", String(input.audio));
      // 参考视频最大 200 MB，上传给足时间
      return asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(600000), body: {} as never, bodySerializer: () => data })));
    },
    remove: async (id: string) => { const result = await apiClient.DELETE(`${root}/projects/{project_id}`, project(id)); if (!result.response.ok) unwrapApiResponse(result as never); },
    settings: async (id: string, body: EcomSettingsUpdate) => asProject(unwrapApiResponse(await apiClient.PATCH(`${root}/projects/{project_id}`, { ...project(id), body }))),
    replan: async (id: string, extra: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/plan`, { ...project(id), body: { extra } }))),
    updateShot: async (id: string, shotId: string, body: EcomShotUpdate) => asProject(unwrapApiResponse(await apiClient.PATCH(`${root}/projects/{project_id}/shots/{shot_id}`, { ...shot(id, shotId), body: body as never }))),
    addShot: async (id: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots`, project(id)))),
    deleteShot: async (id: string, shotId: string) => asProject(unwrapApiResponse(await apiClient.DELETE(`${root}/projects/{project_id}/shots/{shot_id}`, shot(id, shotId)))),
    template: async (id: string, shotId: string, templateId: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots/{shot_id}/template`, { ...shot(id, shotId), signal: AbortSignal.timeout(150000), body: { template_id: templateId } }))),
    polish: async (kind: PolishKind, text: string, projectId?: string) =>
      unwrapApiResponse(await apiClient.POST(`${root}/polish`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(150000), body: { kind: kind as never, text, project_id: projectId ?? null } })).text,
    image: async (id: string, shotId: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots/{shot_id}/image`, shot(id, shotId)))),
    images: async (id: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/images`, project(id)))),
    video: async (id: string, shotId: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots/{shot_id}/video`, shot(id, shotId)))),
    videos: async (id: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/videos`, project(id)))),
    compose: async (id: string) => asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/compose`, project(id)))),
    /** 合同 4：项目 → 画布，返回新画布工程 id（接口由总控集成时实现）。 */
    openInCanvas: async (id: string) => {
      const loose = apiClient as unknown as { POST: (url: string, init: unknown) => Promise<{ data?: unknown; error?: unknown; response: Response }> };
      const result = await loose.POST(`${root}/projects/{project_id}/canvas`, project(id));
      const body = unwrapApiResponse(result) as { id?: string; project_id?: string };
      return String(body.id ?? body.project_id ?? "");
    },
    file: (id: string, name: string | null | undefined, download = false) =>
      name ? mediaUrl(`/api/v1/ecom-video/workspaces/${workspaceId}/projects/${id}/files/${encodeURIComponent(name)}${download ? "?download=true" : ""}`) : undefined,
  };
}
export type EcomVideoApi = ReturnType<typeof ecomVideoApi>;

export const projectBusy = (project: EcomProject) =>
  project.plan_status === "planning" || project.final_status === "running" ||
  project.shots.some(item => item.image_status === "running" || item.video_status === "running" || item.video_status === "waiting");

/** 视频创作框只开放这几个模型（合同 3：12-02 用户决定视频只用 Muse）。按单段时长自动选。 */
export const CREATE_VIDEO_MODELS = ["muse-video", "Muse-15秒", "Muse-30秒", "Muse-60秒"];
