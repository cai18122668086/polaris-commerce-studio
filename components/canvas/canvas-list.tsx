"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { ArrowLeft, Plus, Trash2, X } from "@/components/aurora/filled-icons";
import { errorMessage } from "@/lib/api/request";
import { canvasApi, canvasCoverUrl, canvasRoute, canvasTemplateCoverUrl, type CanvasProjectSummary, type CanvasTemplate } from "@/features/canvas/api";
import styles from "./canvas.module.css";

const KIND_LABEL: Record<string, string> = { image: "图片", video: "视频", text: "文本", audio: "音频", group: "分组" };

function when(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  const sameYear = date.getFullYear() === new Date().getFullYear();
  return `${sameYear ? "" : `${date.getFullYear()}-`}${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function kinds(project: CanvasProjectSummary) {
  return Object.entries(project.node_kinds || {}).filter(([kind]) => KIND_LABEL[kind]).map(([kind, count]) => `${KIND_LABEL[kind]} ${count}`).join(" · ");
}

/** /ecom-video/canvas：我的画布 + 模板库 */
export function CanvasList({ workspaceId }: { workspaceId: string }) {
  const api = useMemo(() => canvasApi(workspaceId), [workspaceId]);
  const queryClient = useQueryClient();
  const projects = useQuery({ queryKey: ["canvas-projects", workspaceId], queryFn: ({ signal }) => api.projects(signal), retry: 1 });
  const templates = useQuery({ queryKey: ["canvas-templates", workspaceId], queryFn: ({ signal }) => api.templates(signal), staleTime: 300_000, retry: 1 });
  const [category, setCategory] = useState<string | null>(null);
  const [detail, setDetail] = useState<CanvasTemplate | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [removeError, setRemoveError] = useState<string | null>(null);

  const categories = useMemo(() => [...new Set((templates.data ?? []).map(item => item.category))], [templates.data]);
  const shownTemplates = (templates.data ?? []).filter(item => !category || item.category === category);

  const remove = async (id: string) => {
    setRemoving(id); setRemoveError(null);
    try {
      await api.remove(id);
      setConfirming(null);
      await queryClient.invalidateQueries({ queryKey: ["canvas-projects", workspaceId] });
    } catch (error) {
      setRemoveError(errorMessage(error));
    } finally {
      setRemoving(null);
    }
  };

  return <main className={styles.page}>
    <header className={styles.top}>
      <Link href="/ecom-video" className={styles.linkButton}><ArrowLeft size={15} />电商视频</Link>
      <strong>无限画布</strong>
      <Link href={canvasRoute({ kind: "new" })} className={styles.inkButton}><Plus size={15} />新建画布</Link>
    </header>

    <section className={styles.section} aria-labelledby="canvas-mine">
      <div className={styles.sectionHead}>
        <h1 id="canvas-mine">我的画布</h1>
        <p>文本、图片、视频节点自由连线，上游节点的产物就是下游的参考。每个节点单独运行、按次扣积分。</p>
      </div>
      {projects.isPending ? <div className={styles.loadingRow}><LoaderCircle size={18} className={styles.spin} /></div>
        : projects.isError ? <div className={styles.errorRow}><span>{errorMessage(projects.error)}</span><button type="button" className={styles.secondary} onClick={() => void projects.refetch()}>重试</button></div>
        : <div className={styles.grid}>
          <Link href={canvasRoute({ kind: "new" })} className={styles.newCard}><Plus size={20} /><span>空白画布</span></Link>
          {projects.data.map(project => <article key={project.id} className={styles.card}>
            <Link href={canvasRoute({ kind: "open", id: project.id })} className={styles.cover} aria-label={`打开「${project.title}」`}>
              {project.cover_asset_id
                ? <img src={canvasCoverUrl(workspaceId, project.cover_asset_id)} alt="" loading="lazy" />
                : <span className={styles.coverEmpty}>{project.node_count ? kinds(project) || `${project.node_count} 个节点` : "空画布"}</span>}
            </Link>
            <div className={styles.cardMeta}>
              <Link href={canvasRoute({ kind: "open", id: project.id })}><strong>{project.title}</strong></Link>
              <span>{project.node_count} 个节点{project.updatedAt ? ` · ${when(project.updatedAt)}` : ""}</span>
            </div>
            {confirming === project.id
              ? <div className={styles.confirm}>
                <span>删除这张画布？</span>
                <button type="button" className={styles.dangerText} disabled={removing === project.id} onClick={() => void remove(project.id)}>{removing === project.id ? "删除中" : "删除"}</button>
                <button type="button" className={styles.linkButton} onClick={() => { setConfirming(null); setRemoveError(null); }}>取消</button>
                {removeError && <span className={styles.error}>{removeError}</span>}
              </div>
              : <button type="button" className={styles.cardAction} aria-label={`删除「${project.title}」`} onClick={() => { setConfirming(project.id); setRemoveError(null); }}><Trash2 size={14} /></button>}
          </article>)}
        </div>}
      {projects.data?.length === 0 && <p className={styles.hint}>还没有画布。从空白画布开始，或者在下面挑一个模板。</p>}
    </section>

    <section className={styles.section} aria-labelledby="canvas-templates">
      <div className={styles.sectionHead}>
        <h2 id="canvas-templates">模板库</h2>
        <p>搭好的工作流，套用后换成你的商品图就能跑。模板会复制一份到我的画布，改动不影响模板。</p>
      </div>
      {categories.length > 1 && <div className={styles.filters} role="group" aria-label="模板分类">
        <button type="button" aria-pressed={category === null} onClick={() => setCategory(null)}>全部</button>
        {categories.map(name => <button key={name} type="button" aria-pressed={category === name} onClick={() => setCategory(name)}>{name}</button>)}
      </div>}
      {templates.isPending ? <div className={styles.loadingRow}><LoaderCircle size={18} className={styles.spin} /></div>
        : templates.isError ? <div className={styles.errorRow}><span>{errorMessage(templates.error)}</span><button type="button" className={styles.secondary} onClick={() => void templates.refetch()}>重试</button></div>
        : <div className={styles.templateGrid}>
          {shownTemplates.map(item => <button key={item.id} type="button" className={styles.templateCard} onClick={() => setDetail(item)}>
            <span className={styles.templateCover}><img src={canvasTemplateCoverUrl(workspaceId, item.id)} alt="" loading="lazy" /></span>
            <small>{item.category} · {item.node_count} 个节点</small>
            <strong>{item.title}</strong>
            <p>{item.summary}</p>
            <ol className={styles.flow}>{item.steps.map(step => <li key={step}>{step}</li>)}</ol>
          </button>)}
        </div>}
    </section>

    {detail && <TemplateDetail template={detail} coverUrl={canvasTemplateCoverUrl(workspaceId, detail.id)} onClose={() => setDetail(null)} />}
  </main>;
}

function TemplateDetail({ template, coverUrl, onClose }: { template: CanvasTemplate; coverUrl: string; onClose: () => void }) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return <div className={styles.overlay} onClick={onClose}>
    <div className={styles.dialog} role="dialog" aria-modal="true" aria-labelledby="canvas-template-title" onClick={event => event.stopPropagation()}>
      <header>
        <div><small>{template.category} · {template.node_count} 个节点</small><h3 id="canvas-template-title">{template.title}</h3></div>
        <button type="button" className={styles.iconButton} aria-label="关闭" onClick={onClose}><X size={16} /></button>
      </header>
      <span className={styles.templateCover}><img src={coverUrl} alt={`「${template.title}」的画布布局`} /></span>
      <p>{template.summary}</p>
      <ol className={styles.steps}>{template.steps.map((step, index) => <li key={step}><b>{index + 1}</b><span>{step}</span></li>)}</ol>
      <p className={styles.hint}>节点不会自动运行。打开后先上传商品图，再逐个节点生成，每次生成按模型扣积分。</p>
      <footer>
        <button type="button" className={styles.secondary} onClick={onClose}>再看看</button>
        <Link href={canvasRoute({ kind: "template", id: template.id })} className={styles.primary} autoFocus>使用此模板</Link>
      </footer>
    </div>
  </div>;
}
