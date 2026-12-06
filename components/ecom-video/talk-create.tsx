"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, LoaderCircle } from "lucide-react";
import { ImagePlus, X } from "@/components/aurora/filled-icons";
import type { EcomCatalog, EcomFeature, EcomProject, EcomVideoApi } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { acceptImages, CTA_CHOICES, ctaName, genderName, narrationName, personFrom, personNote, TALK_GENDERS, TALK_NAME_MAX, TALK_NARRATIONS, TALK_POINTS_MAX, TALK_PRICE_MAX, TALK_SILENT_NOTE, TALK_SILENT_SECONDS, talkCopy, talkLengthLabel, talkMissing, TALK_TITLE_BARS, titleBarName, type PersonChoice, type TalkCta, type TalkGender, type TalkNarration, type TalkTitleBar } from "@/features/ecom-video/rules";
import { countRole, guessNote, refNote, refProblem, refRoles } from "@/features/ecom-video/refs";
import { AiNotice } from "./ai-notice";
import { Options, Pill } from "./create-box";
import { PersonSource } from "./person-source";
import { RefSlots, useRefPicks } from "./ref-slots";
import { useVoiceChoice } from "./voice-choice";
import { BigSamples, CreateSplit, VideoSection } from "@/components/video-shell/video-parts";
import { ECOM_SAMPLES, sampleNote, type EcomSample } from "./samples";
import styles from "./ecom-video.module.css";

const MAX_IMAGES_FALLBACK = 5;

function useObjectUrls(files: File[]) {
  const urls = useMemo(() => files.map(file => URL.createObjectURL(file)), [files]);
  useEffect(() => () => urls.forEach(url => URL.revokeObjectURL(url)), [urls]);
  return urls;
}

/** 电商视频功能的创作框（桌拍带货、口播带货、穿搭上身共用；桌拍带货多一个「标题条：加 / 不加」和可选的包装照）：商品图、商品名、卖点、价格；选项只有时长和音色
    （音色和数字人口播同一套：系统音色库 + 我的克隆音色），穿搭上身多一个「模特」和「配音：加 / 不加」（不加时不选音色），口播带货多一个「出镜人物」。文案和输入提示按功能取（rules.ts 的 talkCopy）。
    收人物照、场景照的功能（talkCopy(功能).refs）把图片区换成三个位置（ref-slots.tsx）；上传了人物照就不再选性别。 */
export function TalkCreate({ feature, catalog, api, onCreated, recent }: { feature: EcomFeature; catalog: EcomCatalog; api: EcomVideoApi; onCreated: (project: EcomProject) => void; recent?: ReactNode }) {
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
  // 口播带货：出镜人物（虚构 / 我的形象 / 固定形象）、下单引导（默认不带）；口型精修在项目页确认稿时再开
  const [person, setPerson] = useState<PersonChoice>({ kind: "fiction" });
  const [cta, setCta] = useState<TalkCta>(CTA_CHOICES[0]);
  const [titleBar, setTitleBar] = useState<TalkTitleBar>(TALK_TITLE_BARS[0]);
  const silent = copy.narration && narration === "off";
  const voiceChoice = useVoiceChoice({ workspaceId: api.workspaceId, fallback: catalog.voices, value: voice, onPick: setVoice });
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fileNote, setFileNote] = useState("");
  const previews = useObjectUrls(images);
  const refLabels = copy.refs;
  const refs = useRefPicks(api, maxImages, refLabels ? refRoles(refLabels) : undefined);
  const ownPerson = Boolean(refLabels) && countRole(refs.picks, "person") > 0;
  const library = Boolean(copy.library);
  // 从形象库选了人：性别以照片为准，不再选；固定形象带的声音能用就顺手选上
  const pickPerson = (choice: PersonChoice) => {
    setPerson(choice);
    if (choice.kind === "persona" && choice.voice && voiceChoice.voices.some(item => item.id === choice.voice)) setVoice(choice.voice);
  };
  const fromLibrary = library && !ownPerson && person.kind !== "fiction";
  const lengthLabel = (item: number) => talkLengthLabel(feature, item, copy.shotsBySeconds);

  // 做同款：只带参数（时长、音色、标题条、配音、性别、下单引导），不动已经放好的图和文字
  const boxRef = useRef<HTMLDivElement>(null);
  const [sampleText, setSampleText] = useState("");
  const samples = ECOM_SAMPLES[feature.id] ?? [];
  const applySample = (item: EcomSample) => {
    const params = item.params;
    const applied: string[] = [];
    if (copy.narration && params.narration) { setNarration(params.narration); applied.push(`配音${narrationName(params.narration)}`); }
    const willBeSilent = copy.narration && (params.narration ?? narration) === "off";
    if (params.seconds && lengths.includes(params.seconds) && !willBeSilent) { setSeconds(params.seconds); applied.push(`时长${lengthLabel(params.seconds)}`); }
    const hit = params.voice && !willBeSilent ? voiceChoice.voices.find(entry => entry.name.includes(params.voice!)) : undefined;
    if (hit) { setVoice(hit.id); applied.push(`音色「${params.voice}」`); }
    if (copy.titleBar && params.titleBar) { setTitleBar(params.titleBar); applied.push(`标题条${titleBarName(params.titleBar)}`); }
    if (params.gender && (copy.gender || library) && !ownPerson && !fromLibrary) { setGender(params.gender); applied.push(`${copy.genderLabel || "出镜"}${genderName(params.gender)}`); }
    if (library && params.cta) { setCta(params.cta); applied.push(`下单引导${ctaName(params.cta)}`); }
    setSampleText(sampleNote(item.title, applied));
    boxRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  const addImages = (list: FileList | File[] | null) => {
    if (!list) return;
    if (refLabels) { refs.add(list, "product"); return; }
    const { taken, note } = acceptImages(images.length, Array.from(list), maxImages);
    setFileNote(note);
    if (taken.length) setImages(current => [...current, ...taken].slice(0, maxImages));
  };
  const missing = talkMissing({ images: refLabels ? countRole(refs.picks, "product") : images.length, name, points, feature: feature.id })
    || (refLabels ? refProblem(refs.picks, refLabels) : "");
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      const files = refLabels ? { images: refs.picks.map(pick => pick.file), roles: refs.picks.map(pick => pick.role) } : { images };
      const extra = library ? { personFrom: personFrom(person, ownPerson) || undefined, cta: cta === "on" ? "on" : undefined } : {};
      onCreated(await api.talkCreate({ feature: feature.id, ...files, name: name.trim(), points: points.trim(), price: price.trim(), seconds, voice, ...(copy.gender && !ownPerson && !fromLibrary ? { gender } : {}), ...(copy.narration ? { narration } : {}), ...(copy.titleBar ? { title: titleBar } : {}), ...extra }));
    } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };

  const panel = <>
    <header className={styles.createHead}>
      <h1>{feature.title}</h1>
      <p>{copy.lead}</p>
    </header>

    <div ref={boxRef} className={styles.box} data-dragging={dragging || undefined}
      onDragOver={event => { event.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
      onDrop={event => { event.preventDefault(); setDragging(false); addImages(event.dataTransfer.files); }}>
      {refLabels ? <RefSlots state={refs} labels={refLabels} maxImages={maxImages} /> : <div className={styles.slots}>
        {previews.map((url, index) => <figure key={url} className={styles.slot}>
          <img src={url} alt={`${copy.slot} ${index + 1}`} />
          {index === 0 && <figcaption>主图</figcaption>}
          <button type="button" aria-label={`移除${copy.slot} ${index + 1}`} onClick={() => { setFileNote(""); setImages(current => current.filter((_, i) => i !== index)); }}><X size={11} /></button>
        </figure>)}
        {images.length < maxImages && <label className={`${styles.slot} ${styles.slotAdd}`}>
          <ImagePlus size={18} /><span>{copy.slot}</span><small>{images.length}/{maxImages} 必填</small>
          <input type="file" accept="image/jpeg,image/png,image/webp" multiple hidden onChange={event => { addImages(event.target.files); event.target.value = ""; }} />
        </label>}
      </div>}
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
              ? <Pill label="时长" value={lengthLabel(seconds)}>{close => <Options items={lengths} value={seconds} render={lengthLabel} onPick={item => { setSeconds(item); close(); }} />}</Pill>
              : <span className={styles.pill} data-static><span>时长</span><b>{lengthLabel(seconds)}</b></span>}
          {copy.narration && <Pill label="配音" value={narrationName(narration)}>{close => <Options items={[...TALK_NARRATIONS]} value={narration} render={narrationName} onPick={item => { setNarration(item); close(); }} />}</Pill>}
          {!silent && <button type="button" className={styles.pill} aria-haspopup="dialog" onClick={voiceChoice.open}><span>音色</span><b>{voiceChoice.name}</b><ChevronDown size={13} /></button>}
          {copy.titleBar && <Pill label="标题条" value={titleBarName(titleBar)}>{close => <Options items={[...TALK_TITLE_BARS]} value={titleBar} render={titleBarName} onPick={item => { setTitleBar(item); close(); }} />}</Pill>}
          {library
            ? <PersonSource api={api} uploaded={ownPerson} choice={person} gender={gender} onChoice={pickPerson} onGender={setGender} />
            : copy.gender && !ownPerson && <Pill label={copy.genderLabel} value={genderName(gender)}>{close => <Options items={[...TALK_GENDERS]} value={gender} render={genderName} onPick={item => { setGender(item); close(); }} />}</Pill>}
          {library && <Pill label="下单引导" value={ctaName(cta)}>{close => <Options items={[...CTA_CHOICES]} value={cta} render={item => item === "on" ? "带：最后一句可以说去下单" : "不带：不说链接、下单"} onPick={item => { setCta(item); close(); }} />}</Pill>}
        </div>
        <div className={styles.actions}>
          <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} title={missing || undefined} onClick={() => void submit()}>
            {busy ? <><LoaderCircle size={15} className={styles.spin} />正在提交</> : silent ? "设计镜头" : "写口播稿"}
          </button>
        </div>
      </footer>
    </div>
    {voiceChoice.dialog}
    {sampleText && <p className={styles.sampleNote} role="status">{sampleText}</p>}
    {copy.imageHint && <p className={styles.createNote}>{copy.imageHint}</p>}
    {fileNote && <p className={styles.createNote} role="status">{fileNote}</p>}
    {refLabels && (refs.fileNote || guessNote(refs.picks, refLabels)) && <p className={styles.createNote} role="status">{refs.fileNote || guessNote(refs.picks, refLabels)}</p>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
    <p className={styles.boxNote}>{silent ? TALK_SILENT_NOTE : copy.note}{fromLibrary ? personNote(person) + (countRole(refs.picks, "scene") && refLabels ? `${refLabels.scene ?? "场景"}用你上传的照片。` : "") : refLabels ? refNote(refs.picks, refLabels) : ""}{missing && <span> · {missing}</span>}</p>
    {copy.aiNotice && <AiNotice />}
  </>;
  return <section className={styles.create}>
    <CreateSplit label={feature.title} panel={panel} stage={<>
      {samples.length > 0 && <VideoSection id={`samples-${feature.id}`} title="看看样片" note="做同款只带时长、音色这些设置，商品和卖点用你自己的"><BigSamples items={samples} onUse={applySample} /></VideoSection>}
      {recent}
    </>} />
  </section>;
}
