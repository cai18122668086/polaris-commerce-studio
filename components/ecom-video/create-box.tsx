"use client";

import Link from "next/link";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowUpRight, ChevronDown, Film, ImagePlus, LoaderCircle, Wand2, X } from "lucide-react";
import { CREATE_VIDEO_MODELS, type EcomCatalog, type EcomProject, type EcomScenario, type EcomVideoApi } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { acceptImages, missingInput, modelFor, nearest, shotCountFor } from "@/features/ecom-video/rules";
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
function Pill({ label, value, children, wide }: { label: string; value: string; children: (close: () => void) => ReactNode; wide?: boolean }) {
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

function Options<T extends string | number>({ items, value, onPick, render }: { items: T[]; value: T; onPick: (item: T) => void; render?: (item: T) => ReactNode }) {
  return <div className={styles.options}>{items.map(item => <button key={String(item)} type="button" aria-pressed={item === value} onClick={() => onPick(item)}>{render ? render(item) : String(item)}</button>)}</div>;
}

export type CreateFeature = { kind: "free" } | { kind: "scenario"; scenario: EcomScenario };

/** 中间的创作框：素材槽位 + 描述（AI 润色）+ 偏好胶囊 + 生成。 */
export function CreateBox({ feature, catalog, api, onCreated }: { feature: CreateFeature; catalog: EcomCatalog; api: EcomVideoApi; onCreated: (project: EcomProject) => void }) {
  const free = feature.kind === "free";
  const scenario = feature.kind === "scenario" ? feature.scenario : undefined;
  const maxImages = catalog.max_product_images || MAX_IMAGES_FALLBACK;
  const models = useMemo(() => {
    const enabled = catalog.video_models.filter(item => CREATE_VIDEO_MODELS.includes(item.id));
    return enabled.length ? enabled : catalog.video_models;
  }, [catalog.video_models]);
  const lengths = useMemo(() => [...new Set(models.flatMap(item => item.seconds))].sort((a, b) => a - b), [models]);
  const segmentChoices = useMemo(() => { const list = SEGMENTS.filter(item => lengths.includes(item)); return list.length ? list : lengths; }, [lengths]);
  const middle = scenario ? (scenario.seconds[0] + scenario.seconds[1]) / 2 : 20;

  const [images, setImages] = useState<File[]>([]);
  const [reference, setReference] = useState<File | undefined>();
  const [consent, setConsent] = useState(false);
  const [text, setText] = useState("");
  const [aspect, setAspect] = useState(catalog.aspects[0] ?? "9:16");
  const [clipSeconds, setClipSeconds] = useState(nearest(lengths, 8));
  const [segment, setSegment] = useState(nearest(segmentChoices, 5));
  const [total, setTotal] = useState(nearest(TOTALS, middle));
  const [firstFrame, setFirstFrame] = useState<"upload" | "generate">("upload");
  const [audio, setAudio] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [polishing, setPolishing] = useState(false);
  const [error, setError] = useState("");
  const [fileNote, setFileNote] = useState("");
  const previews = useObjectUrls(images);

  const seconds = free ? clipSeconds : segment;
  const model = modelFor(models, seconds);
  const modelChoices = models.filter(item => item.seconds.includes(seconds));
  const [pickedModel, setPickedModel] = useState("");
  const videoModel = modelChoices.some(item => item.id === pickedModel) ? pickedModel : model?.id ?? "";
  const local = Boolean(models.find(item => item.id === videoModel)?.local_frames);
  const totals = TOTALS.filter(item => item >= segment);
  const target = totals.includes(total) ? total : totals[0] ?? segment;
  const shotCount = shotCountFor(target, segment, catalog.max_shots);

  const addImages = (list: FileList | File[] | null) => {
    if (!list) return;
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
  const missing = missingInput({ free, images: images.length, text, reference: Boolean(reference), consent });
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      onCreated(await api.create({
        mode: free ? "single" : reference ? "benchmark" : "auto",
        images, reference: free ? undefined : reference, name: "", info: text.trim(), extra: "",
        aspect, shotCount: free ? 1 : shotCount, shotSeconds: seconds, videoModel,
        scenario: scenario?.id, firstFrame: free ? (local ? firstFrame : "generate") : undefined, audio,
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
      <div className={styles.slots}>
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
          <Pill label="画幅" value={aspect}>{close => <Options items={catalog.aspects} value={aspect} render={aspectLabel} onPick={item => { setAspect(item); close(); }} />}</Pill>
          {free
            ? <Pill label="时长" value={`${clipSeconds} 秒`}>{close => <Options items={lengths} value={clipSeconds} render={item => `${item} 秒`} onPick={item => { setClipSeconds(item); close(); }} />}</Pill>
            : <>
              <Pill label="成片" value={`${target} 秒`}>{close => <Options items={totals} value={target} render={item => `${item} 秒`} onPick={item => { setTotal(item); close(); }} />}</Pill>
              <Pill label="单段" value={`${segment} 秒`}>{close => <Options items={segmentChoices} value={segment} render={item => `${item} 秒`} onPick={item => { setSegment(item); close(); }} />}</Pill>
            </>}
          {free && local && <Pill label="首帧" value={firstFrame === "upload" ? "用这张图" : "AI 重新构图"} wide>{close => <>
            <Options items={["upload", "generate"] as ("upload" | "generate")[]} value={firstFrame} render={item => item === "upload" ? "直接用第一张图" : "按描述重新构图"} onPick={item => { setFirstFrame(item); close(); }} />
            <p className={styles.hint}>直接用图最快；重新构图会先按描述出一张首帧（约 30 秒），商品放进描述里的场景。</p>
          </>}</Pill>}
          <Pill label="声音" value={audio ? "环境音" : "静音"} wide>{close => <>
            <Options items={["on", "off"]} value={audio ? "on" : "off"} render={item => item === "on" ? "保留环境音" : "静音，后期配乐"} onPick={item => { setAudio(item === "on"); close(); }} />
            <p className={styles.hint}>模型只生成环境音，不生成人声和口播。</p>
          </>}</Pill>
          {modelChoices.length > 1 && <Pill label="模型" value={models.find(item => item.id === videoModel)?.label ?? ""} wide>{close => <Options items={modelChoices.map(item => item.id)} value={videoModel} render={id => models.find(item => item.id === id)?.label ?? id} onPick={item => { setPickedModel(item); close(); }} />}</Pill>}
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
      ? (local
        ? `一个镜头，约 2–3 分钟出片。${firstFrame === "upload" ? "第一张图就是视频首帧，比例不同会补边。" : ""}`
        : `${seconds} 秒档会先按描述出一张首帧，再出视频。`)
      : `将规划 ${shotCount} 段 × ${segment} 秒，共约 ${shotCount * segment} 秒。这一步只出分镜脚本，确认后再出分镜图和视频。`}
      {missing && <span> · {missing}</span>}</p>
  </section>;
}
