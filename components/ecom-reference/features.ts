import type { RemakeKind } from "@/features/ecom-reference/types";

/** 本页的功能清单（左栏）。地址栏 ?f= 取这里的 id。 */
export type FeatureId = "replicate" | `remake-${RemakeKind}` | "prompts";

export type FeatureItem = { id: FeatureId; title: string; summary: string };
export type FeatureGroup = { id: string; title: string; tagline: string; items: FeatureItem[] };

export const FEATURE_GROUPS: FeatureGroup[] = [
  {
    id: "replicate", title: "爆款复刻", tagline: "学它的结构，拍我的商品",
    items: [{ id: "replicate", title: "爆款复刻", summary: "逐镜拆解对标视频，映射成我的分镜，台词改写后出带字幕成片" }],
  },
  {
    id: "remake", title: "参考同款重拍", tagline: "沿用原片的镜头与节奏，主体换成你的",
    items: [
      { id: "remake-product", title: "换产品", summary: "人物和场景保留，商品换成你的" },
      { id: "remake-person", title: "换人物", summary: "动作和场景保留，出镜人物换成你的" },
      { id: "remake-person_product", title: "换人物＋产品", summary: "人物和商品都换，场景保留" },
      { id: "remake-person_product_scene", title: "换人物＋产品＋场景", summary: "只沿用镜头语言和节奏" },
    ],
  },
  {
    id: "prompts", title: "视频反推提示词", tagline: "把一条视频变成可编辑的提示词",
    items: [{ id: "prompts", title: "视频反推提示词", summary: "整片一份、每镜一份，可改后拿去做视频" }],
  },
];

export const ALL_FEATURES = FEATURE_GROUPS.flatMap(group => group.items);
export const DEFAULT_FEATURE: FeatureId = "replicate";

export function isFeature(value: string | null): value is FeatureId {
  return ALL_FEATURES.some(item => item.id === value);
}

export function remakeKindOf(feature: FeatureId): RemakeKind | null {
  return feature.startsWith("remake-") ? feature.slice("remake-".length) as RemakeKind : null;
}

export const SLOT_TEXT = {
  person: { label: "人物图", hint: "正脸清晰的半身或全身照" },
  product: { label: "商品图", hint: "白底或干净背景的商品照" },
  scene: { label: "场景图", hint: "想换到的场景" },
} as const;

export const AUDIO_TEXT = {
  clips: { label: "片段原声", hint: "用重拍片段自带的环境音" },
  original_music: { label: "保留原片背景音乐", hint: "只在原片没有人声时可选，人声不照搬" },
  mute: { label: "静音", hint: "不带声音，后期自己配乐" },
} as const;
