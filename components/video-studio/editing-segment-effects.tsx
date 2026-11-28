"use client";

import { useEffect, useRef, useState } from "react";
import { SlidersHorizontal } from "lucide-react";
import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import type { components } from "@/lib/api/generated/openapi";
import { billableLabel } from "@/features/video-studio/credit-notes";
import { editingMessage } from "@/features/video-studio/editing-presentation";
import styles from "./editing-segment-effects.module.css";

type EffectsView = components["schemas"]["EditingEffectsView"];
type BatchView = components["schemas"]["EditingBatchResponse"];
const root = "/api/v1/video-studio/workspaces/{workspace_id}" as const;

/**
 * 逐段开关动效（剪辑结果里已完成的一条）：按编排结果列出每段，有动效的段可以关掉，
 * 关掉的段只保留人物画面和字幕。按新设置只重新生成，不重新编排、不扣编排费。
 * 整套版式的模板（后端 effects_available=false）不显示这个入口。
 */
export function EditingSegmentEffects({ workspaceId, itemId, renderTaskId, renderCredits, disabled, onStarted }: {
  workspaceId: string;
  itemId: string;
  /** 当前成片；换了成片就重新读取 */
  renderTaskId: string;
  renderCredits?: number | null;
  disabled?: boolean;
  onStarted: (view: BatchView) => void;
}) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<EffectsView>();
  const [off, setOff] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<{ key: string; id: string }>(undefined);

  useEffect(() => {
    if (!open) return;
    let live = true;
    void apiClient.GET(`${root}/work-items/{item_id}/editing-effects`, { params: { path: { workspace_id: workspaceId, item_id: itemId } }, signal: AbortSignal.timeout(12000) })
      .then(result => {
        if (!live) return;
        const data = unwrapApiResponse(result);
        setView(data);
        setOff((data.segments ?? []).filter(row => row.can_toggle && !row.on).map(row => row.beat_id));
      })
      .catch(caught => { if (live) setError(editingMessage(caught, "暂时读不到这条的动效，请稍后再试。")); });
    return () => { live = false; };
  }, [open, workspaceId, itemId, renderTaskId]);

  const current = (view?.segments ?? []).filter(row => row.can_toggle && !row.on).map(row => row.beat_id).sort();
  const changed = JSON.stringify([...off].sort()) !== JSON.stringify(current);
  const toggles = (view?.segments ?? []).filter(row => row.can_toggle).length;
  const submit = async () => {
    setBusy(true); setError("");
    const wanted = [...off].sort();
    const key = JSON.stringify([renderTaskId, wanted]);
    // One request id per (cut, setting): a double click never renders twice.
    if (request.current?.key !== key) request.current = { key, id: crypto.randomUUID() };
    try {
      const result = unwrapApiResponse(await apiClient.POST(`${root}/work-items/{item_id}/editing-effects`, {
        params: { path: { workspace_id: workspaceId, item_id: itemId } }, signal: AbortSignal.timeout(20000),
        body: { request_id: request.current.id, off_beat_ids: wanted },
      }));
      setOpen(false);
      onStarted(result);
    } catch (caught) { setError(editingMessage(caught, "还在确认中，不会重复扣费；稍后刷新查看。")); }
    finally { setBusy(false); }
  };

  if (!open) return <button type="button" className={styles.toggle} disabled={disabled} onClick={() => setOpen(true)}><SlidersHorizontal size={13} />逐段开关动效</button>;
  return <section className={styles.panel} aria-label="逐段开关动效">
    <header><b>逐段开关动效</b><button type="button" className={styles.close} onClick={() => setOpen(false)}>收起</button></header>
    {!view && !error && <p className={styles.fine} role="status">正在读取…</p>}
    {view && !view.available && <p className={styles.fine}>{view.reason}</p>}
    {view?.available && <>
      <p className={styles.fine}>共 {view.segments?.length ?? 0} 段，其中 {toggles} 段有动效。关掉的段只保留人物画面和字幕。</p>
      <ol className={styles.list}>{(view.segments ?? []).map(row => {
        const on = row.can_toggle ? !off.includes(row.beat_id) : row.on;
        return <li key={row.beat_id} data-on={on}>
          <span className={styles.index}>{row.index}</span>
          <span className={styles.text}>{row.text || "（无字幕）"}</span>
          {row.can_toggle
            ? <label className={styles.switch}><input type="checkbox" role="switch" checked={on} disabled={busy} aria-label={`第 ${row.index} 段动效`} onChange={event => setOff(list => event.target.checked ? list.filter(id => id !== row.beat_id) : [...list, row.beat_id])} /><span>{on ? "动效开" : "已关"}</span></label>
            : <span className={styles.plain}>原画面</span>}
        </li>;
      })}</ol>
      <div className={styles.actions}>
        <button type="button" className={styles.primary} disabled={busy || disabled || !changed} onClick={() => void submit()}>{busy ? "正在提交…" : billableLabel("按新设置重新生成", renderCredits)}</button>
        <small>只重新生成画面，不重新编排、不扣编排费，失败不扣积分。新成片出来前，当前成片照常可用。</small>
      </div>
    </>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
  </section>;
}
