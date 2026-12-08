"use client";

import { Link2 } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import styles from "./replica-studio.module.css";

export type SourceMode = "file" | "link";

export function ReplicaSourceOptions({ mode, onChange, disabled }: {
  mode: SourceMode;
  onChange: (mode: SourceMode) => void;
  disabled: boolean;
}) {
  return <div className={styles.sourceOptions} role="group" aria-label="原片来源">
    <button type="button" aria-pressed={mode === "file"} disabled={disabled} onClick={() => onChange("file")}>上传原片</button>
    <button type="button" aria-pressed={mode === "link"} disabled={disabled} onClick={() => onChange("link")}>链接导入</button>
  </div>;
}

export function ReplicaLinkForm({ children, consent, pending, onImport }: {
  children: ReactNode;
  consent: boolean;
  pending: boolean;
  onImport: (text: string, requestId: string) => Promise<unknown>;
}) {
  const [text, setText] = useState("");
  const attempt = useRef<{ text: string; id: string } | null>(null);
  const shareText = text.trim();

  return <form className={styles.linkForm} onSubmit={event => {
    event.preventDefault();
    if (!consent || !shareText || pending) return;
    if (attempt.current?.text !== shareText) {
      attempt.current = { text: shareText, id: crypto.randomUUID() };
    }
    void onImport(shareText, attempt.current.id);
  }}>
    <div className={styles.linkField}>
      <Link2 size={18} aria-hidden="true" />
      <textarea value={text} onChange={event => setText(event.target.value)} rows={3}
        disabled={pending} maxLength={8192} aria-label="视频链接或分享文案"
        placeholder="粘贴适配链接或分享文案，支持抖音、小红书、微博、今日头条、TikTok、Instagram、Snapchat Spotlight" />
    </div>
    {children}
    <button type="submit" className={styles.primary} disabled={!consent || !shareText || pending}>
      {pending ? "正在导入…" : "导入视频"}
    </button>
  </form>;
}
