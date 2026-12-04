import { withBasePath } from "./base-path";

/* 墨夜极光品牌图（2026-12-04，规则见 design/DESIGN.md「图片」）。
   功能卡、工具卡、导航缩略图、创作入口都从这里取图，不再各自引用旧的案例图。
   工具图都是「原图 → 成品」同框的 3:2 横图，缩略图居中裁切即可看到前后对比。 */
export const brandImage = (name: string) => withBasePath(`/brand/${name}.webp`);

export const FEATURE_BRAND_IMAGES: Readonly<Record<string, string>> = {
  "one-click-replica": brandImage("t-replica"),
  "reference-remix": brandImage("t-replica"),
  "domestic-main-image": brandImage("t-suite"),
  "detail-pack": brandImage("t-detail"),
  "amazon-visual-suite": brandImage("t-amazon"),
  "crossborder-detail": brandImage("t-cross"),
  "change-background": brandImage("p-bg"),
  "change-scene": brandImage("t-scene"),
  "scene-main": brandImage("hp-arch"),
  "white-background": brandImage("t-white"),
  "change-color": brandImage("p-color"),
  "model-image": brandImage("t-modelimg"),
  "try-on": brandImage("t-tryon"),
  "change-model": brandImage("t-swap"),
  "model-pose-transfer": brandImage("t-pose"),
  "local-edit": brandImage("t-edit"),
  "creative-image": brandImage("t-creative"),
  inspiration: brandImage("n-fashion"),
};
