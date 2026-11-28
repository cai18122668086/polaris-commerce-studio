/**
 * 第三轮爆款文案（简报版）的纯函数：表单（店铺信息、目的、谁来说、时长与条数联动）、
 * 进度四步、对标筛选摘要、结果页勾选与入库计划、口播稿一句一行。
 * 契约见 r3/契约.md。不依赖 React 或接口，也没有相对 import，可直接用 node --test 测。
 */

export type WritingPlatform = "douyin" | "xiaohongshu";
export type Goal = "store_visit" | "product" | "promo" | "expertise" | "peer_share";
export type Speaker = "merchant_self" | "visitor" | "narrator";
/** 请求里的时长：0 = 不限。 */
export type DurationValue = 30 | 45 | 60 | 0;
export type Cta = "visit" | "dm" | "link";
export type ShopFacts = { store_name: string; location: string; offering: string; highlights: string; numbers: string; promo: string; cta: Cta | ""; extra: string };

export type BriefAngle = { id: string; name: string; hook?: string; genre?: string; focus?: string[]; platform?: string };
export type Brief = {
  version?: number; speaker?: Speaker; audience?: "consumer" | "peer"; goal?: Goal; category?: string; locality?: string;
  genres?: string[]; search_queries?: Partial<Record<WritingPlatform, string[]>>; summary?: string; angles?: BriefAngle[];
  duration?: DurationValue; thin_facts?: boolean; count_requested?: number; count_planned?: number; fallback?: boolean;
};
export type Screening = { queries?: string[]; searched?: number; candidates?: number; judged?: number; dropped?: Record<string, number>; kept?: number; fallback?: "generic_skeleton" | null };
export type DraftNotes = { unused?: string[]; removed?: string[]; suggest?: string[] };
export type DroppedReason = "duplicate" | "quality" | "insufficient_facts" | "failed";
export type DraftSkeleton = { kind: "benchmark" | "generic"; reference_id?: string | null; name?: string | null };
export type BriefDraft = {
  key: string; label?: string; platform?: string | null; document_id: string | null; reference_id?: string | null;
  angle?: { id: string; name: string } | null; skeleton?: DraftSkeleton | null; duration?: DurationValue | null; chars?: number | null; seconds?: number | null;
  dropped_reason?: DroppedReason | null; dropped_message?: string | null; notes?: DraftNotes | null;
};

/* ------------------------------------------------------------- 表单 */

export const GOALS: { key: Goal; label: string }[] = [
  { key: "store_visit", label: "介绍我的店，吸引本地顾客到店" },
  { key: "product", label: "推一款产品或一个系列" },
  { key: "promo", label: "活动、上新、清仓" },
  { key: "expertise", label: "讲专业知识，让顾客信任我" },
  { key: "peer_share", label: "分享给同行" },
];
export const SPEAKERS: { key: Speaker; label: string; note?: string }[] = [
  { key: "merchant_self", label: "老板或店员自己说" },
  { key: "visitor", label: "顾客或探店口吻", note: "需要由顾客或达人出镜，自己念会显得不真实" },
  { key: "narrator", label: "旁白介绍" },
];
export const DURATIONS: { value: DurationValue; label: string }[] = [
  { value: 30, label: "30 秒" }, { value: 45, label: "45 秒" }, { value: 60, label: "60 秒" }, { value: 0, label: "不限" },
];
export const DEFAULT_DURATION: DurationValue = 45;
export const DEFAULT_SPEAKER: Speaker = "merchant_self";
export const CTAS: { key: Cta; label: string }[] = [{ key: "visit", label: "到店" }, { key: "dm", label: "私信" }, { key: "link", label: "点链接" }];
/** 信息偏少时：只写 30 秒短稿，最多这么多条（与后端 write_plan 同一规则）。 */
export const THIN_MAX_COUNT = 5;
export const THIN_FACTS = 4;
export const FORM_MAX_COUNT = 10;

export const EMPTY_FACTS: ShopFacts = { store_name: "", location: "", offering: "", highlights: "", numbers: "", promo: "", cta: "", extra: "" };
const TEXT_KEYS = ["store_name", "location", "offering", "highlights", "numbers", "promo", "extra"] as const;
const FACT_LABEL: Record<(typeof TEXT_KEYS)[number], string> = { store_name: "店名", location: "在哪", offering: "卖什么", highlights: "最想让人记住的", numbers: "能公开说的数字", promo: "活动", extra: "其他" };
const CTA_LABEL: Record<Cta, string> = { visit: "到店看看", dm: "私信咨询", link: "点链接下单" };

/** 各栏和自由补充里一共有几条事实：一栏里用顿号、分号、换行隔开的算多条。 */
export function factCount(facts: ShopFacts): number {
  let n = 0;
  for (const key of TEXT_KEYS) {
    const value = facts[key].trim();
    if (!value) continue;
    n += key === "store_name" || key === "location" ? 1 : value.split(/[；;、，,\n]+/).filter(part => part.trim().length >= 2).length || 1;
  }
  return n;
}

export const isThin = (facts: ShopFacts) => factCount(facts) < THIN_FACTS;
export const hasFacts = (facts: ShopFacts) => TEXT_KEYS.some(key => facts[key].trim());

/** 信息偏少时把时长锁到 30 秒、条数降到 5；补充后解锁（用户原来选的值保留，由调用方存着）。 */
export function effectivePlan(input: { count: number; duration: DurationValue }, thin: boolean): { count: number; duration: DurationValue; maxCount: number; locked: boolean } {
  if (!thin) return { count: input.count, duration: input.duration, maxCount: FORM_MAX_COUNT, locked: false };
  return { count: Math.min(input.count, THIN_MAX_COUNT), duration: 30, maxCount: THIN_MAX_COUNT, locked: true };
}

/** 按填的信息预选目的：写了活动 → 活动；写了店名或位置 → 介绍我的店；否则推产品。不会预选「分享给同行」。 */
export function presetGoal(facts: ShopFacts): Goal {
  if (facts.promo.trim()) return "promo";
  if (facts.store_name.trim() || facts.location.trim()) return "store_visit";
  return "product";
}

/** 旧后端也能用的一段事实文字（facts_text）：每栏一行。 */
export function factsText(facts: ShopFacts): string {
  const lines = TEXT_KEYS.filter(key => facts[key].trim()).map(key => key === "extra" ? facts.extra.trim() : `${FACT_LABEL[key]}：${facts[key].trim()}`);
  if (facts.cta) lines.push(`希望观众：${CTA_LABEL[facts.cta]}`);
  return lines.join("\n").slice(0, 3000);
}

/** 只发非空的栏（契约：每项 ≤ 500 字）。 */
export function factsPayload(facts: ShopFacts): Partial<ShopFacts> {
  const out: Partial<ShopFacts> = {};
  for (const key of TEXT_KEYS) if (facts[key].trim()) out[key] = facts[key].trim().slice(0, 500);
  if (facts.cta) out.cta = facts.cta;
  return out;
}

/** 从任意来源（上次的请求、浏览器里存的）读回店铺信息；旧请求只有 facts_text 时放进「还有什么想说的」。 */
export function readFacts(source: unknown, factsTextFallback = ""): ShopFacts {
  const raw = source && typeof source === "object" ? source as Record<string, unknown> : {};
  const out: ShopFacts = { ...EMPTY_FACTS };
  for (const key of TEXT_KEYS) if (typeof raw[key] === "string") out[key] = (raw[key] as string).slice(0, 500);
  if (raw.cta === "visit" || raw.cta === "dm" || raw.cta === "link") out.cta = raw.cta;
  if (!hasFacts(out) && factsTextFallback.trim()) out.extra = factsTextFallback.trim().slice(0, 500);
  return out;
}

export const shopMemoryKey = (workspaceId: string) => `polaris.writing.shop.${workspaceId}`;

/** 进度页每个平台一行：「看了 63 条 · 选中 3 条」；还没有筛选数据时返回空串（不显示）。 */
export function laneProgressLine(lane: { screening?: Screening | null; benchmarks?: { rejected?: string }[]; status?: string; message?: string; generic_skeleton?: boolean }): string {
  if (lane.status === "failed") return lane.message || "没找到可用的爆款";
  const s = lane.screening;
  if (!s || !s.candidates) return "";
  const picked = lane.benchmarks?.length ? lane.benchmarks.filter(b => !b.rejected).length : s.kept ?? 0;
  if (lane.generic_skeleton || s.fallback === "generic_skeleton") return `看了 ${s.candidates} 条 · 没有合适的，按通用结构写`;
  return `看了 ${s.candidates} 条 · 选中 ${picked} 条`;
}

export const isGoal = (v: unknown): v is Goal => GOALS.some(g => g.key === v);
export const isSpeaker = (v: unknown): v is Speaker => SPEAKERS.some(s => s.key === v);
export const isDuration = (v: unknown): v is DurationValue => v === 30 || v === 45 || v === 60 || v === 0;

/* ------------------------------------------------------------- 进度 */

export const USER_STEPS = ["理解你的需求", "找合适的爆款", "写稿", "检查"] as const;
const STEP_OF: Record<string, number> = { queued: 0, brief: 0, search: 1, screen: 1, extract: 1, analyse: 1, write: 2, check: 3, done: 4 };

/** 后端阶段 → 第几步（0–3），完成为 4；不认识的算 0。 */
export const userStep = (stage: string | undefined) => STEP_OF[stage || ""] ?? 0;

/** 这次 run 是不是新流程：有简报，或者阶段是新流程才有的。 */
export function isBriefRun(result: { brief?: unknown; stage?: string } | undefined): boolean {
  return !!result && (!!result.brief || result.stage === "brief" || result.stage === "screen" || result.stage === "check");
}

/* ------------------------------------------------------- 对标筛选 */

const DROP_GROUPS: [string, string[]][] = [
  ["面向同行", ["peer", "audience_mismatch", "speaker_mismatch"]],
  ["无关内容", ["game", "off_category"]],
  ["没有口播", ["no_speech"]],
  ["太长", ["too_long"]],
];

/** 合并几个平台的筛选记录。 */
export function mergeScreening(list: (Screening | undefined | null)[]): Screening | null {
  const rows = list.filter((s): s is Screening => !!s);
  if (!rows.length) return null;
  const dropped: Record<string, number> = {};
  for (const row of rows) for (const [k, v] of Object.entries(row.dropped || {})) dropped[k] = (dropped[k] || 0) + (Number(v) || 0);
  return {
    queries: rows.flatMap(r => r.queries || []), candidates: rows.reduce((n, r) => n + (r.candidates || 0), 0), dropped,
    kept: rows.reduce((n, r) => n + (r.kept || 0), 0), fallback: rows.every(r => r.fallback === "generic_skeleton") ? "generic_skeleton" : null,
  };
}

/** 「看了 52 条，排除 31 条（面向同行 9、无关内容 16、没有口播 6、太长 2）」；只有没归类的原因才叫「其他」。 */
export function screeningLine(s: Screening | null): string {
  if (!s || !s.candidates) return "";
  const dropped = s.dropped || {};
  const total = Object.values(dropped).reduce((n, v) => n + (Number(v) || 0), 0);
  if (!total) return `看了 ${s.candidates} 条`;
  const known = new Set(DROP_GROUPS.flatMap(([, keys]) => keys));
  const parts = DROP_GROUPS.map(([label, keys]) => [label, keys.reduce((n, k) => n + (dropped[k] || 0), 0)] as const).filter(([, n]) => n > 0).map(([label, n]) => `${label} ${n}`);
  const other = Object.entries(dropped).filter(([k]) => !known.has(k)).reduce((n, [, v]) => n + (Number(v) || 0), 0);
  if (other) parts.push(`其他 ${other}`);
  return `看了 ${s.candidates} 条，排除 ${total} 条（${parts.join("、")}）`;
}

/* ------------------------------------------------------------- 结果 */

/** 交付判定（契约第五节）：document_id 非空即交付；被丢的稿 document_id 为 null。 */
export const isDelivered = (d: BriefDraft) => !!d.document_id;

const DROP_TEXT: Record<DroppedReason, string> = {
  duplicate: "和已有的太像，没有保留", quality: "没通过检查，没有保留", insufficient_facts: "信息不够撑起这个角度，没写", failed: "没写成",
};

/** 「写好 8 条」下面的说明：少交时如实说（简报规划少了几条 + 每条被丢的原因，同类合并）。 */
export function shortfallLines(brief: Pick<Brief, "count_requested" | "count_planned" | "thin_facts"> | undefined, drafts: BriefDraft[]): string[] {
  const out: string[] = [];
  const requested = brief?.count_requested ?? 0, planned = brief?.count_planned ?? 0;
  if (requested > planned && planned > 0) out.push(brief?.thin_facts
    ? `信息偏少，这次只写了 ${planned} 条 30 秒短稿；补充数字或真实经历后可以写更多、更长`
    : `你要了 ${requested} 条，能写出不同角度的只有 ${planned} 条，没有硬凑`);
  const dropped = drafts.filter(d => !d.document_id);
  const counts = new Map<string, number>();
  for (const d of dropped) {
    const reason = d.dropped_reason || "failed";
    // 后端给了人话就用「另有 N 条：原因」，否则用固定说法「另有 N 条和已有的太像，没有保留」。
    const own = d.dropped_message?.trim().replace(/^这条[，,]?/, "").replace(/[。.]$/, "");
    const text = own ? `：${own}` : DROP_TEXT[reason] || DROP_TEXT.failed;
    counts.set(text, (counts.get(text) || 0) + 1);
  }
  for (const [text, n] of counts) out.push(`另有 ${n} 条${text}`);
  return out;
}

export const DURATION_LABEL: Record<DurationValue, string> = { 30: "30 秒", 45: "45 秒", 60: "60 秒", 0: "不限时长" };

/** 列表副文字：「老板带看镇店款 · 45 秒」。 */
export function draftSubline(d: BriefDraft): string {
  return [d.angle?.name || "", typeof d.duration === "number" && d.duration in DURATION_LABEL ? DURATION_LABEL[d.duration] : ""].filter(Boolean).join(" · ");
}

/* ---------------------------------------------------- 勾选与入库 */

export function toggleKey(selected: string[], key: string): string[] {
  return selected.includes(key) ? selected.filter(k => k !== key) : [...selected, key];
}

/** 全选：有没选上的就全选上，已经全选就全部取消。 */
export function toggleAll(selected: string[], keys: string[]): string[] {
  return keys.length > 0 && keys.every(k => selected.includes(k)) ? [] : [...keys];
}

export function selectState(selected: string[], keys: string[]): "none" | "some" | "all" {
  const n = keys.filter(k => selected.includes(k)).length;
  return n === 0 ? "none" : n === keys.length ? "all" : "some";
}

/** 可勾选的稿（全选的范围）：交付的。 */
export function selectableKeys(drafts: BriefDraft[]): string[] {
  return drafts.filter(isDelivered).map(d => d.key);
}

/**
 * 点「存入文案库」时要做的事，按勾选顺序：已在库的跳过；结果页改过的走单条存（带改后内容）；其余一次 batch。
 * stored: 文稿 id → 文案库条目 id。
 */
export function storePlan(selected: string[], drafts: BriefDraft[], stored: Map<string, string>, edited: Set<string>): { batch: string[]; single: string[]; already: string[] } {
  const byKey = new Map(drafts.map(d => [d.key, d]));
  const out = { batch: [] as string[], single: [] as string[], already: [] as string[] };
  for (const key of selected) {
    const d = byKey.get(key);
    if (!d?.document_id) continue;
    if (stored.has(d.document_id)) out.already.push(key);
    else if (edited.has(key)) out.single.push(key);
    else out.batch.push(d.document_id);
  }
  return out;
}

/** 「存入并去做口播」：按勾选顺序拿文案库条目 id。 */
export function entryIdsInOrder(selected: string[], drafts: BriefDraft[], stored: Map<string, string>): string[] {
  const byKey = new Map(drafts.map(d => [d.key, d]));
  return selected.map(key => byKey.get(key)?.document_id).map(doc => doc ? stored.get(doc) : undefined).filter((id): id is string => !!id);
}

/** 还没存进文案库的交付稿条数（离开结果页时提示一次）。 */
export function unsavedCount(drafts: BriefDraft[], stored: Map<string, string>): number {
  return drafts.filter(d => d.document_id && !stored.has(d.document_id)).length;
}

/* --------------------------------------------------------- 阅读区 */

/** 口播稿一句一行：按句末标点和换行断开，标点留在句尾；引号、括号跟着前一句。 */
export function scriptLines(text: string): string[] {
  const out: string[] = [];
  for (const para of text.split(/\n+/)) {
    const pieces = para.match(/[^。！？!?…]+(?:[。！？!?…]+[”’」』）)]*|$)/g) || [];
    for (const piece of pieces) { const line = piece.trim(); if (line) out.push(line); }
  }
  return out;
}

/** 发布正文拆成正文和话题标签（标签单独一行显示）。 */
export function splitBody(body: string): { text: string; tags: string[] } {
  const pattern = /#[^\s#，,。！？!?、；;：:（）()【】[\]「」]+/g;
  const tags = [...new Set(body.match(pattern) || [])];
  return { text: body.replace(pattern, "").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim(), tags };
}

/** 「1.9 万赞」「4,593 赞」。 */
export function likesLabel(n: number | null | undefined): string {
  if (typeof n !== "number" || !Number.isFinite(n) || n <= 0) return "";
  return n >= 10000 ? `${(n / 10000).toFixed(n >= 100000 ? 0 : 1).replace(/\.0$/, "")} 万赞` : `${n.toLocaleString("en-US")} 赞`;
}

/* ---------------------------------------------------------- 文案库 */

export type LibraryGroup = { run_id: string | null; created_at: string | null; label: string; count: number; platforms?: string[] };

/** 分组标题：「11-28 22:13 · 家具店 · 8 条」；没有批次的是「更早的」。 */
export function groupTitle(group: LibraryGroup, when: (iso: string) => string): string {
  if (!group.run_id) return `更早的 · ${group.count} 条`;
  return [group.created_at ? when(group.created_at) : "", group.label, `${group.count} 条`].filter(Boolean).join(" · ");
}
