// 第三轮 W3：爆款文案（简报版）表单、结果页勾选入库、阅读区、文案库批量操作。
import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import {
  EMPTY_FACTS, THIN_MAX_COUNT, effectivePlan, entryIdsInOrder, factCount, factsPayload, factsText, isBriefRun, isDelivered, isThin, likesLabel,
  mergeScreening, presetGoal, readFacts, screeningLine, scriptLines, selectState, selectableKeys, shortfallLines, splitBody, storePlan,
  toggleAll, toggleKey, unsavedCount, userStep, draftSubline, groupTitle, laneProgressLine,
} from "../features/video-studio/writing-brief.ts";

const require = createRequire(import.meta.url);
function load(file, resolver) {
  const { outputText } = ts.transpileModule(readFileSync(new URL(file, import.meta.url), "utf8"), { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
  const mod = { exports: {} };
  new Function("require", "module", "exports", outputText)(resolver, mod, mod.exports);
  return mod.exports;
}
const read = file => readFileSync(new URL(file, import.meta.url), "utf8");

const shop = { ...EMPTY_FACTS, store_name: "恒志欧式家具店", location: "新恒", offering: "欧式家具、真皮沙发", highlights: "高端设计；真皮；名师设计" };
const drafts = [
  { key: "douyin-v1", platform: "douyin", document_id: "doc-1", angle: { id: "a1", name: "三句话介绍我的店" }, duration: 30 },
  { key: "douyin-v2", platform: "douyin", document_id: "doc-2", angle: { id: "a2", name: "老板带看镇店款" }, duration: 45 },
  { key: "douyin-v3", platform: "douyin", document_id: null, angle: { id: "a3", name: "名师设计到底值在哪" }, dropped_reason: "duplicate", dropped_message: null },
  { key: "xiaohongshu-v1", platform: "xiaohongshu", document_id: "doc-4", angle: { id: "a4", name: "来店里能看到什么" }, duration: 60 },
];

test("时长与条数联动：信息偏少锁 30 秒、条数上限 5；补充后解锁并恢复原来的选择", () => {
  const thin = { ...EMPTY_FACTS, store_name: "恒志", offering: "家具" };
  assert.equal(factCount(thin), 2);
  assert.equal(isThin(thin), true);
  assert.deepEqual(effectivePlan({ count: 10, duration: 60 }, true), { count: THIN_MAX_COUNT, duration: 30, maxCount: 5, locked: true });
  assert.deepEqual(effectivePlan({ count: 3, duration: 0 }, true), { count: 3, duration: 30, maxCount: 5, locked: true });
  assert.equal(factCount(shop), 7); // 店名 1 + 位置 1 + 卖什么 2 + 最想让人记住的 3
  assert.equal(isThin(shop), false);
  assert.deepEqual(effectivePlan({ count: 10, duration: 60 }, false), { count: 10, duration: 60, maxCount: 10, locked: false });
  assert.deepEqual(effectivePlan({ count: 6, duration: 0 }, false), { count: 6, duration: 0, maxCount: 10, locked: false });
});

test("目的预选：活动 → 活动；有店名或位置 → 介绍我的店；否则推产品；从不预选「分享给同行」", () => {
  assert.equal(presetGoal(shop), "store_visit");
  assert.equal(presetGoal({ ...shop, promo: "周末到店送抱枕" }), "promo");
  assert.equal(presetGoal({ ...EMPTY_FACTS, offering: "护手霜" }), "product");
  for (const f of [shop, EMPTY_FACTS, { ...shop, promo: "x" }]) assert.notEqual(presetGoal(f), "peer_share");
});

test("店铺信息：旧后端也能读的 facts_text、只发非空栏、旧请求只有 facts_text 时放进自由补充", () => {
  assert.equal(factsText({ ...shop, cta: "visit" }), "店名：恒志欧式家具店\n在哪：新恒\n卖什么：欧式家具、真皮沙发\n最想让人记住的：高端设计；真皮；名师设计\n希望观众：到店看看");
  assert.deepEqual(factsPayload({ ...shop, numbers: "  ", cta: "dm" }), { store_name: "恒志欧式家具店", location: "新恒", offering: "欧式家具、真皮沙发", highlights: "高端设计；真皮；名师设计", cta: "dm" });
  assert.deepEqual(readFacts({ store_name: "恒志", cta: "bogus", evil: 1 }), { ...EMPTY_FACTS, store_name: "恒志" });
  assert.equal(readFacts(null, "店名恒志，在新恒").extra, "店名恒志，在新恒");
  assert.equal(readFacts({ store_name: "恒志" }, "旧文字").extra, "");
});

test("旧数据分支：没有 brief 的 run 走旧展示；新流程的阶段映射成 4 步", () => {
  assert.equal(isBriefRun(undefined), false);
  assert.equal(isBriefRun({ stage: "write", drafts: [] }), false); // 改版前的 run
  assert.equal(isBriefRun({ stage: "search" }), false);
  assert.equal(isBriefRun({ stage: "brief" }), true);
  assert.equal(isBriefRun({ brief: { summary: "x" }, stage: "done" }), true);
  assert.deepEqual(["queued", "brief", "search", "screen", "extract", "analyse", "write", "check", "done", "??"].map(userStep), [0, 0, 1, 1, 1, 1, 2, 3, 4, 0]);
});

test("结果页勾选与全选：只有交付的稿可选；全选 ↔ 全不选；部分选中", () => {
  const keys = selectableKeys(drafts);
  assert.deepEqual(keys, ["douyin-v1", "douyin-v2", "xiaohongshu-v1"]);
  assert.equal(isDelivered(drafts[2]), false);
  let sel = [];
  assert.equal(selectState(sel, keys), "none");
  sel = toggleKey(sel, "douyin-v2");
  assert.equal(selectState(sel, keys), "some");
  sel = toggleAll(sel, keys);
  assert.deepEqual(sel, keys);
  assert.equal(selectState(sel, keys), "all");
  assert.deepEqual(toggleAll(sel, keys), []);
  assert.deepEqual(toggleKey(toggleKey([], "x"), "x"), []);
});

test("勾 3 条存入：一次 batch；再点一次 → 已在库的全部跳过（+0）；改过的单条存改后内容", () => {
  const sel = ["xiaohongshu-v1", "douyin-v1", "douyin-v2"];
  const first = storePlan(sel, drafts, new Map(), new Set());
  assert.deepEqual(first, { batch: ["doc-4", "doc-1", "doc-2"], single: [], already: [] }); // 按勾选顺序
  const stored = new Map([["doc-4", "e4"], ["doc-1", "e1"], ["doc-2", "e2"]]);
  assert.deepEqual(storePlan(sel, drafts, stored, new Set()), { batch: [], single: [], already: sel });
  assert.deepEqual(storePlan(sel, drafts, new Map([["doc-4", "e4"]]), new Set(["douyin-v2"])), { batch: ["doc-1"], single: ["douyin-v2"], already: ["xiaohongshu-v1"] });
  assert.deepEqual(storePlan(["douyin-v3"], drafts, new Map(), new Set()).batch, []); // 被丢的稿不入库
});

test("存入并去做口播：文案库 id 的顺序与勾选顺序一致；未入库提示的条数", () => {
  const stored = new Map([["doc-1", "e1"], ["doc-2", "e2"], ["doc-4", "e4"]]);
  assert.deepEqual(entryIdsInOrder(["douyin-v2", "xiaohongshu-v1", "douyin-v1"], drafts, stored), ["e2", "e4", "e1"]);
  assert.equal(unsavedCount(drafts, new Map()), 3);
  assert.equal(unsavedCount(drafts, new Map([["doc-1", "e1"]])), 2);
  assert.equal(unsavedCount(drafts, stored), 0);
});

test("少交如实说明：规划少了几条 + 被丢的原因（同类合并）", () => {
  assert.deepEqual(shortfallLines({ count_requested: 10, count_planned: 10 }, drafts), ["另有 1 条和已有的太像，没有保留"]);
  const two = [...drafts, { key: "x", document_id: null, dropped_reason: "duplicate" }, { key: "y", document_id: null, dropped_reason: "quality", dropped_message: "这条提到了你没写过的服务细节，没有保留" }];
  assert.deepEqual(shortfallLines({ count_requested: 10, count_planned: 8 }, two), [
    "你要了 10 条，能写出不同角度的只有 8 条，没有硬凑", "另有 2 条和已有的太像，没有保留", "另有 1 条：提到了你没写过的服务细节，没有保留",
  ]);
  assert.match(shortfallLines({ count_requested: 6, count_planned: 5, thin_facts: true }, [])[0], /信息偏少.*5 条 30 秒短稿/);
  assert.deepEqual(shortfallLines(undefined, drafts.filter(d => d.document_id)), []);
});

test("对标筛选摘要：合并两个平台，按「面向同行 / 无关内容 / 没有口播 / 其他」显示", () => {
  const s = mergeScreening([
    { queries: ["欧式家具 展厅"], candidates: 30, dropped: { peer: 6, game: 3, no_speech: 4 }, kept: 2, fallback: null },
    { queries: ["欧式家具店"], candidates: 22, dropped: { peer: 2, audience_mismatch: 1, off_category: 13, no_speech: 2, too_long: 1 }, kept: 2, fallback: null },
  ]);
  assert.equal(screeningLine(s), "看了 52 条，排除 32 条（面向同行 9、无关内容 16、没有口播 6、太长 1）");
  assert.equal(screeningLine({ candidates: 5, dropped: { peer: 1, mystery: 2 } }), "看了 5 条，排除 3 条（面向同行 1、其他 2）");
  assert.equal(screeningLine(mergeScreening([{ candidates: 12, dropped: {} }])), "看了 12 条");
  assert.equal(screeningLine(null), "");
  assert.equal(mergeScreening([{ candidates: 1, fallback: "generic_skeleton" }]).fallback, "generic_skeleton");
  // 进度页每个平台一行实际进度；没数据不显示
  assert.equal(laneProgressLine({ screening: { candidates: 63, kept: 3 }, benchmarks: [{}, {}, { rejected: "no_speech" }, {}] }), "看了 63 条 · 选中 3 条");
  assert.equal(laneProgressLine({ screening: { candidates: 63, kept: 2 } }), "看了 63 条 · 选中 2 条");
  assert.equal(laneProgressLine({ stage: "search" }), "");
  assert.equal(laneProgressLine({ status: "failed", message: "没找到候选" }), "没找到候选");
  assert.match(laneProgressLine({ screening: { candidates: 20, kept: 0, fallback: "generic_skeleton" } }), /按通用结构写/);
});

test("阅读区：口播稿一句一行、正文拆出话题标签、赞数、列表副文字、分组标题", () => {
  assert.deepEqual(scriptLines("很多人买真皮沙发，第一眼只看颜色。我在新恒开欧式家具店！\n今天带你看「这一套」。真的吗？"), [
    "很多人买真皮沙发，第一眼只看颜色。", "我在新恒开欧式家具店！", "今天带你看「这一套」。", "真的吗？",
  ]);
  assert.deepEqual(scriptLines("没有句号的一句"), ["没有句号的一句"]);
  assert.deepEqual(scriptLines("他说：“好看。”然后走了。"), ["他说：“好看。”", "然后走了。"]);
  assert.deepEqual(splitBody("今天带你看店里这套真皮沙发。\n#欧式家具 #真皮沙发 #欧式家具"), { text: "今天带你看店里这套真皮沙发。", tags: ["#欧式家具", "#真皮沙发"] });
  assert.equal(likesLabel(19000), "1.9 万赞");
  assert.equal(likesLabel(4593), "4,593 赞");
  assert.equal(likesLabel(430000), "43 万赞");
  assert.equal(likesLabel(null), "");
  assert.equal(draftSubline(drafts[1]), "老板带看镇店款 · 45 秒");
  assert.equal(draftSubline({ key: "k", document_id: "d", angle: { id: "a", name: "x" }, duration: 0 }), "x · 不限时长");
  const when = () => "11-28 22:13";
  assert.equal(groupTitle({ run_id: "r", created_at: "2026-11-28T14:13:00Z", label: "家具店", count: 8 }, when), "11-28 22:13 · 家具店 · 8 条");
  assert.equal(groupTitle({ run_id: null, created_at: null, label: "更早的", count: 9 }, when), "更早的 · 9 条");
});

test("阅读区组件：三块各用自己的容器，口播稿一句一个段落、没有内部滚动框；编辑时换成输入框", () => {
  const format = load("../features/video-studio/script-library-format.ts", require);
  const brief = load("../features/video-studio/writing-brief.ts", require);
  const cssProxy = new Proxy({}, { get: (_, key) => key === "__esModule" ? true : key === "default" ? cssProxy : typeof key === "string" ? key : undefined });
  const reader = load("../components/video-studio/script-reader.tsx", name => name === "@/features/video-studio/script-library-format" ? format : name === "@/features/video-studio/writing-brief" ? brief : name.endsWith(".css") ? cssProxy : require(name));
  const parts = { publish_title: "真皮沙发别只看颜色，坐下去才知道", publish_body: "在新恒开欧式家具店。\n#欧式家具 #真皮沙发", script: "很多人买真皮沙发，第一眼只看颜色。我在新恒开欧式家具店。", platform: "douyin" };
  const html = renderToStaticMarkup(createElement(reader.ScriptReader, { parts, onCopy: () => {}, notes: { unused: ["名师设计"], removed: [], suggest: ["开了几年"] }, reference: "结构参考：欧式沙发展厅实拍（抖音，4,593 赞）" }));
  assert.match(html, /<section class="title"[^>]*><h3>真皮沙发别只看颜色，坐下去才知道<\/h3>/);
  assert.match(html, /抖音 · 16\/30 字/);
  assert.match(html, /<section class="body"[^>]*>.*<p class="bodyText">在新恒开欧式家具店。<\/p><p class="tags">#欧式家具 #真皮沙发<\/p>/);
  assert.match(html, /<div class="lines"><p>很多人买真皮沙发，第一眼只看颜色。<\/p><p>我在新恒开欧式家具店。<\/p><\/div>/);
  assert.doesNotMatch(html, /max-height|overflow/);
  assert.match(html, /提示（2）.*没用上你写的：<\/b>名师设计.*建议补充：<\/b>开了几年/);
  assert.match(html, /结构参考：欧式沙发展厅实拍（抖音，4,593 赞）/);
  const edit = renderToStaticMarkup(createElement(reader.ScriptReader, { parts, onCopy: () => {}, edit: { publish_title: parts.publish_title, publish_body: parts.publish_body, script: parts.script }, onChange: () => {} }));
  assert.equal((edit.match(/<textarea/g) || []).length, 2);
  assert.match(edit, /<input[^>]*aria-label="标题"/);
  assert.doesNotMatch(edit, /提示（/);
  const old = renderToStaticMarkup(createElement(reader.ScriptReader, { parts: { ...parts, publish_title: "", publish_body: "" }, onCopy: () => {}, legacy: createElement("button", null, "补写标题和正文") }));
  assert.match(old, /生成于旧版本.*补写标题和正文/);
  // 三块的样式各不相同：标题无底色、正文浅底面板、口播稿左侧细线
  const css = read("../components/video-studio/script-reader.module.css");
  assert.match(css, /\.title h3 \{[^}]*font-size: 20px; font-weight: 600/);
  assert.match(css, /\.body \{[^}]*background: var\(--sr-panel\)/);
  assert.match(css, /\.lines \{[^}]*border-left: 2px solid var\(--ink\)/);
  assert.match(css, /\.lines p \{[^}]*font-size: 15\.5px; line-height: 1\.9/);
  assert.match(css, /\.reader \{[^}]*max-width: 680px/);
});

test("新页面不出现内部用语、不再自动入库的说法、没有发光/渐变/蓝紫", () => {
  const files = ["auto-writing.tsx", "auto-writing-form.tsx", "auto-writing-progress.tsx", "auto-writing-results.tsx", "script-reader.tsx", "script-library-page.tsx"].map(f => `../components/video-studio/${f}`);
  for (const file of files) {
    const src = read(file).replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, "").replace(/\$\{[^{}]*(\{[^{}]*\}[^{}]*)*\}/g, "");
    const shown = [...src.matchAll(/>([^<>{}\n]*[一-鿿][^<>{}\n]*)</g), ...src.matchAll(/"([^"\n]*[一-鿿][^"\n]*)"/g), ...src.matchAll(/`([^`\n]*[一-鿿][^`\n]*)`/g)].map(m => m[1]).join("\n");
    assert.doesNotMatch(shown, /照.{0,6}结构写|对标 ?\d|事实卡|user_declared|brief|skeleton|run_id|角度计划|主对标/, file);
    assert.doesNotMatch(shown, /自动存进文案库|自动存到这里/, file);
  }
  const blueOrPurple = hex => {
    const [r, g, b] = (hex.length === 4 ? [...hex.slice(1)].map(c => c + c) : [hex.slice(1, 3), hex.slice(3, 5), hex.slice(5, 7)]).map(v => parseInt(v, 16) / 255);
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    if (max - min < 0.12) return false; // 中性色
    const h = max === r ? ((g - b) / (max - min) + 6) % 6 : max === g ? (b - r) / (max - min) + 2 : (r - g) / (max - min) + 4;
    return h * 60 >= 190 && h * 60 <= 320;
  };
  for (const file of ["../components/video-studio/script-reader.module.css", "../components/video-studio/auto-writing.module.css", "../components/video-studio/script-library.module.css"]) {
    const css = read(file);
    assert.doesNotMatch(css, /gradient|glow|blur\(/i, file);
    const colors = css.match(/#[0-9a-f]{6}\b|#[0-9a-f]{3}\b/gi) || [];
    assert.deepEqual(colors.filter(blueOrPurple), [], file);
  }
  const results = read("../components/video-studio/auto-writing-results.tsx");
  assert.match(results, /api\.batch\(plan\.batch, run\.id\)/); // 勾选的一次 batch
  assert.match(results, /entryIdsInOrder\(selected, delivered/); // 去做口播按勾选顺序
  const page = read("../components/video-studio/script-library-page.tsx");
  assert.match(page, /lib\.removeMany\(selected\)/); // 批量删除一次请求
  assert.match(read("../features/video-studio/use-script-library.ts"), /script-library\/batch-delete`, \{ \.\.\.opts\(\), body: \{ ids \} \}/);
  assert.match(page, /run_id: group\.run_id \?\? "none"/); // 旧条目归到「更早的」
});
