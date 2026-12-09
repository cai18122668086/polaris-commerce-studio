"use client";

import { apiClient } from "@/lib/api/client";
import { mediaUrl } from "@/lib/api/base-url";
import type { components } from "@/lib/api/generated/openapi";
import { unwrapApiResponse, type ApiResult } from "@/lib/api/request";

type Schema = components["schemas"];
export type ReplicaProject = Schema["ReplicaProject"];
export type ReplicaSummary = Schema["ReplicaSummary"];
export type Shot = Schema["ReplicaShot"];
export type Slot = Schema["LibraryMaterial"]["slot"];
export type Status = ReplicaSummary["status"];
export type Audio = ReplicaProject["audio"];
export type OutputResolution = Schema["ReplicaVersion"]["output_resolution"];
export type Draft = Pick<Schema["DraftChange"], "title" | "requirement" | "audio">;
export const materialSlots = ["person", "product", "scene"] as const satisfies readonly Slot[];

const ROOT = "/api/v1/ecom-video/workspaces/{workspace_id}/replica" as const;
const PROJECTS = `${ROOT}/projects` as const;
const PROJECT = `${PROJECTS}/{project_id}` as const;
const MATERIAL = `${PROJECT}/materials/{slot}` as const;
const VERSION = `${PROJECT}/versions/{version_id}` as const;

function options<Path>(path: Path, timeout = 30_000) {
  return { params: { path }, cache: "no-store" as const, signal: AbortSignal.timeout(timeout) };
}

function multipart<Path>(path: Path, data: FormData) {
  // openapi-typescript describes uploaded files as binary strings. Serialize the
  // original browser FormData so it carries the bytes and multipart boundary.
  return { ...options(path, 600_000), body: {} as never, bodySerializer: () => data };
}

async function read<T>(request: Promise<ApiResult<T>>) {
  return unwrapApiResponse(await request);
}

export function videoReplicaApi(workspaceId: string) {
  const root = "/api/v1/ecom-video/workspaces/" + encodeURIComponent(workspaceId) + "/replica";
  const workspace = { workspace_id: workspaceId };
  const path = (project_id: string) => ({ ...workspace, project_id });
  return {
    projects: () => read(apiClient.GET(PROJECTS, options(workspace))),
    detail: (id: string, version?: string) => read(apiClient.GET(PROJECT, {
      ...options(path(id)), params: { path: path(id), query: version ? { version } : undefined },
    })),
    upload: (file: File, requestId: string) => {
      const data = new FormData();
      data.set("video_file", file);
      data.set("request_id", requestId);
      data.set("consent", "true");
      return read(apiClient.POST(PROJECTS, multipart(workspace, data)));
    },
    importReference: (share_text: string, request_id: string) =>
      read(apiClient.POST(`${ROOT}/reference-import`, {
        ...options(workspace, 360_000), body: { share_text, request_id, consent: true },
      })),
    replaceReference: (id: string, share_text: string, request_id: string, revision: number) =>
      read(apiClient.POST(`${PROJECT}/reference-import`, {
        ...options(path(id), 360_000), body: { share_text, request_id, revision, consent: true },
      })),
    replaceSource: (id: string, file: File, revision: number) => {
      const data = new FormData();
      data.set("video_file", file);
      data.set("revision", String(revision));
      data.set("consent", "true");
      return read(apiClient.POST(`${PROJECT}/source`, multipart(path(id), data)));
    },
    draft: (id: string, revision: number, draft: Draft) =>
      read(apiClient.PATCH(PROJECT, { ...options(path(id)), body: { revision, ...draft } })),
    discuss: (id: string, revision: number, draft: Draft, message: string) =>
      read(apiClient.POST(`${PROJECT}/plans`, {
        ...options(path(id)), body: { revision, title: draft.title, requirement: draft.requirement, audio: draft.audio, message },
      })),
    editShot: (id: string, version_id: string, shot_id: string, revision: number, image_prompt: string, video_prompt: string) =>
      read(apiClient.PATCH(`${VERSION}/shots/{shot_id}`, {
        ...options({ ...path(id), version_id, shot_id }), body: { revision, image_prompt, video_prompt },
      })),
    produce: (id: string, version_id: string, credits: number, revision: number, output_resolution?: OutputResolution) =>
      read(apiClient.POST(`${VERSION}/produce`, {
        ...options({ ...path(id), version_id }), body: { credits, revision, output_resolution },
      })),
    outputResolutions: () => read(apiClient.GET(`${ROOT}/output-resolutions`, options(workspace))),
    materials: () => read(apiClient.GET(`${ROOT}/materials`, options(workspace))),
    setMaterial: (id: string, slot: Slot, revision: number, input: File | string) => {
      const data = new FormData();
      data.set("revision", String(revision));
      if (typeof input === "string") data.set("library_project", input);
      else data.set("image", input);
      return read(apiClient.PUT(MATERIAL, multipart({ ...path(id), slot }, data)));
    },
    removeMaterial: (id: string, slot: Slot, revision: number) =>
      read(apiClient.DELETE(MATERIAL, {
        ...options(path(id)), params: { path: { ...path(id), slot }, query: { revision } },
      })),
    batch: (data: FormData) => read(apiClient.POST(`${ROOT}/batches`, multipart(workspace, data))),
    source: (id: string, version?: string) =>
      mediaUrl(root + "/projects/" + id + "/source" + (version ? "?version=" + version : "")),
    cover: (id: string) => mediaUrl(root + "/projects/" + id + "/source?cover=true"),
    material: (id: string, slot: Slot, version?: string, revision?: number) =>
      mediaUrl(root + "/projects/" + id + "/materials/" + slot
        + (version ? "?version=" + version : revision === undefined ? "" : "?revision=" + revision)),
    film: (id: string, version: string, download = false) =>
      mediaUrl(root + "/projects/" + id + "/versions/" + version + "/film" + (download ? "?download=true" : "")),
  };
}

export type ReplicaApi = ReturnType<typeof videoReplicaApi>;

export const replicaStatus: Record<Status, string> = {
  draft: "草稿", planning: "正在分析与拟定方案", review: "待确认方案",
  producing: "制作中", composing: "正在合成", ready: "成片已就绪", failed: "需要处理",
  reconciliation: "待核对",
};

export function isReplicaRunning(status?: Status) {
  return status === "planning" || status === "producing" || status === "composing";
}
