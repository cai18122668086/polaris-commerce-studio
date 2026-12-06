"use client";

import { useState } from "react";
import { LoaderCircle } from "lucide-react";
import { RefreshCw, Trash2 } from "@/components/aurora/filled-icons";
import { CoverCard, CoverEmpty, CoverGrid, VideoSection, type CoverTone } from "@/components/video-shell/video-parts";
import type { EcomSummary, EcomVideoApi } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { cardStatus } from "@/features/ecom-video/rules";
import { useWaitClock } from "@/features/ecom-video/wait-clock";
import styles from "./ecom-video.module.css";

function when(value: string) {
  const time = new Date(value);
  const minutes = Math.round((Date.now() - time.getTime()) / 60000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} 小时前`;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(time.getMonth() + 1)}-${pad(time.getDate())} ${pad(time.getHours())}:${pad(time.getMinutes())}`;
}

const TONES: Record<string, CoverTone> = { ready: "ok", generating: "run", planning: "run", failed: "err" };
const PAGE = 12;

/** 创作页下面的「最近生成」（2026-12-06 视频工作台，原来是右栏生成历史）：竖版封面网格，默认只看当前功能做的，可以切到全部。
    title = 当前功能名；旧的手持讲解项目算在桌拍带货里。 */
export function RecentGrid({ items, loaded, failed, api, title, also = [], free, onOpen, onRemoved, onRetry }: {
  items: EcomSummary[]; loaded: boolean; failed: boolean; api: EcomVideoApi; title: string; also?: string[]; free: boolean;
  onOpen: (id: string) => void; onRemoved: () => void; onRetry: () => void;
}) {
  const [scope, setScope] = useState<"mine" | "all">("mine");
  const [more, setMore] = useState(false);
  const [removeError, setRemoveError] = useState("");
  // 生成中的卡片按等了多久换文案（线路繁忙时后端自动重试，可能要 5–10 分钟）
  const elapsedOf = useWaitClock("history", items.filter(item => item.status === "generating").map(item => item.id));
  const mine = items.filter(item => free ? item.mode === "single" : item.mode !== "single" && [title, ...also].includes(item.scenario_title));
  const list = scope === "mine" ? mine : items;
  const shown = more ? list : list.slice(0, PAGE);
  const remove = (item: EcomSummary) => {
    if (!window.confirm(`删除「${item.title}」？分镜图和视频会一起删除。`)) return;
    setRemoveError("");
    void api.remove(item.id).then(onRemoved).catch(reason => setRemoveError(`没有删掉：${failureText(reason)}`));
  };
  const scopeSwitch = <div className={styles.scope} role="group" aria-label="显示范围">
    <button type="button" aria-pressed={scope === "mine"} onClick={() => { setScope("mine"); setMore(false); }}>{title}<em>{mine.length}</em></button>
    <button type="button" aria-pressed={scope === "all"} onClick={() => { setScope("all"); setMore(false); }}>全部<em>{items.length}</em></button>
  </div>;

  return <VideoSection id="recent-heading" title="最近生成" note="生成中的可以先离开，好了回来接着看" action={items.length > 0 ? scopeSwitch : undefined}>
    {!loaded && <CoverEmpty><LoaderCircle size={20} className={styles.spin} /></CoverEmpty>}
    {loaded && failed && items.length === 0 && <CoverEmpty><p role="alert">生成记录没有读出来，作品不会丢。</p>
      <button type="button" onClick={onRetry}><RefreshCw size={14} />重新读取</button></CoverEmpty>}
    {loaded && !failed && list.length === 0 && <CoverEmpty>
      <p>{items.length ? `还没有用${title}做过视频。` : "还没有作品。"}生成之后会出现在这里，随时回来接着改。</p>
      {items.length > 0 && scope === "mine" && <button type="button" onClick={() => setScope("all")}>看全部 {items.length} 个</button>}
    </CoverEmpty>}
    {removeError && <p role="alert" className={`${styles.error} ${styles.recentError}`}>{removeError}</p>}
    {shown.length > 0 && <CoverGrid>{shown.map(item => {
      const { status, label, spinning } = cardStatus(item, elapsedOf(item.id));
      const kind = item.scenario_title || (item.mode === "benchmark" ? "对标复刻" : "电商视频");
      return <CoverCard key={item.id} cover={item.cover ? api.file(item.id, item.cover) : undefined} title={item.title}
        tone={TONES[status] ?? "wait"} label={label} spinning={spinning} onOpen={() => onOpen(item.id)}
        meta={<>{kind}{item.mode !== "single" && item.shot_count > 0 ? ` · ${item.shot_count} 镜` : ""}<time dateTime={item.updated_at}>{when(item.updated_at)}</time></>}
        extra={<button type="button" aria-label={`删除 ${item.title}`} onClick={() => remove(item)}><Trash2 size={14} /></button>} />;
    })}</CoverGrid>}
    {list.length > PAGE && <div className={styles.recentMore}><button type="button" className={styles.secondary} onClick={() => setMore(value => !value)}>
      {more ? "收起" : `展开全部 ${list.length} 个`}</button></div>}
  </VideoSection>;
}
