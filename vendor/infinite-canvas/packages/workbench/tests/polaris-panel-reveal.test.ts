import assert from "node:assert/strict";
import { test } from "node:test";
import { panelRevealShift } from "../src/lib/canvas/canvas-node-geometry";

// 1600×1000 的窗口：底部工具栏上沿约在 870，图片节点的面板下沿常落到 900 以下，「生成」按钮被挡住。
test("面板下沿在工具栏上方并留够间距时不挪画布", () => {
    assert.equal(panelRevealShift(800, 870), 0);
    assert.equal(panelRevealShift(858, 870), 0);
});

test("面板下沿被工具栏挡住或落在窗口外时，往上挪到刚好露出来", () => {
    assert.equal(panelRevealShift(930, 870), 72);
    assert.equal(panelRevealShift(1100, 870), 242);
    assert.equal(panelRevealShift(865.4, 870, 12), 8);
});

test("量不到位置时不挪", () => {
    assert.equal(panelRevealShift(Number.NaN, 870), 0);
    assert.equal(panelRevealShift(900, Number.NaN), 0);
});
