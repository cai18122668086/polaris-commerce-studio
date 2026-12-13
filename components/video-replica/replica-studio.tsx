"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, Film, Images, Layers, Upload, CircleHelp } from "lucide-react";
import { useMemo, useRef, useState, type FormEvent } from "react";
import { useVideoWorkspaceGate } from "@/components/ecom-video/ecom-video-gate";
import {
  isReplicaRunning, replicaStatus, videoReplicaApi,
  type OutputResolution, type ReplicaApi, type ReplicaProject, type ReplicaSummary,
} from "@/features/video-replica/api";
import { REPLICA_HOME } from "@/features/video-replica/routes";
import { errorMessage } from "@/lib/api/request";
import { ReplicaProjectView, slotLabels } from "./replica-project";
import { ReplicaLinkForm, ReplicaSourceOptions, type SourceMode } from "./replica-source-link";
import { ReplicaResolutionSelect, useReplicaOutputResolutions } from "./replica-resolution";
import styles from "./replica-studio.module.css";
import { VideoShell, useVideoNav } from "@/components/video-shell/video-shell";
import { CreateSplit, VideoSection } from "@/components/video-shell/video-parts";
import { brandImage } from "@/lib/brand-images";

export type ReplicaScreen = "home" | "projects" | "project" | "materials" | "batches" | "help";
const projectHref = (id: string) => REPLICA_HOME + "/projects/" + id;
const acceptVideo = ".mp4,.mov,.m4v,.webm,video/mp4,video/quicktime,video/webm";
const acceptImage = "image/jpeg,image/png,image/webp";

const SUB_LABELS: Partial<Record<ReplicaScreen, string>> = { projects: "我的项目", project: "项目详情", materials: "素材库", batches: "批量复刻", help: "使用帮助" };
const HELP_HINTS = [
  "上传或通过链接导入你有权使用的原片，支持 60 秒以内的视频，单条最大 200 MB。",
  "填写复刻需求，按需补充人物、商品或场景图。继续讨论可以让助手更新镜头方案。",
  "核对方案和积分后开始制作。制作进度、成片和历史版本都保存在原项目中。",
  "批量复刻会把所选人物图与原片逐一配对，并使用同一份制作要求。",
];
/** 复刻示例（2026-12-06）：原片和成片同机位同动作，只换人和商品。图是品牌示意图（public/brand/v2-rep*.webp）。 */
const EXAMPLES = [
  { source: "v2-rep1-src", result: "v2-rep1-out", title: "手势舞卡点 → 换成你的模特", note: "保留机位、动作和节奏，换人换衣服" },
  { source: "v2-rep2-src", result: "v2-rep2-out", title: "甩包转场 → 换成你的商品", note: "保留转场动作，换模特和包" },
];

/** 右上角的问号：点开是使用帮助的小气泡（原来的「使用帮助」页仍可直接打开）。 */
function HelpButton() {
  const [open, setOpen] = useState(false);
  return <span className={styles.helpWrap} onKeyDown={event => { if (event.key === "Escape") setOpen(false); }}>
    <button type="button" className={styles.helpButton} aria-label="使用帮助" aria-expanded={open} onClick={() => setOpen(value => !value)}><CircleHelp size={20} /></button>
    {open && <div className={styles.helpPop} role="dialog" aria-label="使用帮助">
      <b>怎么用</b>
      <ol>{HELP_HINTS.map(hint => <li key={hint}>{hint}</li>)}</ol>
    </div>}
  </span>;
}

export function ReplicaGate(props: { screen: ReplicaScreen; projectId?: string }) {
  const gate = useVideoWorkspaceGate();
  return <VideoShell>{gate.node ?? <ReplicaStudio key={gate.userId + "/" + gate.workspaceId} workspaceId={gate.workspaceId!} {...props} />}</VideoShell>;
}

function ReplicaStudio({ workspaceId, screen, projectId }: {
  workspaceId: string; screen: ReplicaScreen; projectId?: string;
}) {
  const api = useMemo(() => videoReplicaApi(workspaceId), [workspaceId]);
  const router = useRouter();
  const list = useQuery({
    queryKey: ["video-replica", workspaceId, "projects"],
    queryFn: api.projects,
    enabled: screen === "home" || screen === "projects" || screen === "batches",
    refetchInterval: query => query.state.data?.some(item => isReplicaRunning(item.status)) ? 4000 : false,
  });
  const [filter, setFilter] = useState("");
  const open = (project: ReplicaSummary) => router.push(projectHref(project.id));
  const listError = list.error && (screen === "projects" || screen === "home" || screen === "batches");
  const recent = list.data ?? [];

  useVideoNav("replica", undefined, SUB_LABELS[screen]);
  const errorBox = listError && <div className={styles.error} role="alert">
    {errorMessage(list.error)} <button type="button" onClick={() => void list.refetch()}>重新读取</button>
  </div>;

  if (screen === "home") return <div className={styles.studio}>
    {errorBox}
    <CreateSplit label="视频复刻" panel={<>
      <h1>视频复刻</h1>
      <UploadPanel api={api} onCreated={open} />
    </>} stage={<>
      <VideoSection id="replica-examples" title="复刻示例" action={<>
        <Link href={REPLICA_HOME + "/batches"} className={styles.chip}><Layers size={16} />批量复刻</Link>
        <Link href={REPLICA_HOME + "/materials"} className={styles.chip}><Images size={16} />素材库</Link>
        <HelpButton />
      </>}>
        <ul className={styles.pairs}>{EXAMPLES.map(item => <li key={item.title} className={styles.pair}>
          <div className={styles.pairTwo}>
            <figure><img src={brandImage(item.source)} alt="" loading="lazy" /><figcaption>原片</figcaption></figure>
            <ArrowRight size={22} aria-hidden="true" />
            <figure><img src={brandImage(item.result)} alt="" loading="lazy" /><figcaption>成片</figcaption></figure>
          </div>
          <b>{item.title}</b><span>{item.note}</span>
        </li>)}</ul>
      </VideoSection>
      <VideoSection id="recent-title" title="我的复刻" action={<Link href={REPLICA_HOME + "/projects"} className={styles.chip}>全部项目<ArrowRight size={16} /></Link>}>
        <ProjectGrid api={api} projects={recent.slice(0, 12)} loading={list.isPending} empty="还没有复刻项目。添加一条原片就能开始。" />
      </VideoSection>
    </>} />
  </div>;

  return <div className={styles.studio}>
    <Link href={REPLICA_HOME} className={styles.backLink}><ArrowLeft size={16} />返回视频复刻</Link>
    <div className={screen === "project" ? styles.projectContent : styles.content}>
      {errorBox}
      {screen === "projects" && <>
        <header className={styles.listHeading}>
          <h1>我的项目</h1>
          <input type="search" value={filter} onChange={event => setFilter(event.target.value)} placeholder="搜索项目" aria-label="搜索项目" />
        </header>
        <ProjectGrid api={api} projects={recent.filter(item => item.title.includes(filter.trim()))} loading={list.isPending} />
      </>}
      {screen === "project" && projectId &&
        <ReplicaProjectView key={projectId} api={api} id={projectId} workspaceId={workspaceId} />}
      {screen === "materials" && <MaterialsPage api={api} workspaceId={workspaceId} />}
      {screen === "batches" &&
        <BatchPage api={api} workspaceId={workspaceId} projects={recent} reload={async () => { await list.refetch(); }} />}
      {screen === "help" && <section className={styles.panel}>
        <h1>使用帮助</h1>
        <ol className={styles.hints}>{HELP_HINTS.map(hint => <li key={hint}>{hint}</li>)}</ol>
      </section>}
    </div>
  </div>;
}

function UploadPanel({ api, onCreated }: { api: ReplicaApi; onCreated: (value: ReplicaProject) => void }) {
  const [consent, setConsent] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState<{ file: File; requestId: string } | null>(null);
  const [mode, setMode] = useState<SourceMode>("file");

  async function importReference(text: string, requestId: string) {
    setPending(true);
    setError("");
    try {
      onCreated(await api.importReference(text, requestId));
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setPending(false);
    }
  }

  async function upload(file: File, requestId: string) {
    setPending(true);
    setError("");
    try {
      onCreated(await api.upload(file, requestId));
    } catch (reason) {
      setRetry({ file, requestId });
      setError(errorMessage(reason));
    } finally {
      setPending(false);
    }
  }

  const rights = <label className={styles.consent}>
    <input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} disabled={pending} />
    我确认有权使用原片和参考素材
  </label>;

  return <section className={styles.upload} id="upload">
    <ReplicaSourceOptions mode={mode} disabled={pending} onChange={value => {
      setMode(value);
      setError("");
    }} />
    <div hidden={mode !== "link"}>
      <ReplicaLinkForm consent={consent} pending={pending} onImport={importReference}>{rights}</ReplicaLinkForm>
    </div>
    {mode === "file" && <>
      <label className={styles.drop} data-disabled={!consent || pending || undefined}>
        <span className={styles.dropIcon}><Upload size={28} /></span>
        {pending && <b role="status">正在上传…</b>}
        <span>60 秒以内 · MP4、MOV、WebM · 最大 200 MB</span>
        <span className={styles.dropButton}>选择文件</span>
        <input className={styles.fileInput} type="file" aria-label="选择原片文件" accept={acceptVideo} disabled={!consent || pending}
          onChange={event => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) void upload(file, crypto.randomUUID());
          }} />
      </label>
      {rights}
      {retry && !pending && <button type="button" className={styles.button} disabled={!consent}
        onClick={() => void upload(retry.file, retry.requestId)}>续传这条原片</button>}
    </>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
  </section>;
}

function ProjectGrid({ api, projects, loading, empty = "这里暂无项目。" }: { api: ReplicaApi; projects: ReplicaSummary[]; loading?: boolean; empty?: string }) {
  if (loading) return <p className={styles.empty} role="status">正在读取项目…</p>;
  if (!projects.length) return <p className={styles.empty}>{empty}</p>;
  return <div className={styles.projectGrid}>
    {projects.map(project => <Link key={project.id} href={projectHref(project.id)} className={styles.card}>
      <div className={styles.cardImage + " " + styles.projectCover}>
        {project.has_cover
          ? <img src={api.cover(project.id)} alt="" loading="lazy" />
          : <Film size={28} aria-hidden="true" />}
        <span data-status={project.status}>{replicaStatus[project.status]}</span>
      </div>
      <strong>{project.title}</strong>
    </Link>)}
  </div>;
}

function MaterialsPage({ api, workspaceId }: { api: ReplicaApi; workspaceId: string }) {
  const library = useQuery({ queryKey: ["video-replica", workspaceId, "materials"], queryFn: api.materials });
  return <>
    <h1>素材库</h1>
    <p className={styles.lead}>已在复刻项目里上传的参考图，可以从项目的「选择素材」里再次使用。</p>
    {library.error && <p role="alert" className={styles.error}>{errorMessage(library.error)}</p>}
    {!library.isPending && !library.data?.length && <p className={styles.empty}>这里暂无参考图。</p>}
    <div className={styles.grid}>
      {(library.data ?? []).map(item => <Link href={projectHref(item.project_id)}
        key={item.project_id + item.slot} className={styles.card}>
        <div className={styles.cardImage}>
          { }
          <img src={api.material(item.project_id, item.slot)} alt={slotLabels[item.slot]} loading="lazy" />
        </div>
        <strong>{item.title} · {slotLabels[item.slot]}</strong>
      </Link>)}
    </div>
  </>;
}

function BatchPage({ api, workspaceId, projects, reload }: {
  api: ReplicaApi; workspaceId: string; projects: ReplicaSummary[]; reload: () => Promise<void>;
}) {
  const [active, setActive] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [quote, setQuote] = useState<ReplicaProject[] | null>(null);
  const [resolution, setResolution] = useState<OutputResolution>("720p");
  const resolutions = useReplicaOutputResolutions(api, workspaceId, quote !== null);
  const requestId = useRef<string | null>(null);
  const batches = new Map<string, string>();
  for (const item of projects) if (item.batch_id) batches.set(item.batch_id, item.batch_name ?? "批量视频复刻");
  const items = projects.filter(item => active && item.batch_id === active);

  async function run(fn: () => Promise<void>) {
    setPending(true);
    setError("");
    try { await fn(); } catch (reason) { setError(errorMessage(reason)); }
    finally { setPending(false); }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    requestId.current ??= crypto.randomUUID();
    data.set("request_id", requestId.current);
    void run(async () => {
      const created = await api.batch(data);
      requestId.current = null;
      setActive(created[0]?.batch_id ?? null);
      setCreating(false);
      await reload();
    });
  }

  async function prepare() {
    const failed: string[] = [];
    for (const item of items.filter(item => item.status === "draft")) {
      try {
        const project = await api.detail(item.id);
        await api.discuss(project.id, project.revision, project, "");
      } catch (reason) { failed.push(item.title + " " + errorMessage(reason)); }
    }
    await reload();
    if (failed.length) setError(failed.join("\n"));
  }

  async function openQuote() {
    const revisions = await Promise.all(items.filter(item => item.status === "review").map(item => api.detail(item.id)));
    setResolution("720p");
    setQuote(revisions.filter(project => project.version && project.credits !== null));
  }

  async function produce(revisions: ReplicaProject[]) {
    setQuote(null);
    const failed: string[] = [];
    for (const project of revisions) {
      if (!project.version || project.credits === null) continue;
      try { await api.produce(project.id, project.version.id, project.credits, project.revision, resolution); }
      catch (reason) { failed.push(project.title + " " + errorMessage(reason)); }
    }
    await reload();
    if (failed.length) setError(failed.join("\n"));
  }

  return <>
    <header className={styles.listHeading}>
      <h1>批量复刻</h1>
      <button type="button" className={styles.primary} disabled={pending}
        onClick={() => { setCreating(value => !value); setQuote(null); }}>新建批次</button>
    </header>
    <p className={styles.lead}>每张人物图与每条参考视频各配对一次，共用同一份制作要求。</p>
    {batches.size > 0 && <select aria-label="查看批次" value={active ?? ""}
      onChange={event => { setActive(event.target.value || null); setQuote(null); }}>
      <option value="">选择已有批次</option>
      {Array.from(batches, ([id, title]) => <option key={id} value={id}>{title}</option>)}
    </select>}
    {creating && <form className={styles.batchForm} onSubmit={submit} onChange={() => { requestId.current = null; }}>
      <label>批次名称<input name="title" placeholder="未填写时使用「批量视频复刻」" maxLength={120} /></label>
      <label>参考视频（1–10 条）<input type="file" name="videos" multiple required accept={acceptVideo} /></label>
      <label>人物照片（1–10 张）<input type="file" name="people" multiple required accept={acceptImage} /></label>
      <label>制作要求<textarea name="requirement" required maxLength={5000} placeholder="例如，保留原片机位和转身节奏。" /></label>
      <label>声音<select name="audio"><option value="voiceover">AI 配音口播</option><option value="clips">成片片段原声</option><option value="source">保留原片声音</option><option value="mute">静音</option></select></label>
      <label className={styles.consent}><input type="checkbox" name="consent" value="true" required />
        我确认有权使用这批原片和人物素材
      </label>
      <button className={styles.primary} disabled={pending}>{pending ? "正在建立批次…" : "创建批次"}</button>
    </form>}
    {items.length > 0 && <section className={styles.recent}>
      <header><h2>{items[0].batch_name} · {items.length} 条</h2><div className={styles.actions}>
        <button className={styles.button} type="button" disabled={pending || !items.some(item => item.status === "draft")}
          onClick={() => void run(prepare)}>批量拟定方案</button>
        <button className={styles.primary} type="button" disabled={pending || !items.some(item => item.status === "review")}
          onClick={() => void run(openQuote)}>核对批量制作积分</button>
      </div></header>
      {quote && <aside className={styles.panel} aria-label="批量制作确认">
        <p>将制作 {quote.length} 条待确认方案，共 {quote.reduce((sum, item) => sum + (item.credits ?? 0), 0)} 积分。</p>
        <ReplicaResolutionSelect available={resolutions} value={resolution} onChange={setResolution} />
        <div className={styles.actions}>
          <button type="button" className={styles.primary} disabled={pending || !quote.length || !resolutions.includes(resolution)}
            onClick={() => void run(() => produce(quote))}>确认批量制作</button>
          <button type="button" className={styles.button} onClick={() => setQuote(null)}>取消</button>
        </div>
      </aside>}
      <ProjectGrid api={api} projects={items} />
    </section>}
    {!creating && !items.length && <p className={styles.empty}>选择已有批次，或新建一批。</p>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
  </>;
}
