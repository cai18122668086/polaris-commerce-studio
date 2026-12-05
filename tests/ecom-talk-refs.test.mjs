import assert from "node:assert/strict";
import test from "node:test";
import { applyGuesses, countRole, guessNote, refNote, refProblem, refRoles, settleGuesses } from "../features/ecom-video/refs.ts";

const labels = { product: "服装或鞋", person: "模特", scene: "场景" };
const pick = (key, role = "product", how = "user") => ({ key, file: { type: "image/png" }, role, how });

test("自动判断回来后给还在判断的图写上结果，不认识的按商品图，用户放好的不动", () => {
  const picks = [pick("a", "person"), pick("b", "product", "pending"), pick("c", "product", "pending"), pick("d", "product", "pending")];
  const done = applyGuesses(picks, ["b", "c", "d"], ["scene", "weird", "person"]);
  assert.deepEqual(done.map(item => [item.key, item.role, item.how]), [["a", "person", "user"], ["b", "scene", "auto"], ["c", "product", "auto"], ["d", "person", "auto"]]);
  // 判断失败：按商品图，用户可以自己改
  assert.deepEqual(settleGuesses(picks, ["b"]).map(item => item.how), ["user", "auto", "pending", "pending"]);
});

test("还在识别、人物或场景放了两张时不能提交", () => {
  assert.equal(refProblem([pick("a", "product", "pending")], labels), "正在识别图片");
  assert.equal(refProblem([pick("a"), pick("b", "person"), pick("c", "person")], labels), "模特只能放一张，多的请删掉或改成服装或鞋");
  assert.equal(refProblem([pick("a"), pick("b", "person"), pick("c", "scene")], labels), "");
  assert.equal(countRole([pick("a"), pick("b", "person")], "product"), 1);
});

test("框下面那句按有没有上传模特、场景照来说", () => {
  assert.equal(refNote([pick("a")], labels), "模特是虚构的普通人形象。");
  assert.equal(refNote([pick("a"), pick("b", "person"), pick("c", "scene")], labels), "模特就是你上传的这位。场景用你上传的照片。");
  assert.equal(guessNote([pick("a"), pick("b", "scene", "auto")], labels), "自动认出了场景照，已放到对应位置；不对可以在图下面改。");
  assert.equal(guessNote([pick("a", "product", "auto")], labels), "");
});

test("桌拍带货只收商品图和包装照：别的判断结果按商品图，框下面说开箱", () => {
  const desk = { product: "商品图", package: "包装照" };
  assert.deepEqual(refRoles(desk), ["product", "package"]);
  assert.deepEqual(refRoles(labels), ["product", "person", "scene"]);
  const picks = [pick("a"), pick("b", "product", "pending"), pick("c", "product", "pending")];
  const done = applyGuesses(picks, ["b", "c"], ["person", "package"], refRoles(desk));
  assert.deepEqual(done.map(item => item.role), ["product", "product", "package"]);
  assert.equal(refNote([pick("a")], desk), "放一张包装实拍照，片子会从开箱开始。");
  assert.equal(refNote([pick("a"), pick("b", "package")], desk), "放了包装照，片子从开箱开始。");
  assert.equal(refProblem([pick("a"), pick("b", "package"), pick("c", "package")], desk), "包装照只能放一张，多的请删掉或改成商品图");
  assert.equal(guessNote([pick("a"), pick("b", "package", "auto")], desk), "自动认出了包装照，已放到对应位置；不对可以在图下面改。");
});
