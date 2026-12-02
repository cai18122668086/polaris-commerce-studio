"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Clapperboard, Download, ImagePlus, LoaderCircle, Plus, RefreshCw, Trash2, Upload, Wand2, X } from "lucide-react";
import { errorMessage } from "@/lib/api/request";
import { ecomVideoApi, projectBusy, type EcomCatalog, type EcomMode, type EcomProject, type EcomShot, type EcomSummary, type EcomVideoApi, type PolishKind } from "@/features/ecom-video/api";
import styles from "./ecom-video.module.css";

const MODES: { id: EcomMode; title: string; note: string }[] = [
  { id: "benchmark", title: "对标复刻", note: "上传商品图和一条对标视频，AI 逐镜反推拍法，换成你的商品重拍。" },
  { id: "auto", title: "AI 全自动", note: "只上传商品图和商品信息，AI 策划分镜、出图、生成视频。" },
];
const PLAN_LABEL: Record<string, string> = { draft: "未规划", planning: "正在规划分镜", planned: "分镜已就绪", failed: "规划失败" };
const pad = (value: number) => String(value).padStart(2, "0");

function useObjectUrls(files: File[]) {
  const urls = useMemo(() => files.map(file => URL.createObjectURL(file)), [files]);
  useEffect(() => () => urls.forEach(url => URL.revokeObjectURL(url)), [urls]);
  return urls;
}

/** 左栏 · 新建：两种模式共用一张表单，对标复刻多一个对标视频。 */
function CreateRail({ api, catalog, onCreated }: { api: EcomVideoApi; catalog: EcomCatalog; onCreated: (project: EcomProject) => void }) {
  const [mode, setMode] = useState<EcomMode>("benchmark");
  const [images, setImages] = useState<File[]>([]);
  const [reference, setReference] = useState<File | undefined>();
  const [name, setName] = useState("");
  const [info, setInfo] = useState("");
  const [extra, setExtra] = useState("");
  const [aspect, setAspect] = useState("9:16");
  const [target, setTarget] = useState(20);
  const [segment, setSegment] = useState(0);
  const [pace, setPace] = useState<"fast" | "normal">("fast");
  const [filmType, setFilmType] = useState(catalog.film_types?.[0]?.id ?? "");
  const [videoModel, setVideoModel] = useState(catalog.video_models[0]?.id ?? "");
  const [imageModel, setImageModel] = useState(catalog.image_models[0]?.id ?? "");
  const [busy, setBusy] = useState(false);
  const [polishing, setPolishing] = useState(false);
  const [error, setError] = useState("");
  const previews = useObjectUrls(images);
  // 单段时长跟着模型走：模型一次能出多长，就按多长出分镜；成片时长 ÷ 单段时长 = 分镜数
  const modelSeconds = catalog.video_models.find(item => item.id === videoModel)?.seconds ?? [5];
  const shotSeconds = modelSeconds.includes(segment) ? segment : (modelSeconds.includes(5) ? 5 : modelSeconds[0]);
  const targets = [10, 15, 20, 30, 45, 60].filter(item => item >= shotSeconds);
  const total = targets.includes(target) ? target : targets[0] ?? shotSeconds;
  const shotCount = Math.max(1, Math.min(catalog.max_shots, Math.round(total / shotSeconds)));
  const addImages = (list: FileList | null) => {
    if (!list) return;
    setImages(current => [...current, ...Array.from(list)].slice(0, catalog.max_product_images));
  };
  const missing = !images.length ? "先上传商品图" : mode === "benchmark" && !reference ? "先上传对标视频" : mode === "auto" && !info.trim() && !name.trim() ? "写一下商品名称或卖点" : "";
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      onCreated(await api.create({ mode, images, reference, name: name.trim(), info: info.trim(), extra: extra.trim(), aspect, shotCount, shotSeconds, pace, filmType, videoModel, imageModel }));
    } catch (reason) { setError(errorMessage(reason)); } finally { setBusy(false); }
  };
  const polishInfo = async () => {
    if (polishing || !info.trim()) return;
    setPolishing(true); setError("");
    try { setInfo(await api.polish("brief", info.trim())); } catch (reason) { setError(errorMessage(reason)); } finally { setPolishing(false); }
  };
  return <aside className={styles.rail}>
    <div className={styles.railScroll}>
      <div className={styles.modeSwitch} role="tablist" aria-label="生成方式">
        {MODES.map(item => <button key={item.id} type="button" role="tab" aria-selected={mode === item.id} onClick={() => setMode(item.id)}>{item.title}</button>)}
      </div>
      <p className={styles.modeNote}>{MODES.find(item => item.id === mode)?.note}</p>
      <section className={styles.group}>
        <h3>商品图<small>{images.length}/{catalog.max_product_images}</small></h3>
        <div className={styles.thumbs}>
          {previews.map((url, index) => <figure key={url}>
            { }
            <img src={url} alt={`商品图 ${index + 1}`} />
            <button type="button" aria-label={`移除商品图 ${index + 1}`} onClick={() => setImages(current => current.filter((_, i) => i !== index))}><X size={12} /></button>
          </figure>)}
          {images.length < catalog.max_product_images && <label className={`${styles.drop} ${images.length ? "" : styles.dropHero}`}>
            <ImagePlus size={20} /><span>{images.length ? "添加" : "点击上传商品图"}</span>
            {!images.length && <em>主体清晰、包装文字看得清，画面才还原</em>}
            <input type="file" accept="image/jpeg,image/png,image/webp" multiple hidden onChange={event => { addImages(event.target.files); event.target.value = ""; }} />
          </label>}
        </div>
      </section>
      {mode === "benchmark" && <section className={styles.group}>
        <h3>对标视频</h3>
        <label className={`${styles.drop} ${styles.dropRow}`}>
          <Upload size={17} /><span>{reference ? reference.name : "选择一条想做成这样的视频"}</span>
          <input type="file" accept="video/mp4,video/quicktime,video/webm,.m4v" hidden onChange={event => { setReference(event.target.files?.[0]); event.target.value = ""; }} />
        </label>
        <p className={styles.hint}>MP4 / MOV，200 MB 以内。只学景别、构图、运镜和节奏，不照搬里面的商品和人物。</p>
      </section>}
      <section className={styles.group}>
        <h3>商品信息</h3>
        <input value={name} maxLength={80} aria-label="商品名称" placeholder="商品名称，例如：哑光陶瓷马克杯 350ml" onChange={event => setName(event.target.value)} />
        <div className={styles.textWrap}>
          <textarea rows={4} value={info} maxLength={1500} aria-label="商品信息与卖点" placeholder={`材质、规格、适合谁、卖点${mode === "benchmark" ? "（选填）" : ""}。只写真实信息，AI 不会替你编造。`} onChange={event => setInfo(event.target.value)} />
          <button type="button" className={styles.inlineAction} disabled={polishing || !info.trim()} onClick={() => void polishInfo()}>{polishing ? <LoaderCircle size={13} className={styles.spin} /> : <Wand2 size={13} />}AI 整理</button>
        </div>
        <input value={extra} maxLength={500} aria-label="额外要求" placeholder="额外要求（选填）：偏暖色、出现手拿商品、不要人脸…" onChange={event => setExtra(event.target.value)} />
      </section>
      <section className={styles.group}>
        <h3>生成设置</h3>
        <div className={styles.row}><span>画幅</span><div className={styles.segment}>{catalog.aspects.map(item => <button key={item} type="button" aria-pressed={aspect === item} onClick={() => setAspect(item)}>{item === "9:16" ? "竖屏 9:16" : "横屏 16:9"}</button>)}</div></div>
        {mode === "auto" && <>
          <div className={styles.row}><span>片型</span><select value={filmType} aria-label="片型" onChange={event => setFilmType(event.target.value)}>{(catalog.film_types ?? []).map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></div>
          <p className={styles.hint}>{(catalog.film_types ?? []).find(item => item.id === filmType)?.note}。</p>
        </>}
        <div className={styles.row}><span>视频模型</span><select value={videoModel} aria-label="视频模型" onChange={event => setVideoModel(event.target.value)}>{catalog.video_models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></div>
        <p className={styles.hint}>{catalog.video_models.find(item => item.id === videoModel)?.note}。</p>
        <div className={styles.row}><span>单段时长</span>{modelSeconds.length > 1
          ? <select value={shotSeconds} aria-label="单段时长" onChange={event => setSegment(Number(event.target.value))}>{modelSeconds.map(item => <option key={item} value={item}>{item} 秒</option>)}</select>
          : <span className={styles.fixed}>{shotSeconds} 秒（这个模型固定）</span>}</div>
        {mode === "auto" && <div className={styles.row}><span>成片时长</span><div className={styles.segment}>{targets.map(item => <button key={item} type="button" aria-pressed={total === item} onClick={() => setTarget(item)}>{item}s</button>)}</div></div>}
        {mode === "auto" && shotSeconds >= 10 && <div className={styles.row}><span>节奏</span><div className={styles.segment}>{([["fast", "快节奏带货"], ["normal", "平稳展示"]] as const).map(([id, label]) => <button key={id} type="button" aria-pressed={pace === id} onClick={() => setPace(id)}>{label}</button>)}</div></div>}
        <p className={styles.hint}>{mode === "auto"
          ? `将规划 ${shotCount} 段 × ${shotSeconds} 秒，共约 ${shotCount * shotSeconds} 秒。${shotSeconds >= 10 ? "每段内部按时间线写好节拍，模型一次生成整段。" : "每段是一个单镜头。"}`
          : shotSeconds >= 10 ? `对标视频会按每约 ${shotSeconds} 秒归成一段来反推。` : "按对标视频的真实镜头逐镜反推。"}</p>
        <div className={styles.row}><span>分镜图模型</span><select value={imageModel} aria-label="分镜图模型" onChange={event => setImageModel(event.target.value)}>{catalog.image_models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></div>
      </section>
    </div>
    <footer className={styles.railFoot}>
      {error && <p role="alert" className={styles.error}>{error}</p>}
      <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} onClick={() => void submit()}>
        {busy ? <><LoaderCircle size={16} className={styles.spin} />正在上传</> : missing || (mode === "benchmark" ? "反推对标，规划分镜" : "让 AI 规划分镜")}
      </button>
      <p className={styles.hint}>这一步只规划分镜，不生成视频；确认后再出图、出视频。</p>
    </footer>
  </aside>;
}

/** 左栏 · 项目已建：素材回看 + 整片设置。 */
function ProjectRail({ project, catalog, api, busy, pending, top }: {
  project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi; busy: boolean; pending: string;
  top: (key: string, action: () => Promise<EcomProject>) => void;
}) {
  const [extra, setExtra] = useState(String(project.product.extra ?? ""));
  const model = String(project.settings.video_model ?? "");
  return <aside className={styles.rail}>
    <div className={styles.railScroll}>
      <section className={styles.group}>
        <h3>商品图</h3>
        <div className={styles.thumbs}>{project.product_images.map((name, index) => <figure key={name}>
          { }
          <img src={api.file(project.id, name)} alt={`商品图 ${index + 1}`} />
        </figure>)}</div>
      </section>
      {project.reference_video && <section className={styles.group}>
        <h3>对标视频</h3>
        <video className={styles.refVideo} src={api.file(project.id, project.reference_video)} controls playsInline preload="metadata" />
      </section>}
      {Boolean(project.product.name || project.product.info) && <section className={styles.group}>
        <h3>商品信息</h3>
        <p className={styles.readout}>{[project.product.name, project.product.info].filter(Boolean).join("\n")}</p>
      </section>}
      {(project.notes ?? []).length > 0 && <section className={styles.group}>
        <h3>AI 提醒</h3>
        <ul className={styles.notes}>{(project.notes ?? []).map(note => <li key={note}>{note}</li>)}</ul>
      </section>}
      <section className={styles.group}>
        <h3>整片设置</h3>
        <label className={styles.stack}><span>整片风格</span>
          <textarea rows={3} key={project.style} defaultValue={project.style} maxLength={300} placeholder="光线、色调、质感，所有镜头共用"
            onBlur={event => { if (event.target.value.trim() !== project.style) top("style", () => api.settings(project.id, { style: event.target.value.trim() })); }} /></label>
        <div className={styles.row}><span>视频模型</span><select value={model} aria-label="整片视频模型" disabled={busy} onChange={event => top("model", () => api.settings(project.id, { video_model: event.target.value }))}>{catalog.video_models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></div>
        <div className={styles.row}><span>分镜图模型</span><select value={String(project.settings.image_model ?? "")} aria-label="分镜图模型" onChange={event => top("image-model", () => api.settings(project.id, { image_model: event.target.value }))}>{catalog.image_models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></div>
        {(catalog.video_models.find(item => item.id === model)?.resolutions.length ?? 0) > 1 && <div className={styles.row}><span>清晰度</span><div className={styles.segment}>{(["720p", "1080p"] as const).map(item => <button key={item} type="button" aria-pressed={(project.settings.resolution ?? "720p") === item} onClick={() => top("resolution", () => api.settings(project.id, { resolution: item }))}>{item}</button>)}</div></div>}
      </section>
      <section className={styles.group}>
        <h3>重新规划</h3>
        <input value={extra} maxLength={500} aria-label="额外要求" placeholder="补充要求：偏暖色、多一个手持镜头…" onChange={event => setExtra(event.target.value)} />
        <button type="button" className={styles.secondary} disabled={Boolean(pending) || busy} onClick={() => top("plan", () => api.replan(project.id, extra.trim()))}><RefreshCw size={14} />按要求重新规划分镜</button>
        <p className={styles.hint}>会替换现有全部镜头，已生成的分镜图和视频不再保留。</p>
      </section>
    </div>
  </aside>;
}

/** 带「AI 润色」的提示词输入框：失焦保存，润色结果直接写回并保存。 */
function PromptField({ label, kind, value, placeholder, disabled, projectId, api, onSave, onError }: {
  label: string; kind: PolishKind; value: string; placeholder: string; disabled: boolean; projectId: string; api: EcomVideoApi;
  onSave: (text: string) => Promise<void>; onError: (message: string) => void;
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
    if (polishing || !draft.trim()) return;
    setPolishing(true);
    try { const text = await api.polish(kind, draft.trim(), projectId); setDraft(text); await commit(text); } catch (reason) { onError(errorMessage(reason)); } finally { setPolishing(false); }
  };
  return <div className={styles.prompt}>
    <div className={styles.labelRow}><label>{label}</label>
      <button type="button" className={styles.linkButton} disabled={disabled || polishing || !draft.trim()} onClick={() => void polish()}>{polishing ? <LoaderCircle size={13} className={styles.spin} /> : <Wand2 size={13} />}AI 润色</button></div>
    <textarea rows={5} value={draft} maxLength={1500} placeholder={placeholder} disabled={disabled || polishing} onChange={event => setDraft(event.target.value)} onBlur={() => void commit(draft).catch(reason => onError(errorMessage(reason)))} />
  </div>;
}

/** 画布上的一格：有视频放视频，没有放分镜图。 */
function Tile({ shot, index, project, api, selected, onSelect }: { shot: EcomShot; index: number; project: EcomProject; api: EcomVideoApi; selected: boolean; onSelect: () => void }) {
  const working = shot.image_status === "running" || shot.video_status === "running";
  const failed = shot.video_status === "failed" || shot.image_status === "failed";
  return <article className={styles.tile} data-selected={selected || undefined}>
    <div className={styles.mat} onClick={onSelect}>
      {shot.video_file
        ? <video src={api.file(project.id, shot.video_file)} poster={api.file(project.id, shot.image_file)} controls playsInline preload="metadata" />
        : shot.image_file
           
          ? <img src={api.file(project.id, shot.image_file)} alt={`分镜图 ${index + 1}`} />
          : <div className={styles.blank}><b>{pad(index + 1)}</b><span>{shot.image_status === "running" ? "正在出分镜图" : "待出分镜图"}</span></div>}
      {working && <div className={styles.veil}><LoaderCircle size={18} className={styles.spin} /><span>{shot.video_status === "running" ? (shot.video_stage === "queued" ? "排队中" : "视频生成中") : "出图中"}</span></div>}
    </div>
    <button type="button" className={styles.tileMeta} onClick={onSelect} aria-pressed={selected}>
      <b>{pad(index + 1)}</b><strong>{shot.role || "未命名镜头"}</strong>
      <span data-warn={failed || undefined}>{failed ? "失败，可重试" : shot.video_file ? `视频 · ${shot.seconds} 秒` : shot.image_file ? `分镜图 · ${shot.seconds} 秒` : `${shot.seconds} 秒`}</span>
    </button>
  </article>;
}

/** 画布右侧浮层：选中镜头的提示词与操作。 */
function Inspector({ shot, index, project, catalog, api, run, onClose }: {
  shot: EcomShot; index: number; project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi;
  run: (action: () => Promise<EcomProject>) => Promise<void>; onClose: () => void;
}) {
  const [error, setError] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [applying, setApplying] = useState(false);
  const templates = catalog.shot_templates ?? [];
  const template = templates.find(item => item.id === templateId);
  const model = catalog.video_models.find(item => item.id === shot.video_model) ?? catalog.video_models[0];
  const locked = shot.image_status === "running" || shot.video_status === "running";
  const guarded = (action: () => Promise<EcomProject>) => { setError(""); void run(action).catch(reason => setError(errorMessage(reason))); };
  const update = (body: Parameters<EcomVideoApi["updateShot"]>[2]) => run(() => api.updateShot(project.id, shot.id, body));
  const applyTemplate = () => {
    if (!templateId || applying) return;
    setApplying(true); setError("");
    void run(() => api.template(project.id, shot.id, templateId)).then(() => setTemplateId("")).catch(reason => setError(errorMessage(reason))).finally(() => setApplying(false));
  };
  const seconds = model?.seconds.includes(shot.seconds) ? shot.seconds : model?.seconds.reduce((best, item) => Math.abs(item - shot.seconds) < Math.abs(best - shot.seconds) ? item : best, model.seconds[0]);
  return <aside className={styles.inspector} aria-label={`镜头 ${index + 1}`}>
    <header>
      <b>{pad(index + 1)}</b>
      <input defaultValue={shot.role} maxLength={40} aria-label="镜头作用" disabled={locked}
        onBlur={event => { if (event.target.value.trim() !== shot.role) void update({ role: event.target.value.trim() }).catch(reason => setError(errorMessage(reason))); }} />
      <button type="button" className={styles.iconButton} aria-label="关闭" onClick={onClose}><X size={16} /></button>
    </header>
    <div className={styles.inspectorBody}>
      {shot.reference_note && <div className={styles.refBlock}>
        { }
        {shot.reference_frame && <img src={api.file(project.id, shot.reference_frame)} alt="对标镜头" />}
        <p><b>对标拍法</b>{shot.reference_note}</p>
      </div>}
      <div className={styles.pair}>
        <label><span>时长</span><select value={seconds} disabled={locked} onChange={event => guarded(() => api.updateShot(project.id, shot.id, { seconds: Number(event.target.value) }))}>{model?.seconds.map(item => <option key={item} value={item}>{item} 秒</option>)}</select></label>
        <label><span>视频模型</span><select value={shot.video_model} disabled={locked} onChange={event => guarded(() => api.updateShot(project.id, shot.id, { video_model: event.target.value }))}>{catalog.video_models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
      </div>
      {templates.length > 0 && <div className={styles.templateRow}>
        <select value={templateId} aria-label="镜头模板" disabled={locked || applying} onChange={event => setTemplateId(event.target.value)}>
          <option value="">套用镜头模板…</option>
          {[...new Set(templates.map(item => item.group))].map(group => <optgroup key={group} label={group}>{templates.filter(item => item.group === group).map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</optgroup>)}
        </select>
        <button type="button" className={styles.secondary} disabled={!templateId || locked || applying} onClick={applyTemplate}>{applying ? <LoaderCircle size={14} className={styles.spin} /> : "套用"}</button>
        {template && <p className={styles.hint}>{template.tip} 套用后会按你的商品改写下面两段提示词。</p>}
      </div>}
      <PromptField key={`image:${shot.image_prompt}`} label="画面描述 · 用于出分镜图" kind="image" value={shot.image_prompt} disabled={shot.image_status === "running"} projectId={project.id} api={api}
        placeholder="这一镜的首帧长什么样：商品在哪、什么场景、什么光线和构图" onSave={text => update({ image_prompt: text })} onError={setError} />
      <PromptField key={`video:${shot.video_prompt}`} label="镜头运动 · 用于生成视频" kind="video" value={shot.video_prompt} disabled={shot.video_status === "running"} projectId={project.id} api={api}
        placeholder="镜头怎么动、商品或人物做什么动作，只写一个连贯动作" onSave={text => update({ video_prompt: text })} onError={setError} />
      {shot.video_file && <p className={styles.hint}>验收看三处：起始帧、动作接触的一瞬、结束帧。逐项核对标签、Logo、数量、比例；价格、字幕和按钮在后期叠加。</p>}
      {(error || shot.video_error || shot.image_error) && <p role="alert" className={styles.error}>{error || shot.video_error || shot.image_error}</p>}
    </div>
    <footer>
      <button type="button" className={styles.secondary} disabled={shot.image_status === "running" || !shot.image_prompt.trim()} onClick={() => guarded(() => api.image(project.id, shot.id))}>{shot.image_file ? "重出分镜图" : "出分镜图"}</button>
      <button type="button" className={styles.primary} disabled={shot.video_status === "running" || shot.image_status !== "ready" || !shot.video_prompt.trim()} onClick={() => guarded(() => api.video(project.id, shot.id))}>{shot.video_file ? "重新生成视频" : "生成视频"}</button>
      <button type="button" className={styles.iconButton} aria-label={`删除镜头 ${index + 1}`} disabled={locked} onClick={() => { onClose(); guarded(() => api.deleteShot(project.id, shot.id)); }}><Trash2 size={15} /></button>
    </footer>
  </aside>;
}

function ProjectView({ project, catalog, api, setProject }: { project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi; setProject: (project: EcomProject) => void }) {
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
  const [picked, setPicked] = useState<string | null | undefined>(undefined);
  const [size, setSize] = useState(232);
  const run = useCallback(async (action: () => Promise<EcomProject>) => { setProject(await action()); }, [setProject]);
  const top = (key: string, action: () => Promise<EcomProject>) => {
    if (pending) return;
    setPending(key); setError("");
    void run(action).catch(reason => setError(errorMessage(reason))).finally(() => setPending(""));
  };
  // 有任务在跑时每 4 秒刷新；读不到就下次再试，不打断编辑
  const busy = projectBusy(project);
  useEffect(() => {
    if (!busy) return;
    const timer = setTimeout(() => { void api.get(project.id).then(setProject).catch(() => undefined); }, 4000);
    return () => clearTimeout(timer);
  }, [api, busy, project, setProject]);
  const shots = project.shots;
  // 没点过时默认选中第一个镜头；点了关闭（null）就保持收起
  const selectedId = picked === undefined ? shots[0]?.id : picked;
  const selectedIndex = shots.findIndex(item => item.id === selectedId);
  const images = shots.filter(item => item.image_status === "ready").length;
  const clips = shots.filter(item => item.video_status === "ready").length;
  const queued = shots.filter(item => item.video_stage === "queued").length;
  const generating = shots.filter(item => item.video_stage === "generating").length;
  const needImages = shots.some(item => (item.image_status === "idle" || item.image_status === "failed") && item.image_prompt.trim());
  const needClips = shots.some(item => (item.video_status === "idle" || item.video_status === "failed") && item.image_status === "ready" && item.video_prompt.trim());
  const planning = project.plan_status === "planning";
  const wide = project.settings.aspect === "16:9";
  const total = shots.reduce((sum, item) => sum + item.seconds, 0);
  return <>
    <ProjectRail project={project} catalog={catalog} api={api} busy={busy} pending={pending} top={top} />
    <section className={styles.canvas} data-wide={wide || undefined} style={{ ["--tile" as string]: `${wide ? size * 1.7 : size}px` }}>
      <div className={styles.canvasBar}>
        <div className={styles.canvasTitle}><h1>{project.title}</h1>
          <span>{project.mode === "benchmark" ? "对标复刻" : "AI 全自动"} · {wide ? "16:9" : "9:16"} · {planning ? PLAN_LABEL.planning : `${shots.length} 个镜头，约 ${total} 秒`}</span></div>
        <ol className={styles.progress}>
          <li data-done={shots.length > 0 && images === shots.length || undefined}>分镜图<b>{images}/{shots.length}</b></li>
          <li data-done={shots.length > 0 && clips === shots.length || undefined}>视频<b>{clips}/{shots.length}</b>{(queued > 0 || generating > 0) && <em>{generating > 0 ? `${generating} 个生成中` : ""}{generating > 0 && queued > 0 ? "，" : ""}{queued > 0 ? `${queued} 个排队` : ""}</em>}</li>
          <li data-done={project.final_status === "ready" || undefined}>成片<b>{project.final_status === "ready" ? "已合成" : project.final_status === "running" ? "合成中" : "—"}</b></li>
        </ol>
        <label className={styles.zoom}><span>画布缩放</span><input type="range" min={150} max={340} step={2} value={size} aria-label="画布缩放" onChange={event => setSize(Number(event.target.value))} /></label>
      </div>
      <div className={styles.stage} onClick={event => { if (event.target === event.currentTarget) setPicked(null); }}>
        {planning && <div className={styles.notice}><LoaderCircle size={20} className={styles.spin} /><div><strong>{project.mode === "benchmark" ? "正在拆解对标视频，逐镜反推拍法" : "正在根据商品策划分镜"}</strong><p>通常 1 分钟左右。可以先离开，回来在「我的项目」里继续。</p></div></div>}
        {project.plan_status === "failed" && <div className={styles.notice} role="alert"><div><strong data-warn>分镜没有规划出来</strong><p>{project.plan_error}</p></div><button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => top("plan", () => api.replan(project.id, ""))}>重新规划</button></div>}
        {!planning && <div className={styles.board}>
          {shots.map((item, index) => <Tile key={item.id} shot={item} index={index} project={project} api={api} selected={item.id === selectedId} onSelect={() => setPicked(item.id)} />)}
          {shots.length > 0 && shots.length < catalog.max_shots && <button type="button" className={styles.addTile} disabled={Boolean(pending)} onClick={() => top("add", () => api.addShot(project.id))}><Plus size={18} /><span>加一个镜头</span></button>}
          {project.final_file && <article className={`${styles.tile} ${styles.finalTile}`}>
            <div className={styles.mat}><video src={api.file(project.id, project.final_file)} controls playsInline preload="metadata" /></div>
            <div className={styles.tileMeta}><b>成片</b><strong>{clips} 个镜头拼接</strong>
              <a href={api.file(project.id, project.final_file, true)} download><Download size={13} />下载</a></div>
          </article>}
        </div>}
      </div>
      {selectedIndex >= 0 && !planning && <Inspector key={shots[selectedIndex].id} shot={shots[selectedIndex]} index={selectedIndex} project={project} catalog={catalog} api={api} run={run} onClose={() => setPicked(null)} />}
      {!planning && shots.length > 0 && <div className={styles.dock} data-shift={selectedIndex >= 0 || undefined}>
        {error && <p role="alert" className={styles.error}>{error}</p>}
        <button type="button" disabled={Boolean(pending) || !needImages} onClick={() => top("images", () => api.images(project.id))}>{pending === "images" && <LoaderCircle size={14} className={styles.spin} />}出全部分镜图</button>
        <button type="button" disabled={Boolean(pending) || !needClips} onClick={() => top("videos", () => api.videos(project.id))}>{pending === "videos" && <LoaderCircle size={14} className={styles.spin} />}生成全部视频</button>
        <button type="button" className={styles.dockPrimary} disabled={Boolean(pending) || clips === 0 || project.final_status === "running"} onClick={() => top("compose", () => api.compose(project.id))}>
          {project.final_status === "running" ? <><LoaderCircle size={14} className={styles.spin} />正在合成</> : <><Clapperboard size={15} />{project.final_file ? "重新合成成片" : "合成成片"}</>}
        </button>
      </div>}
    </section>
  </>;
}

/** 还没建项目时的画布：空画框 + 最近的项目。 */
function EmptyCanvas({ items, api, onOpen, onRemoved }: { items: EcomSummary[]; api: EcomVideoApi; onOpen: (id: string) => void; onRemoved: () => void }) {
  return <section className={styles.canvas} style={{ ["--tile" as string]: "200px" }}>
    <div className={styles.stage}>
      <div className={styles.emptyLead}>
        <h1>分镜和视频会出现在这块画布上</h1>
        <p>在左边上传商品。AI 先把每个镜头的画面和运镜写出来给你看，改到满意，再出分镜图和视频。</p>
      </div>
      <div className={`${styles.board} ${styles.ghostBoard}`} aria-hidden="true">
        {["开场钩子", "产品亮相", "卖点特写", "使用场景", "行动号召"].map((role, index) => <article key={role} className={styles.tile}>
          <div className={styles.mat}><div className={styles.blank}><b>{pad(index + 1)}</b></div></div>
          <div className={styles.tileMeta}><b>{pad(index + 1)}</b><strong>{role}</strong></div>
        </article>)}
      </div>
      {items.length > 0 && <div className={styles.recent}>
        <h2>我的项目</h2>
        <div className={styles.recentRow}>{items.map(item => <article key={item.id} className={styles.recentCard}>
          <button type="button" onClick={() => onOpen(item.id)}>
            { }
            {item.cover ? <img src={api.file(item.id, item.cover)} alt="" /> : <div className={styles.blank} />}
            <strong>{item.title}</strong>
            <span>{item.mode === "benchmark" ? "对标复刻" : "AI 全自动"} · {item.final_status === "ready" ? "已出成片" : PLAN_LABEL[item.plan_status] ?? ""}</span>
          </button>
          <button type="button" className={styles.iconButton} aria-label={`删除项目 ${item.title}`} onClick={() => { if (window.confirm(`删除「${item.title}」？分镜图和视频会一起删除。`)) void api.remove(item.id).then(onRemoved).catch(() => undefined); }}><Trash2 size={13} /></button>
        </article>)}</div>
      </div>}
    </div>
  </section>;
}

export function EcomVideoStudio({ workspaceId }: { workspaceId: string }) {
  const api = useMemo(() => ecomVideoApi(workspaceId), [workspaceId]);
  const [catalog, setCatalog] = useState<EcomCatalog>();
  const [items, setItems] = useState<EcomSummary[]>([]);
  const [project, setProject] = useState<EcomProject>();
  const [error, setError] = useState("");
  const refreshList = useCallback(() => { void api.list().then(setItems).catch(() => undefined); }, [api]);
  const show = (value: EcomProject) => { setProject(value); window.history.replaceState(null, "", `?p=${value.id}`); };
  const open = (id: string) => { setError(""); void api.get(id).then(show).catch(reason => setError(errorMessage(reason))); };
  useEffect(() => {
    void api.catalog().then(setCatalog).catch(reason => setError(errorMessage(reason)));
    refreshList();
    const id = new URLSearchParams(window.location.search).get("p");
    if (id) void api.get(id).then(setProject).catch(reason => setError(errorMessage(reason)));
  }, [api, refreshList]);
  const back = () => { setProject(undefined); window.history.replaceState(null, "", window.location.pathname); refreshList(); };
  return <main className={`${styles.page} ${styles.app}`}>
    <header className={styles.top}>
      <Link href="/video" className={styles.linkButton}><ArrowLeft size={15} />视频创作</Link>
      <strong>电商视频生成</strong>
      {project ? <button type="button" className={styles.secondary} onClick={back}><Plus size={15} />新建视频</button> : <span />}
    </header>
    {error && <p role="alert" className={`${styles.error} ${styles.pageError}`}>{error}</p>}
    {!catalog && !error && <div className={styles.loading}><LoaderCircle size={22} className={styles.spin} /></div>}
    {catalog && !catalog.enabled && <div className={styles.loading}><p>电商视频生成暂未开放，功能正在准备中。</p></div>}
    {catalog?.enabled && <div className={styles.workspace}>
      {project
        ? <ProjectView key={project.id} project={project} catalog={catalog} api={api} setProject={setProject} />
        : <><CreateRail api={api} catalog={catalog} onCreated={show} /><EmptyCanvas items={items} api={api} onOpen={open} onRemoved={refreshList} /></>}
    </div>}
  </main>;
}
