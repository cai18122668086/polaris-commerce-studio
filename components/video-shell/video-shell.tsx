"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useSyncExternalStore, type MouseEvent, type ReactNode } from "react";
import { AppShell } from "@/components/app-shell";
import { AuroraIcon } from "@/components/aurora/aurora-icon";
import styles from "./video-shell.module.css";

/**
 * 视频工作台外壳（2026-12-06，design/DESIGN.md「视频工作台」）：主站外壳（左侧图标栏 + 顶栏）里多一列视频二级导航。
 * 视频首页、电商视频、数字人口播、视频复刻、无限画布都用它，不再各自带顶栏和侧栏。
 */
export type VideoNavKey = "home" | "desk" | "koubo" | "wear" | "dh" | "edit" | "replica" | "free" | "canvas" | "works" | "avatars" | "voices" | "library";

type NavItem = { key: VideoNavKey; label: string; icon: string; href: string; badge?: string };
export const VIDEO_NAV: { label?: string; items: NavItem[] }[] = [
  { items: [{ key: "home", label: "视频首页", icon: "film", href: "/video" }] },
  { label: "电商视频", items: [
    { key: "desk", label: "桌拍带货", icon: "bag", href: "/ecom-video?f=desk", badge: "热门" },
    { key: "koubo", label: "口播带货", icon: "mic", href: "/ecom-video?f=koubo" },
    { key: "wear", label: "穿搭上身", icon: "shirt", href: "/ecom-video?f=wear" },
  ] },
  { label: "更多创作", items: [
    { key: "dh", label: "数字人口播", icon: "robot", href: "/video-studio" },
    // 2026-12-12：剪辑单独成一个入口（原来只能从数字人口播的第三步进），直接上传自己的视频来剪。
    { key: "edit", label: "视频剪辑", icon: "clapper", href: "/video-studio/editing?from=nav" },
    { key: "replica", label: "视频复刻", icon: "redo", href: "/video/replica", badge: "新" },
    { key: "free", label: "自由创作", icon: "magic", href: "/ecom-video?f=free" },
    { key: "canvas", label: "无限画布", icon: "node", href: "/ecom-video/canvas" },
  ] },
  { label: "我的", items: [{ key: "works", label: "我的作品", icon: "grid", href: "/video-studio/works" }] },
  { label: "素材", items: [
    { key: "avatars", label: "形象", icon: "user", href: "/video-studio/avatars" },
    { key: "voices", label: "声音", icon: "service", href: "/video-studio/voices" },
    { key: "library", label: "文案库", icon: "book", href: "/video-studio/library" },
  ] },
];

/** 页面内切换：电商视频和数字人口播在本页切功能（不整页刷新），由页面登记处理函数。返回 true 表示已处理。 */
type NavHandler = (key: VideoNavKey) => boolean;
type NavState = { active?: VideoNavKey; handler?: NavHandler; sub?: string };
let state: NavState = {};
const listeners = new Set<() => void>();
const emit = () => listeners.forEach(listener => listener());
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const snapshot = () => state;
const serverSnapshot = () => state;

/** 页面告诉外壳：当前高亮哪一项、点导航时能不能在本页切换；sub 是面包屑最后一级（如数字人口播的「文案」）。 */
export function useVideoNav(active: VideoNavKey | undefined, handler?: NavHandler, sub?: string) {
  useEffect(() => {
    state = { active, handler, sub };
    emit();
  }, [active, handler, sub]);
  useEffect(() => () => { state = {}; emit(); }, []);
}

function fallbackActive(pathname: string): VideoNavKey | undefined {
  if (pathname === "/video") return "home";
  if (pathname.startsWith("/video/replica")) return "replica";
  if (pathname.startsWith("/ecom-video/canvas")) return "canvas";
  if (pathname.startsWith("/ecom-video")) return "desk";
  const screen = pathname.match(/^\/video-studio\/?([a-z]*)/)?.[1];
  if (screen === undefined) return undefined;
  if (screen === "works" || screen === "avatars" || screen === "voices" || screen === "library") return screen;
  if (screen === "editing") return "edit";
  return "dh";
}

const NAV_ITEMS = VIDEO_NAV.flatMap(group => group.items);
function useActiveNav() {
  const pathname = usePathname();
  const nav = useSyncExternalStore(subscribe, snapshot, serverSnapshot);
  return { nav, active: nav.active ?? fallbackActive(pathname) };
}

/** 顶栏左侧的面包屑：视频 › 当前功能 › 当前步骤。左边和二级导航对齐；手机上只显示最后一级。 */
export function VideoCrumb() {
  const { nav, active } = useActiveNav();
  const item = active && active !== "home" ? NAV_ITEMS.find(entry => entry.key === active) : undefined;
  const parts: { label: string; href?: string }[] = [{ label: "视频", href: "/video" }];
  if (item) parts.push({ label: item.label, href: item.href });
  if (item && nav.sub) parts.push({ label: nav.sub });
  return <nav className={styles.crumb} aria-label="当前位置">
    {parts.map((part, index) => {
      const last = index === parts.length - 1;
      return <span key={part.label} className={styles.crumbPart} data-last={last || undefined}>
        {index > 0 && <AuroraIcon name="right" size={16} />}
        {last || !part.href ? <b aria-current={last ? "page" : undefined}>{part.label}</b> : <Link href={part.href}>{part.label}</Link>}
      </span>;
    })}
  </nav>;
}

export function VideoNav() {
  const { nav, active } = useActiveNav();
  const onClick = (event: MouseEvent<HTMLAnchorElement>, key: VideoNavKey) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    if (nav.handler?.(key)) event.preventDefault();
  };
  return <nav className={styles.nav} aria-label="视频创作">
    {VIDEO_NAV.map((group, index) => <div key={group.label ?? index} className={styles.group}>
      {group.label && <span className={styles.groupLabel}>{group.label}</span>}
      {group.items.map(item => <Link key={item.key} href={item.href} className={styles.item}
        aria-current={active === item.key ? "page" : undefined} onClick={event => onClick(event, item.key)}>
        <AuroraIcon name={item.icon} size={20} /><span>{item.label}</span>
        {item.badge && <em className={styles.badge}>{item.badge}</em>}
      </Link>)}
    </div>)}
  </nav>;
}

export function VideoShell({ children }: { children: ReactNode }) {
  return <AppShell topLead={<VideoCrumb />}>
    <div className={styles.layout}>
      <VideoNav />
      <div className={styles.body}>{children}</div>
    </div>
  </AppShell>;
}

/** 载入中、没有权限、连接中断时外壳照常显示，只有内容区换成这一块。 */
export function VideoStatus({ children }: { children: ReactNode }) {
  return <div className={styles.status}>{children}</div>;
}
