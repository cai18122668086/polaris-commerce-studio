import type { ReadonlyCanvasNode } from "@infinite-canvas/plugin-sdk";
import { CanvasNodeType, type Position } from "@infinite-canvas/shared/canvas/schema/canvas";

/**
 * polaris：等用户放图的空图片节点（模板里的「商品图（上传）」「模特图（上传）」、新加的空图片节点）。
 * 没有图、没有提示词、不在生成中也没失败——这种节点点开是生成面板，用户找不到上传入口，
 * 所以节点里直接放「上传图片」按钮，拖进来的图也直接落到这个节点里。
 * 带提示词的空节点是等生成的（如分镜图），不算。
 */
export function isImageUploadSlot(node: ReadonlyCanvasNode) {
    if (node.type !== CanvasNodeType.Image) return false;
    const meta = node.metadata ?? {};
    if (meta.storageKey || meta.content || meta.images?.length) return false;
    if (meta.status === "loading" || meta.status === "error") return false;
    return !`${meta.prompt ?? ""}${meta.composerContent ?? ""}`.trim();
}

/** 拖入文件时落点下的上传位（取最上层的那个）；没有就返回 undefined，按原来的方式在落点新建节点。 */
export function uploadSlotAt(nodes: readonly ReadonlyCanvasNode[], point: Position) {
    for (let index = nodes.length - 1; index >= 0; index -= 1) {
        const node = nodes[index];
        const inside = point.x >= node.position.x && point.x <= node.position.x + node.width && point.y >= node.position.y && point.y <= node.position.y + node.height;
        if (inside) return isImageUploadSlot(node) ? node.id : undefined;
    }
    return undefined;
}

/**
 * 图片填进上传位时不撑大节点：按图片比例缩进原来的框里并居中。
 * 原来按图片尺寸重排节点大小，竖图会把旁边的上传位盖住（模特上身模板传完商品图，模特图那格就点不到了）。
 */
export function fitInsideSlot(slot: { position: Position; width: number; height: number }, imageWidth: number, imageHeight: number) {
    if (!(imageWidth > 0 && imageHeight > 0)) return { position: { ...slot.position }, width: slot.width, height: slot.height };
    const scale = Math.min(slot.width / imageWidth, slot.height / imageHeight);
    const width = Math.round(imageWidth * scale);
    const height = Math.round(imageHeight * scale);
    return { position: { x: slot.position.x + (slot.width - width) / 2, y: slot.position.y + (slot.height - height) / 2 }, width, height };
}

/** 上传区的字：模板写了「商品图（上传）」就显示「上传商品图」，好分清两个格子各放什么；其余显示「上传图片」。 */
export function uploadSlotLabel(title: string | undefined) {
    const match = /^(.+?)\s*[（(]上传[）)]$/.exec((title ?? "").trim());
    return match ? `上传${match[1]}` : "上传图片";
}
