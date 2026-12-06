import { withBasePath } from "@/lib/base-path";
import { brandImage } from "@/lib/brand-images";
import type { VideoSample } from "@/components/video-shell/video-parts";
import { TALK_SILENT_SECONDS, type TalkCta, type TalkGender, type TalkNarration, type TalkTitleBar } from "@/features/ecom-video/rules";
import { DESK_FEATURE, FREE_FEATURE, KOUBO_FEATURE, WEAR_FEATURE } from "./sections";

/** 创作页下面的样片（2026-12-06 视频工作台）。「做同款」只带参数：时长、音色、标题条、配音、出镜性别、下单引导；
    自由创作带画幅、时长、声音。样片里的商品、文案不带，用户换成自己的图和卖点。
    voice 按音色名里的关键词去当前音色库里找，找不到就不换。封面是品牌示意图（public/brand/v-s-*.webp）。 */
export type EcomSampleParams = {
  seconds?: number; voice?: string; titleBar?: TalkTitleBar; narration?: TalkNarration; gender?: TalkGender; cta?: TalkCta;
  aspect?: string; audio?: boolean;
};
export type EcomSample = VideoSample & { params: EcomSampleParams };

/**
 * 已经用站内功能真实生成过的样片（public/ecom-samples/{id}.mp4 + {id}.webp 首帧封面）。
 * 来源（dev 项目号、模型、参数）记在 assets/ecom-samples/sources.json；没在这里的样片只显示品牌示意图。
 */
/** 值是成片实际时长（卡片右上角显示它，不用规划时长）。 */
const REAL_SAMPLES: Record<string, string> = {
  desk1: "00:22", desk2: "00:20", desk3: "00:19", desk4: "00:34",
  koubo1: "00:27", koubo2: "00:19", koubo3: "00:29", koubo4: "00:30",
  wear1: "00:22", wear2: "00:29", wear3: "00:29", wear4: "00:29",
  free1: "00:10", free2: "00:15", free3: "00:20", free4: "00:10",
};

const sample = (id: string, title: string, duration: string, notes: [string, string][], params: EcomSampleParams): EcomSample => ({
  id, title, duration: REAL_SAMPLES[id] ?? duration, notes: notes.map(([icon, text]) => ({ icon, text })), params,
  ...(REAL_SAMPLES[id]
    ? { cover: withBasePath(`/ecom-samples/${id}.webp`), video: withBasePath(`/ecom-samples/${id}.mp4`) }
    : { cover: brandImage(id.endsWith("4") ? `v2-s-${id}` : `v-s-${id}`) }),
});

const silent = `00:${String(TALK_SILENT_SECONDS).padStart(2, "0")}`;

export const ECOM_SAMPLES: Record<string, EcomSample[]> = {
  [DESK_FEATURE]: [
    sample("desk1", "耳机开箱：礼盒里的抹茶绿", "00:35", [["clapper", "22 秒 · 加标题条"], ["mic", "直爽少年男声"], ["bag", "适合数码、礼盒类"]], { voice: "直爽少年男声", titleBar: "on" }),
    sample("desk2", "猫粮：拉开袋口，端一碗颗粒", "00:35", [["clapper", "20 秒 · 不加标题条"], ["mic", "亲切女声"], ["bag", "适合食品、宠物用品"]], { voice: "亲切女声", titleBar: "off" }),
    sample("desk3", "精华液上手：质地特写", "00:35", [["clapper", "19 秒 · 加标题条"], ["mic", "温暖女声"], ["bag", "适合美妆、个护"]], { voice: "温暖女声", titleBar: "on" }),
    sample("desk4", "冻干柠檬茶：冷水一冲就开", "00:35", [["clapper", "34 秒 · 加标题条"], ["mic", "温暖女声"], ["bag", "适合饮品冲调"]], { voice: "温暖女声", titleBar: "on" }),
  ],
  [KOUBO_FEATURE]: [
    sample("koubo1", "精华液：坐在桌前讲质地", "00:28", [["clapper", "约 28 秒"], ["mic", "温暖女声"], ["user", "女 · 不带下单引导"]], { seconds: 28, voice: "温暖女声", gender: "female", cta: "off" }),
    sample("koubo2", "耳机：拿在手上讲耳罩", "00:18", [["clapper", "18 秒"], ["mic", "温和男声"], ["user", "男 · 结尾引导下单"]], { seconds: 18, voice: "温和男声", gender: "male", cta: "on" }),
    sample("koubo3", "猫粮：抓一把颗粒给你看", "00:28", [["clapper", "约 28 秒"], ["mic", "亲切女声"], ["user", "女 · 结尾引导下单"]], { seconds: 28, voice: "亲切女声", gender: "female", cta: "on" }),
    sample("koubo4", "保温杯：讲讲磨砂杯身", "00:28", [["clapper", "约 28 秒"], ["mic", "温和男声"], ["user", "男 · 不带下单引导"]], { seconds: 28, voice: "温和男声", gender: "male", cta: "off" }),
  ],
  [WEAR_FEATURE]: [
    sample("wear1", "运动外套：迎面走过来", silent, [["clapper", `约 ${TALK_SILENT_SECONDS} 秒 · 不加配音`], ["user", "女模特"], ["shirt", "外套 · 全身"]], { narration: "off", gender: "female" }),
    sample("wear2", "缎面裙：摸摸面料看垂感", "00:30", [["clapper", "约 30 秒 · 加配音"], ["mic", "温暖女声"], ["shirt", "裙装 · 全身"]], { narration: "on", voice: "温暖女声", gender: "female" }),
    sample("wear3", "印花 T 恤：林荫道上看版型", "00:30", [["clapper", "约 30 秒 · 加配音"], ["mic", "直爽少年男声"], ["shirt", "男装 · 全身"]], { narration: "on", voice: "直爽少年男声", gender: "male" }),
    sample("wear4", "百褶长裙：走两步看垂感", "00:30", [["clapper", "约 30 秒 · 加配音"], ["mic", "亲切女声"], ["shirt", "裙装 · 全身"]], { narration: "on", voice: "亲切女声", gender: "female" }),
  ],
  [FREE_FEATURE]: [
    sample("free1", "橘猫在窗台伸懒腰", "00:10", [["magic", "时长 10 秒"], ["image", "竖屏 9:16"], ["mic", "带声音"]], { aspect: "9:16", seconds: 10, audio: true }),
    sample("free2", "雨夜霓虹，共撑一把伞", "00:15", [["magic", "时长 15 秒"], ["image", "竖屏 9:16"], ["mic", "带声音"]], { aspect: "9:16", seconds: 15, audio: true }),
    sample("free3", "雪山公路，航拍跟车", "00:20", [["magic", "时长 20 秒"], ["image", "竖屏 9:16"], ["mic", "不带声音"]], { aspect: "9:16", seconds: 20, audio: false }),
    sample("free4", "清晨窗台，光慢慢移过来", "00:10", [["magic", "时长 10 秒"], ["image", "竖屏 9:16"], ["mic", "带声音"]], { aspect: "9:16", seconds: 10, audio: true }),
  ],
};

/** 做同款之后在创作框下面说一句改了什么。 */
export const sampleNote = (title: string, applied: string[]) =>
  applied.length ? `已按「${title}」设好：${applied.join("、")}。换成你自己的图和内容就能生成。` : `「${title}」的设置和现在一样，换成你自己的图和内容就能生成。`;
