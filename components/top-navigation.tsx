"use client";

import { RewardsNavigation } from "./rewards-navigation";
import { usePublicGrowth, useRewards } from "@/features/billing/api/rewards";
import { PrimaryNavigationLink } from "./primary-navigation-link";
import { useVideoStudioAccess } from "@/features/video-studio/access";
import styles from "./top-navigation.module.css";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import type { ReactNode, RefObject } from "react";
import { ChevronDown } from "lucide-react";
import { Menu } from "@/components/aurora/filled-icons";
import { AuroraIcon } from "./aurora/aurora-icon";
import { WELCOME_CREDITS } from "@/lib/pricing-catalog";
import { useCreationSummary } from "@/features/jobs/api/creation-summary";
import { AccountStatusMenu } from "./account-status-menu";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { getFeatureByRoute } from "@/lib/feature-registry";
import { useBodyScrollLock } from "@/lib/hooks/use-body-scroll-lock";
import {
  AI_NAVIGATION_MENUS,
  ALL_TOOLS_MENU,
  MOBILE_PRIMARY_NAVIGATION_LINKS,
  PRIMARY_NAVIGATION_LINKS,
  type NavigationMenuDefinition,
} from "@/lib/navigation-registry";
import { BrandMark } from "./brand-mark";
import { loginHref } from "@/lib/auth/return-to";
import { AnnouncementBanner } from "./announcement-banner";
import {
  MobileNavigationMenu,
  NavigationMegaMenu,
} from "./navigation-mega-menu";

type OpenMenu = NavigationMenuDefinition["key"] | "mobile" | "account" | null;

function menuContainsFeature(menu: NavigationMenuDefinition, featureId: string | undefined) {
  return menu.groups.some((group) =>
    group.items.some((item) => item.featureId === featureId),
  );
}

export function TopNavigation({
  onOpenTasks,
  onOpenSidebar,
  showMenu = true,
  taskOpen,
  taskTriggerRef,
  lead,
}: {
  /** 顶栏左侧换成别的内容（视频工作台放面包屑），不传就显示品牌字标。 */
  lead?: ReactNode;
  onOpenTasks: () => void;
  onOpenSidebar: () => void;
  showMenu?: boolean;
  compactAccountActions?: boolean;
  taskOpen: boolean;
  taskTriggerRef: RefObject<HTMLButtonElement | null>;
}) {
  const pathname = usePathname();
  const publicGrowth = usePublicGrowth();
  const videoStudioAllowed = useVideoStudioAccess();
  const isHome = pathname === "/";
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => {
    if (!isHome) return;
    let frame = 0;
    const update = () => { frame = 0; setScrolled(window.scrollY > 32); };
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(update); };
    update();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => { window.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); };
  }, [isHome]);
  const currentFeature = getFeatureByRoute(pathname);
  const { workspace } = useWorkspace();
  const summary = useCreationSummary(workspace?.id);
  const [openMenu, setOpenMenu] = useState<OpenMenu>(null);
  const desktopNavigationRef = useRef<HTMLElement>(null);
  const mobileTriggerRef = useRef<HTMLButtonElement>(null);
  const mobilePanelRef = useRef<HTMLDivElement>(null);
  const activeCount = summary.data?.active ?? 0;
  const errorCount = summary.data?.needs_attention ?? 0;
  const taskStateClass = activeCount ? "is-active" : errorCount ? styles.taskNotice : "";
  const taskLabel = "任务中心";
  const taskAriaLabel = activeCount
    ? `打开任务中心，${activeCount} 个进行中任务`
    : errorCount ? `打开任务中心，${errorCount} 项任务可查看详情` : "打开任务中心";

  useEffect(() => {
    if (!openMenu) {
      return;
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpenMenu(null);
      }
    };
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (
        !desktopNavigationRef.current?.contains(target) &&
        !mobileTriggerRef.current?.contains(target) &&
        !mobilePanelRef.current?.contains(target)
      ) {
        setOpenMenu(null);
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    document.addEventListener("pointerdown", handlePointerDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("pointerdown", handlePointerDown);
    };
  }, [openMenu]);

  useBodyScrollLock(openMenu === "mobile");

  const renderMegaMenu = (menu: NavigationMenuDefinition) => (
    <NavigationMegaMenu
      key={menu.key}
      definition={menu}
      activeFeatureId={currentFeature?.id}
      active={
        pathname === menu.href ||
        (menu.href === "/tools" && pathname.startsWith("/tools/")) ||
        (menuContainsFeature(menu, currentFeature?.id) &&
          !PRIMARY_NAVIGATION_LINKS.some(item => item.href === pathname))
      }
      open={openMenu === menu.key}
      onClose={() => setOpenMenu(null)}
      onToggle={() => setOpenMenu((current) => (current === menu.key ? null : menu.key))}
    />
  );

  const rewards = useRewards(workspace?.id);
  const bannerVisible = workspace
    ? rewards.data?.welcome_claimed || rewards.data?.checkin_enabled || rewards.data?.referral_enabled
    : publicGrowth.data?.welcome_enabled;
  const checkinVisible = workspace
    ? rewards.data?.checkin_enabled
    : publicGrowth.data?.checkin_enabled;
  return (
    <header data-rewards-navigation={checkinVisible || undefined} className={`top-nav ${styles.header}`} data-lead={lead ? "" : undefined} data-transparent={isHome && !scrolled && !bannerVisible || undefined}>
      <div className="top-nav__inner">
        {showMenu && (
          <button
            className="icon-button mobile-menu"
            onClick={onOpenSidebar}
            aria-label="打开功能侧栏"
          >
            <Menu size={20} />
          </button>
        )}
        {lead ?? <Link href="/" className="top-nav__brand" aria-label="返回首页">
          <BrandMark />
        </Link>}
        <nav ref={desktopNavigationRef} className="main-nav" aria-label="主导航">
          {PRIMARY_NAVIGATION_LINKS.slice(0, 5).map((item) => (
            <PrimaryNavigationLink key={item.href} href={item.href} label={item.label}
              active={pathname === item.href || pathname.startsWith(`${item.href}/`)} />
          ))}
          {renderMegaMenu(ALL_TOOLS_MENU)}
          {videoStudioAllowed && <a href="/video" target="_blank" rel="noopener noreferrer" className={styles.videoEntry}>视频创作</a>}
        </nav>
        <button
          ref={mobileTriggerRef}
          type="button"
          className="mobile-tool-entry"
          onClick={() => setOpenMenu((current) => (current === "mobile" ? null : "mobile"))}
          aria-label="打开主导航"
          aria-controls="mobile-primary-navigation"
          aria-expanded={openMenu === "mobile"}
        >
          <Menu size={15} />
          <span>导航</span>
          <ChevronDown
            className="mobile-tool-entry__chevron"
            size={13}
            style={{ transform: openMenu === "mobile" ? "rotate(180deg)" : undefined }}
          />
        </button>
        <MobileNavigationMenu
          open={openMenu === "mobile"}
          menus={AI_NAVIGATION_MENUS}
          onClose={() => setOpenMenu(null)}
          panelRef={mobilePanelRef}
          primaryLinks={videoStudioAllowed ? [...MOBILE_PRIMARY_NAVIGATION_LINKS, { label: "视频创作", href: "/video" }] : MOBILE_PRIMARY_NAVIGATION_LINKS}
          pathname={pathname}
        />
        <div className="top-nav__actions">
          {!workspace && publicGrowth.data?.welcome_enabled && <Link href="/auth/register" className="aurora-badge"><AuroraIcon name="gift" size={18} /><span className="aurora-hide-m">新人</span>送 {WELCOME_CREDITS} 积分</Link>}
          <RewardsNavigation />
          <AnnouncementBanner />
          <button ref={taskTriggerRef} className={`task-trigger ${taskStateClass}`} onClick={() => workspace ? onOpenTasks() : window.location.assign(loginHref("/jobs"))} aria-label={taskAriaLabel} aria-controls="task-drawer" aria-expanded={taskOpen} aria-haspopup="dialog">
            <AuroraIcon name="list" size={18} /><span>{taskLabel}</span>{activeCount || errorCount ? <i>{activeCount || errorCount}</i> : null}
          </button>
          {workspace ? <AccountStatusMenu /> : <Link href={loginHref(pathname)} className="user-menu">登录<span className="aurora-hide-m"> / 注册</span></Link>}
        </div>
      </div>
    </header>
  );
}
