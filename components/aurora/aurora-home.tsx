"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { withBasePath } from "@/lib/base-path";
import { FEATURE_REGISTRY } from "@/lib/feature-registry";
import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { useAssetAccessUrl } from "@/features/assets/api/assets";
import type { Asset } from "@/lib/api/types";
import { SiteFilingLine } from "@/components/site-filing";
import { CREDIT_PACKS, FIRST_MEMBERSHIP_BONUS_PERCENT, MEMBERSHIP_PLANS, OUTPUT_ESTIMATES, WELCOME_CREDITS, WELCOME_CREDITS_VALIDITY_DAYS, formatCredits, outputCount, yuan } from "@/lib/pricing-catalog";
import { AuroraIcon } from "./aurora-icon";
import styles from "./aurora-home.module.css";

const img = (name: string) => withBasePath(`/brand/${name}.webp`);
const route = (id: string) => FEATURE_REGISTRY.find(feature => feature.id === id)?.route ?? "/tools";

const FEATURES = [
  { title: "一键复刻", text: "有参考图？直接做同款，构图和光影都照着来", href: "/style-replica", image: "t-replica", hot: true },
  { title: "主图套图", text: "上传一张商品图，出 1 张主图 + 5 张轮播", href: route("domestic-main-image"), image: "p-suite" },
  { title: "模特上身", text: "上传衣服，选个模特，直接穿上", href: route("try-on"), image: "p-model", position: "78% 30%", before: true },
];

const TOOLS = [
  { id: "change-background", name: "换背景", text: "一键换场景和光线", icon: "landscape" },
  { id: "detail-pack", name: "详情页", text: "卖点成套讲清楚", icon: "detail" },
  { id: "white-background", name: "白底图", text: "符合平台规范", icon: "image" },
  { id: "local-edit", name: "一句话改图", text: "说一句就能改", icon: "edit" },
  { id: "change-color", name: "商品换色", text: "保留纹理换配色", icon: "brush" },
  { id: "model-pose-transfer", name: "模特换姿势", text: "衣服不变换动作", icon: "shirt" },
];

const CATEGORIES = ["推荐", "服饰", "箱包", "数码", "美妆", "宠物"] as const;
type Category = (typeof CATEGORIES)[number];
const CASES: { image: string; label: string; title: string; feature: string; tags: Category[]; contain?: boolean }[] = [
  { image: "n-model", label: "模特图", title: "开衫 · 模特上身", feature: "try-on", tags: ["推荐", "服饰"] },
  { image: "hp-window", label: "场景图", title: "耳机 · 窗边晨光", feature: "change-scene", tags: ["推荐", "数码"] },
  { image: "n-bag-white", label: "白底主图", title: "手提包 · 白底", feature: "white-background", tags: ["推荐", "箱包"], contain: true },
  { image: "n-outdoor", label: "模特图", title: "冲锋衣 · 户外", feature: "model-image", tags: ["推荐", "服饰"] },
  { image: "n-serum", label: "场景图", title: "精华液 · 薄荷", feature: "scene-main", tags: ["推荐", "美妆"] },
  { image: "n-model2", label: "模特图", title: "牛仔裤 · 街头", feature: "change-model", tags: ["推荐", "服饰"] },
  { image: "n-bag", label: "模特图", title: "手提包 · 樱桃红", feature: "model-image", tags: ["箱包"] },
  { image: "s-bag-scene", label: "场景图", title: "手提包 · 约会", feature: "change-scene", tags: ["箱包"] },
  { image: "hp-studio", label: "棚拍图", title: "耳机 · 棚拍", feature: "scene-main", tags: ["数码"] },
  { image: "hp-table", label: "场景图", title: "耳机 · 书桌", feature: "change-background", tags: ["数码"] },
  { image: "n-serum2", label: "场景图", title: "精华液 · 晨光", feature: "change-background", tags: ["美妆"] },
  { image: "n-pet-scene", label: "场景图", title: "猫粮 · 客厅", feature: "scene-main", tags: ["宠物"] },
  { image: "n-pet-main", label: "主图", title: "猫粮 · 主图", feature: "domestic-main-image", tags: ["宠物"] },
  { image: "n-pet-detail", label: "详情图", title: "猫粮 · 细节", feature: "detail-pack", tags: ["宠物"] },
  { image: "n-fashion", label: "模特图", title: "针织 · 秋冬", feature: "try-on", tags: ["服饰"] },
  { image: "hp-outdoor", label: "场景图", title: "耳机 · 户外", feature: "change-scene", tags: ["数码"] },
  { image: "n-pet-white", label: "白底主图", title: "猫粮 · 白底", feature: "white-background", tags: ["宠物"], contain: true },
  { image: "s-bag-detail", label: "细节图", title: "手提包 · 细节", feature: "detail-pack", tags: ["箱包"] },
];

const MARKETS = [
  { value: "domestic", label: "国内电商", icon: "store" },
  { value: "international", label: "跨境电商", icon: "global" },
] as const;
const IDEAS = ["白底主图", "模特上身", "换个场景", "详情页卖点"];

const noopSubscribe = () => () => undefined;

function greeting() {
  const hour = new Date().getHours();
  return hour < 6 ? "夜深了" : hour < 11 ? "早上好" : hour < 13 ? "中午好" : hour < 18 ? "下午好" : "晚上好";
}

function Composer() {
  const router = useRouter();
  const [text, setText] = useState("");
  const [market, setMarket] = useState<(typeof MARKETS)[number]["value"]>("domestic");
  const field = useRef<HTMLTextAreaElement>(null);
  const start = () => {
    const params = new URLSearchParams({ market });
    const prompt = text.trim();
    if (prompt) params.set("prompt", prompt.slice(0, 2000));
    router.push(`/create?${params}`);
  };
  return (
    <div className={styles.composer} id="start">
      <div className={styles.composerTop}>
        <Link href={`/create?market=${market}`} className={styles.addImage} aria-label="上传商品图">
          <AuroraIcon name="add" />加图
        </Link>
        <textarea
          ref={field}
          className={styles.prompt}
          value={text}
          onChange={event => setText(event.target.value)}
          onKeyDown={event => { if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) start(); }}
          rows={3}
          data-bare
          maxLength={2000}
          aria-label="描述想要的画面"
          placeholder="说说想要的画面，比如：这件针织开衫，换成年轻女模特上身，阳光客厅，天猫主图……"
        />
      </div>
      <div className={styles.composerBar}>
        {MARKETS.map(item => (
          <button key={item.value} type="button" className={styles.chip} aria-pressed={market === item.value} onClick={() => setMarket(item.value)}>
            <AuroraIcon name={item.icon} size={16} />{item.label}
          </button>
        ))}
        {IDEAS.map(idea => (
          <button key={idea} type="button" className={`${styles.chip} ${styles.idea}`} onClick={() => { setText(value => value ? `${value.replace(/[，,\s]+$/u, "")}，${idea}` : idea); field.current?.focus(); }}>
            {idea}
          </button>
        ))}
        <span className={styles.spacer} />
        <button type="button" className={styles.generate} onClick={start}>开始生成<AuroraIcon name="right" size={18} /></button>
      </div>
    </div>
  );
}

function RecentWork({ asset, workspaceId }: { asset: Asset; workspaceId: string }) {
  const access = useAssetAccessUrl(workspaceId, asset.id, "thumbnail");
  const when = new Date(asset.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
  return (
    <Link href="/assets" className={styles.case}>
      {access.data?.url ? <img src={access.data.url} alt={asset.original_filename} loading="lazy" decoding="async" /> : <span className={styles.casePlaceholder} />}
      <div className={styles.caseFoot}><small>{when}</small><span>查看</span></div>
    </Link>
  );
}

function RecentWorks({ workspaceId }: { workspaceId: string }) {
  const recent = useQuery({
    queryKey: ["aurora-home-recent", workspaceId],
    queryFn: async ({ signal }) => unwrapApiResponse(await apiClient.GET("/api/v1/workspaces/{workspace_id}/assets", {
      params: { path: { workspace_id: workspaceId }, query: { origin_kind: "generated", media_kind: "image", limit: 6 } },
      signal,
    })),
    staleTime: 30_000,
  });
  const items = recent.data?.items ?? [];
  if (recent.isSuccess && !items.length) return null;
  return (
    <section className={styles.section} aria-labelledby="aurora-recent">
      <div className={styles.sectionHead}><h2 id="aurora-recent">我的最近作品</h2><Link href="/assets">全部作品<AuroraIcon name="right" size={18} /></Link></div>
      <div className={styles.cases}>
        {recent.isPending
          ? Array.from({ length: 6 }, (_, index) => <span key={index} className={`${styles.case} ${styles.caseLoading}`} />)
          : items.map(asset => <RecentWork key={asset.id} asset={asset} workspaceId={workspaceId} />)}
      </div>
    </section>
  );
}

function CaseGallery() {
  const [category, setCategory] = useState<Category>("推荐");
  const visible = CASES.filter(item => item.tags.includes(category)).slice(0, 6);
  return (
    <section className={styles.section} aria-labelledby="aurora-cases">
      <div className={styles.sectionHead}><h2 id="aurora-cases">看看大家在做什么</h2><Link href="/inspiration">更多案例<AuroraIcon name="right" size={18} /></Link></div>
      <div className={styles.tabs} role="group" aria-label="案例分类">
        {CATEGORIES.map(item => <button key={item} type="button" aria-pressed={category === item} onClick={() => setCategory(item)}>{item}</button>)}
      </div>
      <div className={styles.cases}>
        {visible.map(item => (
          <Link key={item.image} href={route(item.feature)} className={styles.case}>
            <img src={img(item.image)} alt={item.title} loading="lazy" decoding="async" data-contain={item.contain || undefined} />
            <span className={styles.caseBadge}>{item.label}</span>
            <div className={styles.caseFoot}><b>{item.title}</b><span>做同款</span></div>
          </Link>
        ))}
      </div>
    </section>
  );
}

/** 价格：价目来自 lib/pricing-catalog.ts（与后端价目逐项对照），未登录也能看。
    定价 v2：只摆 3 张会员卡 + 月付/季付/年付切换（默认季付）；积分包放在下面一行。 */
const PERIODS = [
  { months: 1, label: "月付", unit: "月", save: "" },
  { months: 3, label: "季付", unit: "季", save: "省 5%" },
  { months: 12, label: "年付", unit: "年", save: "省 20%" },
] as const;
type Period = (typeof PERIODS)[number];
const PLAN_FOR: Record<string, string> = { light: "偶尔上新的个人店主", pro: "持续上新的商家", team: "多店铺、高频上新" };
/** 每月积分能做多少（三选一，口径见 OUTPUT_ESTIMATES） */
const roughly = (credits: number) => "每月可做 " + OUTPUT_ESTIMATES.map(item => `${formatCredits(outputCount(credits, item.credits))} ${item.unit}${/^\d/.test(item.label) ? " " : ""}${item.label}`).join("，或 ");

function planPrice(plan: (typeof MEMBERSHIP_PLANS)[number], period: Period) {
  return period.months === 1 ? plan.monthlyFen : period.months === 3 ? plan.quarterlyFen : plan.annualFen;
}

function Pricing() {
  const [period, setPeriod] = useState<Period>(PERIODS[1]);
  return (
    <section className={styles.section} id="pricing" aria-labelledby="aurora-pricing">
      <div className={styles.sectionHead}><h2 id="aurora-pricing">价格</h2><span className={styles.sectionMeta}>新用户注册送 {WELCOME_CREDITS} 积分（{WELCOME_CREDITS_VALIDITY_DAYS} 天有效）· 生成失败不扣积分</span></div>
      <div className={styles.periods} role="group" aria-label="付费周期">
        {PERIODS.map(item => <button key={item.months} type="button" aria-pressed={item.months === period.months} onClick={() => setPeriod(item)}>{item.label}{item.save && <small>{item.save}</small>}</button>)}
      </div>
      <div className={styles.plans}>
        {MEMBERSHIP_PLANS.map(plan => {
          const fen = planPrice(plan, period);
          const pro = plan.id === "pro";
          return (
            <div key={plan.id} className={styles.plan} data-pro={pro || undefined}>
              <h3>{plan.name}{pro && <em className={styles.planTag}>推荐</em>}</h3>
              <p className={styles.planFor}>{PLAN_FOR[plan.id]}</p>
              <p className={styles.planPrice}><b>¥{yuan(fen)}</b> / {period.unit}</p>
              <p className={styles.planNote}>{period.months > 1 ? `折合 ¥${yuan(Math.round(fen / period.months))} / 月` : `季付 ¥${yuan(plan.quarterlyFen)}，更划算`}</p>
              <ul>
                <li><AuroraIcon name="check" size={16} />每月 {formatCredits(plan.monthlyCredits)} 创作积分</li>
                <li><AuroraIcon name="check" size={16} />{roughly(plan.monthlyCredits)}</li>
                <li><AuroraIcon name="check" size={16} />首次开通，首月多送 {FIRST_MEMBERSHIP_BONUS_PERCENT}%</li>
                <li><AuroraIcon name="check" size={16} />全部图片与视频工具，到期不自动扣款</li>
              </ul>
              <Link href="/account#membership" className={styles.planCta}>开通{plan.name}</Link>
            </div>
          );
        })}
      </div>
      <div className={styles.packs}>
        <div><b>只想按需补充？</b><span>积分包到账后 {CREDIT_PACKS[0].validityMonths} 个月内有效；同样的钱，会员积分更多</span></div>
        <ul>{CREDIT_PACKS.map(pack => <li key={pack.id}><span>{pack.name}</span><b>¥{yuan(pack.amountFen)}</b><small>{formatCredits(pack.credits)} 积分</small></li>)}</ul>
        <Link href="/account#membership" className={styles.packCta}>购买积分包</Link>
      </div>
    </section>
  );
}

/** 首页（C 形态）：标题 → 独占一行的输入框 → 三张功能卡 → 常用工具 → 案例/最近作品 → 数据条 → 页脚。规范见 design/DESIGN.md。 */
export function AuroraHome() {
  const { workspace } = useWorkspace();
  // 问候语按访客本地时间算；服务端渲染时先不出问候，避免水合不一致
  const hello = useSyncExternalStore(noopSubscribe, greeting, () => null);
  return (
    <div className={styles.page}>
      <section className={styles.hero}>
        <h1>{workspace ? `${hello ?? "你好"}，今天想做什么图？` : "让好商品，一眼出彩"}</h1>
        {!workspace && <p>上传一张商品图，说一句想要的画面，几十秒出主图、详情页、场景图</p>}
      </section>
      <Composer />
      <section className={styles.features} aria-label="推荐玩法">
        {FEATURES.map(item => (
          <Link key={item.title} href={item.href} className={styles.feature}>
            <b>{item.title}{item.hot && <em className={styles.hot}>热门</em>}</b>
            <span>{item.text}</span>
            <span className={styles.featureArrow}><AuroraIcon name="right" size={20} /></span>
            <span className={styles.featurePhoto}>
              <img src={img(item.image)} alt="" style={item.position ? { objectPosition: item.position } : undefined} />
              {item.before && <span className={styles.before}><img src={img(item.image)} alt="" /><i>原图</i></span>}
            </span>
          </Link>
        ))}
      </section>
      <section className={styles.section} id="ai-toolbox" aria-labelledby="aurora-tools">
        <div className={styles.sectionHead}><h2 id="aurora-tools">常用工具</h2><Link href="/tools">全部 {FEATURE_REGISTRY.length} 个工具<AuroraIcon name="right" size={18} /></Link></div>
        <div className={styles.tools}>
          {TOOLS.map(tool => (
            <Link key={tool.id} href={route(tool.id)} className={styles.tool}>
              <span className={styles.toolIcon}><AuroraIcon name={tool.icon} /></span>
              <span><b>{tool.name}</b><small>{tool.text}</small></span>
            </Link>
          ))}
        </div>
      </section>
      {workspace ? <RecentWorks workspaceId={workspace.id} /> : <CaseGallery />}
      {!workspace && <Pricing />}
      {!workspace && (
        <div className={styles.proof}>
          <div><b>{FEATURE_REGISTRY.length} 项</b>AI 出图工具</div>
          <div><b>10+ 个</b>国内外电商平台</div>
          <div><b>国内 + 跨境</b>两套平台规范</div>
          <div><b>图片 + 视频</b>一个工作台做完</div>
        </div>
      )}
      <footer className={styles.footer}>
        <nav aria-label="页脚"><Link href="/help">帮助与客服</Link><Link href="/legal/terms">用户协议</Link><Link href="/legal/privacy">隐私政策</Link></nav>
        <SiteFilingLine />
      </footer>
    </div>
  );
}
