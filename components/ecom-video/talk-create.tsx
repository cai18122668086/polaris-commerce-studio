"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ImagePlus, LoaderCircle, Square, Volume2, X } from "lucide-react";
import type { EcomCatalog, EcomFeature, EcomProject, EcomVideoApi, EcomVoice } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { acceptImages, genderName, narrationName, TALK_GENDERS, TALK_NAME_MAX, TALK_NARRATIONS, TALK_POINTS_MAX, TALK_PRICE_MAX, TALK_SILENT_NOTE, TALK_SILENT_SECONDS, talkCopy, talkMissing, talkSecondsLabel, voiceName, type TalkGender, type TalkNarration } from "@/features/ecom-video/rules";
import { mediaUrl } from "@/lib/api/base-url";
import { Options, Pill } from "./create-box";
import styles from "./ecom-video.module.css";

const MAX_IMAGES_FALLBACK = 5;

function useObjectUrls(files: File[]) {
  const urls = useMemo(() => files.map(file => URL.createObjectURL(file)), [files]);
  useEffect(() => () => urls.forEach(url => URL.revokeObjectURL(url)), [urls]);
  return urls;
}

/** 音色列表：点名字选中，右边的按钮播目录里现成的试听文件（不调配音、不花钱）。 */
function VoiceList({ voices, value, onPick }: { voices: EcomVoice[]; value: string; onPick: (id: string) => void }) {
  const [playing, setPlaying] = useState("");
  const audio = useRef<HTMLAudioElement | null>(null);
  const stop = () => { audio.current?.pause(); audio.current = null; setPlaying(""); };
  useEffect(() => () => { audio.current?.pause(); }, []);
  const toggle = (voice: EcomVoice) => {
    const url = mediaUrl(voice.preview_url);
    if (playing === voice.id || !url) { stop(); return; }
    audio.current?.pause();
    const next = new Audio(url);
    audio.current = next;
    next.onended = () => setPlaying(current => current === voice.id ? "" : current);
    setPlaying(voice.id);
    void next.play().catch(() => setPlaying(""));
  };
  return <div className={`${styles.options} ${styles.voices}`}>{voices.map(voice => <div key={voice.id} className={styles.voiceRow}>
    <button type="button" aria-pressed={voice.id === value} onClick={() => { stop(); onPick(voice.id); }}>{voice.name}</button>
    {voice.preview_url && <button type="button" aria-label={playing === voice.id ? `停止试听 ${voice.name}` : `试听 ${voice.name}`} onClick={() => toggle(voice)}>
      {playing === voice.id ? <Square size={12} /> : <Volume2 size={14} />}</button>}
  </div>)}</div>;
}

/** 电商视频功能的创作框（手持讲解、口播带货、穿搭上身共用）：商品图、商品名、卖点、价格；选项只有时长和配音，
    穿搭上身多一个「模特」和「配音：加 / 不加」（不加时不选音色），口播带货多一个「出镜人物」。文案和输入提示按功能取（rules.ts 的 talkCopy）。 */
export function TalkCreate({ feature, catalog, api, onCreated }: { feature: EcomFeature; catalog: EcomCatalog; api: EcomVideoApi; onCreated: (project: EcomProject) => void }) {
  const maxImages = feature.max_images || MAX_IMAGES_FALLBACK;
  const voices = catalog.voices ?? [];
  const lengths = feature.seconds.length ? feature.seconds : [feature.default_seconds];
  const copy = talkCopy(feature.id);

  const [images, setImages] = useState<File[]>([]);
  const [name, setName] = useState("");
  const [points, setPoints] = useState("");
  const [price, setPrice] = useState("");
  const [seconds, setSeconds] = useState(lengths.includes(feature.default_seconds) ? feature.default_seconds : lengths[0]);
  const [voice, setVoice] = useState(voices[0]?.id ?? "");
  const [gender, setGender] = useState<TalkGender>(TALK_GENDERS[0]);
  const [narration, setNarration] = useState<TalkNarration>(TALK_NARRATIONS[0]);
  const silent = copy.narration && narration === "off";
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fileNote, setFileNote] = useState("");
  const previews = useObjectUrls(images);

  const addImages = (list: FileList | File[] | null) => {
    if (!list) return;
    const { taken, note } = acceptImages(images.length, Array.from(list), maxImages);
    setFileNote(note);
    if (taken.length) setImages(current => [...current, ...taken].slice(0, maxImages));
  };
  const missing = talkMissing({ images: images.length, name, points, feature: feature.id });
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      onCreated(await api.talkCreate({ feature: feature.id, images, name: name.trim(), points: points.trim(), price: price.trim(), seconds, voice, ...(copy.gender ? { gender } : {}), ...(copy.narration ? { narration } : {}) }));
    } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };

  return <section className={styles.create}>
    <header className={styles.createHead}>
      <h1>{feature.title}</h1>
      <p>{copy.lead}</p>
    </header>

    <div className={styles.box} data-dragging={dragging || undefined}
      onDragOver={event => { event.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
      onDrop={event => { event.preventDefault(); setDragging(false); addImages(event.dataTransfer.files); }}>
      <div className={styles.slots}>
        {previews.map((url, index) => <figure key={url} className={styles.slot}>
          <img src={url} alt={`${copy.slot} ${index + 1}`} />
          {index === 0 && <figcaption>主图</figcaption>}
          <button type="button" aria-label={`移除${copy.slot} ${index + 1}`} onClick={() => { setFileNote(""); setImages(current => current.filter((_, i) => i !== index)); }}><X size={11} /></button>
        </figure>)}
        {images.length < maxImages && <label className={`${styles.slot} ${styles.slotAdd}`}>
          <ImagePlus size={18} /><span>{copy.slot}</span><small>{images.length}/{maxImages} 必填</small>
          <input type="file" accept="image/jpeg,image/png,image/webp" multiple hidden onChange={event => { addImages(event.target.files); event.target.value = ""; }} />
        </label>}
      </div>
      <div className={styles.talkFields}>
        <label><span>商品名</span>
          <input value={name} maxLength={TALK_NAME_MAX} placeholder={copy.namePlaceholder} onChange={event => setName(event.target.value)} /></label>
        <label><span>卖点</span>
          <textarea rows={4} value={points} maxLength={TALK_POINTS_MAX} placeholder={copy.pointsPlaceholder} onChange={event => setPoints(event.target.value)} /></label>
        <label><span>价格</span>
          <input value={price} maxLength={TALK_PRICE_MAX} placeholder="选填，不填就不讲价格。例如：59 元" onChange={event => setPrice(event.target.value)} /></label>
      </div>
      <footer className={styles.boxFoot}>
        <div className={styles.pills}>
          {silent
            ? <span className={styles.pill} data-static><span>时长</span><b>约 {TALK_SILENT_SECONDS} 秒</b></span>
            : lengths.length > 1
              ? <Pill label="时长" value={talkSecondsLabel(feature, seconds)}>{close => <Options items={lengths} value={seconds} render={item => talkSecondsLabel(feature, item)} onPick={item => { setSeconds(item); close(); }} />}</Pill>
              : <span className={styles.pill} data-static><span>时长</span><b>{talkSecondsLabel(feature, seconds)}</b></span>}
          {copy.narration && <Pill label="配音" value={narrationName(narration)}>{close => <Options items={[...TALK_NARRATIONS]} value={narration} render={narrationName} onPick={item => { setNarration(item); close(); }} />}</Pill>}
          {!silent && (voices.length > 0
            ? <Pill label={copy.narration ? "音色" : "配音"} value={voiceName(voices, voice)}>{close => <VoiceList voices={voices} value={voice} onPick={id => { setVoice(id); close(); }} />}</Pill>
            : <span className={styles.pill} data-static><span>{copy.narration ? "音色" : "配音"}</span><b>默认音色</b></span>)}
          {copy.gender && <Pill label={copy.genderLabel} value={genderName(gender)}>{close => <Options items={[...TALK_GENDERS]} value={gender} render={genderName} onPick={item => { setGender(item); close(); }} />}</Pill>}
        </div>
        <div className={styles.actions}>
          <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} title={missing || undefined} onClick={() => void submit()}>
            {busy ? <><LoaderCircle size={15} className={styles.spin} />正在提交</> : silent ? "设计镜头" : "写口播稿"}
          </button>
        </div>
      </footer>
    </div>
    {copy.imageHint && <p className={styles.createNote}>{copy.imageHint}</p>}
    {fileNote && <p className={styles.createNote} role="status">{fileNote}</p>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
    <p className={styles.boxNote}>{silent ? TALK_SILENT_NOTE : copy.note}{missing && <span> · {missing}</span>}</p>
  </section>;
}
