import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { generatedVideoBox, requestedVideoRatio } from "../src/lib/canvas/video-node-size";

// 四镜头模板的镜头视频节点：236×420 竖框，请求 720x1280
const clip = { position: { x: 760, y: -500 }, width: 236, height: 420, metadata: { size: "720x1280" } };

test("竖版结果在竖框里完整显示：不变横框、不放大、位置不跑", () => {
    const box = generatedVideoBox(clip, { width: 720, height: 1280 });
    assert.equal(box.width, 236);
    assert.equal(box.height, 420);
    assert.deepEqual(box.position, { x: 760, y: -500 });
    assert.ok(box.height > box.width);
});

test("浏览器读不出视频尺寸时按节点请求的画幅，不再当成 1280×720", () => {
    assert.deepEqual(generatedVideoBox(clip, {}), generatedVideoBox(clip, { width: 720, height: 1280 }));
    assert.deepEqual(generatedVideoBox({ ...clip, metadata: { size: "9:16" } }, {}), generatedVideoBox(clip, { width: 720, height: 1280 }));
    // 什么都不知道就保持原框
    assert.deepEqual(generatedVideoBox({ ...clip, metadata: {} }, {}), { position: clip.position, width: 236, height: 420 });
});

test("比例和框不一样时缩进框里并居中，不超出原框（不盖住旁边的节点）", () => {
    const box = generatedVideoBox(clip, { width: 1280, height: 720 });
    assert.equal(box.width, 236);
    assert.equal(box.height, 133);
    assert.equal(box.position.y, -500 + (420 - 133) / 2);
    for (const video of [{ width: 720, height: 1280 }, { width: 1280, height: 720 }, { width: 1080, height: 1080 }, { width: 2160, height: 3840 }]) {
        const b = generatedVideoBox(clip, video);
        assert.ok(b.position.x >= clip.position.x && b.position.y >= clip.position.y, JSON.stringify(video));
        assert.ok(b.position.x + b.width <= clip.position.x + clip.width + 0.5 && b.position.y + b.height <= clip.position.y + clip.height + 0.5, JSON.stringify(video));
    }
});

test("画幅写法：720x1280、9:16、带空格和 ×，认不出返回 undefined", () => {
    assert.deepEqual(requestedVideoRatio("720x1280"), { width: 720, height: 1280 });
    assert.deepEqual(requestedVideoRatio("9:16"), { width: 9, height: 16 });
    assert.deepEqual(requestedVideoRatio(" 1280 × 720 "), { width: 1280, height: 720 });
    assert.equal(requestedVideoRatio("auto"), undefined);
    assert.equal(requestedVideoRatio(undefined), undefined);
    assert.equal(requestedVideoRatio("0x0"), undefined);
});

test("三个模板里的视频节点都按请求画幅排：结果回来框的朝向不变", () => {
    for (const name of ["tpl-four-shots", "tpl-model-wear", "tpl-scene-video"]) {
        const nodes = JSON.parse(readFileSync(new URL(`../../../../../backend/app/data/canvas_templates/${name}.json`, import.meta.url), "utf8")).document.nodes as { type: string; id: string; position: { x: number; y: number }; width: number; height: number; metadata?: { size?: string } }[];
        for (const node of nodes.filter((item) => item.type === "video")) {
            const box = generatedVideoBox(node, {});
            assert.equal(box.height >= box.width, node.height >= node.width, `${name} ${node.id}`);
            assert.ok(box.width <= node.width + 0.5 && box.height <= node.height + 0.5, `${name} ${node.id}`);
        }
    }
});
