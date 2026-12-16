"use client";

import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, Expand, FileVideo, ImagePlus, Send, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  isReplicaRunning, materialSlots, replicaStatus,
  type Audio, type Draft, type OutputResolution, type ReplicaApi, type ReplicaProject, type Shot, type Slot,
} from "@/features/video-replica/api";
import { REPLICA_HOME } from "@/features/video-replica/routes";
import { errorMessage } from "@/lib/api/request";
import { ReplicaResolutionSelect, resolutionLabels, useReplicaOutputResolutions } from "./replica-resolution";
import { ReplicaLinkForm, ReplicaSourceOptions, type SourceMode } from "./replica-source-link";
import styles from "./replica-studio.module.css";

export const slotLabels: Record<Slot, string> = { person: "人物图", product: "商品图", scene: "场景图" };
const analysisLabels: Record<string, string> = {
  cutting: "正在拆解镜头", transcribing: "正在识别声音", describing: "正在观察镜头",
  summarizing: "正在整理参考结构",
};

type Action = () => Promise<ReplicaProject>;

export function ReplicaProjectView({ api, id, workspaceId }: { api: ReplicaApi; id: string; workspaceId: string }) {
  const client = useQueryClient();
  const [version, selectVersion] = useState<string>();
  const projectKey = ["video-replica", workspaceId, "project", id];
  const key = [...projectKey, version ?? "latest"];
  const project = useQuery({
    queryKey: key, queryFn: () => api.detail(id, version),
    refetchInterval: query => isReplicaRunning(query.state.data?.status) ? 2400 : false,
  });
  async function apply(action: Action) {
    const change = await action();
    if (!version || change.version?.id === change.latest_version) {
      client.setQueryData([...projectKey, "latest"], change);
    }
    if (version) client.setQueryData(key, change);
    await client.invalidateQueries({ queryKey: ["video-replica", workspaceId, "projects"] });
    await client.invalidateQueries({ queryKey: ["video-replica", workspaceId, "materials"] });
    return change;
  }
  if (!project.data) {
    return <section className={styles.panel}>
      {project.error ? <><p role="alert">{errorMessage(project.error)}</p>
        <button className={styles.button} type="button" onClick={() => void project.refetch()}>重新读取</button></>
        : <p role="status">正在打开项目…</p>}
    </section>;
  }
  return <ProjectBody api={api} project={project.data} workspaceId={workspaceId} version={version}
    selectVersion={selectVersion} apply={apply} refresh={() => void project.refetch()} />;
}

function ProjectBody({ api, project, workspaceId, version, selectVersion, apply, refresh }: {
  api: ReplicaApi;
  project: ReplicaProject;
  workspaceId: string;
  version?: string;
  selectVersion: (version?: string) => void;
  apply: (action: Action) => Promise<ReplicaProject>;
  refresh: () => void;
}) {
  const [draft, setDraft] = useState<Draft>(() => ({
    title: project.title, requirement: project.requirement, audio: project.audio,
  }));
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const [history, setHistory] = useState(false);
  const [details, setDetails] = useState(false);
  const [expandedVersion, setExpandedVersion] = useState<string>();
  const [confirmation, setConfirmation] = useState(false);
  const [resolution, setResolution] = useState<OutputResolution>("720p");
  const [compare, setCompare] = useState(true);
  const [zoom, setZoom] = useState<"source" | "film" | null>(null);
  const [replace, setReplace] = useState(false);
  const [replacementConsent, setReplacementConsent] = useState(false);
  const [replacementMode, setReplacementMode] = useState<SourceMode>("file");

  const changeField = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft(old => ({ ...old, [key]: value }));
  const result = useRef<HTMLElement>(null);
  const assistant = useRef<HTMLTextAreaElement>(null);
  const requirement = useRef<HTMLTextAreaElement>(null);
  const current = project.version;
  const resolutions = useReplicaOutputResolutions(api, workspaceId, confirmation);
  const historical = Boolean(version && version !== project.latest_version);
  const running = isReplicaRunning(project.status);
  const locked = pending || historical;
  const changed = (
    draft.requirement !== project.requirement || draft.audio !== project.audio || draft.title !== project.title
  );
  const canProduce = Boolean(!locked && current && project.credits !== null
    && (current.status === "review" || current.status === "failed") && !changed);
  const resolutionLocked = Boolean(current && current.output_resolution !== "720p");
  const canConfirm = canProduce && (resolutionLocked || resolutions.includes(resolution));

  async function run(action: Action, success?: string) {
    setPending(true);
    setError("");
    setNotice("");
    try {
      const response = await apply(action);
      if (success) setNotice(success);
      return response;
    } catch (reason) {
      setError(errorMessage(reason));
      return null;
    } finally {
      setPending(false);
    }
  }

  async function replaceWith(action: Action) {
    const response = await run(action, "原片已更换");
    if (response) {
      setExpandedVersion(current?.id);
      setReplace(false);
    }
  }

  async function discuss(note: string) {
    const response = await run(() => api.discuss(project.id, project.revision, draft, note));
    if (response) {
      setDraft({ title: response.title, requirement: response.requirement, audio: response.audio });
      setMessage("");
    }
  }

  function continueEditing() {
    if (historical) {
      selectVersion(undefined);
      return;
    }
    setExpandedVersion(current?.id);
    assistant.current?.scrollIntoView({ block: "center" });
    assistant.current?.focus();
  }

  function confirm() {
    if (!current || !canConfirm || project.credits === null) return;
    const credits = project.credits;
    setConfirmation(false);
    void run(() => api.produce(project.id, current.id, credits, project.revision, resolution)).then(response => {
      if (response) result.current?.scrollIntoView({ block: "start" });
    });
  }

  const source = api.source(project.id, historical ? current?.id : undefined);
  const film = current?.has_film ? api.film(project.id, current.id) : null;
  const filmLabel = current?.film_resolution ? resolutionLabels[current.film_resolution] : null;
  const compact = Boolean(film && current?.status === "ready" && expandedVersion !== current.id
    && (historical || !changed));
  const canDiscuss = !locked && !running && project.status !== "reconciliation"
    && Boolean(draft.requirement.trim() || project.materials.length || message.trim());

  const replacementRights = <label className={styles.consent}>
    <input type="checkbox" checked={replacementConsent} disabled={pending}
      onChange={event => setReplacementConsent(event.target.checked)} />
    我确认有权使用这条原片
  </label>;

  return <>
    <div className={styles.workspace}>
      <div className={styles.mainColumn}>
        <header className={styles.projectHeader}>
          <Link href={REPLICA_HOME + "/projects"} className={styles.projectBack}>
            <ArrowLeft size={15} aria-hidden="true" /> 返回我的项目
          </Link>
          <div className={styles.projectTitle}>
            <h1>{project.title}</h1>
            <div className={styles.actions}>
              <button type="button" className={styles.button} onClick={() => result.current?.scrollIntoView()}>
                查看制作进度
              </button>
              <button type="button" className={styles.button} onClick={() => setHistory(true)}>历史版本</button>
            </div>
          </div>
        </header>
        {(error || notice) && <p className={error ? styles.error : styles.notice} role={error ? "alert" : "status"}>{error || notice}</p>}
        {historical && <p className={styles.notice}>正在查看历史版本 v{current?.number}。 <button type="button"
          className={styles.button} onClick={() => selectVersion(undefined)}>回到最新版本</button></p>}
        <div className={compact ? styles.inputOverview : styles.inputs}>
          <section className={compact ? styles.inputSummary : styles.panel}>
            <header className={styles.panelHeader}>
              <h2>原片</h2>
              {!compact && <div className={styles.actions}>
                <button type="button" className={styles.button} onClick={() => setZoom("source")}>放大</button>
                <button type="button" className={styles.button} disabled={locked} onClick={() => setReplace(true)}>更换</button>
              </div>}
            </header>
            {compact ? <div className={styles.summaryActions}>
              <span><FileVideo size={16} aria-hidden="true" />{project.source_duration
                ? project.source_duration.toFixed(1) + " 秒" : "已添加原片"}</span>
              <button type="button" className={styles.textButton} onClick={() => setZoom("source")} aria-label="预览原片">预览</button>
              {!historical && <button type="button" className={styles.textButton} disabled={locked}
                onClick={() => setReplace(true)}>更换</button>}
            </div> : <video className={styles.sourceVideo} key={project.source_id} src={source}
              preload="metadata" controls playsInline aria-label="项目原片" />}
          </section>
          <ReferencePanel api={api} project={project} workspaceId={workspaceId} historical={historical}
            compact={compact} disabled={locked} onAction={action => { void run(action); }} />
          {compact && <section className={styles.inputSummary}>
            <header className={styles.panelHeader}><h2>复刻需求</h2></header>
            <div className={styles.summaryActions}>
              <p className={styles.summaryText}>{project.requirement || "未填写需求"}</p>
              <button type="button" className={styles.textButton} disabled={pending} onClick={() => {
                setExpandedVersion(current?.id);
                requestAnimationFrame(() => requirement.current?.focus());
              }}>{historical ? "查看" : "编辑"}</button>
            </div>
          </section>}
        </div>
        {!compact && <section className={styles.panel}>
          <label className={styles.field}><span>复刻需求</span>
            <textarea ref={requirement} placeholder="例如，保留原片的动作与节奏，换成参考图里的人物。" maxLength={5000}
              value={historical ? project.requirement : draft.requirement} readOnly={historical}
              onChange={event => changeField("requirement", event.target.value)} />
          </label>
          <details className={styles.settings}>
            <summary>更多设置</summary>
            <label className={styles.field}>项目名称<input value={draft.title} maxLength={120}
              readOnly={historical} onChange={event => changeField("title", event.target.value)} /></label>
            <label className={styles.field}>声音<select value={historical ? project.audio : draft.audio} disabled={historical}
              onChange={event => changeField("audio", event.target.value as Audio)}>
              <option value="voiceover">AI 配音口播</option><option value="clips">成片片段原声</option><option value="source">保留原片声音</option><option value="mute">静音</option>
            </select></label>
          </details>
          <div className={styles.endActions}>
            <button type="button" className={styles.button} disabled={locked || !draft.title.trim() || !changed}
              onClick={() => void run(() => api.draft(project.id, project.revision, draft), "草稿已保存")}>保存草稿</button>
            <button type="button" className={styles.primary} disabled={!canDiscuss || !draft.title.trim()}
              onClick={() => void discuss(message)}>{current ? "继续讨论" : "交给助手"}</button>
          </div>
        </section>}
        <section className={styles.panel} data-collapsed={compact && !details || undefined} aria-label="镜头方案">
          <header className={styles.panelHeader}><h2>镜头方案</h2><div className={styles.actions}>
            {project.shots.length > 0 && <button type="button" className={styles.button}
              aria-expanded={details} onClick={() => setDetails(value => !value)}>制作细节</button>}
            {canProduce && <button type="button" className={styles.primary}
              onClick={() => { setResolution(current?.output_resolution ?? "720p"); setConfirmation(true); }}>
              {current?.status === "failed" ? "继续制作" : "确认制作"}</button>}
          </div></header>
          {(!compact || details) && <>
            <p className={styles.muted}>{current?.summary || (current?.status === "planning"
              ? analysisLabels[project.analysis_stage ?? ""] || "正在拟定镜头方案"
              : project.error || (current ? "查看制作细节，逐镜核对画面与动作。" : "添加参考素材或填写需求后，交给助手拟定方案。"))}</p>
            {current && <p className={styles.muted}>方案 v{current.number}{project.credits !== null ? " · 本次预计 " + project.credits + " 积分" : ""}</p>}
            {!historical && current?.status === "review" && (changed || project.credits === null)
              && <p className={styles.muted}>草稿或素材有改动。继续讨论后可确认新方案。</p>}
          </>}
          {details && current && <div className={styles.shots}>
            {project.shots.map(shot => <ShotEditor key={shot.id + shot.image_prompt + shot.video_prompt} shot={shot}
              readOnly={locked || current.status !== "review" || project.credits === null}
              onSave={(image, video) => void run(() => api.editShot(project.id, current.id, shot.id, project.revision, image, video))} />)}
          </div>}
        </section>
      </div>
      <aside className={styles.agent} aria-label="与 Agent 讨论">
        <header><h2>极光助手</h2></header>
        <div className={styles.context}><span>项目上下文</span><span>{current ? "方案 v" + current.number : "草稿"}</span></div>
        <div className={styles.conversation} role="log" aria-label="项目对话">
          {project.versions.slice().reverse().map(item => <div key={item.id}>
            <p className={styles.fromUser}>{item.message || item.instruction || "按参考素材拟定方案"}</p>
            <p className={styles.fromAgent}>{item.summary || replicaStatus[item.status]}</p>
          </div>)}
        </div>
        <form onSubmit={event => { event.preventDefault(); if (canDiscuss && message.trim()) void discuss(message); }}>
          <textarea ref={assistant} aria-label="补充要求或和助手讨论" maxLength={2000}
            disabled={locked} value={message} onChange={event => setMessage(event.target.value)}
            placeholder="补充要求或和助手讨论…" />
          <div className={styles.endActions}><button type="submit" className={styles.primary}
            disabled={!canDiscuss || !message.trim() || !draft.title.trim()}><Send size={15} /> 发送</button></div>
        </form>
      </aside>
      <section className={styles.panel + " " + styles.result} ref={result} aria-labelledby="project-result-title">
        {film && current ? <>
          <header className={styles.panelHeader}>
            <h2 id="project-result-title">本次成片 <span className={styles.versionBadge}>
              v{current.number}{filmLabel ? ` · ${filmLabel}` : ""}
            </span></h2>
            <div className={styles.actions}>
              <button type="button" className={styles.button}
                onClick={() => setCompare(value => !value)}>{compare ? "只看成片" : "对比原片"}</button>
              <button type="button" className={styles.button} onClick={continueEditing}>{historical ? "回到最新版本继续改版" : "继续改版"}</button>
              <button type="button" className={styles.button} onClick={() => setZoom("film")}><Expand size={15} /> 放大对比</button>
              <a className={styles.primary} href={api.film(project.id, current.id, true)}>
                <Download size={16} /> {filmLabel ? `下载 ${filmLabel} 成片` : "下载成片"}
              </a>
            </div>
          </header>
          {filmLabel && current.film_resolution !== current.output_resolution && <p role="status" className={styles.muted}>
            所选的 {resolutionLabels[current.output_resolution]} 暂未交付，当前可下载 {filmLabel} 成片。
          </p>}
          <Players film={film} source={api.source(project.id, current.id)} compare={compare} />
        </> : <>
          <header className={styles.panelHeader}>
            <h2 id="project-result-title">制作进度</h2>
            <button type="button" className={styles.button} onClick={refresh}>刷新进度</button>
          </header>
          <p role="status" className={styles.muted}>
            {current ? replicaStatus[current.status] : "等待确定镜头方案"}
            {current && (current.status === "producing" || current.status === "composing")
              ? ` · ${resolutionLabels[current.output_resolution]} 成片` : ""}
          </p>
          {project.shots.length > 0 && current?.status !== "review" && current?.status !== "ready" && <ul className={styles.progress}>
            {project.shots.map(shot =>
              <li key={shot.id}><strong>镜头 {shot.position}</strong><span>{shotLabel(shot)}</span>{shot.error && <span>{shot.error}</span>}</li>)}
          </ul>}
        </>}
      </section>
    </div>
    {history && <Dialog title="历史版本" onClose={() => setHistory(false)}>
      {!project.versions.length && <p className={styles.muted}>已有方案和成片会出现在这里。</p>}
      <div className={styles.history}>{project.versions.map(item => <button type="button" key={item.id}
        onClick={() => { selectVersion(item.id === project.latest_version ? undefined : item.id); setHistory(false); }}>
        <strong>方案 v{item.number}</strong><span>{replicaStatus[item.status]}</span>
        <time>{new Date(item.created_at).toLocaleString("zh-CN")}</time>
      </button>)}</div>
    </Dialog>}
    {confirmation && <Dialog title="确认制作" onClose={() => setConfirmation(false)}>
      <p>按方案 v{current?.number} 制作，预计使用 {project.credits} 积分。</p>
      <ReplicaResolutionSelect available={resolutions} value={resolution} onChange={setResolution} locked={resolutionLocked} />
      <div className={styles.endActions}>
        <button type="button" className={styles.button} onClick={() => setConfirmation(false)}>返回核对</button>
        <button type="button" className={styles.primary} disabled={!canConfirm} onClick={confirm}>开始制作</button>
      </div>
    </Dialog>}
    {zoom && <Dialog title={zoom === "film" ? "原片与成片对比" : "原片"} onClose={() => setZoom(null)}>
      {zoom === "film" && film && current
        ? <Players film={film} source={api.source(project.id, current.id)} compare />
        : <video className={styles.sourceVideo} src={source} controls playsInline preload="metadata" aria-label="原片放大预览" />}
    </Dialog>}
    {replace && <Dialog title="更换原片" onClose={() => setReplace(false)}>
      <div className={styles.replaceSource}>
        <p>既有版本会继续使用当时的原片。更换后可重新讨论并制作新版本。</p>
        <ReplicaSourceOptions mode={replacementMode} disabled={pending} onChange={mode => {
          setReplacementMode(mode);
          setError("");
        }} />
        {replacementMode === "link" ? <ReplicaLinkForm consent={replacementConsent} pending={pending}
          onImport={(text, requestId) => replaceWith(() => api.replaceReference(project.id, text, requestId, project.revision))}>
          {replacementRights}
        </ReplicaLinkForm> : <div>
          {replacementRights}
          <label className={styles.primary}>选择新原片<input type="file" className={styles.fileInput} aria-label="选择新原片"
            accept=".mp4,.mov,.m4v,.webm" disabled={!replacementConsent || pending} onChange={event => {
              const file = event.target.files?.[0];
              if (file) void replaceWith(() => api.replaceSource(project.id, file, project.revision));
            }} /></label>
        </div>}
        {error && <p className={styles.error} role="alert">{error}</p>}
      </div>
    </Dialog>}
  </>;
}

function shotLabel(shot: Shot) {
  if (shot.video_status === "reconciliation") return "待核对";
  if (shot.video_status === "ready") return "镜头已生成";
  if (shot.video_status === "running") return "正在生成镜头";
  if (shot.video_status === "waiting") return "等上一段完成后接着生成";
  if (shot.image_status === "running") return "正在准备首帧";
  if (shot.error) return "需要处理";
  return "待制作";
}

function ShotEditor({ shot, readOnly, onSave }: { shot: Shot; readOnly: boolean; onSave: (image: string, video: string) => void }) {
  const [image, setImage] = useState(shot.image_prompt);
  const [motion, setMotion] = useState(shot.video_prompt);
  return <section>
    <h3>镜头 {shot.position} <small>{shot.start.toFixed(1)}–{shot.end.toFixed(1)} 秒</small></h3>
    {shot.note && <p className={styles.muted}>{shot.note}</p>}
    <label className={styles.field}>画面<textarea value={image} readOnly={readOnly} maxLength={1500}
      onChange={event => setImage(event.target.value)} /></label>
    <label className={styles.field}>动作<textarea value={motion} readOnly={readOnly} maxLength={1500}
      onChange={event => setMotion(event.target.value)} /></label>
    {!readOnly && <button type="button" className={styles.button} disabled={!image.trim() || !motion.trim()}
      onClick={() => onSave(image, motion)}>保存镜头</button>}
  </section>;
}

function ReferencePanel({ api, project, workspaceId, historical, compact, disabled, onAction }: {
  api: ReplicaApi; project: ReplicaProject; workspaceId: string; historical: boolean;
  compact: boolean; disabled: boolean; onAction: (action: Action) => void;
}) {
  const [slot, setSlot] = useState<Slot>("person");
  const [choosing, setChoosing] = useState(false);
  const library = useQuery({
    queryKey: ["video-replica", workspaceId, "materials"],
    queryFn: api.materials, enabled: choosing,
  });
  const slotPicker = <select value={slot} aria-label="参考图类型" disabled={disabled}
    onChange={event => setSlot(event.target.value as Slot)}>
    {materialSlots.map(item => <option key={item} value={item}>{slotLabels[item]}</option>)}
  </select>;
  return <section className={compact ? styles.inputSummary : styles.panel}>
    <header className={styles.panelHeader}><h2>参考图</h2>
      {!compact && !historical && <button type="button" className={styles.button} disabled={disabled}
        onClick={() => setChoosing(true)}><ImagePlus size={16} /> 选择素材</button>}
    </header>
    {compact ? <div className={styles.summaryActions}>
      {project.materials.length > 0 && <span>{project.materials.map(item => slotLabels[item]).join("、")}</span>}
      {!historical ? <button type="button" className={styles.textButton} disabled={disabled}
        onClick={() => setChoosing(true)}><ImagePlus size={16} aria-hidden="true" /> 选择素材</button>
        : project.materials.length === 0 && <span>未添加参考图</span>}
    </div> : <>
      <div className={styles.referenceImages}>
        {project.materials.map(item => <figure key={item}>
          <img src={api.material(project.id, item, historical ? project.version?.id : undefined, project.revision)} alt={slotLabels[item]} />
          <figcaption>{slotLabels[item]}
            {!historical && <button type="button" disabled={disabled} onClick={() => onAction(
              () => api.removeMaterial(project.id, item, project.revision)
            )}>移除</button>}
          </figcaption>
        </figure>)}
        {project.materials.length === 0 && <p className={styles.empty}>可选人物、商品或场景图。</p>}
      </div>
      {!historical && <div className={styles.actions}>
        {slotPicker}
        <label className={styles.button}>{project.materials.includes(slot) ? "更换参考图" : "上传参考图"}
          <input type="file" className={styles.fileInput} accept="image/jpeg,image/png,image/webp"
            aria-label={"上传" + slotLabels[slot]} disabled={disabled} onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) onAction(() => api.setMaterial(project.id, slot, project.revision, file));
            }} />
        </label>
      </div>}
    </>}
    {choosing && <Dialog title={compact ? "选择素材" : "选择" + slotLabels[slot]} onClose={() => setChoosing(false)}>
      {compact && <div className={styles.actions}>{slotPicker}</div>}
      {library.isPending && <p>正在读取素材库…</p>}
      {library.error && <p role="alert" className={styles.error}>{errorMessage(library.error)}</p>}
      <div className={styles.pickMaterial}>
        {(library.data ?? []).filter(item => item.slot === slot).map(item => <button type="button" key={item.project_id}
          className={styles.button} disabled={disabled} onClick={() => {
            onAction(() => api.setMaterial(project.id, slot, project.revision, item.project_id));
            setChoosing(false);
          }}>
          { }
          <img src={api.material(item.project_id, slot)} alt="" />{item.title}
        </button>)}
      </div>
      {!library.isPending && !(library.data ?? []).some(item => item.slot === slot) && <p>暂无此类参考图。</p>}
    </Dialog>}
  </section>;
}

function Players({ film, source, compare }: { film: string; source?: string; compare: boolean }) {
  return <div className={styles.players} data-compare={compare}>
    {compare && <figure><figcaption>原片</figcaption><video controls playsInline preload="metadata" src={source} aria-label="原片播放" /></figure>}
    <figure><figcaption>成片</figcaption><video controls playsInline preload="metadata" src={film} aria-label="成片播放" /></figure>
  </div>;
}

function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => { if (dialog?.open) dialog.close(); };
  }, []);
  return <dialog className={styles.dialog} ref={ref} aria-label={title} onClose={onClose}>
    <header className={styles.panelHeader}><h2>{title}</h2>
      <button type="button" className={styles.button} onClick={() => ref.current?.close()} aria-label="关闭"><X size={17} /></button>
    </header>
    {children}
  </dialog>;
}
