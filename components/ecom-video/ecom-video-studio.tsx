"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { ArrowLeft } from "@/components/aurora/filled-icons";
import { useVideoNav, type VideoNavKey } from "@/components/video-shell/video-shell";
import { failureText } from "@/features/ecom-video/errors";
import { ecomVideoApi, type EcomCatalog, type EcomProject, type EcomSummary } from "@/features/ecom-video/api";
import { pickFeature } from "@/features/ecom-video/rules";
import { CreateBox } from "./create-box";
import { ProjectView } from "./project-view";
import { currentFeature, DESK_FEATURE, FREE_FEATURE, KOUBO_FEATURE, SOON_FEATURES, WEAR_FEATURE } from "./sections";

const FEATURE_TITLES: Record<string, string> = { [DESK_FEATURE]: "桌拍带货", [KOUBO_FEATURE]: "口播带货", [WEAR_FEATURE]: "穿搭上身", [FREE_FEATURE]: "自由创作" };
import { RecentGrid } from "./side-panels";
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
  const pick = (next: string) => { setFeature(next); setProject(undefined); go(`?f=${encodeURIComponent(next)}`); };
  const show = (value: EcomProject) => { setProject(value); go(`?p=${value.id}`); refreshList(); };
  const openFromHistory = (id: string) => { go(`?p=${id}`); openProject(id); window.scrollTo({ top: 0 }); };
  const back = () => { const next = project ? featureOf(project) : feature; setProject(undefined); setFeature(next); go(`?f=${encodeURIComponent(next)}`); refreshList(); };

  const features = catalog?.features ?? [];
  // 地址栏要的功能没开（或是已收掉的旧场景）时回到桌拍带货，桌拍带货也没开时回到自由创作
  const currentId = pickFeature(SOON_FEATURES.includes(feature) ? null : feature, features);
  const talkFeature = features.find(item => item.id === currentId && item.enabled && !item.legacy);

  const navActive = (project ? featureOf(project) : currentId) as VideoNavKey;
  const pickRef = useRef(pick);
  useEffect(() => { pickRef.current = pick; });
  const navHandler = useCallback((key: VideoNavKey) => {
    if (key !== DESK_FEATURE && key !== KOUBO_FEATURE && key !== WEAR_FEATURE && key !== FREE_FEATURE) return false;
    pickRef.current(key); return true;
  }, []);
  useVideoNav(navActive, navHandler);

  return <div className={`${styles.page} ${styles.app}`}>
    {project && <button type="button" className={styles.backLink} onClick={back}><ArrowLeft size={16} />返回{FEATURE_TITLES[featureOf(project)] ?? "创作"}</button>}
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
        <div className={styles.center}>{talkFeature
          ? <TalkCreate key={currentId} feature={talkFeature} catalog={catalog} api={api} onCreated={show} />
          : <CreateBox key="free" feature={{ kind: "free" }} catalog={catalog} api={api} onCreated={show} />}</div>
        <RecentGrid items={items} loaded={loaded} failed={listFailed} api={api} free={!talkFeature} title={FEATURE_TITLES[talkFeature ? currentId : FREE_FEATURE] ?? "电商视频"}
          also={currentId === DESK_FEATURE ? ["手持讲解"] : []} onOpen={openFromHistory} onRemoved={refreshList} onRetry={refreshList} />
      </div>)}
  </div>;
}
