"use client";

import type { ReactNode } from "react";
import { Copy } from "lucide-react";
import { LIBRARY_PLATFORM_LABEL, TITLE_LIMIT, scriptStats, titleLength, titleWarning, type LibraryEdit, type LibraryPlatform } from "@/features/video-studio/script-library-format";
import { scriptLines, splitBody, type DraftNotes } from "@/features/video-studio/writing-brief";
import css from "./script-reader.module.css";

export type ReaderParts = { publish_title: string; publish_body: string; script: string; platform: LibraryPlatform | "" };

const NOTE_GROUPS: [keyof DraftNotes, string][] = [["unused", "没用上你写的"], ["removed", "为了不乱说，去掉了"], ["suggest", "建议补充"]];

/**
 * 阅读区：一条文案的标题 / 发布正文 / 口播稿，三块用不同的容器分开（标题无底色、正文浅底面板、
 * 口播稿左侧细线、一句一行、不设内部滚动）。结果页和文案库详情共用；编辑时三块换成输入框。
 */
export function ScriptReader({ parts, head, edit, onChange, onCopy, notes, reference, legacy, hideScript, hidePlatform }: {
  parts: ReaderParts;
  /** 标题上方一行：平台 · 角度 · 时长，右侧翻页。 */
  head?: ReactNode;
  edit?: LibraryEdit | null; onChange?: (edit: LibraryEdit) => void;
  onCopy: (text: string) => void;
  notes?: DraftNotes | null;
  /** 「结构参考：××（抖音，1.9 万赞）」。 */
  reference?: string;
  /** 改版前只有口播稿的条目：标题和正文换成一句说明 + 这里传入的操作。 */
  legacy?: ReactNode;
  hideScript?: boolean;
  /** 上方 head 已经写了平台时，标题字数那行不再重复。 */
  hidePlatform?: boolean;
}) {
  const platform = parts.platform;
  const limit = platform ? TITLE_LIMIT[platform] : null;
  const title = edit ? edit.publish_title : parts.publish_title;
  const warning = titleWarning(title, platform);
  const stats = scriptStats(edit ? edit.script : parts.script);
  const body = splitBody(parts.publish_body);
  const lines = scriptLines(parts.script);
  const noteCount = NOTE_GROUPS.reduce((n, [key]) => n + (notes?.[key]?.length || 0), 0);
  const copy = (text: string, label: string) => <button type="button" className={css.copy} onClick={() => onCopy(text)} disabled={!text.trim()} aria-label={`复制${label}`}><Copy size={13} />复制</button>;
  const showLegacy = legacy !== undefined && !edit;
  return <article className={css.reader}>
    {head && <div className={css.head}>{head}</div>}
    {showLegacy ? <div className={css.legacy}><p>这一条生成于旧版本，没有标题和发布正文。</p>{legacy}</div> : <>
      <section className={css.title} aria-label="标题">
        {edit && onChange
          ? <input className={css.titleInput} aria-label="标题" value={edit.publish_title} maxLength={80} placeholder="写一个发布用的标题" onChange={event => onChange({ ...edit, publish_title: event.target.value })} />
          : <h3>{parts.publish_title || <span className={css.placeholder}>还没有标题</span>}</h3>}
        <div className={css.titleMeta}>
          <small data-warn={warning ? true : undefined} aria-label="标题字数">{platform && !hidePlatform ? `${LIBRARY_PLATFORM_LABEL[platform]} · ` : ""}{titleLength(title.trim())}{limit ? `/${limit}` : ""} 字{warning && edit ? ` · ${warning}` : ""}</small>
          {!edit && copy(parts.publish_title, "标题")}
        </div>
      </section>
      <section className={css.body} aria-label="发布正文">
        <header className={edit ? undefined : css.floatHead}><span>发布正文</span>{!edit && copy(parts.publish_body, "发布正文")}</header>
        {edit && onChange
          ? <textarea className={css.field} aria-label="发布正文" rows={5} maxLength={2000} value={edit.publish_body} placeholder="正文和 #话题 标签" onChange={event => onChange({ ...edit, publish_body: event.target.value })} />
          : parts.publish_body.trim() ? <>
              {body.text && <p className={css.bodyText}>{body.text}</p>}
              {body.tags.length > 0 && <p className={css.tags}>{body.tags.join(" ")}</p>}
            </> : <p className={css.placeholder}>还没有发布正文</p>}
      </section>
    </>}
    {!hideScript && <section className={css.script} aria-label="口播稿">
      <header><span>口播稿</span><small>{stats.label}</small>{!edit && copy(parts.script, "口播稿")}</header>
      {edit && onChange
        ? <textarea className={css.field} aria-label="口播稿" rows={12} maxLength={3000} value={edit.script} onChange={event => onChange({ ...edit, script: event.target.value })} />
        : <div className={css.lines}>{lines.length ? lines.map((line, i) => <p key={i}>{line}</p>) : <p className={css.placeholder}>还没有口播稿</p>}</div>}
    </section>}
    {!edit && (noteCount > 0 || reference) && <div className={css.folds}>
      {noteCount > 0 && <details className={css.fold}>
        <summary>提示（{noteCount}）</summary>
        {NOTE_GROUPS.filter(([key]) => notes?.[key]?.length).map(([key, label]) => <p key={key}><b>{label}：</b>{notes?.[key]?.join("、")}</p>)}
      </details>}
      {reference && <p className={css.reference}>{reference}</p>}
    </div>}
  </article>;
}
