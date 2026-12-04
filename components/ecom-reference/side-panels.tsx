"use client";

import { useState } from "react";
import { LoaderCircle } from "lucide-react";
import { RefreshCw, Trash2, X } from "@/components/aurora/filled-icons";
import { analysisBusy, failureText, STAGE_LABEL, type ReferenceApi } from "@/features/ecom-reference/api";
import type { RefAnalysisSummary, RefProjectSummary } from "@/features/ecom-reference/types";
import { FEATURE_GROUPS, type FeatureId } from "./features";
import styles from "./ecom-reference.module.css";

/** 左栏：本页功能清单（回到电商视频生成在顶栏左侧）。 */
export function FunctionRail({ active, onPick, paused }: { active: FeatureId | null; onPick: (feature: FeatureId) => void; paused: boolean }) {
  return <nav className={styles.functions} aria-label="对标做同款功能">
    {FEATURE_GROUPS.map(group => {
      const single = group.items.length === 1 ? group.items[0] : undefined;
      const item = (feature: (typeof group.items)[number], body = <><strong>{feature.title}</strong><span>{feature.summary}</span></>) => paused && feature.id !== "prompts"
        ? <span className={styles.fnItem} aria-disabled="true" title="正在升级，暂不能新建">{body}</span>
        : <a href={`?f=${feature.id}`} className={styles.fnItem} aria-current={feature.id === active ? "page" : undefined}
          onClick={event => { if (event.metaKey || event.ctrlKey || event.shiftKey) return; event.preventDefault(); onPick(feature.id); }}>{body}</a>;
      return <section key={group.id}>
        {single
          ? <ul><li>{item(single, <><strong>{group.title}</strong><span>{single.summary}</span></>)}</li></ul>
          : <><h2>{group.title}<small>{paused && group.id !== "prompts" ? "正在升级，暂停新建" : group.tagline}</small></h2>
            <ul className={styles.subItems}>{group.items.map(feature => <li key={feature.id}>{item(feature)}</li>)}</ul></>}
      </section>;
    })}
  </nav>;
}

function when(value: string) {
  const time = new Date(value);
  const minutes = Math.round((Date.now() - time.getTime()) / 60000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} 小时前`;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(time.getMonth() + 1)}-${pad(time.getDate())} ${pad(time.getHours())}:${pad(time.getMinutes())}`;
}

function projectStatus(item: RefProjectSummary): { status: string; label: string; spinning: boolean } {
  if (item.final_status === "ready") return { status: "ready", label: "已出成片", spinning: false };
  if (item.final_status === "running") return { status: "running", label: "合成中", spinning: true };
  if (item.plan_status === "planning") return { status: "running", label: item.kind === "remake" ? "拆解与改帧中" : "拆解与映射中", spinning: true };
  if (item.plan_status === "failed") return { status: "failed", label: "规划失败", spinning: false };
  return { status: "planned", label: `${item.shot_count} 镜 · 待出片`, spinning: false };
}

function analysisStatus(item: RefAnalysisSummary) {
  if (analysisBusy(item)) return { status: "running", label: STAGE_LABEL[item.stage ?? "queued"] ?? "拆解中", spinning: true };
  if (item.status === "failed") return { status: "failed", label: "拆解失败", spinning: false };
  return { status: "ready", label: `${item.shot_count} 镜${item.has_prompts ? " · 有提示词" : ""}`, spinning: false };
}

type Tab = "projects" | "analyses";

/** 右栏：作品（复刻/重拍项目）与拆解（上传过的参考视频）两个标签。 */
export function HistoryPanel({ api, projects, analyses, loaded, failed, open, tab, onTab, onClose, onOpenProject, onOpenAnalysis, onChanged }: {
  api: ReferenceApi; projects: RefProjectSummary[]; analyses: RefAnalysisSummary[]; loaded: boolean; failed: boolean; open: boolean;
  tab: Tab; onTab: (tab: Tab) => void; onClose: () => void; onOpenProject: (id: string) => void; onOpenAnalysis: (id: string) => void; onChanged: () => void;
}) {
  const [removeError, setRemoveError] = useState("");
  const remove = (title: string, note: string, run: () => Promise<void>) => {
    if (!window.confirm(`删除「${title}」？${note}`)) return;
    setRemoveError("");
    void run().then(onChanged).catch(reason => setRemoveError(`没有删掉：${failureText(reason)}`));
  };
  const empty = tab === "projects" ? projects.length === 0 : analyses.length === 0;
  return <>
    {open && <div className={styles.scrim} onClick={onClose} aria-hidden="true" />}
    <aside className={styles.history} data-open={open || undefined} aria-label="历史">
      <header>
        <div className={styles.tabs} role="group" aria-label="历史类型">
          <button type="button" aria-pressed={tab === "projects"} onClick={() => onTab("projects")}>作品{projects.length ? ` ${projects.length}` : ""}</button>
          <button type="button" aria-pressed={tab === "analyses"} onClick={() => onTab("analyses")}>拆解{analyses.length ? ` ${analyses.length}` : ""}</button>
        </div>
        <button type="button" className={`${styles.iconButton} ${styles.drawerClose}`} aria-label="收起历史" onClick={onClose}><X size={16} /></button>
      </header>
      {!loaded && <div className={styles.historyEmpty}><LoaderCircle size={18} className={styles.spin} /></div>}
      {loaded && failed && empty && <div className={styles.historyEmpty} role="alert"><p>历史没有读出来，作品不会丢。</p>
        <button type="button" className={styles.secondary} onClick={onChanged}><RefreshCw size={13} />重新读取</button></div>}
      {loaded && !failed && empty && <p className={styles.historyEmpty}>{tab === "projects" ? "还没有作品。复刻或重拍之后会出现在这里。" : "还没有拆解过的视频。上传后会出现在这里，可以反复使用。"}</p>}
      {removeError && <p role="alert" className={`${styles.error} ${styles.historyEmpty}`}>{removeError}</p>}
      {tab === "projects"
        ? <ul className={styles.cards}>{projects.map(item => {
          const { status, label, spinning } = projectStatus(item);
          return <li key={item.id} className={styles.card}>
            <button type="button" onClick={() => onOpenProject(item.id)}>
              {item.cover ? <img src={api.projectFile(item.id, item.cover)} alt="" /> : <span className={styles.cardBlank} />}
              <span className={styles.cardText}>
                <strong>{item.title}</strong>
                <span>{item.kind === "replicate" ? "爆款复刻" : `参考同款重拍 · ${item.kind_label}`}</span>
                <span className={styles.cardStatus} data-status={status}>{spinning && <LoaderCircle size={11} className={styles.spin} />}{label}<time dateTime={item.updated_at}>{when(item.updated_at)}</time></span>
              </span>
            </button>
            <button type="button" className={styles.iconButton} aria-label={`删除 ${item.title}`}
              onClick={() => remove(item.title, "分镜图、片段和成片会一起删除。", () => api.removeProject(item.id))}><Trash2 size={13} /></button>
          </li>;
        })}</ul>
        : <ul className={styles.cards}>{analyses.map(item => {
          const { status, label, spinning } = analysisStatus(item);
          return <li key={item.id} className={styles.card}>
            <button type="button" onClick={() => onOpenAnalysis(item.id)}>
              {item.cover ? <img src={api.refFile(item.id, item.cover)} alt="" /> : <span className={styles.cardBlank} />}
              <span className={styles.cardText}>
                <strong>{item.title}</strong>
                <span>{item.duration ? `${Math.round(item.duration)} 秒` : "参考视频"}</span>
                <span className={styles.cardStatus} data-status={status}>{spinning && <LoaderCircle size={11} className={styles.spin} />}{label}<time dateTime={item.updated_at}>{when(item.updated_at)}</time></span>
              </span>
            </button>
            <button type="button" className={styles.iconButton} aria-label={`删除 ${item.title}`}
              onClick={() => remove(item.title, "参考视频和拆解结果会删除，已做好的作品不受影响。", () => api.removeAnalysis(item.id))}><Trash2 size={13} /></button>
          </li>;
        })}</ul>}
    </aside>
  </>;
}
export type { Tab as HistoryTab };
