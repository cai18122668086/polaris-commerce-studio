"use client";

import Link from "next/link";
import { LoaderCircle, Trash2, X } from "lucide-react";
import type { EcomSummary, EcomVideoApi } from "@/features/ecom-video/api";
import { ECOM_SECTIONS, localFeature, type EcomSection } from "./sections";
import styles from "./ecom-video.module.css";

/** 左栏：功能清单，按 sections.ts 分组渲染。 */
export function FunctionRail({ active, available, onPick }: { active: string; available: (feature: string) => boolean; onPick: (feature: string, route: string) => void }) {
  const sections: EcomSection[] = ECOM_SECTIONS.map(section => ({
    ...section,
    items: section.items.filter(item => { const feature = localFeature(item.route); return feature === null || available(feature); }),
  })).filter(section => section.items.length > 0);
  return <nav className={styles.functions} aria-label="电商视频功能">
    {sections.map(section => <section key={section.id}>
      <h2>{section.title}<small>{section.tagline}</small></h2>
      <ul>{section.items.map(item => {
        const feature = localFeature(item.route);
        const body = <><strong>{item.title}{item.soon && <em>即将上线</em>}</strong><span>{item.summary}</span></>;
        if (item.soon) return <li key={item.id}><span className={styles.fnItem} aria-disabled="true">{body}</span></li>;
        if (feature === null) return <li key={item.id}><Link href={item.route} className={styles.fnItem}>{body}</Link></li>;
        return <li key={item.id}><a href={item.route} className={styles.fnItem} aria-current={feature === active ? "page" : undefined}
          onClick={event => { if (event.metaKey || event.ctrlKey || event.shiftKey) return; event.preventDefault(); onPick(feature, item.route); }}>{body}</a></li>;
      })}</ul>
    </section>)}
  </nav>;
}

const STATUS: Record<string, string> = { planning: "规划中", planned: "待生成", generating: "生成中", ready: "已出片", failed: "有失败" };

function when(value: string) {
  const time = new Date(value);
  const minutes = Math.round((Date.now() - time.getTime()) / 60000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} 小时前`;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(time.getMonth() + 1)}-${pad(time.getDate())} ${pad(time.getHours())}:${pad(time.getMinutes())}`;
}

/** 右栏：生成历史（卡片：封面、标题、状态、时间；点开进入项目）。 */
export function HistoryPanel({ items, loaded, api, open, onClose, onOpen, onRemoved }: {
  items: EcomSummary[]; loaded: boolean; api: EcomVideoApi; open: boolean; onClose: () => void; onOpen: (id: string) => void; onRemoved: () => void;
}) {
  return <>
    {open && <div className={styles.scrim} onClick={onClose} aria-hidden="true" />}
    <aside className={styles.history} data-open={open || undefined} aria-label="生成历史">
      <header><h2>生成历史</h2><button type="button" className={`${styles.iconButton} ${styles.drawerClose}`} aria-label="收起生成历史" onClick={onClose}><X size={16} /></button></header>
      {!loaded && <div className={styles.historyEmpty}><LoaderCircle size={18} className={styles.spin} /></div>}
      {loaded && items.length === 0 && <p className={styles.historyEmpty}>还没有作品。生成之后会出现在这里，随时回来接着改。</p>}
      <ul className={styles.cards}>{items.map(item => {
        const status = item.status ?? (item.final_status === "ready" ? "ready" : item.plan_status);
        const clips = item.clips_ready ?? 0;
        const label = status === "planned" && clips > 0 ? `已出 ${clips}/${item.shot_count} 段` : STATUS[status] ?? "";
        return <li key={item.id} className={styles.card}>
          <button type="button" onClick={() => onOpen(item.id)}>
            {item.cover ? <img src={api.file(item.id, item.cover)} alt="" /> : <span className={styles.cardBlank} />}
            <span className={styles.cardText}>
              <strong>{item.title}</strong>
              <span>{item.scenario_title || (item.mode === "benchmark" ? "对标复刻" : "电商视频")}{item.mode !== "single" && item.shot_count > 0 ? ` · ${item.shot_count} 镜` : ""}</span>
              <span className={styles.cardStatus} data-status={status}>{status === "generating" || status === "planning" ? <LoaderCircle size={11} className={styles.spin} /> : null}{label}<time dateTime={item.updated_at}>{when(item.updated_at)}</time></span>
            </span>
          </button>
          <button type="button" className={styles.iconButton} aria-label={`删除 ${item.title}`} onClick={() => { if (window.confirm(`删除「${item.title}」？分镜图和视频会一起删除。`)) void api.remove(item.id).then(onRemoved).catch(() => undefined); }}><Trash2 size={13} /></button>
        </li>;
      })}</ul>
    </aside>
  </>;
}
