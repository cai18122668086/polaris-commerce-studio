import type { ProductImagePreset } from "./feature-registry";
import { withBasePath } from "./base-path";
import { brandImage } from "./brand-images";

export const PRODUCT_INPUT_EXAMPLES: Record<ProductImagePreset, { product: string; reference?: string }> = {
  change_background: { product: brandImage("hp-before") },
  change_scene: { product: brandImage("n-serum2") },
  change_color: { product: brandImage("n-bag-white") },
  change_model: { product: brandImage("n-model2") },
  try_on: { product: brandImage("n-knit-flat"), reference: brandImage("n-model") },
  scene_main: { product: brandImage("n-bag-white") },
  white_background: { product: brandImage("hp-before") },
  model_image: { product: brandImage("n-knit-flat") },
};

/** Existing site illustrations, retained as illustrations rather than new platform-run evidence. */
export const RETAINED_WORKSPACE_EXAMPLES = [
  { id: "local-edit", title: "一句话改图", change: "修复破损标签，保留原有瓶身与背景", input: withBasePath("/images/homepage-features/native-v2-webp/01-input-desktop.webp"), result: withBasePath("/images/homepage-features/native-v2-webp/01-masked-primary-desktop.webp"), reference: undefined },
  { id: "change-background", title: "更换背景", change: "原桌面耳机 → 浅色场景；保留同一副耳机", input: withBasePath("/images/homepage-features/native-v2-webp/02-input-desktop.webp"), result: withBasePath("/images/homepage-features/native-v2-webp/02-background-primary-desktop.webp"), reference: undefined },
  { id: "reference-remix", title: "一键复刻（单图）", change: "白底商品与构图参考分开提供，保留原站暖色拱门示例作比较", input: withBasePath("/images/homepage-features/native-v2-webp/03-input-desktop.webp"), reference: withBasePath("/images/homepage-features/card-03-remix-reference-v1.webp"), result: withBasePath("/images/homepage-features/card-03-remix-result-serum-v2.png") },
  { id: "detail-pack", title: "详情图套图", change: "普通榨汁杯商品图 → 带细节说明的详情封面", input: withBasePath("/images/homepage-features/native-v2-webp/04-input-desktop.webp"), result: withBasePath("/images/homepage-features/native-v2-webp/04-detail-primary-desktop.webp"), reference: undefined },
  { id: "domestic-main-image", title: "主图套图", change: "电煮锅商品照片 → 渠道主图封面", input: withBasePath("/images/homepage-features/native-v2-webp/05-input-desktop.webp"), result: withBasePath("/images/homepage-features/native-v2-webp/05-domestic-primary-desktop.webp"), reference: undefined },
  { id: "amazon-visual-suite", title: "亚马逊套图", change: "白底收纳包 → 带结构信息的展示封面", input: withBasePath("/images/homepage-features/native-v2-webp/06-input-desktop.webp"), result: withBasePath("/images/homepage-features/native-v2-webp/06-amazon-primary-desktop.webp"), reference: undefined },
] as const;
