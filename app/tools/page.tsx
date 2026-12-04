"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { AppShell } from "@/components/app-shell";
import { AuroraIcon } from "@/components/aurora/aurora-icon";
import { FEATURE_REGISTRY } from "@/lib/feature-registry";
import { FEATURE_BRAND_IMAGES, brandImage } from "@/lib/brand-images";
import { HOT_FEATURE_IDS } from "@/lib/feature-priorities";
import { presentWorkflow, resolveRuntimeCapability, useRuntimeStatus } from "@/features/runtime/api/runtime";
import { useVideoStudioAccess } from "@/features/video-studio/access";
import styles from "./tools.module.css";

/** 全部工具（2026-12-04 墨夜极光，画布 t1）：按「要做的事」分组，每个工具一张原图→成品的效果图卡。 */
const TOOL_GROUPS = [
  { key: "suite", label: "套图", ids: ["domestic-main-image", "detail-pack", "amazon-visual-suite", "crossborder-detail"] },
  { key: "single", label: "单图", ids: ["change-background", "change-scene", "scene-main", "white-background", "change-color"] },
  { key: "model", label: "模特", ids: ["model-image", "try-on", "change-model", "model-pose-transfer"] },
  { key: "edit", label: "修图和创意", ids: ["local-edit", "one-click-replica", "reference-remix", "creative-image"] },
] as const;

const SHORT: Record<string, string> = {
  "domestic-main-image": "1 张主图 + 5 张轮播",
  "detail-pack": "卖点、细节、用法连成一套",
  "amazon-visual-suite": "21 张：主图、副图、A+",
  "crossborder-detail": "8 / 10 / 12 张跨境详情",
  "change-background": "保留商品，替换背景",
  "change-scene": "换到新的使用场景",
  "scene-main": "一键生成商业场景主图",
  "white-background": "符合平台规范的白底",
  "change-color": "保留纹理，换成目标色",
  "model-image": "一键生成模特展示",
  "try-on": "衣服自然穿到模特身上",
  "change-model": "换成目标人群的模特",
  "model-pose-transfer": "保留服装，换个姿势",
  "local-edit": "圈出来，说一句就能改",
  "one-click-replica": "照着同行参考做整套",
  "reference-remix": "照着一张参考图做同款",
  "creative-image": "卖点图、活动图批量出",
};

type GroupKey = (typeof TOOL_GROUPS)[number]["key"] | "video" | "all";

export default function ToolsPage() {
  const runtime = useRuntimeStatus();
  const videoAllowed = useVideoStudioAccess();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState<GroupKey>("all");
  const q = query.trim().toLocaleLowerCase();
  const matches = useMemo(() => new Set(FEATURE_REGISTRY.filter(feature =>
    [feature.title, feature.shortTitle, feature.description, SHORT[feature.id], ...feature.searchKeywords].join(" ").toLocaleLowerCase().includes(q),
  ).map(feature => feature.id)), [q]);
  const videos = [
    ...(videoAllowed ? [{ title: "视频创作", text: "数字人口播，文案到成片", href: "/video", image: "p-avatar", external: true }] : []),
    { title: "电商视频", text: "手持讲解、开箱、穿搭上身", href: "/ecom-video", image: "ev-hand", external: false },
  ].filter(video => !q || `${video.title}${video.text}视频`.toLocaleLowerCase().includes(q));
  const groups = TOOL_GROUPS.map(group => ({ ...group, features: group.ids.flatMap(id => FEATURE_REGISTRY.filter(feature => feature.id === id && matches.has(id))) }));
  const shown = groups.filter(group => (active === "all" || active === group.key) && group.features.length);
  const showVideo = (active === "all" || active === "video") && videos.length > 0;
  const total = groups.reduce((sum, group) => sum + group.features.length, 0) + videos.length;

  return <AppShell>
    <div className={styles.page}>
      <header className={styles.head}>
        <div><h1>全部工具</h1><p>{FEATURE_REGISTRY.length} 个出图工具，按你要做的事情分好了</p></div>
        <label className={styles.search}>
          <AuroraIcon name="search" size={20} />
          <input data-bare value={query} onChange={event => setQuery(event.target.value)} placeholder="搜工具，比如“白底”" aria-label="搜索工具" />
          {query && <button type="button" onClick={() => setQuery("")} aria-label="清空搜索"><AuroraIcon name="close" size={16} /></button>}
        </label>
      </header>
      <div className={styles.tabs} role="group" aria-label="工具分组">
        {([{ key: "all", label: "全部" }, ...TOOL_GROUPS, { key: "video", label: "视频" }] as { key: GroupKey; label: string }[]).map(tab =>
          <button key={tab.key} type="button" aria-pressed={active === tab.key} onClick={() => setActive(tab.key)}>{tab.label}</button>)}
      </div>
      {shown.map(group => <section key={group.key} className={styles.group} aria-labelledby={`tools-${group.key}`}>
        <h2 id={`tools-${group.key}`}>{group.label}<small>{group.features.length} 个</small></h2>
        <div className={styles.grid}>
          {group.features.map(feature => {
            const workflow = presentWorkflow(resolveRuntimeCapability(runtime.data, feature.runtimeCapability));
            return <Link key={feature.id} href={feature.route} className={styles.card} aria-label={`${feature.title}，立即制作`} aria-disabled={!workflow.canSubmit || undefined} tabIndex={workflow.canSubmit ? undefined : -1} title={workflow.canSubmit ? undefined : workflow.message} onClick={event => { if (!workflow.canSubmit) event.preventDefault(); }}>
              <span className={styles.pic}>
                <img src={FEATURE_BRAND_IMAGES[feature.id]} alt="" loading="lazy" decoding="async" width={1200} height={800} />
                {HOT_FEATURE_IDS.has(feature.id) && <em className={styles.tag}>热门</em>}
                {!workflow.canSubmit && !runtime.isPending && <em className={`${styles.tag} ${styles.off}`}>暂不可用</em>}
              </span>
              <span className={styles.body}><b>{feature.title}</b><small>{SHORT[feature.id] ?? feature.description}</small></span>
            </Link>;
          })}
        </div>
      </section>)}
      {showVideo && <section className={styles.group} aria-labelledby="tools-video">
        <h2 id="tools-video">视频<small>{videos.length} 个</small></h2>
        <div className={styles.grid}>
          {videos.map(video => {
            const body = <><span className={styles.pic}><img src={brandImage(video.image)} alt="" loading="lazy" decoding="async" width={1200} height={800} />{video.href === "/ecom-video" && <em className={styles.tag}>新</em>}</span><span className={styles.body}><b>{video.title}</b><small>{video.text}</small></span></>;
            return video.external
              ? <a key={video.title} href={video.href} target="_blank" rel="noopener noreferrer" className={styles.card}>{body}</a>
              : <Link key={video.title} href={video.href} className={styles.card}>{body}</Link>;
          })}
        </div>
      </section>}
      {total === 0 && <div className={styles.empty}><AuroraIcon name="search" size={28} /><b>没有找到匹配的工具</b><p>换个关键词试试，比如“背景”“模特”“主图”。</p><button type="button" onClick={() => { setQuery(""); setActive("all"); }}>查看全部工具</button></div>}
    </div>
  </AppShell>;
}
