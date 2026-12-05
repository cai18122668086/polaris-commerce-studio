import { brandImage } from "@/lib/brand-images";
import type { ProductImagePreset } from "@/lib/feature-registry";

/**
 * 单图工具的「快捷描述」（2026-12-04 墨夜极光工作台）：点一下把一句描述写进「补充描述」，
 * 提交时就是普通的 instruction 文本，后端不需要认识这些预设。场景类带示意图（public/brand/hp-*）。
 */
export type PromptPreset = { label: string; prompt: string; image?: string };

const SCENES: PromptPreset[] = [
  { label: "暖光拱门", prompt: "暖色拱门背景，商品放在圆形展台上，柔和侧光", image: brandImage("hp-arch") },
  { label: "窗边晨光", prompt: "窗边清晨自然光，木质桌面，柔和阴影", image: brandImage("hp-window") },
  { label: "户外自然", prompt: "户外自然场景，绿植和溪水，明亮自然光", image: brandImage("hp-outdoor") },
  { label: "极简纯色", prompt: "极简纯色背景，干净柔光，突出商品本身", image: brandImage("hp-solid") },
  { label: "居家餐桌", prompt: "居家餐桌场景，暖色调，有生活氛围", image: brandImage("hp-table") },
  { label: "影棚浅灰", prompt: "专业影棚浅灰背景，柔光箱布光，干净倒影", image: brandImage("hp-studio") },
];

const MODELS: PromptPreset[] = [
  { label: "都市通勤", prompt: "亚洲女性模特，25 岁左右，都市通勤风格" },
  { label: "简约商务", prompt: "亚洲男性模特，30 岁左右，简约商务风格" },
  { label: "韩系清新", prompt: "韩系清新风格，自然光，表情放松" },
  { label: "户外街拍", prompt: "户外街拍，阳光充足，动作自然" },
  { label: "影棚纯色", prompt: "影棚纯色背景，全身构图，姿势端正" },
];

export const PROMPT_PRESETS: Partial<Record<ProductImagePreset, { title: string; presets: PromptPreset[] }>> = {
  change_background: { title: "换成什么场景", presets: SCENES },
  change_scene: { title: "换成什么场景", presets: SCENES },
  scene_main: { title: "选一个场景", presets: SCENES },
  white_background: { title: "白底要求", presets: [
    { label: "保留自然投影", prompt: "纯白背景，保留商品底部自然投影" },
    { label: "纯白无投影", prompt: "纯白背景，不要投影" },
    { label: "轻微倒影", prompt: "纯白背景，带轻微倒影" },
    { label: "居中留白", prompt: "商品居中，四周留白均匀" },
  ] },
  model_image: { title: "模特风格", presets: MODELS },
  try_on: { title: "模特风格", presets: MODELS },
  change_model: { title: "换成什么样的模特", presets: MODELS },
};

/** 商品换色的常用颜色：点一下填进「目标颜色」。 */
export const COLOR_SWATCHES = [
  { label: "奶油白", value: "奶油白", hex: "#F3EBDD" },
  { label: "雾霾蓝", value: "雾霾蓝", hex: "#8FA3B8" },
  { label: "酒红", value: "哑光酒红色", hex: "#7A1F2B" },
  { label: "墨绿", value: "墨绿色", hex: "#24413A" },
  { label: "燕麦色", value: "燕麦色", hex: "#D8C6A6" },
  { label: "经典黑", value: "经典黑", hex: "#1B1B1D" },
] as const;
