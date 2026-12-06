"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, BookOpenText, ChevronRight, PencilLine, Plus, Search, Sparkles, Trash2, X } from "lucide-react";
import { billableLabel, useVideoCredits } from "@/features/video-studio/credits";
import { LIBRARY_PAGE_SIZE, scriptLibraryApi, useScriptLibrary } from "@/features/video-studio/use-script-library";
import { groupTitle, type LibraryGroup } from "@/features/video-studio/writing-brief";
import {
  LIBRARY_PLATFORM_LABEL, SOURCE_LABEL, bodySummary, displayTitle, editChanged, editOf, needsFill, pageState, scriptStats, toggle, togglePage,
  type FillStatus, type LibraryEdit, type LibraryEntry, type LibraryPlatform, type LibrarySource,
} from "@/features/video-studio/script-library-format";
import type { ToastTone } from "./studio-toast";
import { PageBar } from "@/components/video-shell/video-parts";
import { Empty } from "./studio-primitives";
import { ScriptReader } from "./script-reader";
import studio from "./video-studio.module.css";
import css from "./script-library.module.css";

const when = (iso: string) => new Date(iso).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
const FILTERS: { key: LibraryPlatform | ""; label: string }[] = [{ key: "", label: "全部" }, { key: "douyin", label: "抖音" }, { key: "xiaohongshu", label: "小红书" }];
const SOURCES: { key: LibrarySource | ""; label: string }[] = [{ key: "", label: "全部来源" }, { key: "auto_writing", label: "AI 写的" }, { key: "manual", label: "自己存的" }];

/* ----------------------------------------------------------- 详情抽屉 */

function FillBlock({ entry, busy, credits, onFill }: { entry: LibraryEntry; busy: string; credits: number | null | undefined; onFill: (platform: LibraryPlatform) => Promise<FillStatus | undefined> }) {
  const [platform, setPlatform] = useState<LibraryPlatform>(entry.platform || "douyin");
  const [failed, setFailed] = useState("");
  const running = busy === "fill";
  const run = async () => {
    setFailed("");
    const status = await onFill(platform).catch(() => undefined);
    if (!status || status.status !== "completed") setFailed(status?.message || "这次没写好，没有扣积分，可以再试一次。");
  };
  return <div className={css.fill}>
    <p className={css.note}>这是改版前存的文案，只有口播稿。可以让 AI 按这段口播稿补写标题和发布正文，只用口播稿里说过的内容；没写好不扣积分。</p>
    <div className={css.fillRow}>
      <div className={css.filters} role="radiogroup" aria-label="发布平台">
        {(["douyin", "xiaohongshu"] as LibraryPlatform[]).map(key => <button key={key} type="button" role="radio" aria-checked={platform === key} disabled={running} onClick={() => setPlatform(key)}>{LIBRARY_PLATFORM_LABEL[key]}</button>)}
      </div>
      <button type="button" className={studio.outlineButton} disabled={!!busy} onClick={() => void run()}><Sparkles size={14} />{running ? "正在补写…" : billableLabel("补写标题和正文", credits)}</button>
    </div>
    {failed && <p className={css.error} role="alert">{failed}</p>}
  </div>;
}

function Detail({ entry, busy, credits, onClose, onSave, onDelete, onUse, onCopy, onFill }: {
  entry: LibraryEntry; busy: string; credits: number | null | undefined; onClose: () => void; onSave: (edit: LibraryEdit) => Promise<void>;
  onDelete: () => Promise<void>; onUse: () => void; onCopy: (text: string) => void; onFill: (platform: LibraryPlatform) => Promise<FillStatus | undefined>;
}) {
  const [edit, setEdit] = useState<LibraryEdit | null>(null);
  const [confirming, setConfirming] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => { panel.current?.focus(); }, []);
  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  const ref = entry.benchmark_refs[0];
  return <div className={css.overlay} onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div ref={panel} className={css.drawer} role="dialog" aria-modal="true" aria-label="文案详情" tabIndex={-1}>
      <header className={css.drawerHead}>
        <div>
          <b>{displayTitle(entry)}</b>
          <small>{[entry.platform && LIBRARY_PLATFORM_LABEL[entry.platform], entry.angle?.name, SOURCE_LABEL[entry.source], when(entry.created_at), entry.revision > 1 ? `第 ${entry.revision} 版` : "", entry.used_for_talking ? "已用于口播" : ""].filter(Boolean).join(" · ")}</small>
        </div>
        <button type="button" className={css.close} onClick={onClose} aria-label="关闭"><X size={18} /></button>
      </header>
      <div className={css.drawerBody}>
        {needsFill(entry) && !edit && <FillBlock entry={entry} busy={busy} credits={credits} onFill={onFill} />}
        <ScriptReader parts={entry} edit={edit} onChange={setEdit} onCopy={onCopy}
          reference={ref?.title ? `结构参考：${ref.title}${ref.platform && ref.platform in LIBRARY_PLATFORM_LABEL ? `（${LIBRARY_PLATFORM_LABEL[ref.platform as LibraryPlatform]}）` : ""}` : undefined} />
      </div>
      <footer className={css.drawerFoot}>
        {edit ? <>
          <button type="button" className={studio.outlineButton} onClick={() => setEdit(null)}>取消</button>
          <button type="button" className={studio.primaryButton} disabled={!!busy || !edit.script.trim() || !editChanged(entry, edit)} onClick={() => void onSave(edit).then(() => setEdit(null))}>{busy === "save" ? "正在保存…" : "保存"}</button>
        </> : confirming ? <>
          <span className={css.confirmText}>删除后文案库里不再显示这条。</span>
          <button type="button" className={studio.outlineButton} onClick={() => setConfirming(false)}>不删了</button>
          <button type="button" className={css.danger} disabled={!!busy} onClick={() => void onDelete()}>{busy === "remove" ? "正在删除…" : "确认删除"}</button>
        </> : <>
          <button type="button" className={css.quiet} onClick={() => setConfirming(true)}><Trash2 size={14} />删除</button>
          <button type="button" className={studio.outlineButton} onClick={() => setEdit(editOf(entry))}><PencilLine size={14} />编辑</button>
          <button type="button" className={studio.primaryButton} onClick={onUse}>用这条去做口播<ArrowRight size={14} /></button>
        </>}
      </footer>
    </div>
  </div>;
}

/* --------------------------------------------------------------- 列表 */

function Row({ item, checked, onToggle, onOpen }: { item: LibraryEntry; checked: boolean; onToggle: () => void; onOpen: () => void }) {
  const stats = scriptStats(item.script);
  const summary = bodySummary(item.publish_body) || (item.publish_title ? "" : bodySummary(item.script.split(/[。！？!?\n]/).slice(1).join("。"), 60));
  return <li data-checked={checked || undefined}>
    <input type="checkbox" className={css.check} checked={checked} aria-label={`选择「${displayTitle(item)}」`} onChange={onToggle} />
    <button type="button" className={css.row} onClick={onOpen}>
      <b className={css.rowTitle}>{displayTitle(item)}</b>
      {(summary || item.angle?.name || item.used_for_talking) && <span className={css.rowSummary}>{[item.angle?.name, item.used_for_talking ? "已用于口播" : "", summary].filter(Boolean).join(" · ")}</span>}
      <span className={css.rowMeta}>
        <span className={css.metaPlatform}>{item.platform ? LIBRARY_PLATFORM_LABEL[item.platform] : "未标注"}</span>
        <span className={css.metaStats}>口播 {stats.label}</span>
        <time dateTime={item.created_at}>{when(item.created_at)}</time>
      </span>
    </button>
  </li>;
}

/** 按批次分组时的一组：展开时才读这一组的条目。 */
function GroupSection({ workspaceId, group, filters, version, defaultOpen, selected, setSelected, onOpen, }: {
  workspaceId: string; group: LibraryGroup; filters: { q: string; platform: LibraryPlatform | ""; source: LibrarySource | "" }; version: number; defaultOpen: boolean;
  selected: string[]; setSelected: (update: (ids: string[]) => string[]) => void; onOpen: (item: LibraryEntry) => void;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [items, setItems] = useState<LibraryEntry[] | null>(null);
  const [failed, setFailed] = useState(false);
  const filterKey = `${filters.q}|${filters.platform}|${filters.source}|${version}`;
  useEffect(() => {
    if (!open) return;
    let live = true;
    void scriptLibraryApi(workspaceId).list({ ...filters, run_id: group.run_id ?? "none", limit: 100 })
      .then(page => { if (live) { setItems(page.items); setFailed(false); } })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, workspaceId, group.run_id, filterKey]);
  const ids = (items || []).map(item => item.id);
  const state = pageState(selected, ids);
  return <section className={css.group}>
    <header className={css.groupHead}>
      <input type="checkbox" className={css.check} aria-label={`选择这一组`} disabled={!items?.length} checked={!!items?.length && state === "all"} ref={node => { if (node) node.indeterminate = state === "some"; }} onChange={() => setSelected(list => togglePage(list, ids))} />
      <button type="button" className={css.groupToggle} aria-expanded={open} onClick={() => setOpen(!open)}>
        <ChevronRight size={15} className={css.chevron} data-open={open || undefined} />
        <b>{groupTitle(group, when)}</b>
        {group.platforms && group.platforms.length > 0 && <small>{group.platforms.map(p => LIBRARY_PLATFORM_LABEL[p as LibraryPlatform] || p).join(" · ")}</small>}
      </button>
    </header>
    {open && (failed ? <p className={css.error}>这一组暂时读不到，请稍后再试。</p>
      : !items ? <p className={css.note}>正在读取…</p>
      : !items.length ? <p className={css.note}>这一组没有符合筛选条件的文案。</p>
      : <ul className={css.list}>{items.map(item => <Row key={item.id} item={item} checked={selected.includes(item.id)} onToggle={() => setSelected(list => toggle(list, item.id))} onOpen={() => onOpen(item)} />)}</ul>)}
  </section>;
}

/* --------------------------------------------------------------- 页面 */

export function ScriptLibraryPage({ workspaceId, notify, copyText, onUseScripts, onWrite, headActions }: {
  workspaceId: string; notify: (text: string, tone?: ToastTone) => void; copyText: (text: string) => void;
  onUseScripts: (ids: string[]) => void; onWrite: () => void;
  /** 页头右边多放的按钮（数字人口播页传「任务」进来）。 */
  headActions?: ReactNode;
}) {
  const lib = useScriptLibrary(workspaceId);
  const fillNote = useVideoCredits(workspaceId).note(["writing_publish_fill"]);
  const [selected, setSelected] = useState<string[]>([]);
  const [open, setOpen] = useState<LibraryEntry | null>(null);
  const [view, setView] = useState<"list" | "runs">("list");
  const [groups, setGroups] = useState<LibraryGroup[] | null>(null);
  const [groupsFailed, setGroupsFailed] = useState(false);
  const [version, setVersion] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const items = lib.page?.items || [];
  const total = lib.page?.total || 0;
  const pageIds = items.map(item => item.id);
  const state = pageState(selected, pageIds);
  const pages = Math.max(1, Math.ceil(total / LIBRARY_PAGE_SIZE));
  const current = Math.floor(lib.offset / LIBRARY_PAGE_SIZE) + 1;
  const filtered = !!lib.query.trim() || !!lib.platform || !!lib.source;
  useEffect(() => {
    if (view !== "runs") return;
    let live = true;
    void scriptLibraryApi(workspaceId).runs().then(res => { if (live) { setGroups(res.groups); setGroupsFailed(false); } }).catch(() => { if (live) setGroupsFailed(true); });
    return () => { live = false; };
  }, [view, workspaceId, version]);
  const refresh = () => { setVersion(v => v + 1); void lib.reload(); };
  const save = async (edit: LibraryEdit) => {
    if (!open) return;
    try { const next = await lib.save(open, edit); setOpen(next); setVersion(v => v + 1); notify("已保存到文案库", "success"); }
    catch (caught) { notify(caught instanceof Error && caught.message ? caught.message : "没有保存成功，请重试。", "error"); throw caught; }
  };
  const fill = async (platform: LibraryPlatform) => {
    if (!open) return undefined;
    const status = await lib.fill(open, platform);
    if (status.status === "completed" && status.entry) { setOpen(status.entry); notify("已补写标题和正文", "success"); }
    return status;
  };
  const remove = async () => {
    if (!open) return;
    try { await lib.remove(open.id); setSelected(ids => ids.filter(id => id !== open.id)); setOpen(null); setVersion(v => v + 1); notify("已删除"); }
    catch (caught) { notify(caught instanceof Error && caught.message ? caught.message : "没有删除成功，请重试。", "error"); }
  };
  const removeSelected = async () => {
    try {
      const res = await lib.removeMany(selected);
      setSelected([]); setConfirming(false); setVersion(v => v + 1);
      notify(`已删除 ${res.deleted} 条`);
    } catch (caught) { notify(caught instanceof Error && caught.message ? caught.message : "没有删除成功，请重试。", "error"); }
  };
  const filters = { q: lib.query.trim(), platform: lib.platform, source: lib.source };
  return <div className={css.page} data-selecting={selected.length > 0 || undefined}>
    <PageBar title="文案库" description={<>写好的文案都存在这里：标题、发布正文和口播稿一起保存{lib.page ? <>，共 <b>{total}</b> 条</> : ""}。勾几条就能直接去做口播。</>}
      actions={<>{headActions}<button type="button" className={studio.primaryButton} onClick={onWrite}><Plus size={16} />写爆款文案</button></>} />
    <div className={css.toolbar}>
      <label className={css.search}><Search size={15} /><input data-bare type="search" aria-label="搜索文案" placeholder="搜索标题或正文" value={lib.query} onChange={event => lib.search(event.target.value)} /></label>
      <div className={css.filters} role="radiogroup" aria-label="按平台筛选">
        {FILTERS.map(item => <button key={item.key || "all"} type="button" role="radio" aria-checked={lib.platform === item.key} onClick={() => lib.filter(item.key)}>{item.label}</button>)}
      </div>
      <div className={css.filters} role="radiogroup" aria-label="按来源筛选">
        {SOURCES.map(item => <button key={item.key || "all"} type="button" role="radio" aria-checked={lib.source === item.key} onClick={() => lib.filterSource(item.key)}>{item.label}</button>)}
      </div>
      <div className={css.viewSwitch} role="radiogroup" aria-label="查看方式">
        <button type="button" role="radio" aria-checked={view === "list"} onClick={() => setView("list")}>全部</button>
        <button type="button" role="radio" aria-checked={view === "runs"} onClick={() => setView("runs")}>按生成批次</button>
      </div>
      {view === "list" && items.length > 0 && <label className={css.selectAll}>
        <input type="checkbox" checked={state === "all"} ref={node => { if (node) node.indeterminate = state === "some"; }} onChange={() => setSelected(ids => togglePage(ids, pageIds))} />
        全选本页
      </label>}
    </div>
    {lib.error && <p className={css.error} role="alert">{lib.error} <button type="button" className={css.link} onClick={() => void lib.reload()}>重新读取</button></p>}
    {view === "list" && <>
      {lib.page && !items.length && !lib.loading && (filtered
        ? <Empty icon={<Search size={25} />} title="没有找到匹配的文案" description="换一个关键词、平台或来源试试。" />
        : <Empty icon={<BookOpenText size={27} />} title="文案库还是空的" description="去「爆款文案」写几条，存进文案库后会出现在这里。" action={<button type="button" className={studio.primaryButton} onClick={onWrite}>写爆款文案</button>} />)}
      {items.length > 0 && <ul className={css.list} aria-busy={lib.loading || undefined}>
        {items.map(item => <Row key={item.id} item={item} checked={selected.includes(item.id)} onToggle={() => setSelected(ids => toggle(ids, item.id))} onOpen={() => setOpen(item)} />)}
      </ul>}
      {pages > 1 && <nav className={css.pager} aria-label="翻页">
        <button type="button" disabled={current <= 1 || lib.loading} onClick={() => lib.setOffset(lib.offset - LIBRARY_PAGE_SIZE)}>上一页</button>
        <span>{current} / {pages}</span>
        <button type="button" disabled={current >= pages || lib.loading} onClick={() => lib.setOffset(lib.offset + LIBRARY_PAGE_SIZE)}>下一页</button>
      </nav>}
    </>}
    {view === "runs" && <div className={css.groups}>
      {groupsFailed && <p className={css.error} role="alert">批次暂时读不到。<button type="button" className={css.link} onClick={refresh}>重新读取</button></p>}
      {!groups && !groupsFailed && <p className={css.note}>正在读取…</p>}
      {groups && !groups.length && <Empty icon={<BookOpenText size={27} />} title="文案库还是空的" description="去「爆款文案」写几条，存进文案库后会出现在这里。" />}
      {groups?.map((group, i) => <GroupSection key={group.run_id || "earlier"} workspaceId={workspaceId} group={group} filters={filters} version={version} defaultOpen={i === 0}
        selected={selected} setSelected={setSelected} onOpen={setOpen} />)}
    </div>}
    {selected.length > 0 && <div className={css.bar} role="region" aria-label="已选文案">
      {confirming ? <>
        <span>删除这 <b>{selected.length}</b> 条？删除后文案库里不再显示。</span>
        <button type="button" className={studio.outlineButton} onClick={() => setConfirming(false)}>不删了</button>
        <button type="button" className={css.danger} disabled={!!lib.busy} onClick={() => void removeSelected()}>{lib.busy === "remove" ? "正在删除…" : "确认删除"}</button>
      </> : <>
        <span>已选 <b>{selected.length}</b> 条</span>
        <button type="button" className={css.link} onClick={() => setSelected([])}>清空</button>
        <button type="button" className={css.quietDanger} onClick={() => setConfirming(true)}><Trash2 size={14} />删除</button>
        <button type="button" className={studio.primaryButton} onClick={() => onUseScripts(selected)}>用这 {selected.length} 条去做口播<ArrowRight size={15} /></button>
      </>}
    </div>}
    {open && <Detail key={open.id + open.revision} entry={open} busy={lib.busy} credits={fillNote.credits} onClose={() => setOpen(null)} onSave={save} onDelete={remove} onUse={() => onUseScripts([open.id])} onCopy={copyText} onFill={fill} />}
  </div>;
}
