"use client";

import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import { mediaUrl } from "@/lib/api/base-url";
import type { components } from "@/lib/api/generated/openapi";

export type EcomProject = components["schemas"]["EcomVideoProject"];
export type EcomShot = components["schemas"]["EcomVideoShot"];
export type EcomSummary = components["schemas"]["EcomVideoProjectSummary"];
export type EcomCatalog = components["schemas"]["EcomVideoCatalog"];
export type EcomShotUpdate = components["schemas"]["EcomVideoShotUpdate"];
export type EcomSettingsUpdate = components["schemas"]["EcomVideoSettingsUpdate"];
export type EcomMode = EcomProject["mode"];
export type PolishKind = components["schemas"]["EcomVideoPolishRequest"]["kind"];

const root = "/api/v1/ecom-video/workspaces/{workspace_id}" as const;

export type CreateInput = {
  mode: EcomMode; images: File[]; reference?: File; name: string; info: string; extra: string;
  aspect: string; shotCount: number; shotSeconds: number; pace: "fast" | "normal"; filmType: string; videoModel: string; imageModel: string;
};

/** 电商视频生成的全部接口；每个调用都返回最新的项目，页面直接替换状态。 */
export function ecomVideoApi(workspaceId: string) {
  const path = { workspace_id: workspaceId };
  const base = () => ({ signal: AbortSignal.timeout(30000), cache: "no-store" as const });
  const project = (id: string) => ({ ...base(), params: { path: { ...path, project_id: id } } });
  const shot = (id: string, shotId: string) => ({ ...base(), params: { path: { ...path, project_id: id, shot_id: shotId } } });
  return {
    catalog: async () => unwrapApiResponse(await apiClient.GET(`${root}/catalog`, { ...base(), params: { path } })),
    list: async () => unwrapApiResponse(await apiClient.GET(`${root}/projects`, { ...base(), params: { path } })),
    get: async (id: string) => unwrapApiResponse(await apiClient.GET(`${root}/projects/{project_id}`, project(id))),
    create: async (input: CreateInput) => {
      const data = new FormData();
      data.append("mode", input.mode);
      input.images.forEach(file => data.append("images", file));
      if (input.mode === "benchmark" && input.reference) data.append("reference", input.reference);
      data.append("name", input.name); data.append("info", input.info); data.append("extra", input.extra);
      data.append("aspect", input.aspect); data.append("shot_count", String(input.shotCount)); data.append("shot_seconds", String(input.shotSeconds)); data.append("pace", input.pace); data.append("film_type", input.filmType);
      data.append("video_model", input.videoModel); data.append("image_model", input.imageModel);
      // 对标视频最大 200 MB，上传给足时间
      return unwrapApiResponse(await apiClient.POST(`${root}/projects`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(600000), body: {} as never, bodySerializer: () => data }));
    },
    remove: async (id: string) => { const result = await apiClient.DELETE(`${root}/projects/{project_id}`, project(id)); if (!result.response.ok) unwrapApiResponse(result as never); },
    settings: async (id: string, body: EcomSettingsUpdate) => unwrapApiResponse(await apiClient.PATCH(`${root}/projects/{project_id}`, { ...project(id), body })),
    replan: async (id: string, extra: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/plan`, { ...project(id), body: { extra } })),
    updateShot: async (id: string, shotId: string, body: EcomShotUpdate) => unwrapApiResponse(await apiClient.PATCH(`${root}/projects/{project_id}/shots/{shot_id}`, { ...shot(id, shotId), body })),
    addShot: async (id: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots`, project(id))),
    deleteShot: async (id: string, shotId: string) => unwrapApiResponse(await apiClient.DELETE(`${root}/projects/{project_id}/shots/{shot_id}`, shot(id, shotId))),
    template: async (id: string, shotId: string, templateId: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots/{shot_id}/template`, { ...shot(id, shotId), signal: AbortSignal.timeout(150000), body: { template_id: templateId } })),
    polish: async (kind: PolishKind, text: string, projectId?: string) =>
      unwrapApiResponse(await apiClient.POST(`${root}/polish`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(150000), body: { kind, text, project_id: projectId ?? null } })).text,
    image: async (id: string, shotId: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots/{shot_id}/image`, shot(id, shotId))),
    images: async (id: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/images`, project(id))),
    video: async (id: string, shotId: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/shots/{shot_id}/video`, shot(id, shotId))),
    videos: async (id: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/videos`, project(id))),
    compose: async (id: string) => unwrapApiResponse(await apiClient.POST(`${root}/projects/{project_id}/compose`, project(id))),
    file: (id: string, name: string | null | undefined, download = false) =>
      name ? mediaUrl(`/api/v1/ecom-video/workspaces/${workspaceId}/projects/${id}/files/${encodeURIComponent(name)}${download ? "?download=true" : ""}`) : undefined,
  };
}
export type EcomVideoApi = ReturnType<typeof ecomVideoApi>;

export const projectBusy = (project: EcomProject) =>
  project.plan_status === "planning" || project.final_status === "running" ||
  project.shots.some(item => item.image_status === "running" || item.video_status === "running");
