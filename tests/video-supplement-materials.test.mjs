import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { build } from "esbuild";

const compiled = await build({
  entryPoints: ["features/video-studio/supplement-materials.ts"],
  bundle: true,
  write: false,
  format: "esm",
  platform: "node",
  logLevel: "silent",
});
const m = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString("base64")}`);

const items = [
  { id: "w1", project_id: "p1", script_text: "持久保湿72小时。以前要涂三层，现在一瓶搞定。", supports_images: true, supports_mg: true },
  { id: "w2", project_id: "p2", script_text: "好皮肤是养出来的。", supports_images: true, supports_mg: true },
];

test("default is no supplement: nothing is sent for any work item", () => {
  assert.deepEqual(m.DEFAULT_SUPPLEMENT, { mode: "none", sources: {}, items: {}, pending: 0 });
  assert.deepEqual(m.supplementForWorkItem(m.DEFAULT_SUPPLEMENT, "w1"), { material_ids: [] });
  assert.equal(m.supplementSummary(m.DEFAULT_SUPPLEMENT), "不加素材");
});

test("materials stay per work item and follow source switches", () => {
  let v = m.setMode(m.DEFAULT_SUPPLEMENT, "custom");
  v = m.toggleSource(v, "mine", true);
  v = m.toggleSource(v, "stock", true);
  v = m.setSourceMaterials(v, "w1", "mine", ["a", "b", "a"]);
  v = m.setSourceMaterials(v, "w1", "stock", ["s1"]);
  v = m.setSourceMaterials(v, "w2", "stock", ["s2"]);
  assert.deepEqual(m.supplementForWorkItem(v, "w1"), { material_ids: ["a", "b", "s1"] });
  assert.deepEqual(m.supplementForWorkItem(v, "w2"), { material_ids: ["s2"] });
  v = m.toggleSource(v, "stock", false);
  assert.deepEqual(m.supplementForWorkItem(v, "w1").material_ids, ["a", "b"]);
  assert.deepEqual(m.supplementForWorkItem(v, "w2").material_ids, []);
  // Switching back to "none" sends nothing but keeps the picks for later.
  const none = m.setMode(v, "none");
  assert.deepEqual(m.supplementForWorkItem(none, "w1"), { material_ids: [] });
  assert.deepEqual(m.supplementForWorkItem(m.setMode(none, "custom"), "w1").material_ids, ["a", "b"]);
});

test("MG is sent only when chosen, with the chosen style", () => {
  let v = m.toggleSource(m.setMode(m.DEFAULT_SUPPLEMENT, "custom"), "mg", true);
  assert.deepEqual(m.supplementForWorkItem(v, "w1"), { material_ids: [], supplement: { mg: { style: "paper" } } });
  v = m.setMgStyle(v, "ink");
  assert.equal(m.supplementForWorkItem(v, "w2").supplement.mg.style, "ink");
  assert.match(m.supplementSummary(v), /MG 动效（墨白）/);
});

test("manual pins are dropped with their material and cleared by auto placement", () => {
  let v = m.toggleSource(m.setMode(m.DEFAULT_SUPPLEMENT, "custom"), "mine", true);
  v = m.setSourceMaterials(v, "w1", "mine", ["a", "b"]);
  v = m.setPlacement(v, "manual");
  v = m.setPin(v, "w1", "a", 1);
  v = m.setPin(v, "w1", "b", 0);
  assert.deepEqual(v.items.w1.pins, { a: 1, b: 0 });
  v = m.setSourceMaterials(v, "w1", "mine", ["b"]);
  assert.deepEqual(v.items.w1.pins, { b: 0 });
  v = m.setPlacement(v, "auto");
  assert.deepEqual(v.items.w1.pins, {});
});

test("unavailable sources and unsupported templates are explained, not hidden", () => {
  const states = [
    { key: "mine", available: true, reason: null, price: "免费" },
    { key: "stock", available: false, reason: "暂未开通", price: "免费" },
    { key: "ai_image", available: true, reason: null, price: "7 积分/张", credits_per_image: 7, max_images: 6 },
    { key: "mg", available: true, reason: null, price: "免费" },
  ];
  assert.equal(m.sourceBlocker("stock", items, states), "暂未开通");
  assert.equal(m.sourceBlocker("mine", items, states), null);
  const apple = items.map(item => ({ ...item, supports_mg: false, supports_images: false }));
  assert.match(m.sourceBlocker("mg", apple, states), /暂不叠加 MG/);
  // E3：动效原库模板（不在后端开放列表里）才置灰，说明改为新口径。
  const cards = items.map(item => ({ ...item, template_id: "rotation-cards-v1" }));
  assert.equal(m.sourceBlocker("mg", cards, states, ["bihuo-36-v1"]), "动效原库模板自带整套动效，暂不叠加 MG");
  assert.equal(m.sourceBlocker("mg", [{ ...cards[0], template_id: "bihuo-36-v1" }], states, ["bihuo-36-v1"]), null);
  assert.equal(m.sourceBlocker("mg", cards, states, ["bihuo-36-v1"], ["居中字幕", "a", "b", "c"]), "动效原库模板自带整套动效，暂不叠加 MG，可换成：居中字幕、a、b等");
  const names = { "bihuo-08-v1": "暗夜网格", "bihuo-36-v1": "居中字幕", "bihuo-04-v1": "应用窗口" };
  assert.deepEqual(m.mgTemplateChoices(["bihuo-08-v1", "bihuo-47-v1", "bihuo-36-v1"], id => names[id]), [{ id: "bihuo-08-v1", name: "暗夜网格" }, { id: "bihuo-36-v1", name: "居中字幕" }]);
  // 人物始终在小窗里的模板不推荐；最多列 MG_CHOICE_LIMIT 个。
  assert.deepEqual(m.mgTemplateChoices(["bihuo-04-v1", "bihuo-36-v1"], id => names[id], ["bihuo-04-v1"]), [{ id: "bihuo-36-v1", name: "居中字幕" }]);
  assert.equal(m.mgTemplateChoices(Array.from({ length: 20 }, (_, i) => `t${i}`), id => id).length, m.MG_CHOICE_LIMIT);
  assert.deepEqual(m.mgTemplateChoices(undefined, () => "x"), []);
  assert.equal(m.mgWindowed({ ...items[0], template_id: "bihuo-04-v1" }, ["bihuo-04-v1"]), true);
  assert.equal(m.mgWindowed({ ...items[0], template_id: "bihuo-36-v1" }, ["bihuo-04-v1"]), false);
  assert.equal(m.mgWindowed(items[0], undefined), false);
  // 12-12：所有模板都能加素材（没有配图位的以画中画出现），不再因模板置灰。
  assert.equal(m.sourceBlocker("mine", apple, states), null);
  assert.equal(m.sourceBlocker("ai_image", apple, states), null);
  const noScript = items.map(item => ({ ...item, script_text: " " }));
  assert.match(m.sourceBlocker("ai_image", noScript, states), /需要口播稿/);
  assert.equal(m.sourceBlocker("mine", noScript, states), null);
  // 12-13：上传视频识别口播期间可以先勾选（之前要灰着等约 1 分钟）。
  const recognizing = items.map(item => ({ ...item, script_text: "", recognizing: true }));
  assert.equal(m.sourceBlocker("stock", recognizing, states.map(row => ({ ...row, available: true }))), null);
  assert.equal(m.sourceBlocker("ai_image", recognizing, states), null);
  assert.match(m.sourceHint("ai_image", recognizing), /可以先勾选/);
  assert.equal(m.sourceHint("mine", recognizing), null);
  assert.equal(m.sourceHint("ai_image", items), null);
});

test("pending blocks generation and cost/licence copy is plain Chinese", () => {
  const v = m.setPending(m.DEFAULT_SUPPLEMENT, 3);
  assert.equal(v.pending, 3);
  assert.equal(m.setPending(v, 3), v);
  assert.equal(m.aiCost(3, 7), "3 张 × 7 积分 = 21 积分");
  assert.equal(m.aiCost(0, 7), "不生成");
  assert.equal(m.licenceLine({ provider: "pixabay", author: "Lee", license: "Pixabay Content License" }), "Pixabay · 作者 Lee · Pixabay Content License");
  assert.deepEqual(m.splitSentences("第一句。第二句！\n第三句"), ["第一句。", "第二句！", "第三句"]);
});

test("panel copy avoids internal terms and new colours avoid blue/purple", () => {
  const panel = readFileSync("components/video-studio/supplement-materials-panel.tsx", "utf8");
  const visible = [...panel.matchAll(/>([^<>{}]*[一-鿿][^<>{}]*)</g)].map(match => match[1]).join(" ");
  for (const word of ["bundle", "planning", "contract", "task_id", "token", "provenance"]) assert.ok(!visible.includes(word), word);
  // 墨夜极光自动块（scripts/aurora-gen.py 生成，阴影用冷中性 #0f1928）不算本面板新加的颜色
  const css = readFileSync("components/video-studio/supplement-materials.module.css", "utf8").replace(/\/\* aurora:start[\s\S]*?\/\* aurora:end \*\//, "") + panel;
  for (const hex of css.match(/#[0-9a-fA-F]{6}\b/g) ?? []) {
    const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
    const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    if (!d || d / max <= 0.25) continue;
    let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    h = (h * 60 + 360) % 360;
    assert.ok(h < 190 || h > 300, `${hex} is blue/purple`);
  }
});

test("MG is a whole-batch setting and the panel says so", () => {
  const panel = readFileSync("components/video-studio/supplement-materials-panel.tsx", "utf8");
  assert.match(panel, /MG 动效按整批设置：本批全部/);
  // E3：时间避让新口径；旧的「画面已有信息卡」说法不再出现。
  assert.match(m.MG_TIMING_NOTE, /人物铺满画面、没有模板信息卡的时段/);
  assert.match(panel, /mg_timing_note \?\? MG_TIMING_NOTE/);
  assert.match(panel, /人物一直在小窗里/);
  assert.doesNotMatch(panel, /模板画面已有信息卡/);
  let v = m.toggleSource(m.setMode(m.DEFAULT_SUPPLEMENT, "custom"), "mg", true);
  assert.deepEqual(m.supplementForWorkItem(v, "w1").supplement, m.supplementForWorkItem(v, "w2").supplement);
});
