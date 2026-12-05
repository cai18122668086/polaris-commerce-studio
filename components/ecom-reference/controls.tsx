"use client";

import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Film, X } from "@/components/aurora/filled-icons";
import styles from "./ecom-reference.module.css";

export function useObjectUrls(files: File[]) {
  const urls = useMemo(() => files.map(file => URL.createObjectURL(file)), [files]);
  useEffect(() => () => urls.forEach(url => URL.revokeObjectURL(url)), [urls]);
  return urls;
}

/** 偏好胶囊：显示当前值，点开是小弹层；点外面或按 Esc 收起。与电商视频创作框同一套控件。 */
export function Pill({ label, value, children, wide }: { label: string; value: string; children: (close: () => void) => ReactNode; wide?: boolean }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => { if (!box.current?.contains(event.target as Node)) setOpen(false); };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", escape); };
  }, [open]);
  return <div className={styles.pillWrap} ref={box}>
    <button type="button" className={styles.pill} aria-expanded={open} aria-controls={id} onClick={() => setOpen(current => !current)}>
      <span>{label}</span><b>{value}</b><ChevronDown size={13} />
    </button>
    {open && <div id={id} role="dialog" aria-label={label} className={styles.popover} data-wide={wide || undefined}>{children(() => setOpen(false))}</div>}
  </div>;
}

export function Options<T extends string | number>({ items, value, onPick, render, disabled }: {
  items: T[]; value: T; onPick: (item: T) => void; render?: (item: T) => ReactNode; disabled?: (item: T) => boolean;
}) {
  return <div className={styles.options}>{items.map(item => <button key={String(item)} type="button" aria-pressed={item === value}
    disabled={disabled?.(item)} onClick={() => onPick(item)}>{render ? render(item) : String(item)}</button>)}</div>;
}

const seconds = (value: number) => value >= 60 ? `${Math.floor(value / 60)} 分 ${Math.round(value % 60)} 秒` : `${value.toFixed(1)} 秒`;

/** 参考视频槽位：选了文件后显示文件名和时长，移除即清空授权勾选。 */
export function VideoSlot({ file, duration, onPick, onClear, label = "参考视频" }: {
  file?: File; duration: number; onPick: (file: File) => void; onClear: () => void; label?: string;
}) {
  if (file) return <figure className={`${styles.slot} ${styles.slotVideo}`}>
    <Film size={18} /><span><b title={file.name}>{file.name}</b>{duration > 0 ? seconds(duration) : "读取时长…"}</span>
    <button type="button" aria-label="移除参考视频" onClick={onClear}><X size={11} /></button>
  </figure>;
  return <label className={`${styles.slot} ${styles.slotAdd}`}>
    <Film size={18} /><span>{label}</span><small>必填</small>
    <input type="file" accept="video/mp4,video/quicktime,video/webm,.m4v,.mov" hidden
      onChange={event => { const picked = event.target.files?.[0]; if (picked) onPick(picked); event.target.value = ""; }} />
  </label>;
}

export function Consent({ text, checked, onChange }: { text: string; checked: boolean; onChange: (value: boolean) => void }) {
  return <label className={styles.consent}>
    <input type="checkbox" checked={checked} onChange={event => onChange(event.target.checked)} />
    <span>{text}</span>
  </label>;
}
