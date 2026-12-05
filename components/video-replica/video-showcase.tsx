"use client";

import Link from "next/link";
import { ArrowLeft, ArrowRight, Layers, Mic, Play, ShoppingBag, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { REPLICA_HOME } from "@/features/video-replica/routes";
import { mediaUrl } from "@/lib/api/base-url";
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

const entries = [
  {
    title: "数字人口播", summary: "从文案到带字幕的口播成片",
    href: "/video-studio", action: "进入口播创作", icon: Mic,
  },
  {
    title: "电商视频生成", summary: "制作桌拍、带货和穿搭视频",
    href: "/ecom-video", action: "进入电商视频", icon: ShoppingBag,
  },
  {
    title: "视频复刻", summary: "从参考视频开始，按需改画面",
    href: REPLICA_HOME, action: "进入视频复刻", icon: Layers,
  },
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

  return <main className={styles.page}>
    <header className={styles.header}>
      <Link href="/" className={styles.back}><ArrowLeft size={18} aria-hidden="true" /> 返回首页</Link>
      <span className={styles.brand}>极光商绘</span>
    </header>
    <div className={styles.hub}>
      <h1 className={styles.title}>视频创作</h1>
      <nav className={styles.entries} aria-label="创作入口">
        {entries.map(({ title, summary, href, action, icon: Icon }) => <Link key={href} href={href}
          className={styles.entry} aria-label={action}>
          <span className={styles.entryIcon}><Icon size={34} strokeWidth={1.65} aria-hidden="true" /></span>
          <span className={styles.entryCopy}>
            <strong>{title}</strong><span className={styles.entrySummary}>{summary}</span>
            <span className={styles.action}>{action} <ArrowRight size={17} aria-hidden="true" /></span>
          </span>
        </Link>)}
      </nav>
      <section className={styles.gallery} aria-labelledby="showcase-heading">
        <header className={styles.galleryHeader}><h2 id="showcase-heading">作品案例</h2>
          <div className={styles.filters} role="group" aria-label="案例筛选">
          {filters.map(item => <button type="button" key={item} aria-pressed={item === filter}
            onClick={() => setFilter(item)}>{item}</button>)}
        </div></header>
        <div className={styles.caseGrid}>{cases.filter(item => filter === "全部" || filter === item.category).map(item =>
          <CaseCard key={item.category} item={item} onOpen={() => setSelected(item)} />)}</div>
      </section>
    </div>
    {selected && <CaseDialog key={selected.category} selected={selected} onClose={() => setSelected(null)} />}
  </main>;
}
