"use client";

import { apiClient } from "@/lib/api/client";
import { apiUrl } from "@/lib/api/base-url";
import { unwrapApiResponse, type ApiResult } from "@/lib/api/request";
import { isLocalDevelopmentAuthEnabled, LOCAL_DEV_AUTH_USER_ID } from "@/lib/auth/local-dev";
import { API_BASE_URL } from "@/lib/api/base-url";
import { withBasePath } from "@/lib/base-path";
import type { CanvasProjectSummary, CanvasRecord, CanvasTarget, CanvasTemplate } from "./types";

export type { CanvasHostMessage, CanvasProjectSummary, CanvasTarget, CanvasTemplate } from "./types";

/* 画布接口还不在 openapi 里：用同一个客户端（带登录续期和防伪头），路径按字符串传。 */
type Untyped = {
  GET: (path: string, init?: RequestInit) => Promise<ApiResult<unknown>>;
  DELETE: (path: string, init?: RequestInit) => Promise<ApiResult<unknown>>;
};
const client = apiClient as unknown as Untyped;

const canvasRoot = (workspaceId: string) => `/api/v1/ecom-video/workspaces/${encodeURIComponent(workspaceId)}/canvas`;

export function canvasApi(workspaceId: string) {
  const root = canvasRoot(workspaceId);
  const init = (signal?: AbortSignal): RequestInit => ({ signal: signal ?? AbortSignal.timeout(30000), cache: "no-store" });
  return {
    projects: async (signal?: AbortSignal) => {
      const rows = unwrapApiResponse(await client.GET(`${root}/storage/projects?summary=true`, init(signal))) as CanvasRecord<CanvasProjectSummary | null>[];
      return rows.flatMap(row => row.value ? [{ ...row.value, id: row.value.id || row.key }] : []);
    },
    templates: async (signal?: AbortSignal) => unwrapApiResponse(await client.GET(`${root}/templates`, init(signal))) as CanvasTemplate[],
    remove: async (projectId: string) => {
      const result = await client.DELETE(`${root}/storage/projects/${encodeURIComponent(projectId)}`, init());
      if (!result.response.ok) unwrapApiResponse(result);
    },
  };
}

/** 生成底座资产的缩略图（画布封面） */
export function canvasCoverUrl(workspaceId: string, assetId: string) {
  return apiUrl(`/api/v1/gen/workspaces/${encodeURIComponent(workspaceId)}/assets/${encodeURIComponent(assetId)}/thumb`);
}

/** 模板封面（后端按模板节点布局画的缩略图，或模板指定的封面图） */
export function canvasTemplateCoverUrl(workspaceId: string, templateId: string) {
  return apiUrl(`${canvasRoot(workspaceId)}/templates/${encodeURIComponent(templateId)}/cover`);
}

/**
 * 画布页地址：同源静态文件 /canvas-studio/index.html，参数放查询串，画布内路由走 #。
 * 必须带 index.html：主站生产服务（vinext）不做目录首页，/canvas-studio/ 会被重定向后 404。
 */
export function canvasStudioUrl(workspaceId: string, target: CanvasTarget) {
  const query = new URLSearchParams({ ws: workspaceId });
  if (API_BASE_URL) query.set("api", API_BASE_URL);
  if (isLocalDevelopmentAuthEnabled()) query.set("dev", LOCAL_DEV_AUTH_USER_ID);
  const hash = target.kind === "open" ? `/canvas/${encodeURIComponent(target.id)}`
    : target.kind === "template" ? `/new?template=${encodeURIComponent(target.id)}`
    : "/new";
  return `${withBasePath("/canvas-studio/index.html")}?${query.toString()}#${hash}`;
}

export const CANVAS_LIST_ROUTE = "/ecom-video/canvas";

/** 列表页 ↔ 编辑页都在 /ecom-video/canvas，用查询参数区分，刷新后能回到同一张画布 */
export function canvasTargetFromQuery(query: URLSearchParams): CanvasTarget | null {
  const open = query.get("open");
  if (open) return { kind: "open", id: open };
  const template = query.get("template");
  if (template) return { kind: "template", id: template };
  return query.get("new") === "1" ? { kind: "new" } : null;
}

export function canvasRoute(target: CanvasTarget) {
  if (target.kind === "open") return `${CANVAS_LIST_ROUTE}?open=${encodeURIComponent(target.id)}`;
  if (target.kind === "template") return `${CANVAS_LIST_ROUTE}?template=${encodeURIComponent(target.id)}`;
  return `${CANVAS_LIST_ROUTE}?new=1`;
}
