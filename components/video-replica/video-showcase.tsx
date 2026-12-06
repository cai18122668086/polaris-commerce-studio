"use client";

import { ArrowRight, Play, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { REPLICA_HOME } from "@/features/video-replica/routes";
import { mediaUrl } from "@/lib/api/base-url";
import { brandImage } from "@/lib/brand-images";
import { FunctionCards, GroupLabel, VideoPageHead, type VideoFunction } from "@/components/video-shell/video-parts";
import styles from "./video-showcase.module.css";

const filters = ["全部", "数字人口播", "电商视频", "视频复刻"] as const;
type Filter = (typeof filters)[number];
export type ShowcaseAsset = {
  id: string;
  duration_seconds: number;
  width: number;
  height: number;
  version: string;
};
type Clip = ShowcaseAsset & { label: "原片" | "成片" };
type VideoCase = { category: Exclude<Filter, "全部">; title: string; clips: Clip[] };

const ecomFunctions: VideoFunction[] = [
  { title: "桌拍带货", summary: "不露脸，两只手在桌上演示、开箱", href: "/ecom-video?f=desk", icon: "bag", image: brandImage("v-f-desk"), tag: "热门" },
  { title: "口播带货", summary: "人出镜，拿着商品对镜头讲", href: "/ecom-video?f=koubo", icon: "mic", image: brandImage("v-f-koubo") },
  { title: "穿搭上身", summary: "衣服鞋子穿上身走两步", href: "/ecom-video?f=wear", icon: "shirt", image: brandImage("v-f-wear") },
];
const moreFunctions: VideoFunction[] = [
  { title: "数字人口播", summary: "写文案 → 选形象声音 → 批量剪", href: "/video-studio", icon: "robot", image: brandImage("v-f-avatar") },
  { title: "视频复刻", summary: "照着爆款原片拍同款", href: REPLICA_HOME, icon: "redo", image: brandImage("v-f-replica"), tag: "新" },
  { title: "自由创作", summary: "一张图加一句话出视频", href: "/ecom-video?f=free", icon: "magic", image: brandImage("v-f-free") },
  { title: "无限画布", summary: "连节点搭流程，自己选模型", href: "/ecom-video/canvas", icon: "node", image: brandImage("v-f-canvas") },
];

function clipUrl(asset: Clip, extension: "webp" | "mp4") {
  return mediaUrl(`/video-showcase/${asset.id}.${extension}?v=${asset.version}`);
}

function duration(seconds: number) {
  const rounded = Math.round(seconds);
  return `${Math.floor(rounded / 60)}:${String(rounded % 60).padStart(2, "0")}`;
}

function CaseCard({ item, onOpen }: { item: VideoCase; onOpen: () => void }) {
  const paired = item.clips.length > 1;
  return <article className={styles.caseCard} data-paired={paired || undefined}>
    <button className={styles.caseButton} type="button" onClick={onOpen}
      aria-label={(paired ? "对比播放" : "播放") + item.title}>
      <span className={styles.frames}>
        {item.clips.map(asset => <span key={asset.id} className={styles.frameInset}>
          <span className={styles.cover}>
            <img src={clipUrl(asset, "webp")} alt="" width={asset.width} height={asset.height} loading="lazy" />
            {paired ? <span className={styles.frameLabel}>{asset.label}</span>
              : <span className={styles.mediaStatus}>
                <span className={styles.play}><Play size={16} fill="currentColor" aria-hidden="true" /></span>
                <span className={styles.duration}>{duration(asset.duration_seconds)}</span>
              </span>}
          </span>
        </span>)}
      </span>
      <span className={styles.caseFooter}>
        <strong>{item.title}</strong>
        {paired && <span className={styles.action}>对比播放 <ArrowRight size={17} aria-hidden="true" /></span>}
      </span>
    </button>
  </article>;
}

function CaseDialog({ selected, onClose }: { selected: VideoCase; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const paired = selected.clips.length > 1;
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => { if (node?.open) node.close(); };
  }, []);
  return <dialog className={styles.dialog} data-paired={paired || undefined} ref={dialog} onClose={onClose} aria-labelledby="case-title">
    <header className={styles.dialogHeader}>
      <h2 id="case-title">{selected.title}</h2>
      <button type="button" className={styles.close} onClick={() => dialog.current?.close()} aria-label="关闭案例">
        <X size={20} aria-hidden="true" />
      </button>
    </header>
    <div className={styles.players}>{selected.clips.map(asset => <figure key={asset.id}>
      {paired && <figcaption>{asset.label}</figcaption>}
      <video controls playsInline autoPlay={!paired} preload="metadata" width={asset.width} height={asset.height}
        poster={clipUrl(asset, "webp")} src={clipUrl(asset, "mp4")} aria-label={paired ? asset.label : selected.title} />
    </figure>)}</div>
  </dialog>;
}

export function VideoShowcase({ assets }: { assets: ShowcaseAsset[] }) {
  const [filter, setFilter] = useState<Filter>("全部");
  const [selected, setSelected] = useState<VideoCase | null>(null);
  function clip(id: string, label: Clip["label"] = "成片"): Clip {
    const asset = assets.find(item => item.id === id);
    if (!asset) throw new Error("Missing showcase asset: " + id);
    return { ...asset, label };
  }
  const cases: VideoCase[] = [
    { category: "数字人口播", title: "二手车出险记录讲解", clips: [clip("avatar-presenter")] },
    { category: "电商视频", title: "穿搭上身", clips: [clip("ecommerce-try-on")] },
    { category: "视频复刻", title: "人物动作复刻", clips: [clip("replica-reference", "原片"), clip("replica-edit")] },
  ];

  return <div className={styles.page}>
    <div className={styles.hub}>
      <VideoPageHead title="视频创作" description="电商带货、数字人口播、爆款复刻，选一个开始。生成都在后台跑，可以同时做几条。" />
      <GroupLabel title="电商视频" note="给商品图和卖点，拿走一条能发的视频" />
      <FunctionCards items={ecomFunctions} />
      <GroupLabel title="更多创作" note="口播、复刻、自由发挥" />
      <FunctionCards items={moreFunctions} wide />
      <section className={styles.gallery} aria-labelledby="showcase-heading">
        <header className={styles.galleryHeader}><h2 id="showcase-heading">作品案例</h2><span className={styles.galleryNote}>都是站内功能做的</span>
          <div className={styles.filters} role="group" aria-label="案例筛选">
          {filters.map(item => <button type="button" key={item} aria-pressed={item === filter}
            onClick={() => setFilter(item)}>{item}</button>)}
        </div></header>
        <div className={styles.caseGrid}>{cases.filter(item => filter === "全部" || filter === item.category).map(item =>
          <CaseCard key={item.category} item={item} onOpen={() => setSelected(item)} />)}</div>
      </section>
    </div>
    {selected && <CaseDialog key={selected.category} selected={selected} onClose={() => setSelected(null)} />}
  </div>;
}
