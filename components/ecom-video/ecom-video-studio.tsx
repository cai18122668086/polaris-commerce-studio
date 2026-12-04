"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { ArrowLeft, History } from "@/components/aurora/filled-icons";
import { failureText } from "@/features/ecom-video/errors";
import { ecomVideoApi, type EcomCatalog, type EcomProject, type EcomSummary } from "@/features/ecom-video/api";
import { pickFeature } from "@/features/ecom-video/rules";
import { CreateBox } from "./create-box";
import { ProjectView } from "./project-view";
import { CANVAS_ITEM, currentFeature, DESK_FEATURE, FREE_FEATURE, SOON_FEATURES } from "./sections";
import { FunctionRail, HistoryPanel } from "./side-panels";
import { TalkCreate } from "./talk-create";
import { TalkView } from "./talk-view";
import styles from "./ecom-video.module.css";

/** 地址栏：?f=功能（desk 桌拍带货、free 自由创作；不写时默认桌拍带货；旧的 handheld / demo / unbox 也打开桌拍带货），?p=项目 id。 */
function readLocation() {
  const query = new URLSearchParams(window.location.search);
  return { feature: currentFeature(query.get("f") || DESK_FEATURE), projectId: query.get("p") };
}

/** 项目是从哪个功能做出来的：返回创作框时回到那一项（旧的手持讲解项目、场景项目回到桌拍带货）。 */
function featureOf(project: EcomProject) {
  if (project.mode === "single") return FREE_FEATURE;
  if (project.mode === "talk") return currentFeature(project.feature || DESK_FEATURE);
  return DESK_FEATURE;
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

  // 左栏：自由创作一直在；电商视频的功能认 catalog.features；「即将上线」的照常显示（不可点）
  const features = catalog?.features ?? [];
  const available = (id: string) => id === FREE_FEATURE || SOON_FEATURES.includes(id) || features.some(item => item.id === id && item.enabled);
  // 地址栏要的功能没开（或是已收掉的旧场景）时回到桌拍带货，桌拍带货也没开时回到自由创作
  const currentId = pickFeature(SOON_FEATURES.includes(feature) ? null : feature, features);
  const talkFeature = features.find(item => item.id === currentId && item.enabled && !item.legacy);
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
      ? <div className={styles.workspace}>{project.mode === "talk"
        ? <TalkView key={project.id} project={project} catalog={catalog} api={api} setProject={setProject} />
        : <ProjectView key={project.id} project={project} catalog={catalog} api={api} setProject={setProject} />}</div>
      : <div className={styles.studio}>
        <FunctionRail active={currentId} available={available} soon={id => id === CANVAS_ITEM && !catalog.canvas_enabled} onPick={pick} />
        <div className={styles.center}>{talkFeature
          ? <TalkCreate key={currentId} feature={talkFeature} catalog={catalog} api={api} onCreated={show} />
          : <CreateBox key="free" feature={{ kind: "free" }} catalog={catalog} api={api} onCreated={show} />}</div>
        <HistoryPanel items={items} loaded={loaded} failed={listFailed} api={api} open={drawer} onClose={() => setDrawer(false)} onOpen={openFromHistory} onRemoved={refreshList} onRetry={refreshList} />
      </div>)}
  </main>;
}
