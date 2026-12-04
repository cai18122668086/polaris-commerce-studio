"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { ArrowLeft, History } from "@/components/aurora/filled-icons";
import { analysisBusy, failureText, referenceApi } from "@/features/ecom-reference/api";
import type { RefAnalysis, RefAnalysisSummary, RefCatalog, RefProject, RefProjectSummary } from "@/features/ecom-reference/types";
import { AnalysisView } from "./analysis-view";
import { CreateForm, type Created } from "./create-forms";
import { DEFAULT_FEATURE, isFeature, type FeatureId } from "./features";
import { ProjectView } from "./project-view";
import { FunctionRail, HistoryPanel, type HistoryTab } from "./side-panels";
import styles from "./ecom-reference.module.css";

/** 地址栏：?f=功能，?p=项目 id，?a=拆解 id。 */
function readLocation() {
  const query = new URLSearchParams(window.location.search);
  const feature = query.get("f");
  return { feature: isFeature(feature) ? feature : DEFAULT_FEATURE, projectId: query.get("p"), analysisId: query.get("a") };
}

type Open = { kind: "project"; value: RefProject } | { kind: "analysis"; value: RefAnalysis } | null;

function featureOf(open: Open): FeatureId | null {
  if (!open) return null;
  if (open.kind === "analysis") return "prompts";
  const ref = open.value;
  return ref.kind === "remake" && ref.kind_id ? `remake-${ref.kind_id}` : "replicate";
}

export function ReferenceStudio({ workspaceId }: { workspaceId: string }) {
  const api = useMemo(() => referenceApi(workspaceId), [workspaceId]);
  const [catalog, setCatalog] = useState<RefCatalog>();
  const [projects, setProjects] = useState<RefProjectSummary[]>([]);
  const [analyses, setAnalyses] = useState<RefAnalysisSummary[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [listFailed, setListFailed] = useState(false);
  const [feature, setFeature] = useState<FeatureId>(() => readLocation().feature);
  const [open, setOpen] = useState<Open>(null);
  const [opening, setOpening] = useState(false);
  const [tab, setTab] = useState<HistoryTab>("projects");
  const [drawer, setDrawer] = useState(false);
  const [error, setError] = useState("");

  const refreshLists = useCallback(() => {
    void Promise.all([api.projects(), api.analyses()])
      .then(([p, a]) => { setProjects(p); setAnalyses(a); setListFailed(false); setLoaded(true); })
      .catch(() => { setListFailed(true); setLoaded(true); });
  }, [api]);
  const openProject = useCallback((id: string) => {
    setOpening(true);
    void api.project(id).then(value => { setError(""); setOpen({ kind: "project", value }); })
      .catch(reason => setError(failureText(reason))).finally(() => setOpening(false));
  }, [api]);
  const openAnalysis = useCallback((id: string) => {
    setOpening(true);
    void api.analysis(id).then(value => { setError(""); setOpen({ kind: "analysis", value }); })
      .catch(reason => setError(failureText(reason))).finally(() => setOpening(false));
  }, [api]);
  const loadCatalog = useCallback(() => { void api.catalog().then(setCatalog).catch(reason => setError(failureText(reason))); }, [api]);

  useEffect(() => {
    loadCatalog();
    refreshLists();
    const sync = () => {
      const { feature: next, projectId, analysisId } = readLocation();
      setFeature(next);
      if (projectId) openProject(projectId); else if (analysisId) openAnalysis(analysisId); else setOpen(null);
    };
    sync();
    // 浏览器前进/后退：按地址栏切回对应的功能、项目或拆解
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, [loadCatalog, refreshLists, openProject, openAnalysis]);

  // 历史里有在跑的：每 6 秒刷新卡片状态
  const listBusy = analyses.some(analysisBusy) || projects.some(item => item.plan_status === "planning" || item.final_status === "running");
  useEffect(() => {
    if (!listBusy) return;
    const timer = setTimeout(refreshLists, 6000);
    return () => clearTimeout(timer);
  }, [listBusy, projects, analyses, refreshLists]);

  const go = (query: string) => window.history.pushState(null, "", `${window.location.pathname}${query}`);
  const pick = (next: FeatureId) => { setFeature(next); setOpen(null); setDrawer(false); go(`?f=${next}`); };
  const created = (value: Created) => {
    setDrawer(false); refreshLists();
    if (value.kind === "project") { go(`?p=${value.id}`); openProject(value.id); setTab("projects"); }
    else { go(`?a=${value.id}`); openAnalysis(value.id); setTab("analyses"); }
  };
  const back = () => { const next = featureOf(open) ?? feature; setOpen(null); setFeature(next); go(`?f=${next}`); refreshLists(); };

  const ready = analyses.filter(item => item.status === "ready");
  // 生成开关关着：只开放视频反推提示词（已有作品仍可打开、合成、下载）
  const paused = catalog ? !catalog.generate_enabled : false;
  const shown: FeatureId = paused ? "prompts" : feature;
  const running = projects.filter(item => item.plan_status === "planning" || item.final_status === "running").length + analyses.filter(analysisBusy).length;
  const inside = Boolean(open) || opening;

  return <main className={`${styles.page} ${styles.app}`}>
    <header className={styles.top}>
      {inside
        ? <button type="button" className={styles.linkButton} onClick={back}><ArrowLeft size={15} />返回</button>
        : <Link href="/ecom-video" className={styles.linkButton}><ArrowLeft size={15} />电商视频生成</Link>}
      <strong>对标做同款</strong>
      {!inside
        ? <button type="button" className={`${styles.linkButton} ${styles.historyToggle}`} aria-expanded={drawer} onClick={() => setDrawer(value => !value)}>
          <History size={15} />历史{running > 0 && <em className={styles.hint}>&nbsp;{running} 个进行中</em>}</button>
        : <span />}
    </header>
    {error && catalog && <p role="alert" className={`${styles.error} ${styles.historyEmpty}`}>{error}</p>}
    {error && !catalog && <div className={styles.pageRetry} role="alert"><p>{error}</p>
      <button type="button" className={styles.secondary} onClick={() => { setError(""); loadCatalog(); }}>重新加载</button></div>}
    {!catalog && !error && <div className={styles.loading}><LoaderCircle size={22} className={styles.spin} /></div>}
    {catalog && !catalog.enabled && <div className={styles.loading}><p>电商视频生成暂未开放，功能正在准备中。</p></div>}
    {catalog?.enabled && (inside
      ? opening && !open
        ? <div className={styles.loading}><LoaderCircle size={22} className={styles.spin} /></div>
        : open?.kind === "project"
          ? <ProjectView key={open.value.project.id} initial={open.value} api={api} onChanged={refreshLists} paused={paused} />
          : open?.kind === "analysis" && <AnalysisView key={open.value.id} initial={open.value} api={api} onChanged={refreshLists} />
      : <div className={styles.studio}>
        <FunctionRail active={shown} onPick={pick} paused={paused} />
        <div className={styles.center}><CreateForm key={shown} feature={shown} api={api} catalog={catalog} ready={ready} onCreated={created} /></div>
        <HistoryPanel api={api} projects={projects} analyses={analyses} loaded={loaded} failed={listFailed} open={drawer} tab={tab} onTab={setTab}
          onClose={() => setDrawer(false)} onChanged={refreshLists}
          onOpenProject={id => { setDrawer(false); go(`?p=${id}`); openProject(id); }}
          onOpenAnalysis={id => { setDrawer(false); go(`?a=${id}`); openAnalysis(id); }} />
      </div>)}
  </main>;
}
