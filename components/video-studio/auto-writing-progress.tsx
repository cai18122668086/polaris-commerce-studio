"use client";

import { useEffect, useState } from "react";
import { Check, LoaderCircle } from "lucide-react";
import type { AutoRun } from "@/features/video-studio/use-auto-writing";
import { AUTO_PLATFORM_LABEL, lanesOf, type LaneView } from "@/features/video-studio/auto-writing-plan";
import { USER_STEPS, mergeScreening, screeningLine, userStep, type Screening } from "@/features/video-studio/writing-brief";
import { BenchmarkCover } from "./benchmark-cover";
import css from "./auto-writing.module.css";

export type Pick = { key: string; title: string; reason: string; cover?: string; platform: string };

type ScreenedLane = LaneView & { screening?: Screening; generic_skeleton?: boolean };

/** 「AI 的理解：…　[改一下]」。进度页和结果页顶部共用。 */
export function BriefLine({ summary, onEdit, compact }: { summary: string; onEdit: () => void; compact?: boolean }) {
  return <p className={css.briefLine} data-compact={compact || undefined}>
    <span className={css.briefLabel}>AI 的理解</span>
    <span className={css.briefText}>{summary}</span>
    <button type="button" className={css.textButton} onClick={onEdit}>{compact ? "改一下" : "不对，我改一下"}</button>
  </p>;
}

/** 两个平台的搜索词写成一行：「抖音：欧式家具 展厅、真皮沙发 怎么选 · 小红书：…」。 */
export function queriesLine(lanes: ScreenedLane[], fallback?: Partial<Record<string, string[]>>): string {
  const rows = lanes.map(lane => {
    const list = lane.screening?.queries?.length ? lane.screening.queries : (lane.platform && fallback?.[lane.platform]) || [];
    return list.length ? `${lanes.length > 1 && lane.platform ? `${AUTO_PLATFORM_LABEL[lane.platform]}：` : ""}${list.join("、")}` : "";
  }).filter(Boolean);
  return rows.join(" · ");
}

/** 新流程的进度：四步 + AI 的理解（可改）+ 实际用的搜索词 + 选中的爆款和排除统计。 */
export function AutoWritingProgress({ run, picks, onEdit }: { run: AutoRun; picks: Pick[]; onEdit: () => void }) {
  const r = run.result;
  const lanes = lanesOf(r) as ScreenedLane[];
  const step = userStep(r.stage);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, []);
  const started = r.started_at ? Date.parse(r.started_at) : now;
  const seconds = Math.max(0, Math.round((now - started) / 1000));
  const screening = mergeScreening(lanes.map(lane => lane.screening));
  const queries = queriesLine(lanes, r.brief?.search_queries);
  const generic = lanes.some(lane => lane.generic_skeleton || lane.screening?.fallback === "generic_skeleton");
  return <div className={css.progress}>
    <p className={css.lead}>AI 正在写，已用 {Math.floor(seconds / 60)} 分 {seconds % 60} 秒。可以先去做别的，回到这里就能看到结果。</p>
    <ol className={css.userSteps}>{USER_STEPS.map((label, i) => {
      const state = i < step ? "done" : i === step ? "now" : "todo";
      return <li key={label} data-state={state}>
        <span className={css.stageMark}>{state === "done" ? <Check size={12} /> : state === "now" ? <LoaderCircle size={13} className={css.spin} /> : i + 1}</span>
        <b>{label}</b>
      </li>;
    })}</ol>
    {r.brief?.summary && <BriefLine summary={r.brief.summary} onEdit={onEdit} />}
    {queries && <p className={css.factLine}><span>用了这些搜索词</span>{queries}</p>}
    {lanes.length > 1 && <ul className={css.laneStatus} aria-label="各平台进度">{lanes.map(lane => lane.platform && <li key={lane.platform} data-failed={lane.status === "failed" || undefined}>
      <b>{AUTO_PLATFORM_LABEL[lane.platform]}</b>
      <span>{lane.status === "failed" ? `没找到可用的爆款：${lane.message || "换个说法再试"}` : lane.status === "completed" ? "爆款已找好" : USER_STEPS[Math.min(3, userStep(lane.stage))]}</span>
    </li>)}</ul>}
    {(picks.length > 0 || generic || screeningLine(screening)) && <div className={css.picks}>
      <div className={css.picksHead}><b>选中的爆款</b>{screeningLine(screening) && <small>{screeningLine(screening)}</small>}</div>
      {generic && !picks.length && <p className={css.muted}>这个方向没找到合适的爆款可参考，会按通用结构写。</p>}
      {picks.length > 0 && <ul className={css.pickList}>{picks.map(p => <li key={p.key}>
        <BenchmarkCover src={p.cover} label={p.platform} className={css.pickCover} emptyClassName={css.pickCover} />
        <div><b>{p.title}</b>{p.reason && <span>{p.reason}</span>}</div>
      </li>)}</ul>}
    </div>}
  </div>;
}
