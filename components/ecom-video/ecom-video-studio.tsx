"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowLeft, History, LoaderCircle } from "lucide-react";
import { failureText } from "@/features/ecom-video/errors";
import { ecomVideoApi, type EcomCatalog, type EcomProject, type EcomSummary } from "@/features/ecom-video/api";
import { CreateBox, type CreateFeature } from "./create-box";
import { ProjectView } from "./project-view";
import { FunctionRail, HistoryPanel } from "./side-panels";
import styles from "./ecom-video.module.css";

const DEFAULT_FEATURE = "free";

/** 地址栏：?f=功能（自由创作或场景 id），?p=项目 id。 */
function readLocation() {
  const query = new URLSearchParams(window.location.search);
  return { feature: query.get("f") || DEFAULT_FEATURE, projectId: query.get("p") };
}

/** 项目是从哪个功能做出来的：返回创作框时回到那一项。 */
function featureOf(project: EcomProject) {
  if (project.mode === "single") return "free";
  return project.scenario || DEFAULT_FEATURE;
}

export function EcomVideoStudio({ workspaceId }: { workspaceId: string }) {
  const api = useMemo(() => ecomVideoApi(workspaceId), [workspaceId]);
  const [catalog, setCatalog] = useState<EcomCatalog>();
  const [items, setItems] = useState<EcomSummary[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [listFailed, setListFailed] = useState(false);
  // 页面只在浏览器里渲染（权限闸门在客户端判定），可以直接读地址栏
  const [feature, setFeature] = useState(() => readLocation().feature);
  const [project, setProject] = useState<EcomProject>();
  const [drawer, setDrawer] = useState(false);
  const [error, setError] = useState("");
  // 读不到历史时保留已有卡片，只在一张都没有时显示「重新读取」
  const refreshList = useCallback(() => {
    void api.list().then(list => { setItems(list); setListFailed(false); setLoaded(true); }).catch(() => { setListFailed(true); setLoaded(true); });
  }, [api]);
  const openProject = useCallback((id: string) => {
    void api.get(id).then(value => { setError(""); setProject(value); }).catch(reason => setError(failureText(reason)));
  }, [api]);

  useEffect(() => {
    void api.catalog().then(setCatalog).catch(reason => setError(failureText(reason)));
    refreshList();
    const projectId = readLocation().projectId;
    if (projectId) openProject(projectId);
    // 浏览器前进/后退：按地址栏切回对应的功能或项目
    const sync = () => {
      const { feature: next, projectId: id } = readLocation();
      setFeature(next);
      if (id) openProject(id); else setProject(undefined);
    };
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, [api, refreshList, openProject]);

  // 历史里有在生成的项目时，每 6 秒刷新一次卡片状态
  const listBusy = items.some(item => item.status === "generating" || item.status === "planning");
  useEffect(() => {
    if (!listBusy) return;
    const timer = setTimeout(refreshList, 6000);
    return () => clearTimeout(timer);
  }, [listBusy, items, refreshList]);

  const go = (query: string) => window.history.pushState(null, "", `${window.location.pathname}${query}`);
  const pick = (next: string) => { setFeature(next); setProject(undefined); setDrawer(false); go(`?f=${encodeURIComponent(next)}`); };
  const show = (value: EcomProject) => { setProject(value); setDrawer(false); go(`?p=${value.id}`); refreshList(); };
  const openFromHistory = (id: string) => { setDrawer(false); go(`?p=${id}`); openProject(id); };
  const back = () => { const next = project ? featureOf(project) : feature; setProject(undefined); setFeature(next); go(`?f=${encodeURIComponent(next)}`); refreshList(); };

  const scenarios = catalog?.scenarios ?? [];
  const available = (id: string) => id === "free" || scenarios.some(item => item.id === id);
  const scenario = scenarios.find(item => item.id === feature);
  const current: CreateFeature = scenario ? { kind: "scenario", scenario } : { kind: "free" };
  const currentId = scenario ? scenario.id : "free";
  const generating = items.filter(item => item.status === "generating" || item.status === "planning").length;

  return <main className={`${styles.page} ${styles.app}`}>
    <header className={styles.top}>
      {project
        ? <button type="button" className={styles.linkButton} onClick={back}><ArrowLeft size={15} />返回创作</button>
        : <Link href="/video" className={styles.linkButton}><ArrowLeft size={15} />视频创作</Link>}
      <strong>电商视频生成</strong>
      {!project
        ? <button type="button" className={`${styles.linkButton} ${styles.historyToggle}`} aria-expanded={drawer} onClick={() => setDrawer(value => !value)}>
          <History size={15} />生成历史{generating > 0 && <em>{generating} 个生成中</em>}</button>
        : <span />}
    </header>
    {error && catalog && <p role="alert" className={`${styles.error} ${styles.pageError}`}>{error}</p>}
    {error && !catalog && <div className={styles.pageRetry} role="alert"><p>{error}</p>
      <button type="button" className={styles.secondary} onClick={() => { setError(""); void api.catalog().then(setCatalog).catch(reason => setError(failureText(reason))); }}>重新加载</button></div>}
    {!catalog && !error && <div className={styles.loading}><LoaderCircle size={22} className={styles.spin} /></div>}
    {catalog && !catalog.enabled && <div className={styles.loading}><p>电商视频生成暂未开放，功能正在准备中。</p></div>}
    {catalog?.enabled && (project
      ? <div className={styles.workspace}><ProjectView key={project.id} project={project} catalog={catalog} api={api} setProject={setProject} /></div>
      : <div className={styles.studio}>
        <FunctionRail active={currentId} available={available} onPick={pick} />
        <div className={styles.center}><CreateBox key={currentId} feature={current} catalog={catalog} api={api} onCreated={show} /></div>
        <HistoryPanel items={items} loaded={loaded} failed={listFailed} api={api} open={drawer} onClose={() => setDrawer(false)} onOpen={openFromHistory} onRemoved={refreshList} onRetry={refreshList} />
      </div>)}
  </main>;
}
