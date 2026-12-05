"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Film, Play, X } from "lucide-react";
import styles from "./film-tile.module.css";

export function filmDuration(ms?: number | null): string {
  if (!ms || ms <= 0) return "";
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** 竖版成片卡：封面（没有封面时用视频第一秒画面）+ 居中播放键 + 时长；点开即播。 */
export function FilmTile({ src, poster, title, durationMs, onOpen, badge }: {
  src?: string | null;
  poster?: string | null;
  title: string;
  durationMs?: number | null;
  onOpen?: () => void;
  badge?: ReactNode;
}) {
  const [posterBroken, setPosterBroken] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const playable = Boolean(onOpen);
  const showPoster = Boolean(poster && !posterBroken);
  const media = showPoster
    ? <img src={poster!} alt="" loading="lazy" decoding="async" onLoad={() => setLoaded(true)} onError={() => setPosterBroken(true)} />
    : src
      ? <video src={`${src}#t=0.8`} muted playsInline preload="metadata" onLoadedData={() => setLoaded(true)} aria-hidden="true" tabIndex={-1} />
      : <span className={styles.empty}><Film size={22} /></span>;
  const body = <>
    <span className={styles.media} data-loaded={loaded || (!showPoster && !src)}>{media}</span>
    {playable && <span className={styles.play} aria-hidden="true"><Play size={20} strokeWidth={0} fill="currentColor" /></span>}
    {filmDuration(durationMs) && <span className={styles.duration}>{filmDuration(durationMs)}</span>}
    {badge && <span className={styles.badge}>{badge}</span>}
  </>;
  return playable
    ? <button type="button" className={styles.tile} onClick={onOpen} aria-label={`播放：${title}`}>{body}</button>
    : <div className={styles.tile} data-static="true">{body}</div>;
}

/** 大尺寸播放：竖屏视频占满可视高度，下方是标题与操作。Esc 或点外面关闭。 */
export function FilmPlayer({ src, poster, title, meta, onClose, children }: {
  src: string;
  poster?: string | null;
  title: string;
  meta?: string;
  onClose: () => void;
  children?: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    if (node && !node.open) node.showModal();
    return () => { if (node?.open) node.close(); };
  }, []);
  return <dialog ref={dialog} className={styles.dialog} aria-label={`播放：${title}`} onClose={onClose}
    onClick={event => { if (event.target === dialog.current) onClose(); }}>
    <div className={styles.sheet}>
      <button type="button" className={styles.close} onClick={onClose} aria-label="关闭"><X size={18} /></button>
      <div className={styles.screen}>
        <video src={src} poster={poster ?? undefined} controls autoPlay playsInline preload="auto" />
      </div>
      <div className={styles.caption}>
        <b>{title}</b>
        {meta && <small>{meta}</small>}
        {children && <div className={styles.actions}>{children}</div>}
      </div>
    </div>
  </dialog>;
}
