"use client";

/**
 * 改版前（没有内容简报）的进度与结果展示，原样保留：旧 run 和开关关闭时的 run 都走这里。
 * 新流程见 auto-writing-progress.tsx / auto-writing-results.tsx。
 */
import { useEffect, useRef, useState } from "react";
import { ArrowRight, Check, Copy, LoaderCircle, PencilLine, RotateCcw } from "lucide-react";
import { AUTO_STAGES, type useAutoWriting, type AutoDraft, type AutoRun } from "@/features/video-studio/use-auto-writing";
import { AUTO_PLATFORM_LABEL, groupByPlatform, isAutoPlatform, lanesOf, requestPlatforms, storeBody } from "@/features/video-studio/auto-writing-plan";
import { type AnalysisDoc, type DraftDoc, type ReferenceDoc } from "@/features/video-studio/use-viral-writing";
import { editChanged, editOf, fullText, needsFill, toggle, type FillStatus, type LibraryEdit, type LibraryEntry, type LibraryPlatform } from "@/features/video-studio/script-library-format";
import { scriptLibraryApi } from "@/features/video-studio/use-script-library";
import { billableLabel, useVideoCredits } from "@/features/video-studio/credits";
import { ScriptParts } from "./script-library-parts";
import type { ToastTone } from "./studio-toast";
import lib from "./script-library.module.css";
import { coverSrc } from "./benchmark-cover";
import { ComparisonPanel, TeardownReport } from "./teardown-report";
import studio from "./video-studio.module.css";
import css from "./auto-writing.module.css";

/* --------------------------------------------------------------- progress */

const STAGE_LABEL = Object.fromEntries(AUTO_STAGES.map(stage => [stage.key, stage.label]));

export function LegacyProgress({ run, picks }: { run: AutoRun; picks: { title: string; reason: string }[] }) {
  const lanes = run.result.lanes ? lanesOf(run.result) : [];
  const current = AUTO_STAGES.findIndex(stage => stage.key === run.result.stage);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, []);
  const started = run.result.started_at ? Date.parse(run.result.started_at) : now;
  const seconds = Math.max(0, Math.round((now - started) / 1000));
  return <div className={css.progress}>
    <p className={css.lead}>AI 正在替你干活，已用 {Math.floor(seconds / 60)} 分 {seconds % 60} 秒。可以先去做别的，回来这里就能看到结果。</p>
    <ol className={css.stages}>{AUTO_STAGES.map((stage, i) => {
      const state = current < 0 ? "todo" : i < current ? "done" : i === current ? "now" : "todo";
      return <li key={stage.key} data-state={state}>
        <span className={css.stageMark}>{state === "done" ? <Check size={12} /> : state === "now" ? <LoaderCircle size={13} className={css.spin} /> : i + 1}</span>
        <b>{stage.label}</b>
      </li>;
    })}</ol>
    {lanes.length > 1 && <ul className={css.laneStatus} aria-label="各平台进度">{lanes.map(lane => lane.platform && <li key={lane.platform} data-failed={lane.status === "failed" || undefined}>
      <b>{AUTO_PLATFORM_LABEL[lane.platform]}</b>
      <span>{lane.status === "failed" ? `没找到可用的对标：${lane.message || "换个关键词再试"}` : lane.status === "completed" ? "对标已拆好" : STAGE_LABEL[lane.stage || ""] || "排队中"}</span>
    </li>)}</ul>}
    {picks.length > 0 && <div className={css.picks}>
      <small>AI 选中的对标</small>
      <ul>{picks.map((p, i) => <li key={i}><b>{p.title}</b><span>{p.reason}</span></li>)}</ul>
    </div>}
  </div>;
}

/* ---------------------------------------------------------------- results */

type Parts = { publish_title: string; publish_body: string; script: string; platform: LibraryPlatform | "" };

function VersionCard({ entry, draft, reference, item, platform, selecting, checked, onToggle, onUse, onSave, onStore, onFill, fillCredits, copyText }: {
  entry: AutoDraft; draft: DraftDoc | undefined; reference: ReferenceDoc | undefined; item: LibraryEntry | undefined; platform: LibraryPlatform | "";
  selecting: boolean; checked: boolean; onToggle: () => void; onUse: (id: string) => void;
  onStore: (entry: AutoDraft, parts: Parts) => Promise<void>;
  onSave: (item: LibraryEntry, edit: LibraryEdit) => Promise<void>; copyText: (text: string) => void;
  onFill: (entry: AutoDraft, item: LibraryEntry | undefined, script: string) => Promise<FillStatus | undefined>; fillCredits: number | null | undefined;
}) {
  const [edit, setEdit] = useState<LibraryEdit | null>(null);
  const [saving, setSaving] = useState(false);
  const [filling, setFilling] = useState(false);
  const [fillError, setFillError] = useState("");
  const [storing, setStoring] = useState(false);
  if (!draft) return <div className={css.version} data-empty>
    <header><b>{entry.label}</b></header>
    <p className={css.muted}>这版没有通过事实检查，没写出来。其他几版可以直接用。</p>
  </div>;
  const d = draft.body.draft;
  // One line for the user's own facts this version left out, then the rest.
  const unused = d.warnings.flatMap(t => /你填的「(.+?)」这版没用上/.exec(t)?.[1] ?? []);
  const notes = [
    ...(unused.length ? [`这版没用上：${unused.join("、")}。可以点「编辑」加进去，或挑别的版本。`] : []),
    ...[...d.missing_facts, ...d.warnings].filter(t => !/你填的「/.test(t) && /已删去|缺少|未提供|话题标签/.test(t)),
  ];
  const parts: Parts = item ?? { publish_title: d.publish_title || "", publish_body: d.publish_body || "", script: draft.body.text, platform };
  const blocked = draft.body.shape_check.verdict === "FAIL" || /【[^】]*】|[XＸ]{2,}|待补|待填/.test(parts.script);
  const legacy = needsFill(parts);
  const fill = async () => {
    setFilling(true); setFillError("");
    try {
      const status = await onFill(entry, item, parts.script).catch(() => undefined);
      if (!status || status.status !== "completed") setFillError(status?.message || "这次没写好，没有扣积分，可以再试一次。");
    } finally { setFilling(false); }
  };
  const store = async () => {
    setStoring(true);
    try { await onStore(entry, parts); } finally { setStoring(false); }
  };
  const save = async () => {
    if (!item || !edit) return;
    setSaving(true);
    try { await onSave(item, edit); setEdit(null); } finally { setSaving(false); }
  };
  return <div className={css.version} data-editing={edit ? true : undefined} data-checked={checked || undefined}>
    <header>
      <div className={css.versionTitle}>
        {selecting && item && <input type="checkbox" className={css.check} checked={checked} onChange={onToggle} aria-label={`选择${entry.label}`} />}
        <b>{entry.label}</b>
        {item ? <span className={css.saved}><Check size={12} />已存入文案库</span> : null}
      </div>
      <small>{platform ? `${AUTO_PLATFORM_LABEL[platform]} · ` : ""}参考：{reference?.body.source_metrics?.title || "对标"}{item && item.revision > 1 ? " · 已修改" : ""}</small>
    </header>
    <ScriptParts parts={parts} edit={edit} onChange={setEdit} onCopy={copyText} scriptMaxHeight={360} legacy={legacy ? <>
      <button type="button" className={studio.outlineButton} disabled={filling} onClick={() => void fill()}>{filling ? "正在补写…" : billableLabel("补写标题和正文", fillCredits)}</button>
      {fillError && <small className={css.muted} role="alert">{fillError}</small>}
    </> : undefined} />
    {!edit && !item && <p className={css.muted}>这版是改版前写的，还没存进文案库。</p>}
    {!edit && notes.length > 0 && <details className={css.notes}><summary>提示（{notes.length}）</summary><ul>{notes.map((t, i) => <li key={i}>{t}</li>)}</ul></details>}
    <footer>
      {edit ? <>
        <button type="button" className={studio.outlineButton} onClick={() => setEdit(null)}>取消</button>
        <button type="button" className={studio.primaryButton} disabled={saving || !edit.script.trim() || !item || !editChanged(item, edit)} onClick={() => void save()}>{saving ? "正在保存…" : "保存"}</button>
      </> : <>
        <button type="button" className={css.iconButton} aria-label="复制三项" title="复制标题、正文和口播稿" onClick={() => copyText(fullText(parts))}><Copy size={14} /></button>
        {!item && <button type="button" className={studio.outlineButton} disabled={storing || !parts.script.trim()} onClick={() => void store()}>{storing ? "正在存入…" : "存入文案库"}</button>}
        {item && <button type="button" className={studio.outlineButton} onClick={() => setEdit(editOf(item))}><PencilLine size={14} />编辑</button>}
        {item && <button type="button" className={studio.primaryButton} disabled={blocked} onClick={() => onUse(item.id)}>用这条去做口播<ArrowRight size={14} /></button>}
      </>}
    </footer>
  </div>;
}

export function LegacyResults({ flow, run, copyText, notify, onUseScripts, onRestart, onManual }: {
  flow: ReturnType<typeof useAutoWriting>; run: AutoRun; copyText: (text: string) => void; notify?: (text: string, tone?: ToastTone) => void;
  onUseScripts: (ids: string[]) => void; onRestart: () => void; onManual?: () => void;
}) {
  const r = run.result;
  // 两个平台各有一条对标线；只有一个平台（或贴链接）时就是顶层那一条。
  const lanes = lanesOf(r);
  const benchmarks = lanes.flatMap(lane => (lane.benchmarks || []).filter(b => b.analysis_id).map((b, index) => ({ ...b, lane, index })));
  const [tab, setTab] = useState(r.main_reference_id || lanes[0]?.main_reference_id || benchmarks[0]?.reference_id || "");
  const current = benchmarks.find(b => b.reference_id === tab) || benchmarks[0];
  const currentLane = current?.lane;
  const laneCount = currentLane ? benchmarks.filter(b => b.lane === currentLane).length : 0;
  const drafts = r.drafts || [];
  const order = requestPlatforms(r.request);
  const platform: LibraryPlatform | "" = r.request?.platform === "xiaohongshu" || r.request?.platform === "douyin" ? r.request.platform : "";
  const platformOf = (d: AutoDraft): LibraryPlatform | "" => isAutoPlatform(d.platform) ? d.platform : platform;
  const groups = groupByPlatform(drafts, order);
  const [items, setItems] = useState<Map<string, LibraryEntry>>(new Map());
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const entryIds = drafts.map(d => d.library_entry_id).filter((id): id is string => !!id);
  const docIds = drafts.filter(d => !d.library_entry_id && d.document_id).map(d => d.document_id as string);
  const key = [...entryIds, "|", ...docIds].join(",");
  useEffect(() => {
    let live = true;
    const library = scriptLibraryApi(flow.workspaceId);
    void Promise.all([library.byIds(entryIds), library.byDocuments(docIds)]).then(([a, b]) => {
      if (live) setItems(new Map([...a.items, ...b.items].map(item => [item.id, item])));
    }).catch(() => undefined);
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flow.workspaceId, key]);
  // 旧版本补写时新建的文案库条目，按版本记住（它没有 writing_document_id）。
  const [filled, setFilled] = useState<Map<string, LibraryEntry>>(new Map());
  const fillRequests = useRef(new Map<string, string>());
  const storeRequests = useRef(new Map<string, string>());
  const fillCredits = useVideoCredits(flow.workspaceId).note(["writing_publish_fill"]).credits;
  const itemOf = (d: AutoDraft) => filled.get(d.key) || (d.library_entry_id && items.get(d.library_entry_id)) || [...items.values()].find(item => item.writing_document_id === d.document_id);
  /** 旧版本（只有口播稿）补写标题和正文：复用文案库的 publish-fill；不在库里的先存一条再补写。 */
  const fillLegacy = async (d: AutoDraft, item: LibraryEntry | undefined, script: string): Promise<FillStatus | undefined> => {
    const library = scriptLibraryApi(flow.workspaceId);
    let row = item;
    if (!row) {
      const requestId = fillRequests.current.get(d.key) || crypto.randomUUID();
      fillRequests.current.set(d.key, requestId);
      row = await library.create(d.document_id
        ? storeBody({ document_id: d.document_id, platform: platformOf(d) }, { publish_title: "", publish_body: "", script }, requestId)
        : { request_id: requestId, script, platform: platformOf(d) });
      const created = row;
      setFilled(map => new Map(map).set(d.key, created));
    }
    let status = await library.fill(row.id, platformOf(d) || "douyin", crypto.randomUUID());
    for (let i = 0; i < 60 && status.status === "running"; i += 1) {
      await new Promise(resolve => setTimeout(resolve, 2500));
      status = await library.fillStatus(row.id, status.task_id);
    }
    const next = status.entry;
    if (status.status === "completed" && next) {
      setFilled(map => new Map(map).set(d.key, next));
      notify?.("已补写标题和正文", "success");
    }
    return status;
  };
  /** 旧版本「存入文案库」：按文稿 id 存一条，重复点击或刷新后再点都是同一条。 */
  const store = async (d: AutoDraft, parts: Parts) => {
    if (!d.document_id) return;
    const requestId = storeRequests.current.get(d.key) || crypto.randomUUID();
    storeRequests.current.set(d.key, requestId);
    try {
      const row = await scriptLibraryApi(flow.workspaceId).create(storeBody({ document_id: d.document_id, platform: platformOf(d) }, parts, requestId));
      setFilled(map => new Map(map).set(d.key, row));
      notify?.("已存入文案库", "success");
    } catch (caught) {
      notify?.(caught instanceof Error && caught.message ? caught.message : "没有存进去，请重试。", "error");
    }
  };
  const ready = drafts.map(itemOf).filter((item): item is LibraryEntry => !!item);
  const save = async (item: LibraryEntry, edit: LibraryEdit) => {
    try {
      const next = await scriptLibraryApi(flow.workspaceId).update(item, edit);
      setItems(map => new Map(map).set(next.id, next));
      notify?.("已保存到文案库", "success");
    } catch (caught) {
      notify?.(caught instanceof Error && caught.message ? caught.message : "没有保存成功，请重试。", "error");
      throw caught;
    }
  };
  return <div className={css.results} data-selecting={selecting || undefined}>
    <section>
      <div className={css.sectionHead}>
        <div className={css.headText}>
          <h3>{drafts.filter(d => d.document_id).length} 版文案，挑一版用</h3>
          {groups.length > 1 && <small>{groups.map(g => `${AUTO_PLATFORM_LABEL[g.platform]} ${g.drafts.filter(d => d.document_id).length} 条`).join(" · ")}</small>}
          {ready.length > 0 && <small>标题、发布正文和口播稿已自动存进文案库。</small>}
        </div>
        <div className={css.headActions}>
          {onManual && <button type="button" className={css.textButton} onClick={onManual}>自己挑对标、逐步来</button>}
          <button type="button" className={studio.outlineButton} onClick={onRestart}><RotateCcw size={14} />换个方向重来</button>
          {ready.length > 1 && <button type="button" className={studio.outlineButton} aria-pressed={selecting} onClick={() => { setSelecting(!selecting); setSelected([]); }}>{selecting ? "取消多选" : "选几条去做口播"}</button>}
        </div>
      </div>
      {r.message && <p className={css.notice} role="status">{r.message}</p>}
      {groups.map(group => <div key={group.platform} className={css.group}>
        {groups.length > 1 && <h4 className={css.groupHead}>{AUTO_PLATFORM_LABEL[group.platform]} · {group.drafts.length} 条</h4>}
        <div className={css.versions}>{group.drafts.map(entry => {
          const item = itemOf(entry);
          const doc = flow.latest(flow.doc<DraftDoc>(entry.document_id));
          return <VersionCard key={entry.key} entry={entry} draft={doc} reference={flow.doc<ReferenceDoc>(entry.reference_id)} item={item} platform={platformOf(entry)}
            selecting={selecting} checked={!!item && selected.includes(item.id)} onToggle={() => item && setSelected(ids => toggle(ids, item.id))}
            onUse={id => onUseScripts([id])} onSave={save} onStore={store} onFill={fillLegacy} fillCredits={fillCredits} copyText={copyText} />;
        })}</div>
      </div>)}
    </section>
    {selecting && <div className={lib.bar} role="region" aria-label="已选文案">
      <span>已选 <b>{selected.length}</b> 条</span>
      <button type="button" className={lib.link} onClick={() => setSelected(ready.map(item => item.id))}>全选</button>
      <button type="button" className={studio.primaryButton} disabled={!selected.length} onClick={() => onUseScripts(selected)}>用这 {selected.length} 条去做口播<ArrowRight size={15} /></button>
    </div>}
    {benchmarks.length > 0 && <section>
      <div className={css.sectionHead}><h3>拆解报告</h3></div>
      {!!currentLane?.comparison && laneCount > 1 && <ComparisonPanel comparison={currentLane.comparison as NonNullable<typeof r.comparison>} count={laneCount} />}
      {benchmarks.length > 1 && <div className={css.tabs} role="tablist">{benchmarks.map(b => {
        const ref = flow.doc<ReferenceDoc>(b.reference_id);
        return <button key={b.reference_id} type="button" role="tab" aria-selected={b === current} onClick={() => setTab(b.reference_id)}>
          {b.lane.platform ? `${AUTO_PLATFORM_LABEL[b.lane.platform]} ` : ""}对标 {b.index + 1}{b.reference_id === b.lane.main_reference_id ? " · 主" : ""}<small>{ref?.body.source_metrics?.title?.slice(0, 14)}</small>
        </button>;
      })}</div>}
      {current && (() => {
        const ref = flow.doc<ReferenceDoc>(current.reference_id); const analysis = flow.doc<AnalysisDoc>(current.analysis_id);
        return ref && analysis ? <TeardownReport reference={ref} analysis={analysis} cover={coverSrc(flow.workspaceId, current.lane.search_task_id, current.platform_id)} reason={current.reason} /> : null;
      })()}
    </section>}
  </div>;
}
