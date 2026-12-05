"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { LoaderCircle, Waypoints } from "lucide-react";
import { ArrowUpRight } from "@/components/aurora/filled-icons";
import { CircleAlert, Clapperboard, Copy, Download, Plus, RefreshCw, Trash2, Wand2, X } from "@/components/aurora/filled-icons";
import { projectBusy, type EcomCatalog, type EcomProject, type EcomShot, type EcomVideoApi, type PolishKind } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { busyNote, chainReady, chainedShot, frameless, freeStatus, modelBlock, modelLine, optionsWithCurrent, projectProgress, shotError, shotFailed, shotWorking, singleStatus, stageLabel, waitKind } from "@/features/ecom-video/rules";
import { COMING_SOON, comingSoon, staleSwitch } from "@/features/ecom-video/model-status";
import { useWaitClock } from "@/features/ecom-video/wait-clock";
import { DIGITAL_HUMAN_ROUTE, OPEN_IN_CANVAS_READY } from "./sections";
import styles from "./ecom-video.module.css";

const PLAN_LABEL: Record<string, string> = { draft: "未规划", planning: "正在规划分镜", planned: "分镜已就绪", failed: "规划失败" };
const pad = (value: number) => String(value).padStart(2, "0");

/** 左栏 · 项目已建：素材回看 + 整片设置（+ 口播稿）。 */
function ProjectRail({ project, catalog, api, busy, pending, top }: {
  project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi; busy: boolean; pending: string;
  top: (key: string, action: () => Promise<EcomProject>) => void;
}) {
  const [extra, setExtra] = useState(String(project.product.extra ?? ""));
  const [copied, setCopied] = useState(false);
  const single = project.mode === "single";
  const script = project.shots.filter(item => item.voiceover?.trim());
  const copyScript = () => {
    const text = script.map(item => item.voiceover?.trim()).join("\n");
    void navigator.clipboard?.writeText(text).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1600); }).catch(() => undefined);
  };
  return <aside className={styles.rail}>
    <div className={styles.railScroll}>
      {project.product_images.length > 0 && <section className={styles.group}>
        <h3>{single ? "图片" : "商品图"}</h3>
        <div className={styles.thumbs}>{project.product_images.map((name, index) => <figure key={name}>
          <img src={api.file(project.id, name)} alt={`商品图 ${index + 1}`} />
        </figure>)}</div>
      </section>}
      {project.reference_video && <section className={styles.group}>
        <h3>参考视频</h3>
        <video className={styles.refVideo} src={api.file(project.id, project.reference_video)} controls playsInline preload="metadata" />
      </section>}
      {Boolean(project.product.name || project.product.info) && <section className={styles.group}>
        <h3>{single ? "描述" : "需求"}</h3>
        <p className={styles.readout}>{[project.product.name, project.product.info].filter(Boolean).join("\n")}</p>
      </section>}
      {script.length > 0 && <section className={styles.group}>
        <h3>口播稿<button type="button" className={styles.linkButton} onClick={copyScript}><Copy size={13} />{copied ? "已复制" : "复制全文"}</button></h3>
        <ol className={styles.script}>{script.map(item => <li key={item.id}><b>{pad(project.shots.indexOf(item) + 1)}</b>{item.voiceover}</li>)}</ol>
        <p className={styles.hint}>画面按无人声生成。要真人或数字人出镜说这段话，带着口播稿去
          <Link href={DIGITAL_HUMAN_ROUTE} className={styles.inlineLink}>数字人口播<ArrowUpRight size={12} /></Link>。</p>
      </section>}
      {(project.notes ?? []).length > 0 && <section className={styles.group}>
        <h3>AI 提醒</h3>
        <ul className={styles.notes}>{(project.notes ?? []).map(note => <li key={note}>{note}</li>)}</ul>
      </section>}
      {!single && <section className={styles.group}>
        <h3>整片设置</h3>
        <label className={styles.stack}><span>整片风格</span>
          <textarea rows={3} key={project.style} defaultValue={project.style} maxLength={300} placeholder="光线、色调、质感，所有镜头共用"
            onBlur={event => { if (event.target.value.trim() !== project.style) top("style", () => api.settings(project.id, { style: event.target.value.trim() })); }} /></label>
        <div className={styles.row}><span>分镜图模型</span><select value={String(project.settings.image_model ?? "")} aria-label="分镜图模型" disabled={busy} onChange={event => top("image-model", () => api.settings(project.id, { image_model: event.target.value }))}>{optionsWithCurrent(catalog.image_models, String(project.settings.image_model ?? "")).map(item => <option key={item.id} value={item.id} disabled={item.retired}>{item.label}</option>)}</select></div>
      </section>}
      {!single && <section className={styles.group}>
        <h3>重新规划</h3>
        <input value={extra} maxLength={500} aria-label="补充要求" placeholder="补充要求：偏暖色、多一个手持镜头…" onChange={event => setExtra(event.target.value)} />
        <button type="button" className={styles.secondary} disabled={Boolean(pending) || busy} onClick={() => top("plan", () => api.replan(project.id, extra.trim()))}><RefreshCw size={14} />按要求重新规划分镜</button>
        <p className={styles.hint}>会替换现有全部镜头，已生成的分镜图和视频不再保留。</p>
      </section>}
    </div>
  </aside>;
}

/** 带「AI 润色」的提示词输入框：失焦保存，润色结果直接写回并保存。 */
function PromptField({ label, kind, value, placeholder, disabled, projectId, api, onSave, onError, rows = 5 }: {
  label: string; kind?: PolishKind; value: string; placeholder: string; disabled: boolean; projectId: string; api: EcomVideoApi;
  onSave: (text: string) => Promise<void>; onError: (message: string) => void; rows?: number;
}) {
  const [draft, setDraft] = useState(value);
  const [polishing, setPolishing] = useState(false);
  const saved = useRef(value);
  const commit = async (text: string) => {
    if (text.trim() === saved.current.trim()) return;
    saved.current = text.trim();
    await onSave(text.trim());
  };
  const polish = async () => {
    if (!kind || polishing || !draft.trim()) return;
    setPolishing(true);
    try { const text = await api.polish(kind, draft.trim(), projectId); setDraft(text); await commit(text); } catch (reason) { onError(failureText(reason)); } finally { setPolishing(false); }
  };
  return <div className={styles.prompt}>
    <div className={styles.labelRow}><label>{label}</label>
      {kind && <button type="button" className={styles.linkButton} disabled={disabled || polishing || !draft.trim()} onClick={() => void polish()}>{polishing ? <LoaderCircle size={13} className={styles.spin} /> : <Wand2 size={13} />}AI 润色</button>}</div>
    <textarea rows={rows} value={draft} maxLength={1500} placeholder={placeholder} disabled={disabled || polishing} onChange={event => setDraft(event.target.value)} onBlur={() => void commit(draft).catch(reason => onError(failureText(reason)))} />
  </div>;
}

/** 画布上的一格：有视频放视频，没有放分镜图。 */
function Tile({ shot, index, project, api, selected, elapsed, onSelect }: { shot: EcomShot; index: number; project: EcomProject; api: EcomVideoApi; selected: boolean; elapsed: number; onSelect: () => void }) {
  const working = shotWorking(shot);
  const failed = !working && shotFailed(shot);
  const chained = chainedShot(shot, index);
  const single = project.mode === "single";
  return <article className={styles.tile} data-selected={selected || undefined} data-chained={chained || undefined}>
    {chained && <span className={styles.chainMark} title="用上一镜的最后一帧作首帧"><Waypoints size={12} />接上一镜</span>}
    <div className={styles.mat} onClick={onSelect}>
      {shot.video_file
        ? <video src={api.file(project.id, shot.video_file)} poster={api.file(project.id, shot.image_file)} controls playsInline preload="metadata" />
        : shot.image_file
          ? <img src={api.file(project.id, shot.image_file)} alt={`分镜图 ${index + 1}`} />
          : <div className={styles.blank}><b>{pad(index + 1)}</b><span>{chained ? "首帧取自上一镜" : single && !shot.image_prompt.trim() ? "按文字出片，没有首帧图" : shot.image_status === "running" ? "正在出分镜图" : shot.image_status === "failed" ? "分镜图没出来" : "待出分镜图"}</span></div>}
      {working && <div className={styles.veil}><LoaderCircle size={18} className={styles.spin} /><span>{stageLabel(shot, elapsed)}</span></div>}
      {failed && <p className={styles.failStrip} role="status"><CircleAlert size={13} /><span>{shotError(shot)}</span></p>}
    </div>
    <div className={styles.tileMeta}>
      <b>{pad(index + 1)}</b>
      <button type="button" onClick={onSelect} aria-pressed={selected}><strong>{shot.role || "未命名镜头"}</strong></button>
      <span data-warn={failed || undefined}>{failed ? (shot.video_status === "failed" ? "视频失败 · 点开重试" : "分镜图失败 · 点开重试") : shot.video_file ? `视频 · ${shot.seconds} 秒` : shot.image_file ? `分镜图 · ${shot.seconds} 秒` : `${shot.seconds} 秒`}
        {single && shot.video_file && <> · <a href={api.file(project.id, shot.video_file, true)} download><Download size={12} />下载</a></>}</span>
    </div>
  </article>;
}

const CHAIN_NOTE = "沿用上一镜的结尾画面，动作更连贯；商品特写镜头不建议开，包装细节可能走样。";

function ChainSwitch({ shot, index, previous, model, locked, onChange }: {
  shot: EcomShot; index: number; previous?: EcomShot; model?: EcomCatalog["video_models"][number]; locked: boolean; onChange: (on: boolean) => void;
}) {
  if (index === 0 || !previous) return null;
  const on = Boolean(shot.chain_previous);
  // 为什么不能开由后端给（第一镜 / 模型不支持 / 商品特写 / 前后已有接镜）；老接口没有这个字段时只看模型
  const block = on ? null : shot.chain_block !== undefined ? shot.chain_block : model?.local_frames === false ? "当前视频模型不能用上一镜的尾帧作首帧。" : null;
  const noteId = `chain-note-${shot.id}`;
  return <div className={styles.switchRow} data-blocked={block ? true : undefined}>
    <div><strong>接上一镜</strong>
      <p className={styles.hint} id={noteId}>{CHAIN_NOTE}{on ? " 要等上一镜出片后才开始生成。" : ""}</p>
      {block && <p className={styles.chainBlock}>{block}</p>}</div>
    <button type="button" role="switch" aria-checked={on} aria-label={`镜头 ${index + 1} 接上一镜`} aria-describedby={noteId} title={block ?? undefined}
      className={styles.switch} disabled={locked || Boolean(block)} onClick={() => onChange(!on)}><span /></button>
  </div>;
}

/** 画布右侧浮层：选中镜头的提示词与操作。 */
function Inspector({ shot, index, previous, project, catalog, api, run, elapsed, onClose }: {
  shot: EcomShot; index: number; previous?: EcomShot; project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi;
  run: (action: () => Promise<EcomProject>) => Promise<void>; elapsed: number; onClose: () => void;
}) {
  const [error, setError] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [applying, setApplying] = useState(false);
  const templates = catalog.shot_templates ?? [];
  const template = templates.find(item => item.id === templateId);
  const model = catalog.video_models.find(item => item.id === shot.video_model) ?? catalog.video_models[0];
  const locked = shotWorking(shot);
  const chained = chainedShot(shot, index);
  const single = project.mode === "single";
  const hasScript = project.shots.some(item => item.voiceover?.trim());
  const guarded = (action: () => Promise<EcomProject>) => { setError(""); void run(action).catch(reason => setError(failureText(reason))); };
  const update = (body: Parameters<EcomVideoApi["updateShot"]>[2]) => run(() => api.updateShot(project.id, shot.id, body));
  const applyTemplate = () => {
    if (!templateId || applying) return;
    setApplying(true); setError("");
    void run(() => api.template(project.id, shot.id, templateId)).then(() => setTemplateId("")).catch(reason => setError(failureText(reason))).finally(() => setApplying(false));
  };
  const seconds = model?.seconds.includes(shot.seconds) ? shot.seconds : model?.seconds.reduce((best, item) => Math.abs(item - shot.seconds) < Math.abs(best - shot.seconds) ? item : best, model.seconds[0]);
  // 自由创作里只按文字出片的型号：没有首帧也能出片
  const freeInputs = String((project.settings.free as { inputs?: string } | undefined)?.inputs ?? "");
  const textClip = single && !shot.image_file && (frameless(model) || freeInputs === "text" || freeInputs === "refs");
  const canVideo = Boolean(shot.video_prompt.trim()) && !locked && (chained ? chainReady(previous) : shot.image_status === "ready" || textClip);
  return <aside className={styles.inspector} aria-label={`镜头 ${index + 1}`}>
    <header>
      <b>{pad(index + 1)}</b>
      <input defaultValue={shot.role} maxLength={40} aria-label="镜头作用" disabled={locked}
        onBlur={event => { if (event.target.value.trim() !== shot.role) void update({ role: event.target.value.trim() }).catch(reason => setError(failureText(reason))); }} />
      <button type="button" className={styles.iconButton} aria-label="关闭" onClick={onClose}><X size={16} /></button>
    </header>
    <div className={styles.inspectorBody}>
      {shot.reference_note && <div className={styles.refBlock}>
        {shot.reference_frame && <img src={api.file(project.id, shot.reference_frame)} alt="参考镜头" />}
        <p><b>参考拍法</b>{shot.reference_note}</p>
      </div>}
      {!single && <div className={styles.pair}>
        <label><span>时长</span><select value={seconds} disabled={locked} onChange={event => guarded(() => api.updateShot(project.id, shot.id, { seconds: Number(event.target.value) }))}>{model?.seconds.map(item => <option key={item} value={item}>{item} 秒</option>)}</select></label>
        <label><span>视频模型</span><select value={shot.video_model} disabled={locked} onChange={event => guarded(() => api.updateShot(project.id, shot.id, { video_model: event.target.value }))}>{optionsWithCurrent(catalog.video_models, shot.video_model).map(item => {
          // 这一镜用不了的模型置灰并写明原因（接上一镜要能收本机首帧；其余镜头要收分镜图作首帧）
          const option = catalog.video_models.find(entry => entry.id === item.id);
          // 即将上线的型号照常列出、不能选
          const reason = option && comingSoon(option) ? COMING_SOON : option && item.id !== shot.video_model ? modelBlock(option, chained ? { chained: true } : { firstFrame: true }) : "";
          return <option key={item.id} value={item.id} disabled={item.retired || Boolean(reason)}>{reason ? `${item.label}（${reason}）` : item.label}</option>;
        })}</select></label>
        {model?.id === shot.video_model && <p className={`${styles.hint} ${styles.pairNote}`}>{modelLine(model)}</p>}
      </div>}
      {!single && <ChainSwitch shot={shot} index={index} previous={previous} model={model} locked={locked} onChange={on => guarded(() => api.updateShot(project.id, shot.id, { chain_previous: on }))} />}
      {!single && !chained && templates.length > 0 && <div className={styles.templateRow}>
        <select value={templateId} aria-label="镜头模板" disabled={locked || applying} onChange={event => setTemplateId(event.target.value)}>
          <option value="">套用镜头模板…</option>
          {[...new Set(templates.map(item => item.group))].map(group => <optgroup key={group} label={group}>{templates.filter(item => item.group === group).map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</optgroup>)}
        </select>
        <button type="button" className={styles.secondary} disabled={!templateId || locked || applying} onClick={applyTemplate}>{applying ? <LoaderCircle size={14} className={styles.spin} /> : "套用"}</button>
        {template && <p className={styles.hint}>{template.tip} 套用后会按你的商品改写下面两段提示词。</p>}
      </div>}
      {!chained && !single && <PromptField key={`image:${shot.image_prompt}`} label="画面描述 · 用于出分镜图" kind="image" value={shot.image_prompt} disabled={shot.image_status === "running"} projectId={project.id} api={api}
        placeholder="这一镜的首帧长什么样：商品在哪、什么场景、什么光线和构图" onSave={text => update({ image_prompt: text })} onError={setError} />}
      {chained && <p className={styles.chainNote}><Waypoints size={14} />首帧取自上一镜视频的最后一帧，不用出分镜图。</p>}
      <PromptField key={`video:${shot.video_prompt}`} label={single ? "视频描述" : "镜头运动 · 用于生成视频"} kind={single ? "free" : "video"} value={shot.video_prompt} disabled={locked} projectId={project.id} api={api}
        placeholder="镜头怎么动、商品或人物做什么动作，只写一个连贯动作" onSave={text => update({ video_prompt: text })} onError={setError} />
      {hasScript && <PromptField key={`vo:${shot.voiceover ?? ""}`} label="口播文案 · 这一段主播要说的话" value={shot.voiceover ?? ""} rows={3} disabled={false} projectId={project.id} api={api}
        placeholder="这一段的口播（画面里人物不开口，后期配音）" onSave={text => update({ voiceover: text })} onError={setError} />}
      {shot.video_file && <p className={styles.hint}>验收看三处：起始帧、动作接触的一瞬、结束帧。逐项核对标签、Logo、数量、比例；价格、字幕和按钮在后期叠加。</p>}
      {locked && <p className={styles.hint}><LoaderCircle size={12} className={styles.spin} /> {stageLabel(shot, elapsed)}。生成中先不能改这一镜，可以离开本页，回来在「生成历史」里继续。</p>}
      {(error || (!locked && shotError(shot))) && <p role="alert" className={styles.error}>{error || shotError(shot)}</p>}
    </div>
    <footer>
      {!chained && !single && <button type="button" className={styles.secondary} disabled={shot.image_status === "running" || !shot.image_prompt.trim()} onClick={() => guarded(() => api.image(project.id, shot.id))}>{shot.image_file ? "重出分镜图" : "出分镜图"}</button>}
      {single && !textClip && !shot.image_file && shot.image_status !== "running" && <button type="button" className={styles.secondary} disabled={locked || !shot.image_prompt.trim()} onClick={() => guarded(() => api.image(project.id, shot.id))}>重新出首帧</button>}
      <button type="button" className={styles.primary} disabled={!canVideo} title={chained && !chainReady(previous) ? "先生成上一镜的视频" : undefined} onClick={() => guarded(() => api.video(project.id, shot.id))}>{shot.video_file ? "重新生成视频" : "生成视频"}</button>
      {!single && <button type="button" className={styles.iconButton} aria-label={`删除镜头 ${index + 1}`} disabled={locked} onClick={() => { onClose(); guarded(() => api.deleteShot(project.id, shot.id)); }}><Trash2 size={15} /></button>}
    </footer>
  </aside>;
}

function CanvasButton({ project, api }: { project: EcomProject; api: EcomVideoApi }) {
  const [state, setState] = useState<"" | "busy" | "error">("");
  const router = useRouter();
  const open = () => {
    setState("busy");
    void api.openInCanvas(project.id)
      .then(id => router.push(`/ecom-video/canvas${id ? `?id=${encodeURIComponent(id)}` : ""}`))
      .catch(() => setState("error"));
  };
  const note = OPEN_IN_CANVAS_READY ? (state === "error" ? "没有打开成功，稍后再试" : "把商品图、分镜图和镜头视频连成节点，在画布里接着改") : "画布功能还在接入，接好后可以把这个项目整理成画布节点";
  return <>
    <button type="button" className={styles.canvasButton} disabled={!OPEN_IN_CANVAS_READY || state === "busy"} title={note} aria-describedby={`canvas-note-${project.id}`} onClick={open}>
      {state === "busy" ? <LoaderCircle size={14} className={styles.spin} /> : <Waypoints size={14} />}在画布中打开
    </button>
    <span id={`canvas-note-${project.id}`} className={styles.srOnly}>{note}</span>
  </>;
}

const imagesRunning = (shots: EcomShot[]) => shots.some(item => item.image_status === "running");

export function ProjectView({ project, catalog, api, setProject }: { project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi; setProject: (project: EcomProject) => void }) {
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
  const [picked, setPicked] = useState<string | null | undefined>(undefined);
  const [size, setSize] = useState(project.mode === "single" && project.shots.length <= 1 ? 320 : 232);
  const run = useCallback(async (action: () => Promise<EcomProject>) => { setProject(await action()); }, [setProject]);
  const top = (key: string, action: () => Promise<EcomProject>) => {
    if (pending) return;
    setPending(key); setError("");
    void run(action).catch(reason => setError(failureText(reason))).finally(() => setPending(""));
  };
  // 有任务在跑时每 4 秒刷新；读不到就下次再试，不打断编辑
  const busy = projectBusy(project);
  useEffect(() => {
    if (!busy) return;
    const timer = setTimeout(() => { void api.get(project.id).then(setProject).catch(() => undefined); }, 4000);
    return () => clearTimeout(timer);
  }, [api, busy, project, setProject]);
  const shots = project.shots;
  const single = project.mode === "single";
  // 旧项目里存的型号现在「即将上线」：打开时整片换成默认型号（生成中的镜头不动），提示一句
  const [switched, setSwitched] = useState("");
  const switchTried = useRef("");
  useEffect(() => {
    if (switchTried.current === project.id || project.mode === "talk") return;
    const stale = staleSwitch(catalog.video_models, [String(project.settings.video_model ?? ""), ...project.shots.filter(item => !shotWorking(item)).map(item => item.video_model)],
      single ? undefined : item => !modelBlock(item, { firstFrame: true }));
    if (!stale) return;
    switchTried.current = project.id;
    void api.settings(project.id, { video_model: stale.to.id }).then(next => { setProject(next); setSwitched(stale.notice); }).catch(() => undefined);
  }, [api, catalog.video_models, project, setProject, single]);
  // 自由创作按总时长拆成了几段：各段一格，全部出好后自动拼成一条
  const segmented = single && shots.length > 1;
  // 没点过时默认选中第一个镜头；点了关闭（null）就保持收起
  const selectedId = picked === undefined ? shots[0]?.id : picked;
  const selectedIndex = shots.findIndex(item => item.id === selectedId);
  const progress = projectProgress(project);
  // 每个在跑的镜头各一个等待时钟（等上一镜 / 出图 / 出片分开计）
  const clockKey = (shot: EcomShot) => `${shot.id}:${waitKind(shot)}`;
  const elapsedOf = useWaitClock(project.id, shots.filter(item => waitKind(item)).map(clockKey));
  // 出片、等上一镜有后端的开始时间；出分镜图没有，用本地时钟
  const waitedFor = (shot: EcomShot) => elapsedOf(clockKey(shot), waitKind(shot) === "image" ? null : shot.video_waiting_since);
  const { images, imageTotal, clips, needImages, needClips } = progress;
  const planning = project.plan_status === "planning";
  const wide = project.settings.aspect === "16:9";
  const total = progress.seconds;
  const label = project.scenario_title || (project.mode === "benchmark" ? "对标复刻" : "AI 全自动");
  const note = busyNote(progress);
  const videosRunning = progress.generating + progress.queued + progress.waiting > 0;
  const empty = !planning && project.plan_status !== "failed" && shots.length === 0;
  return <>
    <ProjectRail project={project} catalog={catalog} api={api} busy={busy} pending={pending} top={top} />
    <section className={styles.canvas} data-wide={wide || undefined} style={{ ["--tile" as string]: `${wide ? size * 1.7 : size}px` }}>
      <div className={styles.canvasBar}>
        <div className={styles.canvasTitle}><h1>{project.title}</h1>
          <span>{label} · {wide ? "16:9" : "9:16"} · {planning ? PLAN_LABEL.planning : segmented ? `${shots.length} 段，共 ${total} 秒 · ${freeStatus(project)}` : single ? `${total} 秒 · ${singleStatus(project, shots[0] ? waitedFor(shots[0]) : 0)}` : `${shots.length} 个镜头，约 ${total} 秒`}</span>
          {switched && <p className={styles.switchNote} role="status">{switched}</p>}</div>
        {!single && <ol className={styles.progress}>
          <li data-done={imageTotal > 0 && images === imageTotal || undefined}>分镜图<b>{images}/{imageTotal}</b></li>
          <li data-done={shots.length > 0 && clips === shots.length || undefined}>视频<b>{clips}/{shots.length}</b>{note && <em>{note}</em>}</li>
          <li data-done={project.final_status === "ready" || undefined}>成片<b data-warn={project.final_status === "failed" || undefined}>{project.final_status === "ready" ? "已合成" : project.final_status === "running" ? "合成中" : project.final_status === "failed" ? "失败" : "—"}</b></li>
        </ol>}
        {segmented && clips === shots.length && project.final_status !== "running" && project.final_status !== "ready" &&
          <button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => top("compose", () => api.compose(project.id))}><Clapperboard size={14} />{project.final_status === "failed" ? "重新拼接成片" : "拼成成片"}</button>}
        {(!single || segmented) && <label className={styles.zoom}><span>缩放</span><input type="range" min={150} max={340} step={2} value={size} aria-label="画布缩放" onChange={event => setSize(Number(event.target.value))} /></label>}
        <CanvasButton project={project} api={api} />
      </div>
      <div className={styles.stage} onClick={event => { if (event.target === event.currentTarget) setPicked(null); }}>
        {planning && <div className={styles.notice}><LoaderCircle size={20} className={styles.spin} /><div><strong>{project.mode === "benchmark" ? "正在拆解参考视频，逐镜反推拍法" : `正在按「${label}」的结构策划分镜`}</strong><p>通常 1 分钟左右。可以先离开，回来在右侧「生成历史」里继续。</p></div></div>}
        {project.plan_status === "failed" && <div className={styles.notice} role="alert"><div><strong data-warn>分镜没有规划出来</strong><p>{project.plan_error || "这次没有拿到分镜结果。可以直接重新规划，或在左栏写一句补充要求再规划。"}</p></div><button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => top("plan", () => api.replan(project.id, ""))}>重新规划</button></div>}
        {empty && <div className={styles.notice}><div><strong>还没有镜头</strong><p>可以加一个镜头自己写画面，也可以按需求重新规划一版分镜。</p></div>
          <button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => top("add", () => api.addShot(project.id))}><Plus size={14} />加一个镜头</button>
          <button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => top("plan", () => api.replan(project.id, ""))}><RefreshCw size={14} />重新规划</button></div>}
        {!planning && !empty && <div className={styles.board}>
          {shots.map((item, index) => <Tile key={item.id} shot={item} index={index} project={project} api={api} selected={item.id === selectedId} elapsed={waitedFor(item)} onSelect={() => setPicked(item.id)} />)}
          {!single && shots.length > 0 && shots.length < catalog.max_shots && <button type="button" className={styles.addTile} disabled={Boolean(pending)} onClick={() => top("add", () => api.addShot(project.id))}><Plus size={18} /><span>加一个镜头</span></button>}
          {project.final_file && <article className={`${styles.tile} ${styles.finalTile}`}>
            <div className={styles.mat}><video src={api.file(project.id, project.final_file)} controls playsInline preload="metadata" /></div>
            <div className={styles.tileMeta}><b>成片</b><strong>{clips} {segmented ? "段" : "个镜头"}拼接 · {total} 秒</strong>
              <a href={api.file(project.id, project.final_file, true)} download><Download size={13} />下载</a></div>
          </article>}
        </div>}
      </div>
      {selectedIndex >= 0 && !planning && <Inspector key={shots[selectedIndex].id} shot={shots[selectedIndex]} index={selectedIndex} previous={shots[selectedIndex - 1]} project={project} catalog={catalog} api={api} run={run} elapsed={waitedFor(shots[selectedIndex])} onClose={() => setPicked(null)} />}
      {!planning && !single && shots.length > 0 && <div className={styles.dock} data-shift={selectedIndex >= 0 || undefined}>
        {error && <p role="alert" className={styles.error} title={error}>{error}</p>}
        {!error && project.final_status === "failed" && <p role="alert" className={styles.error} title={project.final_error ?? undefined}>成片没有合成出来：{project.final_error || "请重试"}</p>}
        <button type="button" disabled={Boolean(pending) || !needImages} title="一次出一张四宫格，同一人物、场景和商品四格一致，再裁成各镜头的首帧" onClick={() => top("images", () => api.images(project.id))}>{(pending === "images" || imagesRunning(shots)) && <LoaderCircle size={14} className={styles.spin} />}{imagesRunning(shots) ? "分镜图生成中" : "出全部分镜图"}</button>
        <button type="button" disabled={Boolean(pending) || !needClips} onClick={() => top("videos", () => api.videos(project.id))}>{(pending === "videos" || videosRunning) && <LoaderCircle size={14} className={styles.spin} />}{videosRunning ? `视频生成中 ${clips}/${progress.total}` : "生成全部视频"}</button>
        <button type="button" className={styles.dockPrimary} disabled={Boolean(pending) || clips === 0 || project.final_status === "running"} onClick={() => top("compose", () => api.compose(project.id))}>
          {project.final_status === "running" ? <><LoaderCircle size={14} className={styles.spin} />正在合成</> : <><Clapperboard size={15} />{project.final_file ? "重新合成成片" : "合成成片"}</>}
        </button>
      </div>}
      {single && (error || (segmented && project.final_status === "failed")) && <p role="alert" className={`${styles.error} ${styles.floatError}`}>{error || `成片没有拼好：${project.final_error || "请重新拼接"}`}</p>}
    </section>
  </>;
}
