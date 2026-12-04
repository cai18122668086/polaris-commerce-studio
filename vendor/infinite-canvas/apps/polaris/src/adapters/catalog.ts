/**
 * 模型清单来自生成底座 /catalog（合同 3），只取 enabled 的模型。
 * 画布要求「渠道 → 分组 → 模型」三层结构，这里把整份清单包成一个固定渠道、一个固定分组；
 * 地址与密钥只是占位（真正的通道和密钥都在服务器），渠道不能在页面上修改。
 */
import type { ModelChannel } from "@infinite-canvas/shared/channels";
import type { ModelCapability } from "@infinite-canvas/shared/models";
import type { ChannelAdapter } from "@workbench/services/channels/runtime";
import { nearestAspect, nearestResolution, nearestSeconds as nearestSecondsOf, setModelCaps, type ModelCaps } from "@workbench/lib/canvas/model-caps";
import { hostJson, paths } from "../host";

export type CatalogModel = {
    id: string; label: string; kind: ModelCapability; note: string; enabled: boolean;
    caps: { text_only: boolean; first_frame: boolean; last_frame: boolean; max_ref_images: number; max_ref_videos: number; max_ref_audios: number; audio_out: boolean; refs_with_frames?: boolean };
    seconds: number[]; aspects: string[]; resolutions: string[]; max_count?: number;
    credits: { base: number; per_second: number; per_item: number };
};
type CatalogResponse = { models: CatalogModel[] } | CatalogModel[];

export const POLARIS_CHANNEL_ID = "polaris";
export const POLARIS_GROUP_ID = "polaris";
/** 每类模型对应的内置调用脚本：画布要求每个模型选好脚本，但极光不执行脚本，只按模型 id 提交任务。 */
export const POLARIS_SCRIPT_ID: Record<ModelCapability, string> = { image: "polaris-image", video: "polaris-video", text: "polaris-text", audio: "polaris-audio" };

let catalog: Promise<CatalogModel[]> | null = null;
export function loadCatalog() {
    catalog ??= hostJson<CatalogResponse>(paths.catalog())
        .then((body) => (Array.isArray(body) ? body : body.models).filter((model) => model.enabled))
        .then((models) => { setModelCaps(Object.fromEntries(models.map((model) => [model.id, toModelCaps(model)]))); return models; })
        .catch((error) => { catalog = null; throw error; });
    return catalog;
}

export async function catalogModel(id: string) {
    return (await loadCatalog()).find((model) => model.id === id);
}

function channelsFrom(models: CatalogModel[]): ModelChannel[] {
    return [{
        id: POLARIS_CHANNEL_ID, name: "极光", baseUrl: "polaris",
        groups: [{
            id: POLARIS_GROUP_ID, name: "极光", apiKey: "", hasApiKey: true,
            models: models.map((model) => ({ name: model.id, capability: model.kind, scriptId: POLARIS_SCRIPT_ID[model.kind] })),
        }],
    }];
}

export function createPolarisChannels(): ChannelAdapter {
    return {
        async load() { return channelsFrom(await loadCatalog()); },
        // 渠道只读：页面上的任何修改都不保存，原样返回服务器下发的清单
        async save() { return channelsFrom(await loadCatalog()); },
        async listModels() { return (await loadCatalog()).map((model) => model.id); },
    };
}

/** 界面和适配器共用的能力描述：只按能力判断，不按模型名 */
function toModelCaps(model: CatalogModel): ModelCaps {
    const { caps } = model;
    return {
        label: model.label || model.id, note: model.note || "", kind: model.kind,
        textOnly: caps.text_only, firstFrame: caps.first_frame, lastFrame: caps.last_frame,
        maxRefImages: caps.max_ref_images, maxRefVideos: caps.max_ref_videos, maxRefAudios: caps.max_ref_audios,
        audioOut: caps.audio_out, seconds: model.seconds, aspects: model.aspects, resolutions: model.resolutions,
        refsWithFrames: caps.refs_with_frames ?? true,
    };
}

/** 取最接近的可选值，避免画布的通用选项（比如 7 秒）被模型拒绝；规则与节点设置面板显示的一致 */
export function nearestSeconds(model: CatalogModel, requested: number) {
    return nearestSecondsOf(model, requested);
}

export function pickAspect(model: CatalogModel, ratio: string | undefined) {
    return nearestAspect(model, ratio);
}

export function pickResolution(model: CatalogModel, resolution: string | undefined) {
    return nearestResolution(model, resolution);
}
