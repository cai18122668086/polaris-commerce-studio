"use client";

import { useCallback, useEffect, useState } from "react";
import { LoaderCircle, PanelsTopLeft } from "lucide-react";
import { AlertCircle, ArrowRight, Download, ImageIcon, RefreshCw, Video } from "@/components/aurora/filled-icons";
import { clock, failureText, projectBusy, STAGE_LABEL, type ReferenceApi } from "@/features/ecom-reference/api";
import type { AudioChoice, EcomProject, EcomShot, RefMapItem, RefProject, RefShot } from "@/features/ecom-reference/types";
import { AUDIO_TEXT } from "./features";
import styles from "./ecom-reference.module.css";

const POLL_MS = 4000;

/** 文本框：本地编辑，失焦时有改动才保存。 */
function Field({ label, value, onSave, rows = 2, max, placeholder }: {
  label: string; value: string; onSave: (value: string) => Promise<void>; rows?: number; max: number; placeholder?: string;
}) {
  const [draft, setDraft] = useState(value);
  const [state, setState] = useState<"" | "saving" | "saved" | "failed">("");
  // 服务端的值变了（保存成功、重新规划）时跟上，渲染期间调整，不用 effect
  const [seen, setSeen] = useState(value);
  if (seen !== value) { setSeen(value); setDraft(value); }
  const save = async () => {
    const next = draft.trim();
    if (next === value.trim()) return;
    setState("saving");
    try { await onSave(next); setState("saved"); } catch { setState("failed"); }
  };
  return <label className={styles.field}>
    <span>{label}<em className={styles.hint}>{state === "saving" ? "保存中…" : state === "saved" ? "已保存" : state === "failed" ? "没保存上，改一下再试" : `${draft.length}/${max}`}</em></span>
    <textarea rows={rows} value={draft} maxLength={max} placeholder={placeholder} onChange={event => { setDraft(event.target.value); setState(""); }} onBlur={() => void save()} />
  </label>;
}

function Media({ src, video, running, runningText, empty, label }: {
  src?: string; video?: boolean; running?: boolean; runningText?: string; empty: string; label?: string;
}) {
  return <figure className={styles.media}>
    {src
      ? video ? <video src={src} controls playsInline preload="metadata" /> : <img src={src} alt={label ?? ""} />
      : <span className={styles.blank}>{running ? null : <ImageIcon size={16} />}{running ? "" : empty}</span>}
    {running && <span className={styles.veil}><LoaderCircle size={16} className={styles.spin} />{runningText}</span>}
    {label && <figcaption>{label}</figcaption>}
  </figure>;
}

/** 左边：对标镜头（关键帧、时间、景别运镜、台词与花字）。 */
function Theirs({ data, item, api, sources, remake }: { data: RefProject; item: RefMapItem; api: ReferenceApi; sources: RefShot[]; remake: boolean }) {
  const first = sources[0];
  const project = data.project;
  const frame = remake
    ? api.projectFile(project.id, item.first_frame)
    : first && data.analysis ? api.refFile(data.analysis.id, first.frame) : undefined;
  const speech = sources.map(shot => shot.speech).filter(Boolean).join(" ");
  const onscreen = sources.map(shot => shot.onscreen_text).filter(Boolean).join(" / ");
  const tags = [...new Set(sources.flatMap(shot => [shot.scale, shot.camera]).filter(Boolean))];
  const part = item.parts && item.parts > 1 ? `（第 ${item.part}/${item.parts} 段）` : "";
  return <div className={`${styles.side} ${styles.theirs}`}>
    <Media src={frame} empty="原片帧" label={remake ? "原片首帧" : undefined} />
    <div className={styles.info}>
      <p className={styles.infoHead}><strong>对标 {sources.map(shot => shot.index + 1).join("、") || "—"}{part}</strong><time>{clock(item.start)}–{clock(item.end)}</time></p>
      {tags.length > 0 && <p className={styles.tags}>{tags.map(tag => <span key={tag}>{tag}</span>)}</p>}
      {first && <p className={styles.quote}><b>画面</b>{[first.subject, first.action, first.scene].filter(Boolean).join("，")}</p>}
      {!remake && <p className={styles.quote}><b>台词</b>{speech || "（无人声）"}</p>}
      {!remake && onscreen && <p className={styles.quote}><b>花字</b>{onscreen}</p>}
    </div>
  </div>;
}

type Actions = {
  busy: string; line: (shot: EcomShot, value: string) => Promise<void>;
  prompt: (shot: EcomShot, key: "image_prompt" | "video_prompt", value: string) => Promise<void>;
  run: (key: string, task: () => Promise<RefProject | EcomProject>) => void;
};

function ShotStatus({ shot }: { shot: EcomShot }) {
  const error = shot.video_status === "failed" ? shot.video_error : shot.image_status === "failed" ? shot.image_error : null;
  return error ? <p className={styles.rowError} role="alert"><AlertCircle size={12} /> {error}</p> : null;
}

/** 右边（爆款复刻）：我的分镜，台词与提示词可改。 */
function MineReplicate({ project, shot, item, index, api, actions }: { project: EcomProject; shot: EcomShot; item: RefMapItem; index: number; api: ReferenceApi; actions: Actions }) {
  const imageRunning = shot.image_status === "running";
  const videoRunning = shot.video_status === "running";
  const clip = api.projectFile(project.id, shot.video_file);
  return <div className={styles.side}>
    <Media src={clip ?? api.projectFile(project.id, shot.image_file)} video={Boolean(clip)} running={imageRunning || videoRunning}
      runningText={videoRunning ? "出视频中" : "出图中"} empty="未出分镜图" />
    <div className={styles.info}>
      <p className={styles.infoHead}><b>{String(index + 1).padStart(2, "0")}</b><strong>{shot.role || "镜头"}</strong><time>{shot.seconds} 秒</time></p>
      {(item.keep || item.change) && <p className={styles.mapNote}>
        {item.keep && <span><b>保留</b> {item.keep}</span>}
        {item.change && <span><b>换成</b> {item.change}</span>}
      </p>}
      <Field label="台词（改写后，成片字幕用它）" value={item.line} max={300} onSave={value => actions.line(shot, value)} placeholder="这一镜没有台词" />
      <Field label="画面" value={shot.image_prompt} max={1500} rows={3} onSave={value => actions.prompt(shot, "image_prompt", value)} />
      <Field label="动作与运镜" value={shot.video_prompt} max={1500} rows={2} onSave={value => actions.prompt(shot, "video_prompt", value)} />
      <div className={styles.rowActions}>
        <button type="button" className={styles.ghost} disabled={imageRunning || Boolean(actions.busy)} onClick={() => actions.run(`image-${shot.id}`, () => api.frames(project.id, [shot.id], false))}>
          <ImageIcon size={13} />{shot.image_file ? "重出分镜图" : "出分镜图"}</button>
        <button type="button" className={styles.ghost} disabled={videoRunning || shot.image_status !== "ready" || Boolean(actions.busy)} title={shot.image_status !== "ready" ? "先出分镜图" : undefined}
          onClick={() => actions.run(`video-${shot.id}`, () => api.video(project.id, shot.id))}><Video size={13} />{shot.video_file ? "重出视频" : "出视频"}</button>
      </div>
      <ShotStatus shot={shot} />
    </div>
  </div>;
}

/** 右边（参考同款重拍）：改后首帧 + 重拍片段，可改提示词后单镜重改、重拍。 */
function MineRemake({ project, shot, index, api, actions }: { project: EcomProject; shot: EcomShot; index: number; api: ReferenceApi; actions: Actions }) {
  const imageRunning = shot.image_status === "running";
  const videoRunning = shot.video_status === "running";
  return <div className={styles.side} data-remake>
    <div className={styles.pairMedia}>
      <Media src={api.projectFile(project.id, shot.image_file)} running={imageRunning} runningText="改帧中" empty="未改帧" label="改后首帧" />
      <Media src={api.projectFile(project.id, shot.video_file)} video running={videoRunning && !imageRunning} runningText="重拍中" empty="未重拍" label="重拍片段" />
    </div>
    <div className={styles.info}>
      <p className={styles.infoHead}><b>{String(index + 1).padStart(2, "0")}</b><strong>{shot.role || "镜头"}</strong><time>{shot.seconds} 秒</time></p>
      <Field label="改帧说明" value={shot.image_prompt} max={1500} rows={3} onSave={value => actions.prompt(shot, "image_prompt", value)} />
      <Field label="重拍动作" value={shot.video_prompt} max={1500} rows={3} onSave={value => actions.prompt(shot, "video_prompt", value)} />
      <div className={styles.rowActions}>
        <button type="button" className={styles.ghost} disabled={imageRunning || Boolean(actions.busy)} onClick={() => actions.run(`frame-${shot.id}`, () => api.frames(project.id, [shot.id], false))}>
          <RefreshCw size={13} />重改首帧</button>
        <button type="button" className={styles.ghost} disabled={videoRunning || shot.image_status !== "ready" || Boolean(actions.busy)} title={shot.image_status !== "ready" ? "先改好首帧" : undefined}
          onClick={() => actions.run(`video-${shot.id}`, () => api.video(project.id, shot.id))}><Video size={13} />{shot.video_file ? "重拍这段" : "重拍"}</button>
      </div>
      <ShotStatus shot={shot} />
    </div>
  </div>;
}

function count(shots: EcomShot[], key: "image_status" | "video_status") {
  return shots.filter(shot => shot[key] === "ready").length;
}

export function ProjectView({ initial, api, onChanged, paused }: { initial: RefProject; api: ReferenceApi; onChanged: () => void; paused: boolean }) {
  const [data, setData] = useState(initial);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [subtitles, setSubtitles] = useState(initial.subtitles);
  const [audio, setAudio] = useState<AudioChoice>(initial.audio);
  const project = data.project;
  const remake = data.kind === "remake";
  const id = project.id;

  const refresh = useCallback(() => api.project(id).then(setData), [api, id]);
  const working = projectBusy(data);
  useEffect(() => {
    if (!working) return;
    const timer = setTimeout(() => { void refresh().catch(() => undefined); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [working, data, refresh]);
  useEffect(() => { if (!working) onChanged(); }, [working, onChanged]);

  const apply = (value: RefProject | EcomProject) => {
    if ("kind" in value && "map" in value) setData(value);
    else setData(current => ({ ...current, project: value }));
  };
  const actions: Actions = {
    // 生成暂停时把单镜的出图/出片按钮都置灰（busy 非空即置灰）
    busy: paused ? "paused" : busy,
    line: async (shot, value) => { apply(await api.line(id, shot.id, value)); },
    prompt: async (shot, key, value) => { apply(await api.updateShot(id, shot.id, { [key]: value })); },
    run: (key, task) => {
      setBusy(key); setError("");
      void task().then(apply).catch(reason => setError(failureText(reason))).finally(() => setBusy(""));
    },
  };

  const shots = project.shots;
  const byId = new Map(data.map.map(item => [item.shot_id, item]));
  const sourceShots = (item: RefMapItem) => (data.analysis?.shots ?? []).filter(shot => item.sources.includes(shot.index));
  const images = count(shots, "image_status");
  const clips = count(shots, "video_status");
  const planning = project.plan_status === "planning";
  const analysis = data.analysis;
  const stage = analysis && analysis.status !== "ready" ? STAGE_LABEL[analysis.stage ?? "queued"] ?? "拆解中" : remake ? "改写每一镜的改帧说明" : "逐镜映射、改写台词";
  const composing = project.final_status === "running";
  const allClips = shots.length > 0 && clips === shots.length;
  const wide = (analysis?.aspect ?? project.settings?.aspect) === "16:9";
  const finalUrl = api.projectFile(id, project.final_file);
  const musicBlocked = audio === "original_music" && !data.can_keep_music;

  return <div className={styles.projectWrap}>
    <div className={styles.project} data-wide={wide || undefined}>
      <div className={styles.bar}>
        <div className={styles.barTitle}>
          <h1>{project.title}</h1>
          <p>{remake ? `参考同款重拍 · ${data.kind_label}` : "爆款复刻"}{analysis ? ` · 对标「${analysis.title}」` : ""}{shots.length ? ` · ${shots.length} 镜` : ""}</p>
        </div>
        <ol className={styles.progress}>
          <li data-done={!planning || undefined}>{remake ? "拆解" : "分镜"}<b>{planning ? "进行中" : project.plan_status === "failed" ? "失败" : "完成"}</b></li>
          <li data-done={(shots.length > 0 && images === shots.length) || undefined}>{remake ? "改帧" : "分镜图"}<b>{images}/{shots.length}</b></li>
          <li data-done={allClips || undefined}>{remake ? "重拍" : "视频"}<b>{clips}/{shots.length}</b></li>
          <li data-done={project.final_status === "ready" || undefined}>成片<b data-warn={project.final_status === "failed" || undefined}>{composing ? "合成中" : project.final_status === "ready" ? "已出" : project.final_status === "failed" ? "失败" : "—"}</b></li>
        </ol>
        {finalUrl && <a className={styles.barButton} href={api.projectFile(id, project.final_file, true)}><Download size={14} />下载成片</a>}
        <button type="button" className={styles.barButton} disabled title="画布接入后开放"><PanelsTopLeft size={14} />在画布中打开</button>
      </div>

      <div className={styles.scroll}>
        {planning && <div className={styles.notice} role="status"><LoaderCircle size={22} className={styles.spin} />
          <div><strong>{stage}</strong><p>{remake ? "拆完会逐镜改首帧并开始重拍，整条约 5–10 分钟，可以先离开，回来在右侧「作品」里打开。" : "约 1–2 分钟。完成后左右对照显示，每一镜都可以改。"}</p></div></div>}
        {project.plan_status === "failed" && <div className={styles.notice} role="alert"><AlertCircle size={22} />
          <div><strong data-warn>没有规划出来</strong><p>{project.plan_error || analysis?.error || "请稍后重试，或换一条参考视频。"}</p></div>
          {analysis?.status === "failed" && <button type="button" className={styles.secondary} onClick={() => actions.run("retry", async () => { await api.retry(analysis.id); return api.project(id); })}>重新拆解</button>}</div>}

        {!planning && analysis && !remake && (analysis.summary || analysis.hooks.length > 0) && <section className={styles.overview} data-wide={wide || undefined}>
          <dl>
            {analysis.summary && <><dt>结构</dt><dd>{analysis.summary}</dd></>}
            {analysis.hooks.length > 0 && <><dt>钩子</dt><dd>{analysis.hooks.join("；")}</dd></>}
            <dt>声音</dt><dd>{analysis.speech.length ? "有口播" : "无人声"}{analysis.music.has_music ? ` · 有背景音乐（${analysis.music.tempo}，估计）` : " · 未检出背景音乐（估计）"}</dd>
            {project.style && <><dt>我的风格</dt><dd>{project.style}</dd></>}
          </dl>
          <video src={api.refFile(analysis.id, analysis.video_file)} controls playsInline preload="metadata" aria-label="对标视频" />
        </section>}

        {shots.length > 0 && <>
          <p className={styles.columns}><span>对标视频</span><span>{remake ? "我的重拍" : "我的分镜"}</span></p>
          <ol className={styles.rows}>{shots.map((shot, index) => {
            const item = byId.get(shot.id) ?? { shot_id: shot.id, sources: [], start: 0, end: shot.seconds, target: shot.seconds, part: null, parts: null, keep: "", change: "", line: shot.caption, first_frame: null };
            return <li key={shot.id} className={styles.row}>
              <Theirs data={data} item={item} api={api} sources={sourceShots(item)} remake={remake} />
              <span className={styles.arrow} aria-hidden="true"><ArrowRight size={16} /></span>
              {remake
                ? <MineRemake project={project} shot={shot} index={index} api={api} actions={actions} />
                : <MineReplicate project={project} shot={shot} item={item} index={index} api={api} actions={actions} />}
            </li>;
          })}</ol>
        </>}

        {finalUrl && <section className={styles.final}>
          <video src={finalUrl} controls playsInline preload="metadata" aria-label="成片" />
          <div><h2>成片</h2>
            <p className={styles.hint}>{remake ? `按原片的镜头顺序和时长拼接 · ${AUDIO_TEXT[data.audio].label}` : data.subtitles ? "已按改写后的台词烧录字幕" : "未加字幕"}。改了镜头后可以重新合成。</p>
            {project.final_error && <p className={styles.rowError}>{project.final_error}</p>}
          </div>
        </section>}
      </div>
    </div>

    {shots.length > 0 && !planning && <div className={styles.dock} role="toolbar" aria-label="批量操作">
      {paused && <span className={styles.dockError}>生成正在升级，暂停中；可以合成和下载</span>}
      {!remake && <>
        <button type="button" disabled={paused || Boolean(busy) || images === shots.length} onClick={() => actions.run("images", () => api.frames(id, null, false))}><ImageIcon size={14} />出全部分镜图</button>
        <button type="button" disabled={paused || Boolean(busy) || images < shots.length || allClips} title={images < shots.length ? "先出全部分镜图" : undefined} onClick={() => actions.run("videos", () => api.videos(id))}><Video size={14} />出全部视频</button>
        <label><input type="checkbox" checked={subtitles} onChange={event => setSubtitles(event.target.checked)} />叠字幕</label>
      </>}
      {remake && <>
        <button type="button" disabled={paused || Boolean(busy) || working || clips === shots.length} onClick={() => actions.run("frames", () => api.frames(id, null, true))}><RefreshCw size={14} />补齐未完成的镜头</button>
        <select aria-label="声音" value={audio} onChange={event => setAudio(event.target.value as AudioChoice)}>
          {(["clips", "original_music", "mute"] as AudioChoice[]).map(item => <option key={item} value={item} disabled={item === "original_music" && !data.can_keep_music}>{AUDIO_TEXT[item].label}{item === "original_music" && !data.can_keep_music ? "（原片有人声）" : ""}</option>)}
        </select>
      </>}
      <button type="button" className={styles.dockPrimary} disabled={Boolean(busy) || !allClips || composing || musicBlocked} title={!allClips ? "所有镜头出完视频后才能合成" : undefined}
        onClick={() => actions.run("compose", () => api.compose(id, remake ? false : subtitles, remake ? audio : null))}>
        {composing || busy === "compose" ? <LoaderCircle size={14} className={styles.spin} /> : null}{project.final_file ? "重新合成" : "合成成片"}</button>
      {error && <span className={styles.dockError} role="alert" title={error}>{error}</span>}
    </div>}
  </div>;
}
