"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { withBasePath } from "@/lib/base-path";
import { useVideoStudioAccess } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { loginHref } from "@/lib/auth/return-to";
import { AuroraIcon } from "./aurora-icon";
import styles from "./aurora-rail.module.css";

type RailItem = { label: string; href: string; icon: string; match: (path: string) => boolean; external?: boolean };

const isVideo = (path: string) => path === "/video" || path.startsWith("/video/") || path.startsWith("/video-studio") || path.startsWith("/ecom-video");
const isTool = (path: string) => path === "/tools" || path.startsWith("/workspace/") || path === "/create" || path === "/style-replica";

/** 左侧图标栏（桌面 88px）+ 手机底部标签栏。顺序按 DESIGN.md：首页、工具、案例、视频、素材、历史，底部客服。 */
export function AuroraRail() {
  const pathname = usePathname();
  const videoAllowed = useVideoStudioAccess();
  const { workspace } = useWorkspace();
  const items: RailItem[] = [
    { label: "首页", href: "/", icon: "home", match: path => path === "/" },
    { label: "工具", href: "/tools", icon: "apps", match: isTool },
    { label: "案例", href: "/inspiration", icon: "masonry", match: path => path.startsWith("/inspiration") },
    // 视频工作台（2026-12-06）并入主站外壳：本页打开，视频首页、电商视频、数字人口播、复刻、画布都算「视频」
    { label: "视频", href: videoAllowed ? "/video" : "/ecom-video", icon: "film", match: isVideo },
    { label: "素材", href: "/assets", icon: "folder", match: path => path.startsWith("/assets") },
    { label: "历史", href: "/jobs", icon: "time", match: path => path.startsWith("/jobs") },
  ];
  const tabs: RailItem[] = [
    items[0], items[1], items[2], items[4],
    { label: "我的", href: workspace ? "/account" : loginHref("/account"), icon: "user", match: path => path.startsWith("/account") },
  ];
  const render = (item: RailItem) => {
    const active = item.match(pathname);
    const body = <><AuroraIcon name={item.icon} /><span>{item.label}</span></>;
    return item.external
      ? <a key={item.label} href={item.href} target="_blank" rel="noopener noreferrer" className={styles.item}>{body}</a>
      : <Link key={item.label} href={item.href} className={styles.item} data-active={active || undefined} aria-current={active ? "page" : undefined}>{body}</Link>;
  };
  return <>
    <nav className={styles.rail} aria-label="主导航">
      <Link href="/" className={styles.logo} aria-label="极光商绘首页">
        <img src={withBasePath("/aurora/mark.svg")} width={44} height={44} alt="" />
      </Link>
      {items.map(render)}
      <span className={styles.gap} />
      {render({ label: "客服", href: "/help", icon: "service", match: path => path.startsWith("/help") })}
    </nav>
    <nav className={styles.tabbar} aria-label="底部导航">{tabs.map(render)}</nav>
  </>;
}
