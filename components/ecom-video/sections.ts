/* 电商视频生成 · 左栏功能清单（配置）。
   页面按这里分组渲染；条目的 route 是站内地址：
   - 「/ecom-video?f=…」在本页内切换创作框（f = free 或场景 id，场景 id 与
     backend/app/data/ecom_video_scenarios.json 一致，后端目录里没有的场景自动隐藏）；
   - 其他地址是独立页面（对标、画布由各自的线实现，集成时总控在这里加条目）。
   soon = 还没上线：显示但不能点。 */

export type EcomSectionItem = {
  id: string;
  title: string;
  summary: string;
  route: string;
  soon?: boolean;
};

export type EcomSection = {
  id: string;
  title: string;
  /** 分组下面的一句话，说明这一组是干什么的 */
  tagline: string;
  items: EcomSectionItem[];
};

export const CREATE_ROUTE = "/ecom-video";

/** 「在画布中打开」接口（POST /projects/{id}/canvas）由总控集成时实现，接好后改成 true。 */
export const OPEN_IN_CANVAS_READY = false;

const scene = (id: string, title: string, summary: string): EcomSectionItem => ({
  id, title, summary, route: `${CREATE_ROUTE}?f=${id}`,
});

export const ECOM_SECTIONS: EcomSection[] = [
  {
    id: "create",
    title: "做一条视频",
    tagline: "放入商品，说想怎么拍",
    items: [
      { id: "free", title: "自由创作", summary: "一张图加一句描述，直接出一条视频", route: `${CREATE_ROUTE}?f=free` },
      scene("koubo", "口播带货", "主播式讲解，出画面脚本和口播文案"),
      scene("promo", "促销转化", "大促上新，节奏快、留足促销信息位"),
      scene("zhongcao", "场景种草", "从生活场景切入，自然带出商品"),
      scene("pain", "痛点解决", "先呈现麻烦，再看商品怎么解决"),
      scene("demo", "功能演示", "一个动作讲清怎么用、用完什么样"),
      scene("showcase", "商品展示", "揭幕、微距扫光、多角度定妆"),
      scene("selling_point", "卖点广告", "一镜一个卖点，讲清最关心的几处"),
      scene("creative_ad", "创意广告", "用一个视觉创意放大一个卖点"),
      scene("concept", "创意概念", "意象和氛围表达调性，最后揭晓商品"),
    ],
  },
  {
    id: "reference",
    title: "对标做同款",
    tagline: "看中一条视频，照着做",
    items: [
      { id: "remake", title: "爆款复刻", summary: "对标视频加商品图，拆解后换成你的商品", route: "/ecom-video/reference" },
    ],
  },
  {
    id: "canvas",
    title: "无限画布",
    tagline: "节点连线，自由搭工作流",
    items: [
      { id: "canvas", title: "我的画布", summary: "文本、图片、视频节点，上游连线即参考", route: "/ecom-video/canvas" },
    ],
  },
  {
    id: "edit",
    title: "修改视频",
    tagline: "已有的视频，再加工",
    items: [
      { id: "upscale", title: "高清放大", summary: "把成片放大到更高清晰度", route: "/ecom-video/edit/upscale", soon: true },
      { id: "erase", title: "字幕擦除", summary: "去掉画面里烧录的字幕", route: "/ecom-video/edit/erase", soon: true },
    ],
  },
];

/** 本页内切换的条目：返回 f 的值；独立页面返回 null。 */
export function localFeature(route: string): string | null {
  const [path, query = ""] = route.split("?");
  if (path !== CREATE_ROUTE) return null;
  return new URLSearchParams(query).get("f");
}

/** 数字人口播板块（口播带货场景的跳转目标）。 */
export const DIGITAL_HUMAN_ROUTE = "/video-studio";
