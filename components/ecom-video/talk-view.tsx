"use client";

import { useEffect, useState } from "react";
import { ChevronDown, LoaderCircle } from "lucide-react";
import { CircleAlert, Download, RefreshCw } from "@/components/aurora/filled-icons";
import type { EcomCatalog, EcomProject, EcomVideoApi, TalkCanon, TalkQuote } from "@/features/ecom-video/api";
import { failureText } from "@/features/ecom-video/errors";
import { QUEUED_LABEL, lipNote, redoConfirm, fitNotice, quoteDetail, quoteLabel, shotFailed, shotWorking, talkBusy, talkClipMuted, talkFailure, talkGroups, talkShotNote, talkShotQueue, talkShotStatus, talkSilent, finalLength, shotSkipped, talkSteps, talkCopy, talkView, talkWait, voiceName, type TalkGroup, type TalkStepKey, type TalkView as TalkViewState } from "@/features/ecom-video/rules";
import { useWaitClock } from "@/features/ecom-video/wait-clock";
import { AiNotice } from "./ai-notice";
import { ConfirmDock, SceneGroup, ScriptPanel } from "./talk-script";
import { useVoiceChoice } from "./voice-choice";
import styles from "./ecom-video.module.css";
import own from "./ref-slots.module.css";

const pad = (value: number) => String(value).padStart(2, "0");
const DOING: Record<TalkStepKey, string> = { voice: "正在配音", frames: "正在出首帧图", videos: "正在出视频", compose: "正在合成配音和字幕" };
const REFUND_NOTE = "没做成的部分，预扣的积分已退回。";

/** 「跳过这一镜，直接合成」的确认文案。 */
function skipConfirm(shots: EcomProject["shots"], id: string) {
  const shot = shots.find(item => item.id === id);
  const number = shot ? shot.position + 1 : 0;
  const failed = shot ? shot.image_status === "failed" || shot.video_status === "failed" : false;
  return `跳过第 ${number} 个镜头？这一镜和它的口播句子都不进成片，用其余镜头直接合成，合成不扣积分。`
    + (failed ? "这一镜预扣的积分已退回。" : shot?.drift ? "这一镜的视频积分会退回（首帧图已出好，照常计）。" : "这一镜的视频已经出了，积分照常计。");
}

/** 商品定妆（稳定性开关开着时新建的桌拍 / 口播）：挑中的标准图、部件图、没用上的图；
    合成的标准图要用户确认「就用它 / 重出一张」，确认前不能生成。 */
function CanonGroup({ canon, project, api, busy, onAction }: {
  canon: TalkCanon; project: EcomProject; api: EcomVideoApi; busy: string; onAction: (action: "confirm" | "redo") => void;
}) {
  const made = canon.source === "made";
  const pending = canon.confirm === "pending";
  const unused = canon.unused ?? [];
  return <section className={styles.group}>
    <h3>标准图<small>{made ? "按你的图合成" : "从你的图里挑的"}</small></h3>
    <div className={styles.canonPics}>
      <figure className={styles.canonMain}><img src={api.file(project.id, canon.standard)} alt="标准图" /></figure>
      {canon.part && <figure><img src={api.file(project.id, canon.part)} alt="部件图" /><figcaption className={own.thumbTag}>部件</figcaption></figure>}
    </div>
    <p className={styles.hint}>视频里每个画面的商品都照这张画{canon.part ? "，部件照右边那张" : ""}。</p>
    {canon.hint && <p className={styles.canonHint}><CircleAlert size={14} /><span>{canon.hint}</span></p>}
    {pending && <>
      <p className={styles.canonAsk}>这张是不是你的商品？确认后才能生成视频。</p>
      <div className={styles.canonActs}>
        <button type="button" className={styles.primary} disabled={Boolean(busy)} onClick={() => onAction("confirm")}>{busy === "canon:confirm" && <LoaderCircle size={14} className={styles.spin} />}就用它</button>
        <button type="button" className={styles.secondary} disabled={Boolean(busy) || !canon.can_redo} title={canon.can_redo ? "按你上传的图重新合成一张，要等一两分钟，不扣积分" : "已经重出过一次了"} onClick={() => onAction("redo")}>
          {busy === "canon:redo" ? <><LoaderCircle size={14} className={styles.spin} />正在重出</> : "重出一张"}</button>
      </div>
    </>}
    {unused.length > 0 && <>
      <p className={styles.hint}>这几张没用来出画面</p>
      <div className={styles.canonUnused}>{unused.map(item => <figure key={item.file} title={item.why}>
        <img src={api.file(project.id, item.file)} alt={item.why} /><figcaption>{item.why}</figcaption>
      </figure>)}</div>
    </>}
  </section>;
}

/** 一个镜头：有视频放视频，没有放首帧图，都没有时写这一镜要拍的动作。 */
function ShotCard({ group, project, api, view, locked, onImage, onVideo, onSkip }: {
  group: TalkGroup; project: EcomProject; api: EcomVideoApi; view: TalkViewState; locked: boolean; onImage: (shotId: string) => void; onVideo: (shotId: string) => void; onSkip: (shotId: string) => void;
}) {
  const shot = group.shot;
  const working = shot ? shotWorking(shot) : false;
  const failed = shot ? !working && shotFailed(shot) : false;
  // 成片后可以单镜重做；失败的镜头随时可以重试
  const redo = Boolean(shot) && !working && (view === "ready" || failed);
  const number = group.index + 1;
  const title = [group.kind, group.scale].filter(Boolean).join(" · ") || `镜头 ${number}`;
  const status = talkShotStatus(shot ?? { image_status: "idle", video_status: "idle", seconds: 0 }, view, talkShotQueue(project, group.index));
  const note = talkShotNote(project.script, group.index, view, working || failed);
  const reason = !shot || !failed ? "" : shot.video_status === "failed"
    ? shot.video_error?.trim() || "视频没有生成出来，可以重试。" : shot.image_error?.trim() || "首帧图没有出来，可以重试。";
  return <article className={`${styles.tile} ${styles.talkTile}`} data-skipped={shotSkipped(shot) || undefined}>
    <div className={styles.mat}>
      {shot?.video_file
        ? <video src={api.file(project.id, shot.video_file)} poster={api.file(project.id, shot.image_file)} controls playsInline preload="metadata" muted={talkClipMuted(group.kind)} />
        : shot?.image_file
          ? <img src={api.file(project.id, shot.image_file)} alt={`镜头 ${number} 首帧图`} />
          : <div className={styles.blank}><b>{pad(number)}</b>{!working && <span>{group.lines.map(line => line.action).filter(Boolean).join("；")}</span>}</div>}
      {working && <div className={styles.veil}><LoaderCircle size={18} className={styles.spin} /><span>{status}</span></div>}
      {failed && <p className={styles.failStrip} role="status"><CircleAlert size={13} /><span>{reason} 这一镜预扣的积分已退回。</span></p>}
      {!failed && !working && shot?.drift && <p className={styles.failStrip} role="status"><CircleAlert size={13} /><span>视频里商品可能变了样：{shot.drift}</span></p>}
    </div>
    <div className={styles.tileMeta}>
      <b>{pad(number)}</b>
      <strong>{title}</strong>
      <span data-warn={failed || undefined}>{status}</span>
      {note && <span className={styles.tileNote}>{note}</span>}
      {(redo || (shot?.can_skip && !working)) && shot && <span className={styles.talkActs}>
        {redo && <button type="button" disabled={locked} title="重出这一镜的首帧图，再重出视频，做完自动重新合成；按这一镜的首帧图和视频计积分" onClick={() => onImage(shot.id)}>重出画面</button>}
        {redo && shot.image_status === "ready" && <button type="button" disabled={locked} title="首帧图不变，只重做这一镜的视频，做完自动重新合成；按这一镜的视频计积分" onClick={() => onVideo(shot.id)}>重做视频</button>}
        {shot.can_skip && !working && <button type="button" disabled={locked} title="这一镜和它的口播句子都不要了，用其余镜头直接合成；合成不扣积分" onClick={() => onSkip(shot.id)}>跳过这一镜，直接合成</button>}
      </span>}
    </div>
  </article>;
}

/** 电商视频功能的项目页（手持讲解、穿搭上身共用）：同一页按状态换内容（写稿中 → 确认口播稿 → 生成中 → 成片 / 失败）。 */
export function TalkView({ project, catalog, api, setProject }: { project: EcomProject; catalog: EcomCatalog; api: EcomVideoApi; setProject: (project: EcomProject) => void }) {
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
  const [quoteState, setQuoteState] = useState<{ key: string; value?: TalkQuote; failed?: boolean }>();
  const [quoteTry, setQuoteTry] = useState(0);
  const run = (key: string, action: () => Promise<EcomProject>) => {
    if (pending) return;
    setPending(key); setError("");
    void action().then(setProject).catch(reason => setError(failureText(reason))).finally(() => setPending(""));
  };

  const view = talkView(project);
  // 写稿中、生成中每 4 秒刷新；读不到就下次再试
  const busy = talkBusy(project);
  useEffect(() => {
    if (!busy) return;
    const timer = setTimeout(() => { void api.get(project.id).then(setProject).catch(() => undefined); }, 4000);
    return () => clearTimeout(timer);
  }, [api, busy, project, setProject]);

  const script = project.script ?? undefined;
  const produce = project.produce;
  const shots = project.shots;
  const failure = talkFailure(project);
  const steps = talkSteps(project);
  // 音色和数字人口播同一套（系统音色库 + 我的克隆音色）
  const voiceChoice = useVoiceChoice({ workspaceId: api.workspaceId, fallback: catalog.voices, value: script?.voice ?? "", onPick: id => pickVoice(id) });
  const voices = voiceChoice.voices;

  // 所需积分：确认稿时、以及整次生成要重来时读；改了句子或音色后重读
  // 镜头失败在那个镜头上重试；没有哪个镜头是失败的（比如生成中断）就整次接着做
  const shotToRetry = shots.some(item => !shotWorking(item) && shotFailed(item));
  const restart = view === "failed" && (failure?.step === "voice" || failure?.step === "produce" || (failure?.step !== "compose" && !shotToRetry));
  // 口播带货：口型精修开关（默认关）。成片后也读一次报价，开关旁边写明开它多花多少、多等多久
  const copy = talkCopy(project.feature);
  const lipOn = project.settings?.lip_refine === true;
  const lipShown = Boolean(copy.library) && !talkSilent(project);
  const quoteKey = view === "confirm" || restart || (lipShown && view === "ready") ? `${project.id}:${script?.chars ?? 0}:${script?.voice ?? ""}:${lipOn}:${quoteTry}` : "";
  useEffect(() => {
    if (!quoteKey) return;
    let alive = true;
    void api.talkQuote(project.id).then(value => { if (alive) setQuoteState({ key: quoteKey, value }); }).catch(() => { if (alive) setQuoteState({ key: quoteKey, failed: true }); });
    return () => { alive = false; };
  }, [api, project.id, quoteKey]);
  const quote = quoteState?.key === quoteKey ? quoteState.value : undefined;
  const quoteFailed = quoteState?.key === quoteKey && Boolean(quoteState.failed);

  const elapsedOf = useWaitClock(`talk:${project.id}`, view === "producing" ? ["produce"] : []);
  const elapsed = elapsedOf("produce", produce?.started_at);

  // 不加配音的片子（穿搭上身可选）：没有口播、配音和字幕，确认的是每镜的画面说明
  const silent = talkSilent(project);
  const rewrite = () => { if (window.confirm(silent ? "重新设计会替换现在的镜头设计，改过的画面说明不保留。" : "重写一版会替换现在的口播稿，改过的句子不保留。")) run("rewrite", () => api.talkScript(project.id, "rewrite")); };
  const changeScene = () => { if (window.confirm(silent ? "换一个场景，镜头会按新场景重新设计，改过的画面说明不保留。" : "换一个场景，口播稿会按新场景重写，改过的句子不保留。")) run("scene", () => api.talkScript(project.id, "scene")); };
  const pickVoice = (id: string) => {
    if (!script || id === script.voice) return;
    if (view === "ready" && !window.confirm(`换成「${voiceName(voices, id)}」？会重新配音并重新合成，按配音计一次积分；镜头视频不重出。`)) return;
    run("voice", () => api.talkSettings(project.id, { voice: id }));
  };
  const settable = (view === "confirm" || view === "ready") && !pending;
  const doing = steps.find(step => step.state === "doing");
  const label = project.scenario_title || catalog.features?.find(item => item.id === project.feature)?.title || "手持讲解";
  const fit = fitNotice(script?.warnings);
  const groups = script ? talkGroups(script.lines, shots) : [];
  const name = String(project.product.name ?? "");
  const price = String(project.product.price ?? "");
  const refName = (role: "person" | "scene" | "package") => copy.refs?.[role] ?? { person: "人物", scene: "场景", package: "包装" }[role];

  return <>
    <aside className={styles.rail}>
      <div className={styles.railScroll}>
        <section className={styles.group}>
          <h3>商品</h3>
          <div className={styles.thumbs}>{project.product_images.map((file, index) => <figure key={file}>
            <img src={api.file(project.id, file)} alt={`商品图 ${index + 1}`} />
          </figure>)}
          {/* 用户另外给的人物照、场景照、包装照（可选，refs.ts） */}
          {([["person", project.person_images], ["scene", project.scene_images], ["package", project.package_images]] as const).flatMap(([role, files]) => (files ?? []).map(file => <figure key={file}>
            <img src={api.file(project.id, file)} alt={refName(role)} /><figcaption className={own.thumbTag}>{refName(role)}</figcaption>
          </figure>))}</div>
          {(name || price) && <p className={styles.readout}>{[name, price ? `价格 ${price}` : ""].filter(Boolean).join("\n")}</p>}
        </section>
        {project.canon && <CanonGroup canon={project.canon} project={project} api={api} busy={pending.startsWith("canon:") ? pending : pending ? "busy" : ""}
          onAction={action => run(`canon:${action}`, () => api.talkCanon(project.id, action))} />}
        {script && view !== "script_failed" && <>
          <SceneGroup script={script} editable={view === "confirm"} busy={Boolean(pending)} onChangeScene={changeScene} />
          <ScriptPanel project={project} script={script} editable={view === "confirm"} onSaveLine={(index, text) => api.talkLine(project.id, index, text).then(setProject)}
            onSaveAction={(index, action) => api.talkAction(project.id, index, action).then(setProject)} />
          {!silent && <section className={styles.group}>
            <h3>音色和字幕</h3>
            <div className={styles.row}><span>音色</span>
              <button type="button" className={styles.voicePick} aria-haspopup="dialog" aria-label="音色" disabled={!settable} onClick={voiceChoice.open}><b>{voiceChoice.name}</b><ChevronDown size={14} /></button></div>
            <div className={styles.switchRow}>
              <div><strong>字幕</strong><p className={styles.hint} id={`talk-subtitles-${project.id}`}>按口播逐句显示在画面下方。</p></div>
              <button type="button" role="switch" aria-checked={script.subtitles} aria-label="字幕" aria-describedby={`talk-subtitles-${project.id}`} className={styles.switch}
                disabled={!settable} onClick={() => run("subtitles", () => api.talkSettings(project.id, { subtitles: !script.subtitles }))}><span /></button>
            </div>
            {lipShown && <div className={styles.switchRow}>
              <div><strong>口型精修</strong><p className={styles.hint} id={`talk-lip-${project.id}`}>{lipNote(quote?.lip)}</p></div>
              <button type="button" role="switch" aria-checked={lipOn} aria-label="口型精修" aria-describedby={`talk-lip-${project.id}`} className={styles.switch}
                disabled={!settable} onClick={() => {
                  if (view === "ready" && !lipOn && !window.confirm(`打开口型精修？会把人物镜头的嘴型按配音重画并重新合成，${quote?.lip?.shots ? `多 ${quote.lip.credits} 积分、多等约 ${quote.lip.minutes} 分钟` : "按精修的镜头另算积分"}；没做成的镜头不收。`)) return;
                  run("lip", () => api.talkSettings(project.id, { lip_refine: !lipOn }));
                }}><span /></button>
            </div>}
            {view === "ready" && <p className={styles.hint}>换音色会重新配音并重新合成，按配音计一次积分，镜头视频不重出。开关字幕只重新合成，不扣积分。{lipShown ? "关掉口型精修也只重新合成，不扣积分。" : ""}</p>}
          </section>}
        </>}
      </div>
      {voiceChoice.dialog}
    </aside>

    <section className={styles.canvas} style={{ ["--tile" as string]: "206px" }}>
      <div className={styles.canvasBar}>
        <div className={styles.canvasTitle}><h1>{project.title}</h1>
          <span>{label} · 竖屏{script ? ` · ${shots.length ? `${shots.length} 个镜头，` : ""}${finalLength(script, project.final_status === "ready")}` : ""}</span></div>
        {script && view !== "writing" && view !== "script_failed" && <ol className={styles.progress}>{steps.map(step =>
          <li key={step.key} data-done={step.state === "done" || undefined}>{step.label}<b data-warn={step.state === "failed" || undefined}>{step.value}</b></li>)}</ol>}
      </div>
      <div className={styles.stage}>
        {view === "writing" && <div className={styles.notice}><LoaderCircle size={20} className={styles.spin} /><div><strong>{silent ? "正在设计镜头" : "正在写口播稿"}</strong><p>通常不到一分钟，这一步不扣费。可以先离开，回来在「生成历史」里继续。</p></div></div>}
        {view === "script_failed" && <div className={styles.notice} role="alert"><div><strong data-warn>{silent ? "镜头没有设计出来" : "口播稿没有写出来"}</strong><p>{project.plan_error || (silent ? "这次没有拿到镜头设计，可以重新设计。" : "这次没有拿到口播稿，可以重写一版。")}</p></div>
          <button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => run("rewrite", () => api.talkScript(project.id, "rewrite"))}><RefreshCw size={14} />{silent ? "重新设计" : "重写一版"}</button></div>}
        {view === "confirm" && project.plan_error && <p className={styles.talkTip} role="status"><CircleAlert size={14} />{project.plan_error}</p>}
        {view === "confirm" && project.canon?.confirm === "pending" && <p className={styles.talkTip} role="status"><CircleAlert size={14} />你传的图里没有一张单件、完整的正面图，按你的图合成了一张标准图。先在左边确认是不是这件商品，再生成视频。</p>}
        {view === "ready" && produce?.error && <p className={styles.talkTip} role="status"><CircleAlert size={14} />{produce.error}</p>}
        {view === "confirm" && fit && <p className={styles.talkTip} role="status"><CircleAlert size={14} />{fit}</p>}
        {view === "confirm" && script?.dense_text && <p className={styles.talkTip}><CircleAlert size={14} />这类包装上的小字可能走样，效果会差一档。</p>}
        {view === "producing" && <p className={styles.talkTip} role="status"><LoaderCircle size={14} className={styles.spin} />{talkWait(produce, elapsed)}</p>}
        {view === "failed" && failure && <div className={`${styles.notice} ${styles.talkNotice}`} role="alert">
          <div><strong data-warn>{failure.title}</strong><p>{failure.reason}{failure.reason.includes("退回") ? "" : ` ${REFUND_NOTE}`}{shotToRetry && failure.step !== "compose" ? " 在下面失败的镜头上重试，做完会自动接着合成。" : ""}</p></div>
          {restart && (quoteFailed && !quote
            ? <button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => setQuoteTry(value => value + 1)}>重新读取积分</button>
            : <button type="button" className={styles.secondary} disabled={Boolean(pending) || !quote} title={quoteDetail(quote) || undefined} onClick={() => run("produce", () => api.talkProduce(project.id))}>{quoteLabel(quote, "重新生成")}</button>)}
          {failure.step === "compose" && <button type="button" className={styles.secondary} disabled={Boolean(pending)} onClick={() => run("compose", () => api.compose(project.id))}>重新合成</button>}
        </div>}
        {script && project.final_file && (view === "ready" || view === "producing") && <div className={styles.talkFinal}>
          <div className={styles.mat}><video src={api.file(project.id, project.final_file)} controls playsInline preload="metadata" /></div>
          <div><strong>成片</strong>
            <p>{view === "ready" ? (silent ? `${finalLength(script, true)} · 不加配音，保留环境声` : `${finalLength(script, true)} · 配音${script.subtitles ? "和字幕" : "，不带字幕"}`) : "正在更新。这是上一版，新的做好后自动换上。"}</p>
            {copy.aiNotice && <AiNotice />}</div>
        </div>}
        {script && view !== "writing" && view !== "script_failed" && <div className={styles.board}>
          {groups.map(group => <ShotCard key={group.index} group={group} project={project} api={api} view={view} locked={Boolean(pending)}
            onImage={id => { if (window.confirm(redoConfirm("image", shots, id))) run("shot", () => api.image(project.id, id)); }}
            onVideo={id => { if (window.confirm(redoConfirm("video", shots, id))) run("shot", () => api.video(project.id, id)); }}
            onSkip={id => { if (window.confirm(skipConfirm(shots, id))) run("skip", () => api.skipShot(project.id, id)); }} />)}
        </div>}
      </div>
      {view === "confirm" && script && <ConfirmDock script={script} quote={quote} quoteFailed={quoteFailed} pending={pending} error={error}
        onRewrite={rewrite} onProduce={() => run("produce", () => api.talkProduce(project.id))} onQuoteRetry={() => setQuoteTry(value => value + 1)} />}
      {view === "producing" && <div className={styles.dock}>
        {error && <p role="alert" className={styles.error} title={error}>{error}</p>}
        <span className={styles.dockNote}>{produce?.queued ? QUEUED_LABEL : <><LoaderCircle size={14} className={styles.spin} />{doing ? (silent && doing.key === "compose" ? "正在合成" : lipOn && lipShown && doing.key === "compose" ? "正在精修口型并合成，要多等几分钟" : DOING[doing.key]) : "生成中"}，可以先离开</>}</span>
      </div>}
      {view === "ready" && project.final_file && <div className={styles.dock}>
        {error && <p role="alert" className={styles.error} title={error}>{error}</p>}
        <span className={styles.dockNote}>哪个镜头不满意，单独重做那一个</span>
        <a className={styles.dockPrimary} href={api.file(project.id, project.final_file, true)} download><Download size={15} />下载成片</a>
      </div>}
      {error && view !== "confirm" && view !== "producing" && !(view === "ready" && project.final_file) && <p role="alert" className={`${styles.error} ${styles.floatError}`}>{error}</p>}
    </section>
  </>;
}
