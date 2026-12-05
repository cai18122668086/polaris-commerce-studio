import type { Position } from "@infinite-canvas/shared/canvas/schema/canvas";
import { fitInsideSlot } from "./upload-slot";

/** 节点上请求的画幅（"720x1280"、"9:16"）；认不出返回 undefined。 */
export function requestedVideoRatio(size: unknown) {
    const match = typeof size === "string" ? /^\s*(\d+(?:\.\d+)?)\s*[x:×]\s*(\d+(?:\.\d+)?)/i.exec(size) : null;
    if (!match) return undefined;
    const width = Number(match[1]);
    const height = Number(match[2]);
    return width > 0 && height > 0 ? { width, height } : undefined;
}

/**
 * polaris：视频结果回来后节点的位置和大小。和上传位同一套规则：按视频宽高比缩进节点原来的框里并居中，
 * 不撑大、不改朝向，竖版视频在竖框里完整显示，也不会盖住旁边的节点。
 * 浏览器读不出视频尺寸（解不了码）时按节点请求的画幅；两样都没有就保持原框。
 * 原来按 1280×720 兜底再放到 420 见方里，9:16 的结果会变成横框、视频缩在中间。
 */
export function generatedVideoBox(node: { position: Position; width: number; height: number; metadata?: { size?: unknown } }, video: { width?: number; height?: number }) {
    const ratio = video.width && video.height ? { width: video.width, height: video.height } : requestedVideoRatio(node.metadata?.size);
    if (!ratio) return { position: { ...node.position }, width: node.width, height: node.height };
    return fitInsideSlot(node, ratio.width, ratio.height);
}
