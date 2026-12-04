"use client";

import { useMemo, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { ImagePlus, X } from "@/components/aurora/filled-icons";
import { failureText, readDuration, type ReferenceApi } from "@/features/ecom-reference/api";
import type { AudioChoice, RefAnalysisSummary, RefCatalog, RemakeKind, Slot } from "@/features/ecom-reference/types";
import { Consent, Options, Pill, useObjectUrls, VideoSlot } from "./controls";
import { AUDIO_TEXT, SLOT_TEXT, type FeatureId, remakeKindOf } from "./features";
import styles from "./ecom-reference.module.css";

const TOTALS = [0, 10, 15, 20, 30, 45, 60];
const IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];
const aspectLabel = (item: string) => item === "9:16" ? "竖屏 9:16" : item === "16:9" ? "横屏 16:9" : item;

type Created = { kind: "project"; id: string } | { kind: "analysis"; id: string };

/** 参考视频来源：新上传（要勾授权），或直接用一条已拆解好的。 */
function useSource(api: ReferenceApi, ready: RefAnalysisSummary[]) {
  const [file, setFile] = useState<File>();
  const [duration, setDuration] = useState(0);
  const [consent, setConsent] = useState(false);
  const [reuse, setReuse] = useState<RefAnalysisSummary>();
  const pick = (next: File) => {
    setFile(next); setReuse(undefined); setConsent(false); setDuration(0);
    void readDuration(next).then(setDuration);
  };
  const clear = () => { setFile(undefined); setDuration(0); setConsent(false); setReuse(undefined); };
  const seconds = reuse ? reuse.duration ?? 0 : duration;
  const missing = !file && !reuse ? "请先放一条参考视频" : file && !consent ? "请先勾选授权确认" : "";
  /** 返回要用的拆解 id：新文件先上传，拆解在后台跑，后续接口会等它完成。 */
  const resolve = async () => reuse ? reuse.id : (await api.upload(file!, consent)).id;
  const chips = ready.slice(0, 4);
  return { file, consent, setConsent, reuse, setReuse, pick, clear, seconds, missing, resolve, chips };
}

function SourceBlock({ source, catalog, limit }: { source: ReturnType<typeof useSource>; catalog: RefCatalog; limit: number }) {
  const over = source.seconds > limit + 0.5;
  return <>
    {source.file && <Consent text={catalog.consent_text} checked={source.consent} onChange={source.setConsent} />}
    {!source.file && source.chips.length > 0 && <div className={styles.reuse}>
      <span>或用已拆解的：</span>
      {source.chips.map(item => <button key={item.id} type="button" aria-pressed={source.reuse?.id === item.id}
        onClick={() => source.setReuse(source.reuse?.id === item.id ? undefined : item)}>
        {source.reuse?.id === item.id ? "✓ " : ""}{item.title}{item.duration ? ` · ${Math.round(item.duration)} 秒` : ""}</button>)}
    </div>}
    {over && <p className={`${styles.reuse} ${styles.error}`}>参考视频超过 {limit} 秒，请先剪短再上传。</p>}
  </>;
}

function ReusedSlot({ source, api }: { source: ReturnType<typeof useSource>; api: ReferenceApi }) {
  if (!source.reuse) return null;
  return <figure className={styles.slot}>
    {source.reuse.cover ? <img src={api.refFile(source.reuse.id, source.reuse.cover)} alt="" /> : null}
    <figcaption>已拆解</figcaption>
    <button type="button" aria-label="不用这条" onClick={() => source.setReuse(undefined)}><X size={11} /></button>
  </figure>;
}

function ImageSlots({ files, max, label, onChange, caption }: { files: File[]; max: number; label: string; onChange: (files: File[]) => void; caption?: string }) {
  const urls = useObjectUrls(files);
  return <>
    {urls.map((url, index) => <figure key={url} className={styles.slot}>
      <img src={url} alt={`${label} ${index + 1}`} />
      {index === 0 && <figcaption>{caption ?? label}</figcaption>}
      <button type="button" aria-label={`移除${label} ${index + 1}`} onClick={() => onChange(files.filter((_, i) => i !== index))}><X size={11} /></button>
    </figure>)}
    {files.length < max && <label className={`${styles.slot} ${styles.slotAdd}`}>
      <ImagePlus size={18} /><span>{label}</span><small>{max > 1 ? `${files.length}/${max} ` : ""}必填</small>
      <input type="file" accept={IMAGE_TYPES.join(",")} multiple={max > 1} hidden onChange={event => {
        const picked = Array.from(event.target.files ?? []).filter(file => IMAGE_TYPES.includes(file.type));
        onChange([...files, ...picked].slice(0, max)); event.target.value = "";
      }} />
    </label>}
  </>;
}

function Head({ title, lead, steps }: { title: string; lead: string; steps: string[] }) {
  return <header className={styles.createHead}>
    <h1>{title}</h1>
    <p>{lead}</p>
    <p className={styles.steps}><span>流程</span>{steps.join(" → ")}</p>
  </header>;
}

/** 爆款复刻：参考视频 + 商品图 + 创作需求（必填）+ 市场 / 成片时长 / 画幅 / 模型。 */
function ReplicateForm({ api, catalog, ready, onCreated }: FormProps) {
  const source = useSource(api, ready);
  const [images, setImages] = useState<File[]>([]);
  const [text, setText] = useState("");
  const [market, setMarket] = useState(catalog.markets[0]?.id ?? "cn");
  const [total, setTotal] = useState(0);
  const [aspect, setAspect] = useState(catalog.aspects[0] ?? "9:16");
  // 后端按启用清单排序，第一个就是默认模型（不按模型名挑）
  const [model, setModel] = useState(catalog.video_models[0]?.id ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const limit = catalog.max_analysis_seconds;
  const missing = source.missing || (images.length === 0 ? "请放至少一张商品图" : "") || (!text.trim() ? "请写创作需求" : "")
    || (source.seconds > limit + 0.5 ? `参考视频不能超过 ${limit} 秒` : "");
  const modelInfo = catalog.video_models.find(item => item.id === model);
  const follow = source.seconds ? `跟随参考（约 ${Math.round(source.seconds)} 秒）` : "跟随参考视频";
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      const analysisId = await source.resolve();
      const ref = await api.replicate({ analysisId, images, requirement: text.trim(), market, seconds: total, aspect, videoModel: model });
      onCreated({ kind: "project", id: ref.project.id });
    } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };
  return <section className={styles.create}>
    <Head title="爆款复刻" lead="放一条对标视频和你的商品图，逐镜拆出它的结构和拍法，换成你的商品重新规划；台词按你的商品改写，不照抄。"
      steps={["拆解对标", "逐镜映射", "改写台词", "出分镜图和视频", "合成带字幕成片"]} />
    <div className={styles.box}>
      <div className={styles.slots}>
        {source.reuse ? <ReusedSlot source={source} api={api} /> : <VideoSlot file={source.file} duration={source.seconds} onPick={source.pick} onClear={source.clear} />}
        <ImageSlots files={images} max={catalog.max_product_images} label="商品图" caption="主图" onChange={setImages} />
      </div>
      <SourceBlock source={source} catalog={catalog} limit={limit} />
      <div className={styles.describe}>
        <textarea rows={4} value={text} maxLength={1000} aria-label="创作需求" placeholder="创作需求（必填）：例如「主推降噪和续航，面向通勤上班族，语气轻松，不要夸张叫卖」" onChange={event => setText(event.target.value)} />
      </div>
      <footer className={styles.boxFoot}>
        <div className={styles.pills}>
          <Pill label="市场" value={catalog.markets.find(item => item.id === market)?.label ?? market}>{close =>
            <Options items={catalog.markets.map(item => item.id)} value={market} render={id => catalog.markets.find(item => item.id === id)?.label ?? id} onPick={item => { setMarket(item); close(); }} />}</Pill>
          <Pill label="成片" value={total ? `${total} 秒` : "跟随参考"} wide>{close => <>
            <Options items={TOTALS} value={total} render={item => item ? `${item} 秒` : follow} onPick={item => { setTotal(item); close(); }} />
            <p className={styles.hint}>镜头时长按参考视频的节奏等比缩放，再按所选模型的单段时长取整。</p>
          </>}</Pill>
          <Pill label="画幅" value={aspect}>{close => <Options items={catalog.aspects} value={aspect} render={aspectLabel} onPick={item => { setAspect(item); close(); }} />}</Pill>
          {catalog.video_models.length > 0 && <Pill label="模型" value={modelInfo?.label ?? model} wide>{close => <>
            <Options items={catalog.video_models.map(item => item.id)} value={model} onPick={item => { setModel(item); close(); }}
              render={id => { const item = catalog.video_models.find(option => option.id === id); return item ? `${item.label} · 单段 ${item.seconds.join("/")} 秒` : id; }} />
            {modelInfo?.note && <p className={styles.hint}>{modelInfo.note}</p>}
          </>}</Pill>}
        </div>
        <div className={styles.actions}>
          <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} title={missing || undefined} onClick={() => void submit()}>
            {busy ? <><LoaderCircle size={15} className={styles.spin} />{source.file ? "正在上传参考视频" : "正在提交"}</> : "拆解并生成我的分镜"}
          </button>
        </div>
      </footer>
    </div>
    {error && <p role="alert" className={styles.error}>{error}</p>}
    <p className={styles.boxNote}>这一步只出分镜和改写后的台词（约 1–2 分钟），对照确认后再出图、出视频。{missing && <span> · {missing}</span>}</p>
  </section>;
}

const REMAKE_LEAD: Record<RemakeKind, string> = {
  product: "原片里的人物、手部动作和场景都保留，只把商品换成你的。",
  person: "原片的动作、场景和镜头保留，出镜人物换成你提供的人。",
  person_product: "人物和商品都换成你的，场景和镜头沿用原片。",
  person_product_scene: "人物、商品、场景都换成你的，只沿用原片的镜头语言和节奏。",
};

/** 参考同款重拍：四个条目共用一个表单，按条目显示人物 / 商品 / 场景图槽位。 */
function RemakeForm({ api, catalog, ready, onCreated, kind }: FormProps & { kind: RemakeKind }) {
  const source = useSource(api, ready);
  const slots: Slot[] = catalog.remake_kinds.find(item => item.id === kind)?.slots ?? [];
  const [files, setFiles] = useState<Partial<Record<Slot, File>>>({});
  const [note, setNote] = useState("");
  const [audio, setAudio] = useState<AudioChoice>("clips");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const limit = catalog.max_remake_seconds;
  const lacking = slots.find(slot => !files[slot]);
  const missing = source.missing || (lacking ? `请放${SLOT_TEXT[lacking].label}` : "")
    || (source.seconds > limit + 0.5 ? `参考同款重拍的参考视频不能超过 ${limit} 秒` : "");
  const title = catalog.remake_kinds.find(item => item.id === kind)?.label ?? "参考同款重拍";
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try {
      const analysisId = await source.resolve();
      const ref = await api.remake({ analysisId, kind, files, note: note.trim(), audio });
      onCreated({ kind: "project", id: ref.project.id });
    } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };
  return <section className={styles.create}>
    <Head title={`参考同款重拍 · ${title}`} lead={`${REMAKE_LEAD[kind]}按原片的镜头顺序和时长重拍拼接，主体像你的，动作不会逐帧贴合原片。`}
      steps={["切镜取首帧", "改首帧", "按动作重拍", "按原片顺序拼接"]} />
    <div className={styles.box}>
      <div className={styles.slots}>
        {source.reuse ? <ReusedSlot source={source} api={api} /> : <VideoSlot file={source.file} duration={source.seconds} onPick={source.pick} onClear={source.clear} />}
        {slots.map(slot => <ImageSlots key={slot} files={files[slot] ? [files[slot]!] : []} max={1} label={SLOT_TEXT[slot].label}
          onChange={list => setFiles(current => ({ ...current, [slot]: list[0] }))} />)}
      </div>
      <SourceBlock source={source} catalog={catalog} limit={limit} />
      <div className={styles.describe}>
        <textarea rows={3} value={note} maxLength={500} aria-label="补充说明" placeholder="补充说明（选填）：例如「耳机拿在手里展示，最后放到台面上」" onChange={event => setNote(event.target.value)} />
      </div>
      <footer className={styles.boxFoot}>
        <div className={styles.pills}>
          <Pill label="时长" value={source.seconds ? `跟随参考 · ${Math.round(source.seconds)} 秒` : "跟随参考视频"} wide>{() =>
            <p className={styles.hint}>按原片的镜头时长重拍。短于 1 秒的碎镜头会并进相邻镜头，超过单段上限的镜头拆段接续。</p>}</Pill>
          <Pill label="声音" value={AUDIO_TEXT[audio].label} wide>{close => <>
            <Options items={["clips", "original_music", "mute"] as AudioChoice[]} value={audio} render={item => AUDIO_TEXT[item].label} onPick={item => { setAudio(item); close(); }} />
            <p className={styles.hint}>{AUDIO_TEXT[audio].hint}。合成前还能再改。</p>
          </>}</Pill>
        </div>
        <div className={styles.actions}>
          <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} title={missing || undefined} onClick={() => void submit()}>
            {busy ? <><LoaderCircle size={15} className={styles.spin} />{source.file ? "正在上传参考视频" : "正在提交"}</> : "开始重拍"}
          </button>
        </div>
      </footer>
    </div>
    {error && <p role="alert" className={styles.error}>{error}</p>}
    <p className={styles.boxNote}>会自动改好每一镜的首帧并开始重拍，约 5–10 分钟；每一镜都能单独重改、重拍。{missing && <span> · {missing}</span>}</p>
  </section>;
}

/** 视频反推提示词：只要一条视频。 */
function PromptsForm({ api, catalog, ready, onCreated }: FormProps) {
  const source = useSource(api, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const limit = catalog.max_analysis_seconds;
  const missing = source.missing || (source.seconds > limit + 0.5 ? `视频不能超过 ${limit} 秒` : "");
  const submit = async () => {
    if (busy || missing) return;
    setBusy(true); setError("");
    try { onCreated({ kind: "analysis", id: await source.resolve() }); } catch (reason) { setError(failureText(reason)); } finally { setBusy(false); }
  };
  const recent = useMemo(() => ready.slice(0, 6), [ready]);
  return <section className={styles.create}>
    <Head title="视频反推提示词" lead="上传一条视频，拆出镜头、台词和拍法，写成可以直接改的提示词：整片一份，每个镜头一份。"
      steps={["拆解", "写提示词", "修改", "用它做一条视频"]} />
    <div className={styles.box}>
      <div className={styles.slots}>
        <VideoSlot file={source.file} duration={source.seconds} onPick={source.pick} onClear={source.clear} label="视频" />
      </div>
      {source.file && <Consent text={catalog.consent_text} checked={source.consent} onChange={source.setConsent} />}
      {source.seconds > limit + 0.5 && <p className={`${styles.reuse} ${styles.error}`}>视频超过 {limit} 秒，请先剪短再上传。</p>}
      <footer className={styles.boxFoot}>
        <p className={styles.hint}>拆解约 1 分钟，期间可以离开本页，回来在右侧「拆解」里打开。</p>
        <div className={styles.actions}>
          <button type="button" className={styles.primary} disabled={busy || Boolean(missing)} title={missing || undefined} onClick={() => void submit()}>
            {busy ? <><LoaderCircle size={15} className={styles.spin} />正在上传</> : "拆解并写提示词"}
          </button>
        </div>
      </footer>
    </div>
    {error && <p role="alert" className={styles.error}>{error}</p>}
    {recent.length > 0 && <p className={styles.boxNote}>也可以直接打开已拆解的：{recent.map((item, index) =>
      <span key={item.id}>{index > 0 && "、"}<a href={`?a=${item.id}`} onClick={event => { event.preventDefault(); onCreated({ kind: "analysis", id: item.id }); }}><u>{item.title}</u></a></span>)}</p>}
  </section>;
}

type FormProps = { api: ReferenceApi; catalog: RefCatalog; ready: RefAnalysisSummary[]; onCreated: (created: Created) => void };

export function CreateForm({ feature, ...props }: FormProps & { feature: FeatureId }) {
  // 调用方以 feature 作 key：切换功能时表单内容清空
  const kind = remakeKindOf(feature);
  if (kind) return <RemakeForm kind={kind} {...props} />;
  if (feature === "prompts") return <PromptsForm {...props} />;
  return <ReplicateForm {...props} />;
}
export type { Created };
