/**
 * polaris: 模型能力（生成底座 /catalog 里每个模型的 caps、时长、画幅、清晰度）。
 *
 * 画布界面和模型适配器只按这里判断：模式能不能选、能带几张参考图/参考视频/参考音频、
 * 首尾帧怎么对应到任务输入、时长/画幅/清晰度取哪个值。不按模型名分支——
 * 登记表加一个模型、配置里启用，画布就自动按它的能力显示和提交。
 */
import { useSyncExternalStore } from "react";

export type ModelKind = "image" | "video" | "text" | "audio";

export type ModelCaps = {
    label: string;
    note: string;
    kind: ModelKind;
    /** 不给任何图也能生成 */
    textOnly: boolean;
    firstFrame: boolean;
    lastFrame: boolean;
    maxRefImages: number;
    maxRefVideos: number;
    maxRefAudios: number;
    audioOut: boolean;
    seconds: number[];
    aspects: string[];
    /** 形如 "720p" */
    resolutions: string[];
    /** 首帧/尾帧能不能和参考图同一次一起用（如 Seedance 2.x 的参考图模式和首帧二选一）；不写 = 能 */
    refsWithFrames?: boolean;
    /** 即将上线：清单里照常显示、灰掉写「即将上线」，不能选、不能当默认（后端提交也会拒绝）；不写 = 可用 */
    comingSoon?: boolean;
    /** 即将上线时下面那一句说明 */
    comingSoonNote?: string;
};

export type VideoMode = "frames" | "reference";
export type ImageRole = "first_frame" | "last_frame" | "reference_image";
export type ReferenceCounts = { images: number; videos: number; audios: number };

// ---------------------------------------------------------------- 能力表

let table = new Map<string, ModelCaps>();
const listeners = new Set<() => void>();

export function setModelCaps(entries: Record<string, ModelCaps>) {
    table = new Map(Object.entries(entries));
    for (const listener of listeners) listener();
}

function subscribe(listener: () => void) {
    listeners.add(listener);
    return () => listeners.delete(listener);
}

/** 画布里的模型值是「分组::模型 id」，能力表按模型 id 存 */
function modelId(value: string) {
    const index = value.indexOf("::");
    return index < 0 ? value : value.slice(index + 2);
}

export function getModelCaps(value: string | undefined) {
    return value ? table.get(modelId(value)) : undefined;
}

export function useModelCaps(value: string | undefined) {
    const current = useSyncExternalStore(subscribe, () => table);
    return value ? current.get(modelId(value)) : undefined;
}

/** 下拉里显示登记表的名称（如「Muse」），没有登记的显示模型 id */
export function modelDisplayName(value: string) {
    return getModelCaps(value)?.label || modelId(value);
}

// ---------------------------------------------------------------- 上线状态

export const COMING_SOON = "即将上线";

/** 这个模型「即将上线」：能看到，不能选 */
export function isComingSoon(value: string | undefined) {
    return Boolean(getModelCaps(value)?.comingSoon);
}

type ModelNode = { type: string; metadata?: { model?: string; status?: string; tasks?: readonly unknown[]; webVideoTask?: unknown } };

/**
 * 旧画布里节点选的模型现在「即将上线」：换成同类的默认模型（fallback 按模型类别给，值是画布里的「分组::模型 id」）。
 * 正在生成的节点不动（任务已经提交了）。返回换过的节点和被换掉的模型名称（去重）。
 */
export function swapComingSoon<T extends ModelNode>(nodes: readonly T[], fallback: Partial<Record<ModelKind, string>>): { nodes: T[]; swapped: string[] } {
    const swapped = new Set<string>();
    const next = nodes.map((node) => {
        const model = node.metadata?.model;
        const caps = getModelCaps(model);
        if (!model || !caps?.comingSoon) return node;
        if (node.metadata?.status === "loading" || node.metadata?.tasks?.length || node.metadata?.webVideoTask) return node;
        const target = fallback[caps.kind];
        if (!target || target === model) return node;
        swapped.add(caps.label);
        return { ...node, metadata: { ...node.metadata, model: target } };
    });
    return { nodes: next, swapped: [...swapped] };
}

/**
 * polaris: 换过模型的画布要提示的那一句，按画布记下；用户打开这个画布时才取出来提示，
 * 每个画布一次会话只提示一次。读全部画布（列表、刚从模板新建）时只记不提示。
 */
const swapNotices = new Map<string, string>();
const shownNotices = new Set<string>();

export function noteSwap(projectId: string, notice: string) {
    if (!shownNotices.has(projectId)) swapNotices.set(projectId, notice);
}

export function takeSwapNotice(projectId: string) {
    const notice = swapNotices.get(projectId);
    swapNotices.delete(projectId);
    if (notice === undefined || shownNotices.has(projectId)) return undefined;
    shownNotices.add(projectId);
    return notice;
}

// ---------------------------------------------------------------- 取值

/** 时长：取模型支持的最接近的一档 */
export function nearestSeconds(caps: Pick<ModelCaps, "seconds">, requested: number) {
    if (!caps.seconds.length) return undefined;
    return caps.seconds.reduce((best, value) => (Math.abs(value - requested) < Math.abs(best - requested) ? value : best), caps.seconds[0]);
}

function ratioValue(ratio: string | undefined) {
    const match = /^(\d+(?:\.\d+)?)[:x](\d+(?:\.\d+)?)$/.exec(ratio || "");
    return match ? Number(match[1]) / Number(match[2]) : null;
}

/** 画幅：完全一致就用，否则取比例最接近的 */
export function nearestAspect(caps: Pick<ModelCaps, "aspects">, ratio: string | undefined) {
    if (!caps.aspects.length) return undefined;
    if (ratio && caps.aspects.includes(ratio)) return ratio;
    const target = ratioValue(ratio);
    if (target === null) return caps.aspects[0];
    return caps.aspects.reduce((best, value) => (Math.abs((ratioValue(value) ?? 1) - target) < Math.abs((ratioValue(best) ?? 1) - target) ? value : best), caps.aspects[0]);
}

/** 清晰度："720" 与 "720p" 视为同一档；不支持就取最接近的 */
export function nearestResolution(caps: Pick<ModelCaps, "resolutions">, resolution: string | undefined) {
    if (!caps.resolutions.length) return undefined;
    const lines = (value: string | undefined) => Number(String(value || "").replace(/p$/i, "")) || 0;
    const wanted = lines(resolution);
    return caps.resolutions.reduce((best, value) => (Math.abs(lines(value) - wanted) < Math.abs(lines(best) - wanted) ? value : best), caps.resolutions[0]);
}

// ---------------------------------------------------------------- 视频模式与输入

/** 首尾帧模式要能放首帧；全能参考模式要至少能带一种参考素材 */
export function videoModes(caps: ModelCaps): VideoMode[] {
    const modes: VideoMode[] = [];
    if (caps.firstFrame) modes.push("frames");
    if (caps.maxRefImages + caps.maxRefVideos + caps.maxRefAudios > 0) modes.push("reference");
    return modes;
}

/** 节点上记的模式这个模型不支持时，改用它支持的第一个 */
export function effectiveVideoMode(caps: ModelCaps | undefined, requested: string | undefined): VideoMode {
    const wanted: VideoMode = requested === "reference" ? "reference" : "frames";
    if (!caps) return wanted;
    const modes = videoModes(caps);
    return modes.includes(wanted) ? wanted : (modes[0] ?? "frames");
}

export function videoModeName(caps: ModelCaps | undefined, mode: VideoMode) {
    if (mode === "reference") return "全能参考模式";
    // 不收首帧也不收参考素材的模型：只按文字出片
    if (caps && videoModes(caps).length === 0) return "纯文字";
    return caps && !caps.lastFrame ? "首帧模式" : "首尾帧模式";
}

/**
 * 视频节点连进来的图片（按连线顺序）各自作为什么输入：
 * 首尾帧模式第 1 张是首帧、第 2 张是尾帧（模型不支持尾帧时当参考图），其余是参考图；
 * 全能参考模式全部是参考图。
 */
export function videoImageRoles(caps: ModelCaps | undefined, mode: VideoMode, count: number): ImageRole[] {
    return Array.from({ length: count }, (_, index): ImageRole => {
        if (mode === "reference") return "reference_image";
        if (index === 0 && (!caps || caps.firstFrame)) return "first_frame";
        if (index === 1 && (!caps || caps.lastFrame)) return "last_frame";
        return "reference_image";
    });
}

function over(label: string, what: string, unit: string, limit: number, count: number) {
    return limit === 0 ? `${label} 不支持${what}，现在连了 ${count} ${unit}` : `${label} 最多 ${limit} ${unit}${what}，现在连了 ${count} ${unit}`;
}

/**
 * 按能力检查连进来的素材，返回超出的说明（提交时生成底座会按同样的规则拒绝）。
 * 图片节点只看参考图；视频节点按模式先分好首帧/尾帧/参考图再逐项比。
 */
export function referenceProblems(caps: ModelCaps, mode: VideoMode, counts: ReferenceCounts): string[] {
    const problems: string[] = [];
    const { label } = caps;
    if (caps.kind !== "video") {
        if (counts.images > caps.maxRefImages) problems.push(over(label, "参考图", "张", caps.maxRefImages, counts.images));
        return problems;
    }
    const roles = videoImageRoles(caps, mode, counts.images);
    const refImages = roles.filter((role) => role === "reference_image").length;
    if (refImages > caps.maxRefImages) {
        const frames = roles.length - refImages;
        // polaris: 只按文字出片的型号（不收首帧也不收参考图）说清楚不能连图
        problems.push(!caps.firstFrame && caps.maxRefImages === 0
            ? `${label} 只按文字出片，不能连图片，现在连了 ${counts.images} 张；去掉图片连线，或换一个支持首帧的模型`
            : mode === "frames" && caps.maxRefImages === 0
            ? `${label} 只用 ${frames} 张图作${caps.lastFrame ? "首帧和尾帧" : "首帧"}，现在连了 ${counts.images} 张`
            : over(label, "参考图", "张", caps.maxRefImages, refImages));
    }
    // polaris: 参考图和首尾帧二选一的模型，首尾帧模式里多连的图不能再当参考图
    if (caps.refsWithFrames === false && mode === "frames" && refImages > 0 && refImages <= caps.maxRefImages) {
        problems.push(`${label} 的参考图不能和首帧一起用：首帧模式只连 ${roles.length - refImages} 张图，或切到全能参考模式`);
    }
    if (counts.videos > caps.maxRefVideos) problems.push(over(label, "参考视频", "段", caps.maxRefVideos, counts.videos));
    if (counts.audios > caps.maxRefAudios) problems.push(over(label, "参考音频", "段", caps.maxRefAudios, counts.audios));
    if (!caps.textOnly && !roles.includes("first_frame")) problems.push(`${label} 需要连一张图作首帧`);
    return problems;
}

/** 一句话说明这个模型能用哪些参考素材 */
export function referenceSummary(caps: ModelCaps) {
    const parts: string[] = [];
    if (caps.kind === "video") {
        if (caps.firstFrame) parts.push(caps.lastFrame ? "首帧、尾帧" : "首帧");
        if (caps.maxRefImages) parts.push(`参考图最多 ${caps.maxRefImages} 张`);
        if (caps.maxRefVideos) parts.push(`参考视频最多 ${caps.maxRefVideos} 段`);
        if (caps.maxRefAudios) parts.push(`参考音频最多 ${caps.maxRefAudios} 段`);
    } else if (caps.maxRefImages) {
        parts.push(`参考图最多 ${caps.maxRefImages} 张`);
    }
    return parts.length ? `${caps.label} 可用：${parts.join(" · ")}` : `${caps.label} 只用文字描述生成`;
}
