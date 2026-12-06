"use client";

import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import { mediaUrl } from "@/lib/api/base-url";
import type { EcomCatalog, EcomFreePlan, EcomMode, EcomProject, EcomSettingsUpdate, EcomShotUpdate, EcomSummary, PolishKind, TalkPersonSource, TalkQuote, TalkScriptChange, TalkSettingsUpdate } from "./types";

export type { EcomCatalog, EcomFeature, EcomFreePlan, EcomMode, EcomProject, EcomScenario, EcomSettingsUpdate, EcomShot, EcomShotUpdate, EcomSummary, EcomVideoModel, EcomVoice, PolishKind, TalkCanon, TalkLine, TalkPersonSource, TalkProduce, TalkQuote, TalkScript, TalkScriptChange, TalkSettingsUpdate } from "./types";

const root = "/api/v1/ecom-video/workspaces/{workspace_id}" as const;

export type CreateInput = {
  mode: EcomMode; images: File[]; reference?: File; name: string; info: string; extra: string;
  aspect: string; shotCount: number; shotSeconds: number; videoModel: string; imageModel?: string;
  scenario?: string; firstFrame?: "upload" | "generate"; audio?: boolean;
  /** 自由创作的总时长：超过模型单段上限时后端拆成几段再拼；0 / 不传 = 一段 */
  totalSeconds?: number;
};

export type FreePlanInput = { info: string; videoModel: string; totalSeconds: number; images: number; firstFrame: "upload" | "generate" };

/** 手持讲解的建项目输入（POST /talk/projects，multipart）。 */
export type TalkCreateInput = {
  feature: string; images: File[]; name: string; points: string; price: string; seconds: number; voice: string;
  /** 穿搭上身的模特（female / male）；别的功能不传 */
  gender?: string;
  /** 穿搭上身加不加配音（on / off，默认 on）；别的功能不传 */
  narration?: string;
  /** 收人物照、场景照的功能（talkCopy(功能).refs）：和 images 一一对应的 product / person / scene；别的功能不传 */
  roles?: string[];
  /** 口播带货：带不带下单引导（on；默认不带，不传） */
  cta?: string;
  /** 口播带货：口型精修（on；默认关，不传） */
  lip?: string;
  /** 口播带货：出镜人物从形象库选（avatar:<id> 我的形象 / persona:<id> 固定形象）；和上传的人物照二选一 */
  personFrom?: string;
  /** 桌拍带货加不加顶部标题条（on / off，默认 on）；别的功能不传 */
  title?: string;
};

/* 新增字段的请求/返回在 openapi 重新生成前没有类型：这里按手写类型收发。 */
const asProject = (value: unknown) => value as EcomProject;

/* 手持讲解的接口还不在 openapi 里：用不带路径类型的客户端发，地址和参数替换与生成的客户端一致。
   openapi 重新生成后可以换回 apiClient 的带类型调用。 */
type LooseResult = { data?: unknown; error?: unknown; response: Response };
type LooseCall = (url: string, init: unknown) => Promise<LooseResult>;
const loose = apiClient as unknown as { GET: LooseCall; POST: LooseCall; PATCH: LooseCall };

/** 电商视频生成的全部接口；每个调用都返回最新的项目，页面直接替换状态。 */
export function ecomVideoApi(workspaceId: string) {
  const path = { workspace_id: workspaceId };
  const base = () => ({ signal: AbortSignal.timeout(30000), cache: "no-store" as const });
  const project = (id: string) => ({ ...base(), params: { path: { ...path, project_id: id } } });
  const shot = (id: string, shotId: string) => ({ ...base(), params: { path: { ...path, project_id: id, shot_id: shotId } } });
  const line = (id: string, index: number) => ({ ...base(), params: { path: { ...path, project_id: id, index } } });
  return {
    /** 当前工作区：选音色时读口播那边的音色列表要用 */
    workspaceId,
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
      if (input.totalSeconds) data.append("total_seconds", String(input.totalSeconds));
      // 参考视频最大 200 MB，上传给足时间
      return asProject(unwrapApiResponse(await apiClient.POST(`${root}/projects`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(600000), body: {} as never, bodySerializer: () => data })));
    },
    /** 自由创作提交前的预览：分几段、共多少秒、约多少积分（不扣费）。 */
    freePlan: async (input: FreePlanInput, signal?: AbortSignal) =>
      unwrapApiResponse(await loose.POST(`${root}/free/plan`, {
        params: { path }, cache: "no-store", signal: signal ?? AbortSignal.timeout(15000),
        body: { info: input.info, video_model: input.videoModel, total_seconds: input.totalSeconds, images: input.images, first_frame: input.firstFrame },
      })) as EcomFreePlan,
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
    /* —— 手持讲解（设计 3.1）—— */
    /** 建项目并开始写稿；返回的项目 plan_status = "planning"。 */
    talkCreate: async (input: TalkCreateInput) => {
      const data = new FormData();
      data.append("feature", input.feature);
      input.images.forEach(file => data.append("images", file));
      data.append("name", input.name); data.append("points", input.points);
      if (input.price) data.append("price", input.price);
      data.append("seconds", String(input.seconds));
      if (input.voice) data.append("voice", input.voice);
      if (input.gender) data.append("gender", input.gender);
      if (input.narration) data.append("narration", input.narration);
      if (input.roles?.length) data.append("roles", input.roles.join(","));
      if (input.cta) data.append("cta", input.cta);
      if (input.lip) data.append("lip", input.lip);
      if (input.personFrom) data.append("person_from", input.personFrom);
      if (input.title) data.append("title", input.title);
      return asProject(unwrapApiResponse(await loose.POST(`${root}/talk/projects`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(120000), body: {}, bodySerializer: () => data })));
    },
    /** 口播带货创建页「出镜人物」：我的形象、固定形象（公共数字人不列）。 */
    talkPersonSources: async () =>
      unwrapApiResponse(await loose.GET(`${root}/talk/person-sources`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(15000) })) as TalkPersonSource[],
    /** 看一眼放进来的图，每张是商品、人物还是场景（不扣费、不落库；模拟通道下都按商品）。 */
    talkImageRoles: async (images: File[]) => {
      const data = new FormData();
      images.forEach(file => data.append("images", file));
      const body = unwrapApiResponse(await loose.POST(`${root}/talk/image-roles`, { params: { path }, cache: "no-store", signal: AbortSignal.timeout(90000), body: {}, bodySerializer: () => data })) as { roles: string[] };
      return body.roles;
    },
    /** 改一句口播（≤60 字）。 */
    talkLine: async (id: string, index: number, text: string) =>
      asProject(unwrapApiResponse(await loose.PATCH(`${root}/projects/{project_id}/script/lines/{index}`, { ...line(id, index), body: { text } }))),
    /** 不加配音的片子：改一条画面说明（≤40 字），这一镜的首帧跟着改。 */
    talkAction: async (id: string, index: number, action: string) =>
      asProject(unwrapApiResponse(await loose.PATCH(`${root}/projects/{project_id}/script/lines/{index}`, { ...line(id, index), body: { action } }))),
    /** 重写一版或换场景；返回的项目回到 planning。有镜头在生成时 409，重写超过 10 次时后端给中文提示。 */
    talkScript: async (id: string, change: TalkScriptChange) =>
      asProject(unwrapApiResponse(await loose.POST(`${root}/projects/{project_id}/script`, { ...project(id), body: { change } }))),
    /** 改音色、字幕开关。成片已出时：换音色会重配音并重新合成（扣一笔配音），改字幕只重新合成。 */
    talkSettings: async (id: string, body: TalkSettingsUpdate) =>
      asProject(unwrapApiResponse(await loose.PATCH(`${root}/projects/{project_id}/talk`, { ...project(id), body }))),
    /** 一键生成要多少积分（不落库）。 */
    talkQuote: async (id: string) => unwrapApiResponse(await loose.GET(`${root}/projects/{project_id}/quote`, project(id))) as TalkQuote,
    /** 一键生成：402 积分不够，409 已在生成，422 某一镜句子太长。 */
    talkProduce: async (id: string) => asProject(unwrapApiResponse(await loose.POST(`${root}/projects/{project_id}/produce`, project(id)))),
    /** 合成的标准图：confirm 就用它；redo 重出一张（最多 1 次，要等一两分钟）。 */
    talkCanon: async (id: string, action: "confirm" | "redo") =>
      asProject(unwrapApiResponse(await loose.POST(`${root}/projects/{project_id}/canon`, { ...project(id), signal: AbortSignal.timeout(300000), body: { action } }))),
    /** 「跳过这一镜，直接合成」：没生成成功或被标记的镜头；这一镜和它的口播句子都不要了，用其余镜头合成。 */
    skipShot: async (id: string, shotId: string) =>
      asProject(unwrapApiResponse(await loose.POST(`${root}/projects/{project_id}/shots/{shot_id}/skip`, shot(id, shotId)))),
    /** 合同 4：项目 → 画布，返回新画布工程 id（接口由总控集成时实现）。 */
    openInCanvas: async (id: string) => {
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
