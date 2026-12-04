import assert from "node:assert/strict";
import test from "node:test";

import { videoModeName, effectiveVideoMode, isComingSoon, nearestAspect, nearestResolution, nearestSeconds, referenceProblems, referenceSummary, noteSwap, setModelCaps, swapComingSoon, takeSwapNotice, videoImageRoles, videoModes, type ModelCaps } from "../src/lib/canvas/model-caps";

const base: ModelCaps = { label: "", note: "", kind: "video", textOnly: true, firstFrame: false, lastFrame: false, maxRefImages: 0, maxRefVideos: 0, maxRefAudios: 0, audioOut: true, seconds: [], aspects: [], resolutions: [] };
// 只有首帧（如现在的 Muse）
const firstOnly: ModelCaps = { ...base, label: "首帧模型", firstFrame: true, seconds: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], aspects: ["9:16", "16:9", "1:1"], resolutions: ["720p"] };
// 能力全的（首尾帧 + 多参考图 + 参考视频 + 参考音频）
const full: ModelCaps = { ...base, label: "全能模型", firstFrame: true, lastFrame: true, maxRefImages: 9, maxRefVideos: 2, maxRefAudios: 1, seconds: [5, 10, 15], aspects: ["9:16", "16:9"], resolutions: ["720p", "1080p"] };
// 只能带参考图、不能放首帧
const refOnly: ModelCaps = { ...base, label: "参考模型", maxRefImages: 3 };

test("模式来自能力：首帧决定首尾帧模式，参考素材决定全能参考模式", () => {
    assert.deepEqual(videoModes(firstOnly), ["frames"]);
    assert.deepEqual(videoModes(full), ["frames", "reference"]);
    assert.deepEqual(videoModes(refOnly), ["reference"]);
    assert.deepEqual(videoModes(base), []);
    assert.equal(videoModeName(base, "frames"), "纯文字");
    assert.equal(videoModeName(firstOnly, "frames"), "首帧模式");
    assert.equal(effectiveVideoMode(firstOnly, "reference"), "frames");
    assert.equal(effectiveVideoMode(refOnly, "frames"), "reference");
    assert.equal(effectiveVideoMode(full, "reference"), "reference");
    assert.equal(effectiveVideoMode(undefined, "reference"), "reference");
});

test("首尾帧模式：第 1 张首帧、第 2 张尾帧（不支持尾帧时当参考图），其余参考图", () => {
    assert.deepEqual(videoImageRoles(full, "frames", 4), ["first_frame", "last_frame", "reference_image", "reference_image"]);
    assert.deepEqual(videoImageRoles(firstOnly, "frames", 2), ["first_frame", "reference_image"]);
    assert.deepEqual(videoImageRoles(full, "reference", 2), ["reference_image", "reference_image"]);
    // 没有能力表时按合同默认
    assert.deepEqual(videoImageRoles(undefined, "frames", 3), ["first_frame", "last_frame", "reference_image"]);
});

test("超出能力的素材给出中文说明", () => {
    assert.deepEqual(referenceProblems(firstOnly, "frames", { images: 1, videos: 0, audios: 0 }), []);
    assert.deepEqual(referenceProblems(firstOnly, "frames", { images: 2, videos: 1, audios: 0 }), ["首帧模型 只用 1 张图作首帧，现在连了 2 张", "首帧模型 不支持参考视频，现在连了 1 段"]);
    // 首帧、尾帧之外还有 9 张参考图，正好到上限；参考音频多了一段
    assert.deepEqual(referenceProblems(full, "frames", { images: 11, videos: 2, audios: 2 }), ["全能模型 最多 1 段参考音频，现在连了 2 段"]);
    assert.deepEqual(referenceProblems(full, "reference", { images: 10, videos: 0, audios: 0 }), ["全能模型 最多 9 张参考图，现在连了 10 张"]);
    // 参考图和首帧二选一（Seedance 2.x）：首尾帧模式里第 3 张起不能当参考图，全能参考模式没问题
    const either: ModelCaps = { ...full, label: "二选一", lastFrame: false, refsWithFrames: false };
    assert.deepEqual(referenceProblems(either, "frames", { images: 1, videos: 0, audios: 0 }), []);
    assert.deepEqual(referenceProblems(either, "frames", { images: 3, videos: 0, audios: 0 }), ["二选一 的参考图不能和首帧一起用：首帧模式只连 1 张图，或切到全能参考模式"]);
    assert.deepEqual(referenceProblems(either, "reference", { images: 3, videos: 0, audios: 0 }), []);
    assert.deepEqual(referenceProblems({ ...full, textOnly: false }, "reference", { images: 1, videos: 0, audios: 0 }), ["全能模型 需要连一张图作首帧"]);
    // 只按文字出片的型号：连了图要说清楚不能连，而不是「只用 0 张图作首帧」
    assert.deepEqual(referenceProblems({ ...base, label: "文字模型" }, "frames", { images: 1, videos: 0, audios: 0 }), ["文字模型 只按文字出片，不能连图片，现在连了 1 张；去掉图片连线，或换一个支持首帧的模型"]);
    assert.deepEqual(referenceProblems({ ...base, label: "文字模型" }, "frames", { images: 0, videos: 0, audios: 0 }), []);
    assert.deepEqual(referenceProblems({ ...base, kind: "image", label: "图片模型", maxRefImages: 4 }, "frames", { images: 5, videos: 0, audios: 0 }), ["图片模型 最多 4 张参考图，现在连了 5 张"]);
});

test("时长、画幅、清晰度取最接近的可选值", () => {
    assert.equal(nearestSeconds(firstOnly, 2), 2);
    assert.equal(nearestSeconds(full, 7), 5);
    assert.equal(nearestSeconds({ seconds: [60] }, 6), 60);
    assert.equal(nearestAspect(full, "1:1"), "9:16");
    assert.equal(nearestAspect(full, "16:9"), "16:9");
    assert.equal(nearestAspect(full, "4:3"), "16:9");
    assert.equal(nearestResolution(full, "1080"), "1080p");
    assert.equal(nearestResolution(full, "480"), "720p");
    assert.equal(nearestResolution(firstOnly, "1080p"), "720p");
});

test("能力说明", () => {
    assert.equal(referenceSummary(firstOnly), "首帧模型 可用：首帧");
    assert.equal(referenceSummary(full), "全能模型 可用：首帧、尾帧 · 参考图最多 9 张 · 参考视频最多 2 段 · 参考音频最多 1 段");
    assert.equal(referenceSummary({ ...base, label: "文字模型" }), "文字模型 只用文字描述生成");
});

test("即将上线：能力表标了的模型不能选；旧节点换成同类默认模型，生成中的节点不动", () => {
    setModelCaps({
        "muse-video": { ...firstOnly, label: "Muse" },
        "seedance-2.0": { ...firstOnly, label: "Seedance 2.0", comingSoon: true, comingSoonNote: "即将上线，暂不可用" },
        "seedance-2.5": { ...firstOnly, label: "Seedance 2.5", comingSoon: true },
        "gpt-image-2": { ...base, kind: "image", label: "GPT Image 2", maxRefImages: 4 },
    });
    assert.equal(isComingSoon("polaris::seedance-2.0"), true);
    assert.equal(isComingSoon("seedance-2.0"), true);
    assert.equal(isComingSoon("polaris::muse-video"), false);
    assert.equal(isComingSoon(undefined), false);
    assert.equal(isComingSoon("polaris::not-in-catalog"), false, "能力表里没有的模型按原有规则处理，不算即将上线");

    const nodes = [
        { id: "a", type: "video", metadata: { model: "polaris::seedance-2.0", status: "success" } },
        { id: "b", type: "video", metadata: { model: "polaris::seedance-2.5" } },
        { id: "c", type: "video", metadata: { model: "polaris::seedance-2.0", status: "loading" } },
        { id: "d", type: "video", metadata: { model: "polaris::seedance-2.0", tasks: [{ taskId: "t" }] } },
        { id: "e", type: "video", metadata: { model: "polaris::muse-video" } },
        { id: "f", type: "image", metadata: { model: "polaris::gpt-image-2" } },
        { id: "g", type: "text" },
    ];
    const { nodes: next, swapped } = swapComingSoon(nodes, { video: "polaris::muse-video", image: "polaris::gpt-image-2" });
    assert.deepEqual(next.map((node) => node.metadata?.model), ["polaris::muse-video", "polaris::muse-video", "polaris::seedance-2.0", "polaris::seedance-2.0", "polaris::muse-video", "polaris::gpt-image-2", undefined]);
    assert.deepEqual(swapped, ["Seedance 2.0", "Seedance 2.5"]);
    assert.equal(next[0].metadata?.status, "success", "只换模型，节点其余内容不动");
    assert.equal(next[4], nodes[4], "没换的节点原样返回");
    // 没有同类的默认模型可换：不动
    assert.deepEqual(swapComingSoon(nodes, {}).swapped, []);
    setModelCaps({});
});

test("即将上线的提示：按画布记下，打开这个画布时才取，一次会话一个画布只提示一次", () => {
    assert.equal(takeSwapNotice("new-from-template"), undefined, "从模板新建的画布没有记过，不提示");
    noteSwap("old", "Seedance 2.0 Mini 即将上线");
    noteSwap("other", "Seedance 2.5 即将上线");
    assert.equal(takeSwapNotice("old"), "Seedance 2.0 Mini 即将上线");
    assert.equal(takeSwapNotice("old"), undefined);
    noteSwap("old", "Seedance 2.0 Mini 即将上线"); // 之后再读一遍（没保存过）也不再提示
    assert.equal(takeSwapNotice("old"), undefined);
    assert.equal(takeSwapNotice("other"), "Seedance 2.5 即将上线", "别的画布各自提示");
});
