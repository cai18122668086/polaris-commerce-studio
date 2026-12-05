import { brandImage } from "./brand-images";

/** 一键复刻空状态的示意图（墨夜极光品牌图，2026-12-04）：白底商品 + 风格参考 → 复刻结果。
    t-scene、t-replica 都是左右两半「原图 / 成品」同框的横图，用 objectPosition 取其中一半。 */
const example = {
  product: { src: brandImage("t-scene"), width: 600, height: 800, objectPosition: "0% 50%" },
  reference: { src: brandImage("t-replica"), width: 600, height: 800, objectPosition: "0% 50%" },
  result: { src: brandImage("t-replica"), width: 600, height: 800, objectPosition: "100% 50%" },
} as const;

export const WORKSPACE_REPLICA_EXAMPLES = { exact: example, style: example } as const;
