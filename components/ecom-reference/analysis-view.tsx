"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { LoaderCircle, PanelsTopLeft } from "lucide-react";
import { ArrowUpRight } from "@/components/aurora/filled-icons";
import { AlertCircle, Copy, RefreshCw } from "@/components/aurora/filled-icons";
import { analysisBusy, clock, CREATE_WITH_DRAFT, failureText, STAGE_LABEL, stashDraft, type ReferenceApi } from "@/features/ecom-reference/api";
import type { RefAnalysis } from "@/features/ecom-reference/types";
import styles from "./ecom-reference.module.css";

const POLL_MS = 3000;

/** 视频反推提示词：左边原视频与词级台词（点词跳到对应时间），右边整片提示词 + 每镜提示词，可改可保存。 */
export function AnalysisView({ initial, api, onChanged }: { initial: RefAnalysis; api: ReferenceApi; onChanged: () => void }) {
  const router = useRouter();
  const [data, setData] = useState(initial);
  const [overall, setOverall] = useState(initial.prompts.overall);
  const [shots, setShots] = useState(initial.prompts.shots);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [now, setNow] = useState(0);
  const player = useRef<HTMLVideoElement>(null);
  const asked = useRef(false);
  const id = data.id;

  const working = analysisBusy(data) || data.prompts.status === "running";
  const load = useCallback((value: RefAnalysis) => {
    setData(value);
    // 正在编辑时不覆盖用户的改动
    if (!dirty) { setOverall(value.prompts.overall); setShots(value.prompts.shots); }
  }, [dirty]);
  useEffect(() => {
    if (!working) return;
    const timer = setTimeout(() => { void api.analysis(id).then(load).catch(() => undefined); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [working, data, api, id, load]);
  useEffect(() => { if (!working) onChanged(); }, [working, onChanged]);
  // 拆完还没写过提示词：自动写一次
  useEffect(() => {
    if (data.status !== "ready" || data.prompts.status !== "idle" || asked.current) return;
    asked.current = true;
    void api.writePrompts(id).then(load).catch(reason => setError(failureText(reason)));
  }, [data.status, data.prompts.status, api, id, load]);

  const run = (key: string, task: () => Promise<RefAnalysis>, done = "") => {
    setBusy(key); setError(""); setNote("");
    void task().then(value => { setDirty(false); setData(value); setOverall(value.prompts.overall); setShots(value.prompts.shots); setNote(done); })
      .catch(reason => setError(failureText(reason))).finally(() => setBusy(""));
  };
  const seek = (at: number) => { const video = player.current; if (video) { video.currentTime = at + 0.01; void video.play().catch(() => undefined); } };
  const use = (text: string) => { stashDraft(text); router.push(CREATE_WITH_DRAFT); };
  const copy = (text: string) => { void navigator.clipboard?.writeText(text).then(() => setNote("已复制")).catch(() => setError("复制失败，请手动选中复制")); };

  const busyAnalysis = analysisBusy(data);
  const wide = data.aspect === "16:9" || data.aspect === "4:3";
  return <div className={styles.project} data-wide={wide || undefined}>
    <div className={styles.bar}>
      <div className={styles.barTitle}><h1>{data.title}</h1>
        <p>视频反推提示词{data.duration ? ` · ${data.duration.toFixed(1)} 秒` : ""}{data.shots.length ? ` · ${data.shots.length} 镜` : ""}{data.aspect ? ` · ${data.aspect}` : ""}</p></div>
      <button type="button" className={styles.barButton} disabled title="画布接入后开放"><PanelsTopLeft size={14} />发到画布</button>
    </div>
    <div className={styles.scroll}>
      {busyAnalysis && <div className={styles.notice} role="status"><LoaderCircle size={22} className={styles.spin} />
        <div><strong>{STAGE_LABEL[data.stage ?? "queued"] ?? "拆解中"}</strong><p>切镜 → 识别台词 → 逐镜看画面 → 归纳结构，约 1 分钟。可以先离开，回来在右侧「拆解」里打开。</p></div></div>}
      {data.status === "failed" && <div className={styles.notice} role="alert"><AlertCircle size={22} />
        <div><strong data-warn>拆解没有完成</strong><p>{data.error || "请重试，或换一条视频。"}</p></div>
        <button type="button" className={styles.secondary} disabled={Boolean(busy)} onClick={() => run("retry", () => api.retry(id))}>重新拆解</button></div>}

      {data.status === "ready" && <div className={styles.analysis}>
        <aside className={styles.player}>
          <video ref={player} src={api.refFile(id, data.video_file)} controls playsInline preload="metadata" onTimeUpdate={event => setNow(event.currentTarget.currentTime)} aria-label="原视频" />
          <dl>
            {data.summary && <><dt>结构</dt><dd>{data.summary}</dd></>}
            {data.hooks.length > 0 && <><dt>钩子</dt><dd>{data.hooks.join("；")}</dd></>}
            <dt>声音</dt><dd>{data.speech.length ? "有口播" : "无人声"}{data.music.has_music ? ` · 背景音乐${data.music.tempo ? `偏${data.music.tempo}` : ""}（估计）` : " · 未检出背景音乐（估计）"}</dd>
          </dl>
          {data.speech.length > 0 && <div><p className={styles.hint}>台词（点词跳到对应时间）</p>
            <p className={styles.words}>{data.speech.map((word, index) => <button key={`${index}-${word.start}`} type="button" data-on={now > 0 && now >= word.start && now < word.end ? "" : undefined}
              title={`${clock(word.start)}–${clock(word.end)}`} onClick={() => seek(word.start)}>{word.word}</button>)}</p></div>}
          {data.speech_note && <p className={styles.hint}>{data.speech_note}</p>}
        </aside>

        <div>
          <section className={styles.promptBlock}>
            <h2>整片提示词{data.prompts.status === "running" && <span className={styles.hint}><LoaderCircle size={12} className={styles.spin} /> 正在写</span>}</h2>
            {data.prompts.status === "failed" && <p className={styles.rowError}>{data.prompts.error || "提示词没有写出来"}</p>}
            <textarea value={overall} maxLength={3000} aria-label="整片提示词" disabled={data.prompts.status === "running"} placeholder={data.prompts.status === "running" ? "正在根据拆解结果写提示词…" : ""}
              onChange={event => { setOverall(event.target.value); setDirty(true); }} />
            <div className={styles.promptActions}>
              <button type="button" className={styles.primary} disabled={!overall.trim()} onClick={() => use(overall)}>用它做一条视频<ArrowUpRight size={14} /></button>
              <button type="button" className={styles.secondary} disabled={!dirty || Boolean(busy)} onClick={() => run("save", () => api.savePrompts(id, overall.trim(), shots.map(item => item.trim())), "已保存")}>
                {busy === "save" && <LoaderCircle size={13} className={styles.spin} />}保存修改</button>
              <button type="button" className={styles.ghost} disabled={!overall.trim()} onClick={() => copy([overall, ...shots.map((text, index) => `镜头 ${index + 1}：${text}`)].join("\n\n"))}><Copy size={13} />复制全部</button>
              <button type="button" className={styles.ghost} disabled={Boolean(busy) || data.prompts.status === "running"}
                onClick={() => { if (!dirty || window.confirm("重写会覆盖你的修改，继续？")) run("rewrite", () => api.writePrompts(id)); }}><RefreshCw size={13} />重写</button>
              {note && <span className={styles.hint} role="status">{note}</span>}
              {error && <span className={styles.rowError} role="alert">{error}</span>}
            </div>
          </section>

          <ol className={styles.shotList}>{data.shots.map((shot, index) => {
            const on = now > 0 && now >= shot.start && now < shot.end;
            return <li key={shot.index} className={styles.shotItem} data-on={on || undefined}>
              <button type="button" onClick={() => seek(shot.start)} aria-label={`播放镜头 ${index + 1}`}><img src={api.refFile(id, shot.frame)} alt="" /></button>
              <div className={styles.info}>
                <p className={styles.infoHead}><b>{String(index + 1).padStart(2, "0")}</b><strong>{shot.role || "镜头"}</strong><time>{clock(shot.start)}–{clock(shot.end)}</time></p>
                <p className={styles.tags}>{[shot.scale, shot.camera].filter(Boolean).map(tag => <span key={tag}>{tag}</span>)}</p>
                {shot.speech && <p className={styles.quote}><b>台词</b>{shot.speech}</p>}
                <label className={styles.field}><span>这一镜的提示词</span>
                  <textarea rows={3} maxLength={1500} value={shots[index] ?? ""} disabled={data.prompts.status === "running"}
                    onChange={event => { const next = [...shots]; next[index] = event.target.value; setShots(next); setDirty(true); }} /></label>
                <div className={styles.rowActions}>
                  <button type="button" className={styles.ghost} disabled={!(shots[index] ?? "").trim()} onClick={() => use(shots[index])}><ArrowUpRight size={13} />用这一镜做</button>
                  <button type="button" className={styles.ghost} disabled={!(shots[index] ?? "").trim()} onClick={() => copy(shots[index])}><Copy size={13} />复制</button>
                </div>
              </div>
            </li>;
          })}</ol>
        </div>
      </div>}
    </div>
  </div>;
}
