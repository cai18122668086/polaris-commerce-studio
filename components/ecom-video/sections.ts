/* 电商视频生成 · 左栏功能清单（配置）。
   四块：电商视频、爆款复刻、自由创作、无限画布。页面按这里分组渲染；条目的 route 是站内地址：
   - 「/ecom-video?f=…」在本页内切换创作框（f = 功能 id：desk 桌拍带货、koubo 口播带货、wear 穿搭上身、free 自由创作；
     电商视频的功能以后端 catalog.features 为准，没开的自动隐藏）。手持讲解、功能演示、开箱三个入口 12-04 合成了桌拍带货：
     旧地址 ?f=handheld / demo / unbox 都打开桌拍带货（LEGACY_FEATURES），旧的手持讲解项目照常打开、续做；
   - 其他地址是独立页面（爆款复刻、画布由各自的线实现）。
   soon = 还没上线：显示「即将上线」，不能点。爆款复刻这次不上线，左栏固定「即将上线」，
   直达地址 /ecom-video/reference 由后端开关（reference_enabled）决定开不开；无限画布的左栏状态认 canvas_enabled。 */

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

/** 已开放的电商视频功能（id 与 catalog.features 一致）：桌拍带货、口播带货、穿搭上身。走同一条流程，只换规则和文案。 */
export const DESK_FEATURE = "desk";
/** 手持讲解：已合进桌拍带货，只剩旧项目（catalog 里 legacy）。 */
export const HANDHELD_FEATURE = "handheld";
export const KOUBO_FEATURE = "koubo";
export const WEAR_FEATURE = "wear";
export const FREE_FEATURE = "free";
/** 无限画布在左栏的条目 id：开没开放认后端目录的 canvas_enabled，没开时显示「即将上线」。 */
export const CANVAS_ITEM = "canvas";

const local = (id: string, title: string, summary: string, soon = false): EcomSectionItem => ({
  id, title, summary, route: `${CREATE_ROUTE}?f=${id}`, ...(soon ? { soon: true } : {}),
});

export const ECOM_SECTIONS: EcomSection[] = [
  {
    id: "ecom",
    title: "电商视频",
    tagline: "给商品图和卖点，拿走一条能发的视频",
    items: [
      local(DESK_FEATURE, "桌拍带货", "不露脸，两只手在桌上上手、演示、开箱"),
      local(KOUBO_FEATURE, "口播带货", "人出镜，拿着商品对镜头讲"),
      local(WEAR_FEATURE, "穿搭上身", "衣服鞋子穿上身展示"),
    ],
  },
  {
    id: "reference",
    title: "爆款复刻",
    tagline: "看中一条视频，照着做",
    items: [
      { id: "remake", title: "爆款复刻", summary: "给一条对标视频，换成你的商品", route: "/ecom-video/reference", soon: true },
    ],
  },
  {
    id: "free",
    title: "自由创作",
    tagline: "直接用视频模型",
    items: [
      local(FREE_FEATURE, "自由创作", "一张图加一句描述，出一段视频"),
    ],
  },
  {
    id: "canvas",
    title: "无限画布",
    tagline: "自己控制每一步",
    items: [
      { id: CANVAS_ITEM, title: "我的画布", summary: "连节点搭流程，自己选模型", route: "/ecom-video/canvas" },
    ],
  },
];

/** 合进桌拍带货的旧入口：地址栏里是它们时打开桌拍带货。 */
export const LEGACY_FEATURES: Record<string, string> = { handheld: DESK_FEATURE, demo: DESK_FEATURE, unbox: DESK_FEATURE };
export const currentFeature = (id: string) => LEGACY_FEATURES[id] ?? id;

/** 本页内切换的条目：返回 f 的值；独立页面返回 null。 */
export function localFeature(route: string): string | null {
  const [path, query = ""] = route.split("?");
  if (path !== CREATE_ROUTE) return null;
  return new URLSearchParams(query).get("f");
}

/** 「即将上线」的本页条目：左栏照常显示（不可点），不受 catalog 开关影响。 */
export const SOON_FEATURES: string[] = ECOM_SECTIONS.flatMap(section => section.items)
  .filter(item => item.soon).map(item => localFeature(item.route)).filter((id): id is string => id !== null);

/** 数字人口播板块（口播带货场景的跳转目标）。 */
export const DIGITAL_HUMAN_ROUTE = "/video-studio";
