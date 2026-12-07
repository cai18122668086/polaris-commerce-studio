import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { CREDIT_PACKS, FIRST_MEMBERSHIP_BONUS_PERCENT, MEMBERSHIP_PLANS, OUTPUT_ESTIMATES, WELCOME_CREDITS, WELCOME_CREDITS_VALIDITY_DAYS, yuan } from "../lib/pricing-catalog.ts";

const products = readFileSync(new URL("../backend/app/credit_products.py", import.meta.url), "utf8");
const welcome = readFileSync(new URL("../backend/app/welcome_credits.py", import.meta.url), "utf8");
const payments = readFileSync(new URL("../backend/app/credit_payment_routes.py", import.meta.url), "utf8");
const landing = readFileSync(new URL("../components/ember-landing.tsx", import.meta.url), "utf8");

function tuples(pattern) {
  return [...products.matchAll(pattern)].map((match) => match.slice(1));
}

test("首页会员价目与后端 credit_products.py 完全一致", () => {
  const backend = tuples(/\("(light|pro|team)", "([^"]+)", (\d+), (\d+), (\d+), (\d+)\)/g)
    .map(([id, name, credits, monthly, quarterly, annual]) => ({ id, name, monthlyFen: +monthly, quarterlyFen: +quarterly, annualFen: +annual, monthlyCredits: +credits }));
  assert.equal(backend.length, 3);
  assert.deepEqual(MEMBERSHIP_PLANS.map((plan) => ({ ...plan })), backend);
});

test("首页积分包价目与后端 credit_products.py 完全一致", () => {
  const validity = Number(/PRODUCTS\[product_id\] = Product\(\s*product_id, name, price, credits, "pack", validity_months=(\d+)/.exec(products)?.[1]);
  const backend = tuples(/\("(pack_\w+)", "([^"]+)", (\d+), (\d+)\)/g)
    .map(([id, name, price, credits]) => ({ id, name, amountFen: +price, credits: +credits, validityMonths: validity }));
  assert.equal(backend.length, 3);
  assert.deepEqual(CREDIT_PACKS.map((pack) => ({ ...pack })), backend);
});

test("新用户赠送积分与后端 welcome_credits.py 一致", () => {
  assert.equal(WELCOME_CREDITS, Number(/^WELCOME_CREDITS = (\d+)$/m.exec(welcome)?.[1]));
  assert.equal(WELCOME_CREDITS_VALIDITY_DAYS, Number(/^VALIDITY_DAYS = (\d+)$/m.exec(welcome)?.[1]));
});

test("首月多送比例与后端 credit_payment_routes.py 一致", () => {
  assert.equal(FIRST_MEMBERSHIP_BONUS_PERCENT, Number(/^FIRST_MONTH_BONUS_PCT = (\d+)$/m.exec(payments)?.[1]));
});

test("元金额格式化", () => {
  assert.equal(yuan(9900), "99");
  assert.equal(yuan(2990), "29.9");
  assert.equal(yuan(94800), "948");
  assert.equal(yuan(1999), "19.99");
});

test("首页价格区不再写死价格，也不宣传尚未上线的能力", () => {
  assert.match(landing, /MEMBERSHIP_PLANS/);
  assert.match(landing, /CREDIT_PACKS/);
  for (const claim of ["1,200 积分", "多人协作", "品牌素材库", "发票", "优先排队"]) {
    assert.ok(!landing.includes(claim), `首页仍包含「${claim}」`);
  }
});

test("购买页「能做多少」口径与后端现价一致", () => {
  const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
  const billing = read("../backend/app/credit_billing.py");
  const video = read("../backend/app/video_credit_prices.py");
  const catalog = read("../backend/app/gen_catalog.py");
  const price = (key) => Number(new RegExp(`"${key}": (\\d+)`).exec(video)?.[1]);
  const per = Object.fromEntries(OUTPUT_ESTIMATES.map((item) => [item.id, item.credits]));
  assert.equal(per.image, Number(/^SINGLE_IMAGE_CREDITS = (\d+)$/m.exec(billing)?.[1]));
  assert.equal(per.talk, price("writing_generate") + price("lipsync") + price("editing_planning") + price("editing_render"));
  const muse = Number(/"muse-video"[\s\S]*?per_second=(\d+)/.exec(catalog)?.[1]);
  assert.equal(muse, 5);
  assert.equal(per.video, muse * 30 + 4 * per.image + 2);
});
