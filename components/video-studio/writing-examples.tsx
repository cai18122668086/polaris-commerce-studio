"use client";

import { brandImage } from "@/lib/brand-images";
import { VideoSection } from "@/components/video-shell/video-parts";
import css from "./writing-examples.module.css";

/** 写文案页右边：写出来大概是什么样（示例，2026-12-06）。真实结果出来后换成结果页。 */
const EXAMPLES = [
  { platform: "抖音", title: "办公室常备的一杯酸甜，我回购第三盒了", body: "上班到下午三点就想喝点酸甜的。这盒冻干柠檬蜂蜜茶，一袋就是一杯，柠檬是整片冻干的，泡开看得见果肉……", meta: "128 字 · 约 38 秒", ref: "v-s-desk3", refNote: "参考：开头说场景 → 亲测 → 算账" },
  { platform: "抖音", title: "冷水也能冲开的柠檬茶，真的不骗你", body: "很多冻干柠檬茶要热水才化得开，这个我专门拿冷水试了，摇两下就开了，夏天直接加冰……", meta: "116 字 · 约 35 秒", ref: "v2-s-desk4", refNote: "参考：先抛疑问 → 当场演示" },
  { platform: "小红书", title: "工位抽屉里的快乐小袋子", body: "同事问我天天喝的是什么，就是这个冻干柠檬蜂蜜茶，十袋一盒，放抽屉刚好……", meta: "146 字 · 约 44 秒", ref: "v-s-koubo1", refNote: "参考：同事问 → 种草清单" },
];

export function WritingExamples() {
  return <VideoSection id="writing-examples" title="写出来是这样的" note="示例。每条都照着一条点赞高的同类视频写，内容只用你填的">
    <ul className={css.list}>{EXAMPLES.map(item => <li key={item.title} className={css.card}>
      <span className={css.platform}>{item.platform}</span>
      <b>{item.title}</b>
      <p>{item.body}</p>
      <div className={css.meta}><span>{item.meta}</span><span>含标题、发布正文、口播稿</span></div>
      <div className={css.ref}><img src={brandImage(item.ref)} alt="" loading="lazy" />{item.refNote}</div>
    </li>)}</ul>
    <ol className={css.flow}>
      <li><b>1</b>找同类爆款</li><li><b>2</b>拆开头、节奏、结尾</li><li><b>3</b>按你的信息写几条</li><li><b>4</b>挑几条去做口播</li>
    </ol>
  </VideoSection>;
}
