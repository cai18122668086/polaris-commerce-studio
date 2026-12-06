"use client";

import Link from "next/link";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, LoaderCircle } from "lucide-react";
import { ArrowUpRight, Film, ImagePlus, Wand2, X } from "@/components/aurora/filled-icons";
import { type EcomCatalog, type EcomFreePlan, type EcomProject, type EcomScenario, type EcomVideoApi } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { acceptImages, aspectBlock, aspectFor, audioBlock, capsText, freeDurations, freePlanText, frameless, missingInput, modelBlock, modelLine, nearest, referenceHint, secondsBlock, secondsFor, secondsHint, shotCountFor, takesReferences, uploadFrameBlock } from "@/features/ecom-video/rules";
import { COMING_SOON, comingSoon, defaultModel, soonNote } from "@/features/ecom-video/model-status";
import { BigSamples, CreateSplit, VideoSection } from "@/components/video-shell/video-parts";
import { DIGITAL_HUMAN_ROUTE, FREE_FEATURE } from "./sections";
import { ECOM_SAMPLES, sampleNote, type EcomSample } from "./samples";
import styles from "./ecom-video.module.css";

const TOTALS = [10, 15, 20, 30, 45, 60];
const SEGMENTS = [4, 5, 6, 8, 10, 15];
// 自由创作的总时长：超过模型单段上限的档会拆成几段再拼
const FREE_LONGER = [15, 20, 30, 45, 60];
const MAX_IMAGES_FALLBACK = 9;

function useObjectUrls(files: File[]) {
  const urls = useMemo(() => files.map(file => URL.createObjectURL(file)), [files]);
  useEffect(() => () => urls.forEach(url => URL.revokeObjectURL(url)), [urls]);
  return urls;
}

/** 偏好胶囊：显示当前值，点开是一个小弹层；点外面或按 Esc 收起。 */
export function Pill({ label, value, children, wide }: { label: string; value: string; children: (close: () => void) => ReactNode; wide?: boolean }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => { if (!box.current?.contains(event.target as Node)) setOpen(false); };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", escape); };
  }, [open]);
  return <div className={styles.pillWrap} ref={box}>
    <button type="button" className={styles.pill} aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
      <span>{label}</span><b>{value}</b><ChevronDown size={13} />
    </button>
    {open && <div id={id} role="dialog" aria-label={label} className={styles.popover} data-wide={wide || undefined}>{children(() => setOpen(false))}</div>}
  </div>;
}

/** 选项列表；blocked 返回非空时这一项置灰，原因写在这一项下面（quiet 时只放在悬停提示里，由弹层统一说明；也可以按项给）。 */
export function Options<T extends string | number>({ items, value, onPick, render, blocked, quiet }: {
  items: T[]; value: T; onPick: (item: T) => void; render?: (item: T) => ReactNode; blocked?: (item: T) => string; quiet?: boolean | ((item: T) => boolean);
}) {
  return <div className={styles.options}>{items.map(item => {
    const reason = blocked?.(item) ?? "";
    const silent = typeof quiet === "function" ? quiet(item) : quiet;
    return <button key={String(item)} type="button" aria-pressed={item === value} disabled={Boolean(reason)} title={reason || undefined} onClick={() => onPick(item)}>
      {render ? render(item) : String(item)}{reason && !silent && <small className={styles.optionBlock}>{reason}</small>}
    </button>;
  })}</div>;
}

export type CreateFeature = { kind: "free" } | { kind: "scenario"; scenario: EcomScenario };

/** 中间的创作框：素材槽位 + 描述（AI 润色）+ 偏好胶囊 + 生成。 */
export function CreateBox({ feature, catalog, api, onCreated, recent }: { feature: CreateFeature; catalog: EcomCatalog; api: EcomVideoApi; onCreated: (project: EcomProject) => void; recent?: ReactNode }) {
  const free = feature.kind === "free";
  const scenario = feature.kind === "scenario" ? feature.scenario : undefined;
  const maxImages = catalog.max_product_images || MAX_IMAGES_FALLBACK;
  // 可选模型完全由 catalog 决定（后端只放启用的模型，默认的排第一个）；能不能选、能选什么只看 catalog 字段
  const models = catalog.video_models;
  // 能选的型号（「即将上线」的照常列在下拉里，但不参与时长档和「换成某某模型」的建议）
  const openModels = useMemo(() => models.filter(item => !comingSoon(item)), [models]);
  const lengths = useMemo(() => [...new Set(openModels.flatMap(item => item.seconds))].sort((a, b) => a - b), [openModels]);
  const segmentChoices = useMemo(() => { const list = SEGMENTS.filter(item => lengths.includes(item)); return list.length ? list : lengths; }, [lengths]);
  // 两种模式都要用图作首帧（上传的图或分镜图）：不收首帧图的模型置灰；「即将上线」的不能当默认
  const usable = (item: (typeof models)[number]) => !modelBlock(item, { firstFrame: true });
  const fallbackModel = defaultModel(models, usable) ?? models[0];
  const middle = scenario ? (scenario.seconds[0] + scenario.seconds[1]) / 2 : 20;

  const [images, setImages] = useState<File[]>([]);
  const [reference, setReference] = useState<File | undefined>();
  const [consent, setConsent] = useState(false);
  const [text, setText] = useState("");
  const [aspect, setAspect] = useState(catalog.aspects[0] ?? "9:16");
  const [pickedModel, setPickedModel] = useState("");
  const [clipSeconds, setClipSeconds] = useState(() => nearest(fallbackModel?.seconds ?? lengths, 8));
  const [planned, setPlanned] = useState<{ key: string; plan: EcomFreePlan } | null>(null);
  const [segment, setSegment] = useState(() => secondsFor(fallbackModel, nearest(segmentChoices, 5), segmentChoices));
  const [total, setTotal] = useState(nearest(TOTALS, middle));
  const [firstFrame, setFirstFrame] = useState<"upload" | "generate">("upload");
  const [audio, setAudio] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [polishing, setPolishing] = useState(false);
  const [error, setError] = useState("");
  const [fileNote, setFileNote] = useState("");
  const previews = useObjectUrls(images);

  const model = models.find(item => item.id === pickedModel && !comingSoon(item)) ?? fallbackModel;
  // 自由创作：模型一段能出的档直接出；更长的档拆段再拼（后端按登记表的单段上限拆）
  const freeChoices = useMemo(() => freeDurations(model, FREE_LONGER), [model]);
  const longest = model?.seconds.length ? Math.max(...model.seconds) : 0;
  const freeLong = free && clipSeconds > longest;
  const seconds = free ? (freeLong ? clipSeconds : secondsFor(model, clipSeconds)) : secondsFor(model, segment, segmentChoices);
  const pickModel = (id: string) => {
    const next = models.find(item => item.id === id);
    setPickedModel(id);
    // 新模型没有当前时长档时换到最接近的
    const top = next?.seconds.length ? Math.max(...next.seconds) : 0;
    if (free) setClipSeconds(current => current > top ? current : secondsFor(next, current)); else setSegment(current => secondsFor(next, current, segmentChoices));
  };
  const secondsReason = (item: number) => free && item > longest ? "" : secondsBlock(model, item, openModels);
  const audioReason = audioBlock(model);
  const frameReason = uploadFrameBlock(model);
  // 自由创作选了只按文字出片的型号：不收图，图片槽位换成一句说明
  const noFrame = free && frameless(model);
  const aspectUsed = aspectFor(model, aspect);
  const withAudio = audio && !audioReason;
  // 两张及以上的图总是一起合成首帧（每张都用上），「直接用这张图」只对一张图有意义
  const firstFrameUsed = frameReason || images.length > 1 ? "generate" : firstFrame;
  const refsMode = free && takesReferences(model, images.length) && !(images.length === 1 && firstFrameUsed === "upload" && !frameReason);
  const textOnly = free && !images.length && model?.caps?.text_only !== false;
  const hint = free ? referenceHint(openModels, model, images.length, text) : "";

  // 自由创作提交前的预览：分几段、共几秒、约多少积分（后端按登记表算，和预扣同一套）
  const planInput = free && model && text.trim()
    ? { info: text, videoModel: model.id, totalSeconds: freeLong ? clipSeconds : 0, images: noFrame ? 0 : images.length, firstFrame: firstFrameUsed }
    : null;
  const planKey = planInput ? JSON.stringify(planInput) : "";
  // 只显示和当前输入对得上的预览：描述、模型、时长、图一变，旧的那句就不显示了
  const plan = planned && planned.key === planKey ? planned.plan : null;
  useEffect(() => {
    if (!planKey) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api.freePlan(JSON.parse(planKey), controller.signal)
        .then(result => setPlanned({ key: planKey, plan: result })).catch(() => undefined);
    }, 450);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [api, planKey]);
  const timeline = free && plan?.source === "timeline";
  const totals = TOTALS.filter(item => item >= seconds);
  const target = totals.includes(total) ? total : totals[0] ?? seconds;
  const shotCount = shotCountFor(target, seconds, catalog.max_shots);

  const addImages = (list: FileList | File[] | null) => {
    if (!list) return;
    if (noFrame) { setFileNote(`${model?.label ?? "当前模型"} 只按文字出片，不收图片；要用图作首帧请换一个模型。`); return; }
    const { taken, note } = acceptImages(images.length, Array.from(list), maxImages);
    setFileNote(note);
    if (taken.length) setImages(current => [...current, ...taken].slice(0, maxImages));
  };
  const onDrop = (files: FileList) => {
    const all = Array.from(files);
    const video = all.find(file => file.type.startsWith("video/"));
    if (video && !free) { setReference(video); setConsent(false); }
    // 自由创作不收视频；场景页的视频已作参考视频，不再当成「不是图片」提示
    const rest = all.filter(file => !(file === video && !free));
    if (rest.length) addImages(rest); else setFileNote("");
  };
  const missing = missingInput({ free, images: images.length, text, reference: Boolean(reference), consent, noImage: noFrame || textOnly }) || (free && plan?.error ? plan.error : "");
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      onCreated(await api.create({
        mode: free ? "single" : reference ? "benchmark" : "auto",
        images: noFrame ? [] : images, reference: free ? undefined : reference, name: "", info: text.trim(), extra: "",
        aspect: aspectUsed, shotCount: free ? 1 : shotCount, shotSeconds: freeLong ? longest : seconds, videoModel: model?.id ?? "",
        scenario: scenario?.id, firstFrame: free && !noFrame ? firstFrameUsed : undefined, audio: withAudio,
        totalSeconds: freeLong ? clipSeconds : undefined,
      }));
    } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };
  const polish = async () => {
    if (polishing || !text.trim()) return;
    setPolishing(true); setError("");
    try { setText(await api.polish(free ? "free" : "brief", text.trim())); } catch (reason) { setError(failureText(reason)); } finally { setPolishing(false); }
  };

  const title = free ? "自由创作" : scenario!.title;
  const lead = free ? "写下想要的画面，可以放图作首帧或人物参考，直接生成视频；人物、风景、剧情、动画都可以。写了「0-5s：…」这样的时间线会按段生成再拼成一条。" : scenario!.goal;
  const aspectLabel = (item: string) => item === "9:16" ? "竖屏 9:16" : item === "16:9" ? "横屏 16:9" : item;
  // 做同款（自由创作）：只带画幅、时长、声音，不带描述和图
  const boxRef = useRef<HTMLDivElement>(null);
  const [sampleText, setSampleText] = useState("");
  const samples = free ? ECOM_SAMPLES[FREE_FEATURE] ?? [] : [];
  const applySample = (item: EcomSample) => {
    const params = item.params;
    const applied: string[] = [];
    if (params.aspect && catalog.aspects.includes(params.aspect)) { setAspect(params.aspect); applied.push(`画幅 ${params.aspect}`); }
    if (params.seconds && freeChoices.includes(params.seconds)) { setClipSeconds(params.seconds); applied.push(`时长 ${params.seconds} 秒`); }
    if (params.audio !== undefined) { setAudio(params.audio); applied.push(params.audio ? "带声音" : "不带声音"); }
    setSampleText(sampleNote(item.title, applied));
    boxRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  const panel = <>
    <header className={styles.createHead}>
      <h1>{title}</h1>
      <p>{lead}</p>
      {scenario && <p className={styles.structure}><span>分镜结构</span>{scenario.roles.join(" → ")}</p>}
      {scenario?.voiceover && <p className={styles.aside}>会同时写出每一镜的口播文案；画面按无人声生成，人物不对口型。要真人或数字人出镜说话，可以带着口播稿去
        <Link href={DIGITAL_HUMAN_ROUTE} className={styles.inlineLink}>数字人口播<ArrowUpRight size={12} /></Link>。</p>}
    </header>

    <div ref={boxRef} className={styles.box} data-dragging={dragging || undefined}
      onDragOver={event => { event.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
      onDrop={event => { event.preventDefault(); setDragging(false); onDrop(event.dataTransfer.files); }}>
      {noFrame && <p className={styles.slotNote}>{model?.label} 只按文字出片，不用放图{images.length ? "；已放的图这次不会用到" : ""}。想用图作首帧，换一个支持首帧的模型。</p>}
      <div className={styles.slots} hidden={noFrame}>
        {previews.map((url, index) => <figure key={url} className={styles.slot}>
          <img src={url} alt={`图片 ${index + 1}`} />
          {free ? <figcaption>{images.length === 1 && !refsMode ? "首帧" : `图片${index + 1}`}</figcaption> : index === 0 && <figcaption>主图</figcaption>}
          <button type="button" aria-label={`移除图片 ${index + 1}`} onClick={() => { setFileNote(""); setImages(current => current.filter((_, i) => i !== index)); }}><X size={11} /></button>
        </figure>)}
        {images.length < maxImages && <label className={`${styles.slot} ${styles.slotAdd}`}>
          <ImagePlus size={18} /><span>{free ? "图片" : "商品图"}</span><small>{images.length}/{maxImages} {free && model?.caps?.text_only !== false ? "选填" : "必填"}</small>
          <input type="file" accept="image/jpeg,image/png,image/webp" multiple hidden onChange={event => { addImages(event.target.files); event.target.value = ""; }} />
        </label>}
        {!free && (reference
          ? <figure className={`${styles.slot} ${styles.slotVideo}`}><Film size={18} /><span title={reference.name}>{reference.name}</span>
            <button type="button" aria-label="移除参考视频" onClick={() => { setReference(undefined); setConsent(false); }}><X size={11} /></button></figure>
          : <label className={`${styles.slot} ${styles.slotAdd}`}>
            <Film size={18} /><span>参考视频</span><small>选填</small>
            <input type="file" accept="video/mp4,video/quicktime,video/webm,.m4v" hidden onChange={event => { setReference(event.target.files?.[0]); setConsent(false); event.target.value = ""; }} />
          </label>)}
      </div>
      {reference && <label className={styles.consent}><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} />
        <span>我确认有权参考该视频，生成内容不照搬原视频的台词、人物肖像和品牌标识。有参考视频时，按它的镜头拍法反推分镜。</span></label>}
      <div className={styles.describe}>
        <textarea rows={4} value={text} maxLength={1500} aria-label="描述" placeholder={free ? "例如：清晨的海边，一只柯基追着浪花跑，镜头跟着它慢慢拉远。\n想要更长的片子，可以按时间线写：0-5s：…  5-10s：…" : scenario!.placeholder} onChange={event => setText(event.target.value)} />
      </div>
      <footer className={styles.boxFoot}>
        <div className={styles.pills}>
          <Pill label="画幅" value={aspectUsed} wide={catalog.aspects.some(item => aspectBlock(model, item))}>{close => <Options items={catalog.aspects} value={aspectUsed} render={aspectLabel} blocked={item => aspectBlock(model, item)} onPick={item => { setAspect(item); close(); }} />}</Pill>
          {/* 只有一个模型时不给下拉，只显示它是谁；catalog 多于一个时自动变成可选 */}
          {models.length > 1
            ? <Pill label="模型" value={model?.label ?? ""} wide>{close => <Options items={models.map(item => item.id)} value={model?.id ?? ""}
              blocked={id => { const item = models.find(entry => entry.id === id); return !item ? "" : comingSoon(item) ? soonNote(item) : !free ? modelBlock(item, { firstFrame: true }) : ""; }}
              quiet={id => comingSoon(models.find(entry => entry.id === id))}
              render={id => { const item = models.find(entry => entry.id === id); if (!item) return id;
                // 即将上线：和左栏一样，名称灰掉、后面一个小字「即将上线」，不能点
                if (comingSoon(item)) return <><b className={styles.optionName}>{item.label}<em>{COMING_SOON}</em></b><small className={styles.optionNote}>{soonNote(item)}</small></>;
                return <><b className={styles.optionName}>{item.label}</b><small className={styles.optionNote}>{modelLine(item)}</small>{free && capsText(item) && <small className={styles.optionNote}>{capsText(item)}</small>}</>; }}
              onPick={id => { pickModel(id); close(); }} />}</Pill>
            : model && <span className={styles.pill} data-static title={modelLine(model)}><span>模型</span><b>{model.label}</b></span>}
          {free
            ? <Pill label="时长" value={timeline && plan ? `${plan.total_seconds} 秒 · 按时间线` : `${seconds} 秒`} wide>{close => <>
              <Options items={freeChoices} value={seconds} render={item => item > longest ? `${item} 秒（分段）` : `${item} 秒`}
                blocked={item => timeline ? "提示词里写了时间线，按时间线的总长出片" : secondsReason(item)} quiet onPick={item => { setClipSeconds(item); close(); }} />
              <p className={styles.hint}>{timeline
                ? "提示词里写了「0-5s：…」这样的时间线：按时间线分段，总时长以时间线为准。"
                : `${model?.label ?? "所选模型"} 一段最长 ${longest} 秒；选更长的会拆成几段分别生成，出好后自动拼成一条。`}</p>
            </>}</Pill>
            : <>
              <Pill label="成片" value={`${target} 秒`}>{close => <Options items={totals} value={target} render={item => `${item} 秒`} onPick={item => { setTotal(item); close(); }} />}</Pill>
              <Pill label="单段" value={`${seconds} 秒`} wide={segmentChoices.some(secondsReason)}>{close => <>
                <Options items={segmentChoices} value={seconds} render={item => `${item} 秒`} blocked={secondsReason} quiet onPick={item => { setSegment(item); close(); }} />
                {secondsHint(model, segmentChoices, openModels) && <p className={styles.hint}>{secondsHint(model, segmentChoices, openModels)}</p>}
              </>}</Pill>
            </>}
          {free && !noFrame && images.length > 0 && <Pill label="图片用法" value={refsMode ? "作参考图" : firstFrameUsed === "upload" ? "直接作首帧" : "合成首帧"} wide>{close => <>
            <Options items={["upload", "generate"] as ("upload" | "generate")[]} value={firstFrameUsed} render={item => item === "upload" ? "直接用这张图作首帧" : takesReferences(model, images.length) ? "作参考图交给模型" : "按描述和图合成首帧"}
              blocked={item => item === "upload" ? frameReason || (images.length > 1 ? "多张图会全部用上，不能只用一张作首帧" : "") : ""} onPick={item => { setFirstFrame(item); close(); }} />
            <p className={styles.hint}>{takesReferences(model, images.length)
              ? `${model?.label} 可以直接参考 ${model?.caps?.max_ref_images} 张以内的图，人物长相按图保持；参考图和首帧二选一。`
              : "直接作首帧最快；合成首帧会先按描述和全部图片出一张（约 30 秒），每个人的五官和发型按图保持。"}</p>
          </>}</Pill>}
          <Pill label="声音" value={withAudio ? "环境音" : "静音"} wide>{close => <>
            <Options items={["on", "off"]} value={withAudio ? "on" : "off"} render={item => item === "on" ? "保留环境音" : "静音，后期配乐"}
              blocked={item => item === "on" ? audioReason : ""} onPick={item => { setAudio(item === "on"); close(); }} />
            <p className={styles.hint}>人物不说话、不对口型；保留的只是环境音，口播要后期配。</p>
          </>}</Pill>
        </div>
        <div className={styles.actions}>
          <button type="button" className={styles.ghost} disabled={polishing || !text.trim()} onClick={() => void polish()}>{polishing ? <LoaderCircle size={14} className={styles.spin} /> : <Wand2 size={14} />}AI 润色</button>
          <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} title={missing || undefined} onClick={() => void submit()}>
            {busy ? <><LoaderCircle size={15} className={styles.spin} />{reference ? "正在上传参考视频" : "正在提交"}</> : free ? "生成视频" : reference ? "反推并生成分镜" : "生成分镜脚本"}
          </button>
        </div>
      </footer>
    </div>
    {fileNote && <p className={styles.createNote} role="status">{fileNote}</p>}
    {hint && <p className={styles.createNote} role="status">{hint}</p>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
    <p className={styles.boxNote}>{free
      ? (plan ? freePlanText(plan, model, images.length) : noFrame ? "画面完全按描述生成，没有首帧图。" : "写下描述后，这里会显示分几段、共几秒、约多少积分。")
      : `将规划 ${shotCount} 段 × ${seconds} 秒，共约 ${shotCount * seconds} 秒。这一步只出分镜脚本，确认后再出分镜图和视频。`}
      {missing && <span> · {missing}</span>}</p>
    {sampleText && <p className={styles.sampleNote} role="status">{sampleText}</p>}
  </>;
  return <section className={styles.create}>
    <CreateSplit label={title} panel={panel} stage={<>
      {samples.length > 0 && <VideoSection id="samples-free" title="看看样片" note="做同款只带画幅、时长这些设置，描述和图用你自己的"><BigSamples items={samples} onUse={applySample} /></VideoSection>}
      {recent}
    </>} />
  </section>;
}
