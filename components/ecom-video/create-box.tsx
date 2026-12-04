"use client";

import Link from "next/link";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, LoaderCircle } from "lucide-react";
import { ArrowUpRight } from "@/components/aurora/filled-icons";
import { Film, ImagePlus, Wand2, X } from "@/components/aurora/filled-icons";
import { type EcomCatalog, type EcomProject, type EcomScenario, type EcomVideoApi } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { acceptImages, aspectBlock, aspectFor, audioBlock, frameless, missingInput, modelBlock, modelLine, nearest, secondsBlock, secondsFor, secondsHint, shotCountFor, uploadFrameBlock } from "@/features/ecom-video/rules";
import { DIGITAL_HUMAN_ROUTE } from "./sections";
import styles from "./ecom-video.module.css";

const TOTALS = [10, 15, 20, 30, 45, 60];
const SEGMENTS = [4, 5, 6, 8, 10, 15];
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

/** 选项列表；blocked 返回非空时这一项置灰，原因写在这一项下面（quiet 时只放在悬停提示里，由弹层统一说明）。 */
export function Options<T extends string | number>({ items, value, onPick, render, blocked, quiet }: {
  items: T[]; value: T; onPick: (item: T) => void; render?: (item: T) => ReactNode; blocked?: (item: T) => string; quiet?: boolean;
}) {
  return <div className={styles.options}>{items.map(item => {
    const reason = blocked?.(item) ?? "";
    return <button key={String(item)} type="button" aria-pressed={item === value} disabled={Boolean(reason)} title={reason || undefined} onClick={() => onPick(item)}>
      {render ? render(item) : String(item)}{reason && !quiet && <small className={styles.optionBlock}>{reason}</small>}
    </button>;
  })}</div>;
}

export type CreateFeature = { kind: "free" } | { kind: "scenario"; scenario: EcomScenario };

/** 中间的创作框：素材槽位 + 描述（AI 润色）+ 偏好胶囊 + 生成。 */
export function CreateBox({ feature, catalog, api, onCreated }: { feature: CreateFeature; catalog: EcomCatalog; api: EcomVideoApi; onCreated: (project: EcomProject) => void }) {
  const free = feature.kind === "free";
  const scenario = feature.kind === "scenario" ? feature.scenario : undefined;
  const maxImages = catalog.max_product_images || MAX_IMAGES_FALLBACK;
  // 可选模型完全由 catalog 决定（后端只放启用的模型，默认的排第一个）；能不能选、能选什么只看 catalog 字段
  const models = catalog.video_models;
  const lengths = useMemo(() => [...new Set(models.flatMap(item => item.seconds))].sort((a, b) => a - b), [models]);
  const segmentChoices = useMemo(() => { const list = SEGMENTS.filter(item => lengths.includes(item)); return list.length ? list : lengths; }, [lengths]);
  // 两种模式都要用图作首帧（上传的图或分镜图）：不收首帧图的模型置灰
  const usable = (item: (typeof models)[number]) => !modelBlock(item, { firstFrame: true });
  const fallbackModel = models.find(usable) ?? models[0];
  const middle = scenario ? (scenario.seconds[0] + scenario.seconds[1]) / 2 : 20;

  const [images, setImages] = useState<File[]>([]);
  const [reference, setReference] = useState<File | undefined>();
  const [consent, setConsent] = useState(false);
  const [text, setText] = useState("");
  const [aspect, setAspect] = useState(catalog.aspects[0] ?? "9:16");
  const [pickedModel, setPickedModel] = useState("");
  const [clipSeconds, setClipSeconds] = useState(() => nearest(fallbackModel?.seconds ?? lengths, 8));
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

  const model = models.find(item => item.id === pickedModel) ?? fallbackModel;
  const seconds = free ? secondsFor(model, clipSeconds) : secondsFor(model, segment, segmentChoices);
  const pickModel = (id: string) => {
    const next = models.find(item => item.id === id);
    setPickedModel(id);
    // 新模型没有当前时长档时换到最接近的
    if (free) setClipSeconds(current => secondsFor(next, current)); else setSegment(current => secondsFor(next, current, segmentChoices));
  };
  const secondsReason = (item: number) => secondsBlock(model, item, models);
  const audioReason = audioBlock(model);
  const frameReason = uploadFrameBlock(model);
  // 自由创作选了只按文字出片的型号：不收图，图片槽位换成一句说明
  const noFrame = free && frameless(model);
  const aspectUsed = aspectFor(model, aspect);
  const withAudio = audio && !audioReason;
  const firstFrameUsed = frameReason ? "generate" : firstFrame;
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
  const missing = missingInput({ free, images: images.length, text, reference: Boolean(reference), consent, noImage: noFrame });
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      onCreated(await api.create({
        mode: free ? "single" : reference ? "benchmark" : "auto",
        images: noFrame ? [] : images, reference: free ? undefined : reference, name: "", info: text.trim(), extra: "",
        aspect: aspectUsed, shotCount: free ? 1 : shotCount, shotSeconds: seconds, videoModel: model?.id ?? "",
        scenario: scenario?.id, firstFrame: free && !noFrame ? firstFrameUsed : undefined, audio: withAudio,
      }));
    } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };
  const polish = async () => {
    if (polishing || !text.trim()) return;
    setPolishing(true); setError("");
    try { setText(await api.polish(free ? "free" : "brief", text.trim())); } catch (reason) { setError(failureText(reason)); } finally { setPolishing(false); }
  };

  const title = free ? "自由创作" : scenario!.title;
  const lead = free ? "放一张商品图或场景图，用一句话说想要的画面，直接出一条视频。" : scenario!.goal;
  const aspectLabel = (item: string) => item === "9:16" ? "竖屏 9:16" : item === "16:9" ? "横屏 16:9" : item;
  return <section className={styles.create}>
    <header className={styles.createHead}>
      <h1>{title}</h1>
      <p>{lead}</p>
      {scenario && <p className={styles.structure}><span>分镜结构</span>{scenario.roles.join(" → ")}</p>}
      {scenario?.voiceover && <p className={styles.aside}>会同时写出每一镜的口播文案；画面按无人声生成，人物不对口型。要真人或数字人出镜说话，可以带着口播稿去
        <Link href={DIGITAL_HUMAN_ROUTE} className={styles.inlineLink}>数字人口播<ArrowUpRight size={12} /></Link>。</p>}
    </header>

    <div className={styles.box} data-dragging={dragging || undefined}
      onDragOver={event => { event.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
      onDrop={event => { event.preventDefault(); setDragging(false); onDrop(event.dataTransfer.files); }}>
      {noFrame && <p className={styles.slotNote}>{model?.label} 只按文字出片，不用放图{images.length ? "；已放的图这次不会用到" : ""}。想用图作首帧，换一个支持首帧的模型。</p>}
      <div className={styles.slots} hidden={noFrame}>
        {previews.map((url, index) => <figure key={url} className={styles.slot}>
          <img src={url} alt={`图片 ${index + 1}`} />
          {index === 0 && <figcaption>{free ? "首帧" : "主图"}</figcaption>}
          <button type="button" aria-label={`移除图片 ${index + 1}`} onClick={() => { setFileNote(""); setImages(current => current.filter((_, i) => i !== index)); }}><X size={11} /></button>
        </figure>)}
        {images.length < maxImages && <label className={`${styles.slot} ${styles.slotAdd}`}>
          <ImagePlus size={18} /><span>{free ? "图片" : "商品图"}</span><small>{images.length}/{maxImages} 必填</small>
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
        <textarea rows={4} value={text} maxLength={1500} aria-label="描述" placeholder={free ? "例如：杯子立在清晨的窗台上，镜头慢慢推近，阳光从左侧扫过杯身" : scenario!.placeholder} onChange={event => setText(event.target.value)} />
      </div>
      <footer className={styles.boxFoot}>
        <div className={styles.pills}>
          <Pill label="画幅" value={aspectUsed} wide={catalog.aspects.some(item => aspectBlock(model, item))}>{close => <Options items={catalog.aspects} value={aspectUsed} render={aspectLabel} blocked={item => aspectBlock(model, item)} onPick={item => { setAspect(item); close(); }} />}</Pill>
          {/* 只有一个模型时不给下拉，只显示它是谁；catalog 多于一个时自动变成可选 */}
          {models.length > 1
            ? <Pill label="模型" value={model?.label ?? ""} wide>{close => <Options items={models.map(item => item.id)} value={model?.id ?? ""}
              blocked={id => { const item = models.find(entry => entry.id === id); return item && !free ? modelBlock(item, { firstFrame: true }) : ""; }}
              render={id => { const item = models.find(entry => entry.id === id); return item ? <><b className={styles.optionName}>{item.label}</b><small className={styles.optionNote}>{modelLine(item)}</small></> : id; }}
              onPick={id => { pickModel(id); close(); }} />}</Pill>
            : model && <span className={styles.pill} data-static title={modelLine(model)}><span>模型</span><b>{model.label}</b></span>}
          {free
            ? <Pill label="时长" value={`${seconds} 秒`} wide={lengths.some(secondsReason)}>{close => <>
              <Options items={lengths} value={seconds} render={item => `${item} 秒`} blocked={secondsReason} quiet onPick={item => { setClipSeconds(item); close(); }} />
              {secondsHint(model, lengths, models) && <p className={styles.hint}>{secondsHint(model, lengths, models)}</p>}
            </>}</Pill>
            : <>
              <Pill label="成片" value={`${target} 秒`}>{close => <Options items={totals} value={target} render={item => `${item} 秒`} onPick={item => { setTotal(item); close(); }} />}</Pill>
              <Pill label="单段" value={`${seconds} 秒`} wide={segmentChoices.some(secondsReason)}>{close => <>
                <Options items={segmentChoices} value={seconds} render={item => `${item} 秒`} blocked={secondsReason} quiet onPick={item => { setSegment(item); close(); }} />
                {secondsHint(model, segmentChoices, models) && <p className={styles.hint}>{secondsHint(model, segmentChoices, models)}</p>}
              </>}</Pill>
            </>}
          {free && !noFrame && <Pill label="首帧" value={firstFrameUsed === "upload" ? "用这张图" : "AI 重新构图"} wide>{close => <>
            <Options items={["upload", "generate"] as ("upload" | "generate")[]} value={firstFrameUsed} render={item => item === "upload" ? "直接用第一张图" : "按描述重新构图"}
              blocked={item => item === "upload" ? frameReason : ""} onPick={item => { setFirstFrame(item); close(); }} />
            <p className={styles.hint}>直接用图最快；重新构图会先按描述出一张首帧（约 30 秒），商品放进描述里的场景。</p>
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
    {error && <p role="alert" className={styles.error}>{error}</p>}
    <p className={styles.boxNote}>{free
      ? `一个镜头。${noFrame ? "画面完全按描述生成，没有首帧图。" : frameReason ? `${frameReason}。` : firstFrameUsed === "upload" ? "第一张图就是视频首帧，比例不同会补边。" : "先按描述出一张首帧，再出视频。"}`
      : `将规划 ${shotCount} 段 × ${seconds} 秒，共约 ${shotCount * seconds} 秒。这一步只出分镜脚本，确认后再出分镜图和视频。`}
      {missing && <span> · {missing}</span>}</p>
  </section>;
}
