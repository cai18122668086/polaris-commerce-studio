import { getFeatureById } from "./feature-registry";
import { FEATURE_BRAND_IMAGES } from "./brand-images";

function route(featureId: string) {
  const feature = getFeatureById(featureId);
  if (!feature) throw new Error(`Missing primary creation feature: ${featureId}`);
  return feature.route;
}

/** Shared wayfinding for the homepage, desktop navigation and mobile navigation. */
export const PRIMARY_CREATION_ENTRIES = [
  {
    id: "one-click-replica", label: "一键复刻", href: route("one-click-replica"),
    question: "有同行参考，想做自己的套图？", description: "借鉴参考图的构图与风格，换成自己的好商品。",
    input: "商品原图 + 参考链接 / 图片", output: "自己的商品套图", action: "开始复刻",
    image: FEATURE_BRAND_IMAGES["one-click-replica"], tag: "优先体验",
  },
  {
    id: "domestic-main-image", label: "主图套图", href: "/create?goal=main",
    question: "准备上新，先把第一眼做好？", description: "围绕商品卖点，制作搜索主图与连续轮播图。",
    input: "商品原图 + 核心卖点", output: "按国内或跨境市场选择套图", action: "选择市场，制作主图",
    image: FEATURE_BRAND_IMAGES["domestic-main-image"], tag: "上新必备",
  },
  {
    id: "detail-pack", label: "详情图套图", href: "/create?goal=detail",
    question: "想把卖点和细节一次讲清？", description: "把商品信息组织成完整、连贯的详情页视觉。",
    input: "商品素材 + 商品信息", output: "国内详情 / 跨境详情 / 亚马逊 A+", action: "选择市场，制作详情",
    image: FEATURE_BRAND_IMAGES["detail-pack"], tag: "讲清卖点",
  },
  {
    id: "inspiration", label: "灵感专区", href: "/inspiration",
    question: "还没方向，想先看看好图？", description: "按品类找案例，查看创作指令，带着灵感做同款。",
    input: "挑选喜欢的案例", output: "参考指令 + 同款创作入口", action: "去找灵感",
    image: FEATURE_BRAND_IMAGES.inspiration, tag: "新手友好",
  },
] as const;

export const FEATURE_THUMBNAILS: Readonly<Record<string, string>> = FEATURE_BRAND_IMAGES;
