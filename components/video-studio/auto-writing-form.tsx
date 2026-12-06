"use client";

import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ArrowRight, Check, Minus, Plus } from "lucide-react";
import type { AutoStart } from "@/features/video-studio/use-auto-writing";
import {
  AUTO_PLATFORM_HINT, AUTO_PLATFORM_LABEL, AUTO_PLATFORMS, MIN_COUNT, allocationNote, allocationText, creditTotal, estimateText,
  parseCount, requestPlatforms, searchCount, togglePlatform, type AutoPlatform,
} from "@/features/video-studio/auto-writing-plan";
import {
  CTAS, DEFAULT_DURATION, DEFAULT_SPEAKER, DURATIONS, EMPTY_FACTS, GOALS, SPEAKERS, THIN_MAX_COUNT,
  effectivePlan, factsPayload, factsText, hasFacts, isDuration, isGoal, isSpeaker, isThin, presetGoal, readFacts, shopMemoryKey,
  type Cta, type DurationValue, type Goal, type ShopFacts, type Speaker,
} from "@/features/video-studio/writing-brief";
import { creditPhrase, isPriced } from "@/features/video-studio/credits";
import studio from "./video-studio.module.css";
import css from "./auto-writing.module.css";

const LIMITS = [["price", "不写价格"], ["net_quantity", "不写净含量"], ["health_effect", "不写功效疗效"]] as const;
/** 新表单的默认条数（旧表单是 3）。 */
const FORM_DEFAULT_COUNT = 6;

type Prices = { search: number | null | undefined; write: number | null | undefined };

function readMemory(workspaceId: string): ShopFacts | null {
  try {
    const raw = window.localStorage.getItem(shopMemoryKey(workspaceId));
    if (!raw) return null;
    const facts = readFacts(JSON.parse(raw));
    return hasFacts(facts) ? facts : null;
  } catch { return null; }
}

function writeMemory(workspaceId: string, facts: ShopFacts | null) {
  try {
    if (facts && hasFacts(facts)) window.localStorage.setItem(shopMemoryKey(workspaceId), JSON.stringify(factsPayload(facts)));
    else window.localStorage.removeItem(shopMemoryKey(workspaceId));
  } catch { /* 浏览器不让存就算了，下次手动填 */ }
}

function Radio<T extends string | number>({ name, value, current, onPick, children, disabled }: { name: string; value: T; current: T; onPick: (v: T) => void; children: ReactNode; disabled?: boolean }) {
  return <label className={css.radio} data-active={value === current || undefined} data-disabled={disabled || undefined}>
    <input type="radio" name={name} checked={value === current} disabled={disabled} onChange={() => onPick(value)} />
    <span className={css.dot} aria-hidden />
    <span>{children}</span>
  </label>;
}

/**
 * 表单：先「你的店或产品」，再「这条视频想达到什么 / 谁来说」，再「发到哪、写几条、多长」，
 * 搜索词和限制项放进「高级」。店铺信息按工作区记住上次填的。
 */
export function AutoWritingForm({ workspaceId, initial, productFacts, busy, onStart, onCancel, prices }: {
  workspaceId: string; initial: Partial<AutoStart> | undefined; productFacts: string; busy: boolean;
  onStart: (input: AutoStart) => void; onCancel?: () => void; prices: Prices;
}) {
  const fromRequest = initial?.facts ? readFacts(initial.facts, initial.facts_text) : initial?.facts_text ? readFacts(null, initial.facts_text) : null;
  const [facts, setFacts] = useState<ShopFacts>(() => fromRequest && hasFacts(fromRequest) ? fromRequest : readFacts(null, productFacts));
  const [remembered, setRemembered] = useState(() => !!fromRequest && hasFacts(fromRequest));
  // 浏览器里记住的店铺信息只能在挂载后读（服务端渲染时没有 localStorage）。
  useEffect(() => {
    if (fromRequest && hasFacts(fromRequest)) return;
    const memory = readMemory(workspaceId);
    if (memory) { setFacts(memory); setRemembered(true); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceId]);
  const [goalPick, setGoalPick] = useState<Goal | null>(isGoal(initial?.goal) ? initial.goal : null);
  const [speaker, setSpeaker] = useState<Speaker>(isSpeaker(initial?.speaker) ? initial.speaker : DEFAULT_SPEAKER);
  const [platforms, setPlatforms] = useState<AutoPlatform[]>(() => requestPlatforms(initial));
  const [countText, setCountText] = useState(String(initial?.count ?? FORM_DEFAULT_COUNT));
  const [duration, setDuration] = useState<DurationValue>(isDuration(initial?.duration) ? initial.duration : DEFAULT_DURATION);
  const [query, setQuery] = useState(initial?.query || "");
  const [limits, setLimits] = useState<AutoStart["restricted_claims"]>(initial?.restricted_claims || []);
  const [forbidden, setForbidden] = useState((initial?.forbidden_terms || []).join("，"));
  const [advanced, setAdvanced] = useState(!!(initial?.query || initial?.restricted_claims?.length || initial?.forbidden_terms?.length));

  const goal = goalPick ?? presetGoal(facts);
  const thin = hasFacts(facts) && isThin(facts);
  const typed = parseCount(countText);
  const plan = effectivePlan({ count: typed ?? FORM_DEFAULT_COUNT, duration }, thin);
  const count = typed === null ? null : plan.count;
  const isLinks = /https?:\/\//.test(query);
  const text = factsText(facts);
  const ready = hasFacts(facts) && text.length >= 4 && count !== null;
  const total = creditTotal(count ?? FORM_DEFAULT_COUNT, searchCount(count ?? FORM_DEFAULT_COUNT, platforms, query), prices);
  const credit = isPriced(total) ? `预计最多 ${creditPhrase(total, { failureFree: true })}` : creditPhrase(total);
  const note = count === null ? "" : allocationNote(count, platforms);
  const set = (key: keyof ShopFacts) => (value: string) => setFacts(current => ({ ...current, [key]: value }));
  const step = (delta: number) => setCountText(String(Math.min(plan.maxCount, Math.max(MIN_COUNT, (count ?? FORM_DEFAULT_COUNT) + delta))));

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready || count === null) return;
    writeMemory(workspaceId, facts);
    // 旧字段 platform 照发（先勾选的那个），旧后端也能照单平台写；facts_text 照发，旧后端只认它。
    onStart({ platform: platforms[0], platforms, count, query: query.trim(), facts_text: text, facts: factsPayload(facts), goal, speaker, duration: plan.duration,
      restricted_claims: limits, forbidden_terms: forbidden.split(/[，,\n]/).map(s => s.trim()).filter(Boolean).slice(0, 50) });
  };
  const [more, setMore] = useState<boolean | null>(null);
  const input = (key: keyof ShopFacts, label: string, placeholder: string, wide = false) => <label className={css.factField} data-wide={wide || undefined}>
    <span>{label}</span>
    <input value={facts[key]} maxLength={500} placeholder={placeholder} onChange={event => set(key)(event.target.value)} />
  </label>;
  // 「更多设置」：选填项收起来；带出了上次填的选填项时默认展开
  const optionalFilled = Boolean(facts.store_name || facts.location || facts.numbers || facts.promo || facts.cta || facts.extra);
  const moreOpen = more ?? optionalFilled;

  return <form className={css.form} onSubmit={submit}>
    <header className={css.formHead}>
      <h1>写文案</h1>
      <p>写清楚卖什么、想让人记住什么。AI 先找同类爆款参考结构，再写几条不同角度的文案，每条都有标题、发布正文和口播稿。</p>
    </header>
    <fieldset className={css.block}>
      <legend className={css.blockHead}><b>你的店或产品</b>
        {remembered && <span className={css.blockAside}>已带出上次填的<button type="button" className={css.textButton} onClick={() => { setFacts(EMPTY_FACTS); setRemembered(false); setGoalPick(null); writeMemory(workspaceId, null); }}>清空</button></span>}
      </legend>
      <div className={css.factGrid}>
        {input("offering", "卖什么", "例如：欧式家具、真皮沙发", true)}
        {input("highlights", "最想让人记住的 2–3 点", "用顿号或分号隔开，例如：高端设计；真皮；名师设计", true)}
      </div>
      <small className={css.hint} aria-live="polite">{thin
        ? `信息偏少：这次先写 30 秒短稿，最多 ${THIN_MAX_COUNT} 条。在「更多设置」里补上数字或一段真实经历，可以写更长、更多条。`
        : "没写的信息不会出现在稿子里；别人视频里的品牌、价格、功效也不会被搬过来。"}</small>
    </fieldset>

    <fieldset className={css.block}>
      <legend className={css.blockHead}><b>这条视频想达到什么</b>{!goalPick && hasFacts(facts) && <span className={css.blockAside}>已按上面的信息预选，可以改</span>}</legend>
      <div className={css.radioGrid} role="radiogroup" aria-label="这条视频想达到什么">
        {GOALS.map(g => <Radio key={g.key} name="goal" value={g.key} current={goal} onPick={setGoalPick}>{g.label}</Radio>)}
      </div>
    </fieldset>

    <details className={css.more} open={moreOpen} onToggle={event => setMore((event.target as HTMLDetailsElement).open)}>
      <summary><b>更多设置</b><small>店名 · 在哪 · 数字 · 活动 · 谁来说</small></summary>
      <div className={css.factGrid}>
        {input("store_name", "店名或品牌", "例如：恒志欧式家具店")}
        {input("location", "在哪", "城市、商圈或街道，例如：新恒")}
        {input("numbers", "能公开说的数字", "价格带、开了几年、多大面积、多少款…", true)}
        {input("promo", "活动", "例如：周末到店送抱枕", true)}
        <div className={css.factField} data-wide role="radiogroup" aria-label="希望观众做什么">
          <span>希望观众做什么</span>
          <div className={css.radioRow}>{CTAS.map(c => <Radio<Cta | ""> key={c.key} name="cta" value={c.key} current={facts.cta} onPick={v => setFacts(f => ({ ...f, cta: f.cta === v ? "" : v }))}>{c.label}</Radio>)}</div>
        </div>
        <label className={css.factField} data-wide>
          <span>还有什么想说的</span>
          <textarea rows={2} maxLength={500} value={facts.extra} placeholder="真实的经历、顾客反馈、服务细节…AI 只会用你写的内容" onChange={event => set("extra")(event.target.value)} />
        </label>
      </div>
      <div className={css.subField}>
        <span className={css.subLabel}>谁来说</span>
        <div className={css.radioRow} role="radiogroup" aria-label="谁来说">
          {SPEAKERS.map(s => <Radio key={s.key} name="speaker" value={s.key} current={speaker} onPick={setSpeaker}>{s.label}</Radio>)}
        </div>
        {SPEAKERS.find(s => s.key === speaker)?.note && <small className={css.hint}>{SPEAKERS.find(s => s.key === speaker)?.note}。</small>}
      </div>
    </details>

    <fieldset className={css.block}>
      <legend className={css.blockHead}><b>发到哪、写几条</b></legend>
      <div className={css.platformCards} role="group" aria-label="平台，可多选">
        {AUTO_PLATFORMS.map(key => {
          const on = platforms.includes(key);
          return <label key={key} data-active={on || undefined}>
            <input type="checkbox" checked={on} onChange={() => setPlatforms(list => togglePlatform(list, key))} />
            <span className={css.box} aria-hidden>{on && <Check size={12} />}</span>
            <span className={css.cardText}><b>{AUTO_PLATFORM_LABEL[key]}</b><small>{AUTO_PLATFORM_HINT[key]}</small></span>
          </label>;
        })}
      </div>
      <div className={css.countRow}>
        <span className={css.subLabel} id="auto-count-label">条数</span>
        <div className={css.stepper} data-invalid={typed === null || undefined}>
          <button type="button" aria-label="少写一条" disabled={count !== null && count <= MIN_COUNT} onClick={() => step(-1)}><Minus size={14} /></button>
          <input aria-labelledby="auto-count-label" inputMode="numeric" value={typed === null ? countText : String(count)} onChange={event => setCountText(event.target.value.replace(/\D/g, "").slice(0, 2))} />
          <button type="button" aria-label="多写一条" disabled={count !== null && count >= plan.maxCount} onClick={() => step(1)}><Plus size={14} /></button>
        </div>
        <span className={css.split} aria-live="polite">{count === null ? `请填 ${MIN_COUNT}–${plan.maxCount} 条` : allocationText(count, platforms)}</span>
      </div>
      {note && <small className={css.hint}>{note}</small>}
      <div className={css.countRow}>
        <span className={css.subLabel}>时长</span>
        <div className={css.radioRow} role="radiogroup" aria-label="时长">
          {DURATIONS.map(d => <Radio key={d.value} name="duration" value={d.value} current={plan.duration} onPick={setDuration} disabled={plan.locked && d.value !== 30}>{d.label}</Radio>)}
        </div>
      </div>
    </fieldset>

    <details className={css.advanced} open={advanced} onToggle={event => setAdvanced((event.target as HTMLDetailsElement).open)}>
      <summary>高级：自己指定搜索词或贴对标链接 · 不写价格 / 净含量 / 功效 · 禁用词</summary>
      <div className={css.advancedBody}>
        <label className={css.field}>
          <span className={css.subLabel}>搜索词或链接（选填）</span>
          <textarea rows={2} maxLength={4000} value={query} onChange={event => setQuery(event.target.value)} placeholder="不填的话，AI 会按上面的信息自己想搜索词；也可以粘贴 1–3 条分享链接" />
          <small>{isLinks ? "识别到链接：AI 直接用你给的作品做参考。" : query.trim() ? "会和 AI 想的搜索词一起用。" : ""}</small>
        </label>
        <div className={css.limits}>
          {LIMITS.map(([key, label]) => <label key={key}><input type="checkbox" checked={limits.includes(key)} onChange={event => setLimits(event.target.checked ? [...limits, key] : limits.filter(v => v !== key))} />{label}</label>)}
          <input aria-label="禁用词" className={css.forbidden} value={forbidden} onChange={event => setForbidden(event.target.value)} placeholder="禁用词，逗号隔开（选填）" />
        </div>
      </div>
    </details>

    <div className={css.actions}>
      {onCancel && <button type="button" className={studio.outlineButton} onClick={onCancel}>取消</button>}
      <small>{estimateText(count ?? FORM_DEFAULT_COUNT, platforms)}，可以离开这个页面。每条都有标题、发布正文和口播稿。{credit}。</small>
      <button type="submit" className={studio.primaryButton} disabled={busy || !ready}>{busy ? "提交中…" : `让 AI 写 ${count ?? "几"} 条`}<ArrowRight size={15} /></button>
    </div>
  </form>;
}
