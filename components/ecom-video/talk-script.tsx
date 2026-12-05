"use client";

import { useState } from "react";
import { LoaderCircle } from "lucide-react";
import { RefreshCw } from "@/components/aurora/filled-icons";
import type { EcomProject, TalkLine, TalkQuote, TalkScript } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { actionBlock, lineBlock, QUOTE_NOTE, quoteDetail, quoteLabel, rewriteBlock, scriptNotes, speakOnlyNote, TALK_ACTION_MAX, TALK_LINE_MAX, TALK_REWRITE_LIMIT, talkGroups, talkLength } from "@/features/ecom-video/rules";
import styles from "./ecom-video.module.css";

const pad = (value: number) => String(value).padStart(2, "0");

/** 一句口播：确认稿时是输入框，失焦保存；生成后只读。 */
function LineRow({ line, editable, onSave }: { line: TalkLine; editable: boolean; onSave: (text: string) => Promise<void> }) {
  const [draft, setDraft] = useState(line.text);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const commit = () => {
    const text = draft.trim();
    if (text === line.text.trim()) { setError(""); return; }
    const block = lineBlock(text);
    if (block) { setError(block); return; }
    setSaving(true); setError("");
    void onSave(text).catch(reason => setError(failureText(reason))).finally(() => setSaving(false));
  };
  const size = [...draft.trim()].length;
  return <li>
    <b>{pad(line.index + 1)}</b>
    <div className={styles.talkLine}>
      {editable
        ? <textarea rows={Math.max(1, Math.ceil(size / 18))} value={draft} disabled={saving} aria-label={`第 ${line.index + 1} 句`}
          onChange={event => setDraft(event.target.value)} onBlur={commit} />
        : <p>{line.text}</p>}
      {line.action && <small>画面：{line.action}</small>}
      {editable && size > TALK_LINE_MAX && !error && <small data-warn>{size}/{TALK_LINE_MAX} 字</small>}
      {saving && <small><LoaderCircle size={11} className={styles.spin} /> 正在保存</small>}
      {error && <small role="alert" data-warn>{error}</small>}
    </div>
  </li>;
}

/** 不加配音的片子：一条画面说明。确认时是输入框，失焦保存；生成后只读。 */
function ActionRow({ line, order, editable, onSave }: { line: TalkLine; order: number; editable: boolean; onSave: (action: string) => Promise<void> }) {
  const [draft, setDraft] = useState(line.action);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const commit = () => {
    const text = draft.trim();
    if (text === line.action.trim()) { setError(""); return; }
    const block = actionBlock(text);
    if (block) { setError(block); return; }
    setSaving(true); setError("");
    void onSave(text).catch(reason => setError(failureText(reason))).finally(() => setSaving(false));
  };
  const size = [...draft.trim()].length;
  return <li>
    <b>{pad(order)}</b>
    <div className={styles.talkLine}>
      {editable
        ? <textarea rows={Math.max(1, Math.ceil(size / 18))} value={draft} disabled={saving} maxLength={TALK_ACTION_MAX} aria-label={`镜头 ${line.shot + 1} 的第 ${order} 个动作`}
          onChange={event => setDraft(event.target.value)} onBlur={commit} />
        : <p>{line.action}</p>}
      {saving && <small><LoaderCircle size={11} className={styles.spin} /> 正在保存</small>}
      {error && <small role="alert" data-warn>{error}</small>}
    </div>
  </li>;
}

/** 左栏 · 口播稿：字数和预计时长、提醒、按镜头分组的句子。不加配音的片子这里是镜头设计：每镜的画面说明。 */
export function ScriptPanel({ project, script, editable, onSaveLine, onSaveAction }: {
  project: EcomProject; script: TalkScript; editable: boolean; onSaveLine: (index: number, text: string) => Promise<void>; onSaveAction: (index: number, action: string) => Promise<void>;
}) {
  const groups = talkGroups(script.lines, project.shots);
  const length = talkLength(script);
  const notes = scriptNotes(script.warnings);  // 「不太适合这个功能」那一条在页面顶上单独显示
  const speakOnly = speakOnlyNote(script);
  if (script.silent) return <section className={styles.group}>
    <h3>镜头设计<small>{groups.length} 个镜头 · 约 {script.target_seconds} 秒</small></h3>
    {editable && <p className={styles.talkLength}>不加配音，没有口播和字幕。每个镜头按下面的画面说明依次做动作，点文字可以改。</p>}
    {editable && notes.length > 0 && <ul className={styles.notes}>{notes.map(item => <li key={item}>{item}</li>)}</ul>}
    {groups.filter(group => group.lines.length > 0).map(group => <div key={group.index} className={styles.talkGroup}>
      <h4>镜头 {group.index + 1}{(group.kind || group.scale) && <span>{[group.kind, group.scale].filter(Boolean).join(" · ")}</span>}</h4>
      <ol className={styles.script}>{group.lines.map((line, order) =>
        <ActionRow key={`${line.index}:${line.action}`} line={line} order={order + 1} editable={editable} onSave={action => onSaveAction(line.index, action)} />)}</ol>
    </div>)}
  </section>;
  return <section className={styles.group}>
    <h3>口播稿<small>{script.chars} 字 · 预计 {length.seconds} 秒</small></h3>
    {editable && <p className={styles.talkLength}><span data-warn={length.over ? true : undefined}>{length.note}</span>。点句子可以改，画面跟着句子走。</p>}
    {editable && notes.length > 0 && <ul className={styles.notes}>{notes.map(item => <li key={item}>{item}</li>)}</ul>}
    {/* 桌拍带货：准入时判定只能讲的卖点，确认前后都写明（降级成短版时也说一句） */}
    {speakOnly && <ul className={styles.notes}><li>{speakOnly}</li></ul>}
    {script.title_bar && (script.title?.length ?? 0) > 0 && <p className={styles.hint}>顶部标题条：{script.title?.join(" / ")}</p>}
    {groups.filter(group => group.lines.length > 0).map(group => <div key={group.index} className={styles.talkGroup}>
      <h4>镜头 {group.index + 1}{(group.kind || group.scale) && <span>{[group.kind, group.scale].filter(Boolean).join(" · ")}</span>}</h4>
      <ol className={styles.script}>{group.lines.map(line =>
        <LineRow key={`${line.index}:${line.text}`} line={line} editable={editable} onSave={text => onSaveLine(line.index, text)} />)}</ol>
    </div>)}
  </section>;
}

/** 左栏 · 品类和场景：品类只读；场景可以换一个（口播稿跟着重写）。 */
export function SceneGroup({ script, editable, busy, onChangeScene }: { script: TalkScript; editable: boolean; busy: boolean; onChangeScene: () => void }) {
  // 换场景也算一次重写：次数用完时和「重写一版」一样不能点
  const block = rewriteBlock(script);
  return <section className={styles.group}>
    <h3>品类和场景</h3>
    <div className={styles.row}><span>品类</span><span className={styles.fixed}>{script.category || "没有认出来"}</span></div>
    <div className={styles.row}><span>场景</span><span className={styles.talkScene}><span className={styles.fixed}>{script.scene.name}</span>
      {editable && script.scene.can_change && <button type="button" className={styles.linkButton} disabled={busy || Boolean(block)} title={block || (script.silent ? "换一个场景，镜头会按新场景重新设计" : "换一个场景，口播稿会按新场景重写")} onClick={onChangeScene}>换场景</button>}</span></div>
    {script.scene.text && <p className={styles.hint}>{script.scene.text}</p>}
  </section>;
}

/** 确认稿的底部操作条：重写一版、生成视频（按钮上是 /quote 的总积分）。 */
export function ConfirmDock({ script, quote, quoteFailed, pending, error, onRewrite, onProduce, onQuoteRetry }: {
  script: TalkScript; quote: TalkQuote | undefined; quoteFailed: boolean; pending: string; error: string;
  onRewrite: () => void; onProduce: () => void; onQuoteRetry: () => void;
}) {
  const block = rewriteBlock(script);
  const silent = Boolean(script.silent);
  // 按钮上的积分是上限：旁边说明按实际用量结算
  const note = error ? "" : block ? (silent ? `已重新设计 ${TALK_REWRITE_LIMIT} 次，可以直接改画面说明` : `已重写 ${TALK_REWRITE_LIMIT} 次，可以直接改句子`) : quoteFailed ? "所需积分没有读出来" : QUOTE_NOTE;
  return <div className={styles.dock}>
    {error && <p role="alert" className={styles.error} title={error}>{error}</p>}
    {note && <span className={styles.dockNote}>{note}</span>}
    <button type="button" disabled={Boolean(pending) || Boolean(block)} title={block || (silent ? "替换现在的镜头设计，不扣费" : "替换现在的口播稿，不扣费")} onClick={onRewrite}>
      {pending === "rewrite" ? <LoaderCircle size={14} className={styles.spin} /> : <RefreshCw size={14} />}{silent ? "重新设计" : "重写一版"}</button>
    {quoteFailed && !quote
      ? <button type="button" className={styles.dockPrimary} disabled={Boolean(pending)} onClick={onQuoteRetry}>重新读取积分</button>
      : <button type="button" className={styles.dockPrimary} disabled={Boolean(pending) || !quote} title={quoteDetail(quote) || undefined} onClick={onProduce}>
        {(pending === "produce" || !quote) && <LoaderCircle size={14} className={styles.spin} />}{quoteLabel(quote)}</button>}
  </div>;
}
