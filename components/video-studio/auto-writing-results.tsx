"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, Check, ChevronLeft, ChevronRight, PencilLine, X } from "lucide-react";
import type { AutoDraft, AutoRun, useAutoWriting } from "@/features/video-studio/use-auto-writing";
import { AUTO_PLATFORM_LABEL, groupByPlatform, isAutoPlatform, lanesOf, requestPlatforms, storeBody, type LaneView } from "@/features/video-studio/auto-writing-plan";
import type { AnalysisDoc, DraftDoc, ReferenceDoc } from "@/features/video-studio/use-viral-writing";
import { editChanged, editOf, fullText, type LibraryEdit, type LibraryEntry, type LibraryPlatform } from "@/features/video-studio/script-library-format";
import { scriptLibraryApi } from "@/features/video-studio/use-script-library";
import {
  draftSubline, entryIdsInOrder, isDelivered, likesLabel, mergeScreening, screeningLine, selectState, selectableKeys, shortfallLines,
  storePlan, toggleAll, toggleKey, unsavedCount, type Screening,
} from "@/features/video-studio/writing-brief";
import type { ToastTone } from "./studio-toast";
import { coverSrc } from "./benchmark-cover";
import { ComparisonPanel, TeardownReport } from "./teardown-report";
import { BriefLine } from "./auto-writing-progress";
import { ScriptReader, type ReaderParts } from "./script-reader";
import studio from "./video-studio.module.css";
import css from "./auto-writing.module.css";

type Flow = ReturnType<typeof useAutoWriting>;
type ScreenedLane = LaneView & { screening?: Screening; generic_skeleton?: boolean };
const leftKey = (runId: string) => `polaris.writing.unsaved-noted.${runId}`;

/** 对标和拆解：默认收起，点开是右侧抽屉，里面沿用现有拆解报告。 */
function TeardownDrawer({ flow, lanes, onClose }: { flow: Flow; lanes: ScreenedLane[]; onClose: () => void }) {
  const benchmarks = lanes.flatMap(lane => (lane.benchmarks || []).filter(b => b.analysis_id && !b.rejected).map((b, index) => ({ ...b, lane, index })));
  const [tab, setTab] = useState(benchmarks[0]?.reference_id || "");
  const current = benchmarks.find(b => b.reference_id === tab) || benchmarks[0];
  const laneCount = current ? benchmarks.filter(b => b.lane === current.lane).length : 0;
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => { panel.current?.focus(); }, []);
  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  const ref = current && flow.doc<ReferenceDoc>(current.reference_id);
  const analysis = current && flow.doc<AnalysisDoc>(current.analysis_id);
  return <div className={css.overlay} onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div ref={panel} className={css.drawer} role="dialog" aria-modal="true" aria-label="参考的爆款和拆解" tabIndex={-1}>
      <header className={css.drawerHead}><b>参考的爆款和拆解</b><button type="button" className={css.close} onClick={onClose} aria-label="关闭"><X size={18} /></button></header>
      <div className={css.drawerBody}>
        {!benchmarks.length && <p className={css.muted}>这次没有用到爆款，稿子是按通用结构写的。</p>}
        {!!current?.lane.comparison && laneCount > 1 && <ComparisonPanel comparison={current.lane.comparison as NonNullable<AutoRun["result"]["comparison"]>} count={laneCount} />}
        {benchmarks.length > 1 && <div className={css.tabs} role="tablist">{benchmarks.map(b => {
          const doc = flow.doc<ReferenceDoc>(b.reference_id);
          return <button key={b.reference_id} type="button" role="tab" aria-selected={b === current} onClick={() => setTab(b.reference_id)}>
            {b.lane.platform ? `${AUTO_PLATFORM_LABEL[b.lane.platform]} ` : ""}第 {b.index + 1} 条<small>{doc?.body.source_metrics?.title?.slice(0, 14)}</small>
          </button>;
        })}</div>}
        {current && ref && analysis && <TeardownReport reference={ref} analysis={analysis} cover={coverSrc(flow.workspaceId, current.lane.search_task_id, current.platform_id)} reason={current.fit?.reason || current.reason} />}
      </div>
    </div>
  </div>;
}

/**
 * 新流程（有内容简报）的结果页：顶部 AI 的理解 + 参考摘要；左列表、右阅读区（窄屏是列表 → 详情两级）；
 * 底部固定条：已选 N 条 · 存入文案库 · 存入并去做口播。生成完不入库，用户勾了才存。
 */
export function AutoWritingResults({ flow, run, copyText, notify, onUseScripts, onEdit, onManual }: {
  flow: Flow; run: AutoRun; copyText: (text: string) => void; notify?: (text: string, tone?: ToastTone) => void;
  onUseScripts: (ids: string[]) => void; onEdit: () => void; onManual?: () => void;
}) {
  const r = run.result;
  const brief = r.brief;
  const lanes = lanesOf(r) as ScreenedLane[];
  const drafts = useMemo(() => r.drafts || [], [r.drafts]);
  const order = requestPlatforms(r.request);
  const fallbackPlatform: LibraryPlatform | "" = isAutoPlatform(r.request?.platform) ? r.request.platform : "";
  const platformOf = (d: AutoDraft): LibraryPlatform | "" => isAutoPlatform(d.platform) ? d.platform : fallbackPlatform;
  const delivered = drafts.filter(isDelivered);
  const groups = groupByPlatform(delivered, order);
  const listed = groups.flatMap(g => g.drafts);
  const keys = selectableKeys(listed);

  const [current, setCurrent] = useState(listed[0]?.key || "");
  const [detail, setDetail] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [stored, setStored] = useState<Map<string, LibraryEntry>>(new Map());
  const [edits, setEdits] = useState<Map<string, LibraryEdit>>(new Map());
  const [editing, setEditing] = useState<LibraryEdit | null>(null);
  const [busy, setBusy] = useState("");
  const [drawer, setDrawer] = useState(false);
  const requestIds = useRef(new Map<string, string>());

  const docIds = delivered.map(d => d.document_id as string);
  const docKey = docIds.join(",");
  useEffect(() => {
    let live = true;
    if (!docIds.length) return;
    void scriptLibraryApi(flow.workspaceId).byDocuments(docIds).then(page => {
      if (live) setStored(new Map(page.items.filter(item => item.writing_document_id).map(item => [item.writing_document_id as string, item])));
    }).catch(() => undefined);
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flow.workspaceId, docKey]);
  const storedIds = useMemo(() => new Map([...stored].map(([doc, item]) => [doc, item.id])), [stored]);

  // 离开结果页时还有没存的稿：提示一次（同一次生成只提示一次）；关标签页时浏览器自己的确认。
  const unsaved = unsavedCount(delivered, storedIds);
  const unsavedRef = useRef(unsaved);
  const notifyRef = useRef(notify);
  useEffect(() => { unsavedRef.current = unsaved; notifyRef.current = notify; }, [unsaved, notify]);
  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => { if (unsavedRef.current > 0) event.preventDefault(); };
    window.addEventListener("beforeunload", beforeUnload);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      const n = unsavedRef.current, notify = notifyRef.current;
      if (!n || !notify) return;
      try { if (window.sessionStorage.getItem(leftKey(run.id))) return; window.sessionStorage.setItem(leftKey(run.id), "1"); } catch { /* 存不了就照常提示 */ }
      notify(`还有 ${n} 条文案没存进文案库，回到「爆款文案」随时可以存。`);
    };
  }, [run.id]);

  const draftDoc = (d: AutoDraft) => flow.doc<DraftDoc>(d.document_id);
  const partsOf = (d: AutoDraft): ReaderParts => {
    const item = d.document_id ? stored.get(d.document_id) : undefined;
    if (item) return { publish_title: item.publish_title, publish_body: item.publish_body, script: item.script, platform: item.platform || platformOf(d) };
    const local = edits.get(d.key);
    const doc = draftDoc(d);
    const base = { publish_title: doc?.body.draft.publish_title || "", publish_body: doc?.body.draft.publish_body || "", script: doc?.body.text || "", platform: platformOf(d) };
    return local ? { ...base, ...local } : base;
  };
  const referenceOf = (d: AutoDraft): string => {
    const skeleton = d.skeleton;
    if (!skeleton) return "";
    if (skeleton.kind === "generic") return `结构参考：通用结构${skeleton.name ? `「${skeleton.name}」` : ""}`;
    const metrics = flow.doc<ReferenceDoc>(skeleton.reference_id || d.reference_id)?.body.source_metrics;
    const title = metrics?.title || skeleton.name || "";
    if (!title) return "";
    const extra = [metrics?.platform && isAutoPlatform(metrics.platform) ? AUTO_PLATFORM_LABEL[metrics.platform] : "", likesLabel(metrics?.like_count)].filter(Boolean).join("，");
    return `结构参考：${title}${extra ? `（${extra}）` : ""}`;
  };

  /** 把勾选的存进文案库（已在库的跳过，改过的单条存改后内容，其余一次 batch），返回最新的 文稿 id → 条目。 */
  const storeSelected = async (keysToStore: string[]): Promise<Map<string, LibraryEntry>> => {
    const plan = storePlan(keysToStore, delivered, storedIds, new Set(edits.keys()));
    const next = new Map(stored);
    const api = scriptLibraryApi(flow.workspaceId);
    if (plan.batch.length) {
      const res = await api.batch(plan.batch, run.id);
      for (const item of res.items) if (item.writing_document_id) next.set(item.writing_document_id, item);
    }
    for (const key of plan.single) {
      const d = delivered.find(x => x.key === key);
      if (!d?.document_id) continue;
      const requestId = requestIds.current.get(key) || crypto.randomUUID();
      requestIds.current.set(key, requestId);
      const item = await api.create(storeBody({ document_id: d.document_id, platform: platformOf(d) }, partsOf(d), requestId));
      next.set(d.document_id, item);
    }
    setStored(next);
    return next;
  };
  const run_ = async (label: string, work: () => Promise<void>) => {
    setBusy(label);
    try { await work(); }
    catch (caught) { notify?.(caught instanceof Error && caught.message ? caught.message : "没有存进去，请重试。", "error"); }
    finally { setBusy(""); }
  };
  const storeOnly = () => run_("store", async () => {
    const before = stored.size;
    const next = await storeSelected(selected);
    const added = next.size - before;
    notify?.(added > 0 ? `已存入文案库 ${added} 条` : "勾选的都已经在文案库里了", "success");
  });
  const storeAndTalk = () => run_("talk", async () => {
    const next = await storeSelected(selected);
    const ids = entryIdsInOrder(selected, delivered, new Map([...next].map(([doc, item]) => [doc, item.id])));
    if (ids.length) onUseScripts(ids);
  });

  const index = Math.max(0, listed.findIndex(d => d.key === current));
  const draft = listed[index];
  const open = (key: string) => { setCurrent(key); setDetail(true); setEditing(null); };
  const go = (delta: number) => { const next = listed[index + delta]; if (next) { setCurrent(next.key); setEditing(null); } };
  const state = selectState(selected, keys);
  const saveEdit = () => run_("save", async () => {
    if (!draft?.document_id || !editing) return;
    const item = stored.get(draft.document_id);
    if (item) {
      const next = await scriptLibraryApi(flow.workspaceId).update(item, editing);
      setStored(map => new Map(map).set(draft.document_id as string, next));
      notify?.("已保存到文案库", "success");
    } else {
      setEdits(map => new Map(map).set(draft.key, { publish_title: editing.publish_title.trim(), publish_body: editing.publish_body.trim(), script: editing.script.trim() }));
      notify?.("已改好，存入文案库时用改后的版本", "success");
    }
    setEditing(null);
  });

  const screening = mergeScreening(lanes.map(lane => lane.screening));
  const kept = lanes.reduce((n, lane) => n + (lane.benchmarks || []).filter(b => b.analysis_id && !b.rejected).length, 0);
  const generic = lanes.some(lane => lane.generic_skeleton || lane.screening?.fallback === "generic_skeleton");
  const shortfall = shortfallLines(brief, drafts);
  const refLine = [kept ? `参考了 ${kept} 条爆款` : "", screeningLine(screening)].filter(Boolean).join(" · ");
  const droppedTotal = Object.values(screening?.dropped || {}).reduce((n, v) => n + (Number(v) || 0), 0);
  const refShort = [kept ? `参考了 ${kept} 条` : "", droppedTotal ? `排除 ${droppedTotal} 条` : ""].filter(Boolean).join(" · ") || refLine;
  const [shortfallOpen, setShortfallOpen] = useState(false);
  const parts = draft ? partsOf(draft) : null;
  const isStored = (d: AutoDraft) => !!d.document_id && stored.has(d.document_id);

  return <div className={css.board} data-detail={detail || undefined}>
    <div className={css.summary}>
      {brief?.summary && <BriefLine summary={brief.summary} onEdit={onEdit} compact />}
      {generic
        ? <p className={css.refLine}><span>{lanes.every(lane => lane.generic_skeleton || lane.screening?.fallback === "generic_skeleton")
            ? "这个方向没找到合适的爆款可参考，这几条是按通用结构写的。可以换个搜索词再找，或在「高级」里贴你觉得好的视频链接。"
            : `${refLine}。有一个平台没找到合适的爆款，那几条按通用结构写。`}</span>
            {kept > 0 && <button type="button" className={css.textButton} onClick={() => setDrawer(true)}>看对标和拆解</button>}</p>
        : refLine && <p className={css.refLine}><span><span className={css.refLong}>{refLine}</span><span className={css.refShort}>{refShort}</span></span><button type="button" className={css.textButton} onClick={() => setDrawer(true)}>看对标和拆解</button></p>}
    </div>

    <div className={css.split2}>
      <section className={css.listPane} aria-label="写好的文案">
        <header className={css.listHead}>
          <b>写好 {delivered.length} 条</b>
          {keys.length > 0 && <label className={css.selectAll}>
            <input type="checkbox" checked={state === "all"} ref={node => { if (node) node.indeterminate = state === "some"; }} onChange={() => setSelected(list => toggleAll(list, keys))} />全选
          </label>}
        </header>
        {shortfall.length > 0 && <p className={css.shortfall} data-open={shortfallOpen || undefined} onClick={() => setShortfallOpen(true)}>{shortfall.join("；")}。</p>}
        {!delivered.length && <p className={css.muted}>这次一条也没写成。可以补充店铺信息后重新生成，或者换个方向。</p>}
        {groups.map(group => <div key={group.platform} className={css.listGroup}>
          {(groups.length > 1 || order.length > 1) && <h4>{AUTO_PLATFORM_LABEL[group.platform]} · {group.drafts.length} 条</h4>}
          <ul>{group.drafts.map(d => {
            const p = partsOf(d);
            const checked = selected.includes(d.key);
            return <li key={d.key} data-current={d.key === draft?.key || undefined} data-checked={checked || undefined}>
              <input type="checkbox" className={css.check} checked={checked} aria-label={`选择「${p.publish_title || d.angle?.name || "这条"}」`} onChange={() => setSelected(list => toggleKey(list, d.key))} />
              <button type="button" className={css.itemButton} onClick={() => open(d.key)}>
                <b>{p.publish_title || d.angle?.name || "这条还没有标题"}</b>
                <small>{draftSubline(d)}{isStored(d) ? " · 已在文案库" : edits.has(d.key) ? " · 已修改" : ""}</small>
              </button>
            </li>;
          })}</ul>
        </div>)}
        <div className={css.listFoot}>
          <button type="button" className={css.textButton} onClick={onEdit}>换个方向重来</button>
          {onManual && <button type="button" className={css.textButton} onClick={onManual}>自己挑对标、逐步来</button>}
        </div>
      </section>

      {draft && parts && <section className={css.readerPane} aria-label="文案详情">
        <ScriptReader parts={parts} onCopy={copyText} edit={editing} onChange={setEditing} hidePlatform
          notes={draft.notes} reference={referenceOf(draft)}
          head={<>
            <button type="button" className={css.back} onClick={() => { setDetail(false); setEditing(null); }}><ArrowLeft size={14} />返回</button>
            <span className={css.readerMeta}>{[platformOf(draft) ? AUTO_PLATFORM_LABEL[platformOf(draft) as LibraryPlatform] : "", draftSubline(draft)].filter(Boolean).join(" · ")}</span>
            {isStored(draft) && <span className={css.inLibrary}><Check size={12} />已在文案库</span>}
            <span className={css.pager}>
              <button type="button" aria-label="上一条" disabled={index <= 0} onClick={() => go(-1)}><ChevronLeft size={15} /></button>
              <span>{index + 1}/{listed.length}</span>
              <button type="button" aria-label="下一条" disabled={index >= listed.length - 1} onClick={() => go(1)}><ChevronRight size={15} /></button>
            </span>
          </>} />
        <div className={css.readerActions}>
          {editing ? <>
            <button type="button" className={studio.outlineButton} onClick={() => setEditing(null)}>取消</button>
            <button type="button" className={studio.primaryButton} disabled={!!busy || !editing.script.trim() || !editChanged(parts, editing)} onClick={() => void saveEdit()}>{busy === "save" ? "正在保存…" : "保存"}</button>
          </> : <>
            <label className={css.pickThis}><input type="checkbox" className={css.check} checked={selected.includes(draft.key)} onChange={() => setSelected(list => toggleKey(list, draft.key))} />选这条</label>
            <button type="button" className={studio.outlineButton} onClick={() => setEditing(editOf(parts))}><PencilLine size={14} />编辑</button>
            <button type="button" className={studio.outlineButton} onClick={() => copyText(fullText(parts))}>复制三项</button>
          </>}
        </div>
      </section>}
    </div>

    {delivered.length > 0 && <div className={css.bar} role="region" aria-label="已选文案">
      <span>已选 <b>{selected.length}</b> 条</span>
      <button type="button" className={studio.outlineButton} disabled={!selected.length || !!busy} onClick={() => void storeOnly()}><span>{busy === "store" ? "正在存入…" : <>存入<span className={css.wide}>文案库</span></>}</span></button>
      <button type="button" className={studio.primaryButton} disabled={!selected.length || !!busy} onClick={() => void storeAndTalk()}><span>{busy === "talk" ? "正在存入…" : <><span className={css.wide}>存入并</span>去做口播</>}</span><ArrowRight size={15} /></button>
    </div>}
    {drawer && <TeardownDrawer flow={flow} lanes={lanes} onClose={() => setDrawer(false)} />}
  </div>;
}
