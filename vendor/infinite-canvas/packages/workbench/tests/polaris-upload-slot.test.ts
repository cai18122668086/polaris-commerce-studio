import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import type { ReadonlyCanvasNode } from "@infinite-canvas/plugin-sdk";
import { fitInsideSlot, isImageUploadSlot, uploadSlotAt, uploadSlotLabel } from "../src/lib/canvas/upload-slot";

const template = (name: string) => JSON.parse(readFileSync(new URL(`../../../../../backend/app/data/canvas_templates/${name}.json`, import.meta.url), "utf8")).document.nodes as ReadonlyCanvasNode[];
const node = (patch: Partial<ReadonlyCanvasNode> & { metadata?: Record<string, unknown> }) => ({ id: "n", type: "image", title: "", position: { x: 0, y: 0 }, width: 100, height: 100, metadata: { content: "", status: "idle" }, ...patch }) as ReadonlyCanvasNode;

// 正式站反馈：四镜头模板第一步「上传商品图」点节点只出生成面板，找不到上传入口。
test("三个模板里等用户放图的节点都是上传位，等生成的分镜/场景节点不是", () => {
    const slots = (name: string) => template(name).filter(isImageUploadSlot).map((item) => item.id).sort();
    assert.deepEqual(slots("tpl-four-shots"), ["product"]);
    for (const name of ["tpl-model-wear", "tpl-scene-video"]) {
        const nodes = template(name);
        const found = nodes.filter(isImageUploadSlot);
        assert.ok(found.length >= 1, `${name} 至少一个上传位`);
        for (const item of found) assert.match(item.title, /上传/, `${name} 的 ${item.id} 标题应写明上传`);
        for (const item of nodes.filter((n) => n.type === "image" && /上传/.test(n.title))) assert.ok(isImageUploadSlot(item), `${name} 的 ${item.id} 应是上传位`);
    }
});

test("有图、有提示词、生成中、失败的图片节点和非图片节点都不是上传位", () => {
    assert.equal(isImageUploadSlot(node({})), true);
    assert.equal(isImageUploadSlot(node({ metadata: { storageKey: "image:a" } })), false);
    assert.equal(isImageUploadSlot(node({ metadata: { content: "/x.png" } })), false);
    assert.equal(isImageUploadSlot(node({ metadata: { prompt: "把商品放中间" } })), false);
    assert.equal(isImageUploadSlot(node({ metadata: { composerContent: " 写了点 " } })), false);
    assert.equal(isImageUploadSlot(node({ metadata: { prompt: "  " } })), true);
    assert.equal(isImageUploadSlot(node({ metadata: { status: "loading" } })), false);
    assert.equal(isImageUploadSlot(node({ metadata: { status: "error" } })), false);
    assert.equal(isImageUploadSlot(node({ type: "video" as ReadonlyCanvasNode["type"] })), false);
});

test("拖入文件：落在上传位上填进去，落在别的节点或空白处不填", () => {
    const nodes = [node({ id: "slot", position: { x: 0, y: 0 } }), node({ id: "frame", position: { x: 200, y: 0 }, metadata: { prompt: "p" } })];
    assert.equal(uploadSlotAt(nodes, { x: 50, y: 50 }), "slot");
    assert.equal(uploadSlotAt(nodes, { x: 250, y: 50 }), undefined);
    assert.equal(uploadSlotAt(nodes, { x: 150, y: 50 }), undefined);
    // 叠在上面的节点优先：上面盖着一个分镜节点时不往下穿透
    assert.equal(uploadSlotAt([...nodes, node({ id: "top", position: { x: 20, y: 20 }, metadata: { prompt: "p" } })], { x: 50, y: 50 }), undefined);
});

test("图片填进上传位：按比例缩进原来的框里并居中，不撑大", () => {
    const slot = { position: { x: 0, y: 120 }, width: 280, height: 280 };
    assert.deepEqual(fitInsideSlot(slot, 864, 1536), { position: { x: 61, y: 120 }, width: 158, height: 280 });
    assert.deepEqual(fitInsideSlot(slot, 1600, 900), { position: { x: 0, y: 181 }, width: 280, height: 158 });
    assert.deepEqual(fitInsideSlot(slot, 500, 500), { position: { x: 0, y: 120 }, width: 280, height: 280 });
    assert.deepEqual(fitInsideSlot(slot, 0, 0), { position: { x: 0, y: 120 }, width: 280, height: 280 });
});

test("上传区的字按模板标题写明放什么", () => {
    assert.equal(uploadSlotLabel("商品图（上传）"), "上传商品图");
    assert.equal(uploadSlotLabel("模特图(上传)"), "上传模特图");
    assert.equal(uploadSlotLabel("图片 1"), "上传图片");
    assert.equal(uploadSlotLabel(undefined), "上传图片");
});
