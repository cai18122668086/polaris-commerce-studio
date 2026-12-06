"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { AuroraIcon } from "@/components/aurora/aurora-icon";
import styles from "./video-parts.module.css";

/** 视频工作台的公用块（design/DESIGN.md「视频工作台」）：区块标题、样片卡（做同款）、竖版封面网格。 */
export function VideoSection({ title, note, action, children, id }: { title: string; note?: string; action?: ReactNode; children: ReactNode; id?: string }) {
  return <section className={styles.section} aria-labelledby={id}>
    <header className={styles.sectionHead}><h2 id={id}>{title}</h2>{note && <span>{note}</span>}{action && <div className={styles.sectionAction}>{action}</div>}</header>
    {children}
  </section>;
}

export type VideoSample = { id: string; title: string; cover: string; duration: string; notes: { icon: string; text: string }[] };

/** 样片：封面 + 标题 + 三条做法 + 「做同款」。做同款只带参数（时长、音色等），不带样片里的商品和文字。 */
export function SampleCards<T extends VideoSample>({ items, onUse }: { items: T[]; onUse: (item: T) => void }) {
  return <div className={styles.samples}>{items.map(item => <article key={item.id} className={styles.sample}>
    <div className={styles.sampleCover}><img src={item.cover} alt="" loading="lazy" /><span className={styles.duration}>{item.duration}</span></div>
    <div className={styles.sampleBody}>
      <b>{item.title}</b>
      <ul>{item.notes.map(note => <li key={note.text}><AuroraIcon name={note.icon} size={16} />{note.text}</li>)}</ul>
      <button type="button" className={styles.same} onClick={() => onUse(item)}><AuroraIcon name="redo" size={18} />做同款</button>
    </div>
  </article>)}</div>;
}

export type CoverTone = "ok" | "run" | "wait" | "err";

/** 竖版封面卡：左上角状态，右下角时长；生成中蒙一层浅灰。删除等操作放在 extra 里（悬停出现）。 */
export function CoverCard({ cover, title, meta, tone, label, spinning, duration, wide, onOpen, extra }: {
  cover?: string; title: string; meta?: ReactNode; tone?: CoverTone; label?: ReactNode; spinning?: boolean; duration?: string; wide?: boolean;
  onOpen: () => void; extra?: ReactNode;
}) {
  return <li className={styles.cover}>
    <button type="button" className={styles.coverButton} onClick={onOpen}>
      <span className={styles.coverImage} data-wide={wide || undefined}>
        {cover ? <img src={cover} alt="" loading="lazy" /> : <span className={styles.coverBlank}><AuroraIcon name="film" size={28} /></span>}
        {tone === "run" && <span className={styles.shade} />}
        {label && <span className={styles.tag} data-tone={tone}>{spinning && <span className={styles.dotSpin} />}{label}</span>}
        {duration && <span className={styles.duration}>{duration}</span>}
      </span>
      <b className={styles.coverTitle}>{title}</b>
      {meta && <span className={styles.coverMeta}>{meta}</span>}
    </button>
    {extra && <div className={styles.coverExtra}>{extra}</div>}
  </li>;
}

export function CoverGrid({ children, columns = 6 }: { children: ReactNode; columns?: 4 | 5 | 6 }) {
  return <ul className={styles.grid} data-cols={columns}>{children}</ul>;
}

export function CoverEmpty({ children }: { children: ReactNode }) {
  return <div className={styles.empty}>{children}</div>;
}

export type VideoFunction = { title: string; summary: string; href: string; icon: string; image: string; tag?: string };

/** 视频首页的功能卡：上图下字，左边面性图标，右边圆形箭头。 */
export function FunctionCards({ items, wide }: { items: VideoFunction[]; wide?: boolean }) {
  return <div className={styles.functions} data-wide={wide || undefined}>{items.map(item => <Link key={item.href} href={item.href} className={styles.functionCard}>
    <span className={styles.functionImage}><img src={item.image} alt="" loading="lazy" />{item.tag && <em>{item.tag}</em>}</span>
    <span className={styles.functionText}>
      <span className={styles.functionIcon}><AuroraIcon name={item.icon} size={22} /></span>
      <span><b>{item.title}</b><span>{item.summary}</span></span>
      <span className={styles.functionGo}><AuroraIcon name="right" size={18} /></span>
    </span>
  </Link>)}</div>;
}

export function VideoPageHead({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return <header className={styles.pageHead}><h1>{title}</h1>{description && <p>{description}</p>}{children}</header>;
}

export function GroupLabel({ title, note }: { title: string; note?: string }) {
  return <div className={styles.groupLabel}><b>{title}</b>{note && <span>{note}</span>}</div>;
}
