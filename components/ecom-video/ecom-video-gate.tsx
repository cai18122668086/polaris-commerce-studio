"use client";

import Link from "next/link";
import { withBasePath } from "@/lib/base-path";
import { useLayoutEffect, type ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import { ArrowRight } from "@/components/aurora/filled-icons";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { useEcomModule } from "@/features/ecom-video/modules";
import { EcomVideoStudio } from "./ecom-video-studio";
import styles from "./ecom-video.module.css";

/** 与视频创作同一道权限闸门；页面自带浅色主题，全站主题层据 data-video-studio 跳过本页。 */
function useStandalonePage() {
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-video-studio", "");
    return () => root.removeAttribute("data-video-studio");
  }, []);
}

function Status({ children }: { children: ReactNode }) {
  return <main className={styles.page}><div className={styles.loading}>{children}</div></main>;
}

function useGate() {
  useStandalonePage();
  const grant = useVideoStudioGrantState();
  const { workspace } = useWorkspace();
  if (grant.status === "denied" || grant.status === "revoked") return { node: <Status><div><p>页面暂不可用</p><Link href="/" className={styles.linkButton}>返回首页</Link></div></Status> };
  if (grant.status === "error") return { node: <Status><button type="button" className={styles.secondary} onClick={grant.retry}>连接中断，重新检查</button></Status> };
  if (!grant.userId || !workspace) return { node: <Status><LoaderCircle size={22} className={styles.spin} /></Status> };
  return { userId: grant.userId, workspaceId: workspace.id };
}

export function EcomVideoGate() {
  const gate = useGate();
  if (gate.node) return gate.node;
  return <EcomVideoStudio key={`${gate.userId}:${gate.workspaceId}`} workspaceId={gate.workspaceId!} />;
}

export function VideoHubGate() {
  const gate = useGate();
  if (gate.node) return gate.node;
  return <VideoHub workspaceId={gate.workspaceId!} />;
}


const CANVAS_POINT = "无限画布：连节点搭流程，自己选模型";

const BOARDS = [
  { href: "/video-studio", image: "/brand/ev-talk.webp", tag: "数字人出镜 · 口播", title: "数字人口播视频", points: ["写爆款文案，或导入自己的稿子", "选数字人形象和声音，生成口播", "自动剪辑、配字幕和封面，出成片"], enter: "进入口播创作" },
  { href: "/ecom-video", image: "/brand/ev-hand.webp", tag: "商品出镜 · 画面", title: "电商视频生成", points: ["手持讲解、口播带货、穿搭上身：给商品图和卖点，出带配音和字幕的成片", "自由创作：一张图加一句描述，出一段视频", CANVAS_POINT], enter: "进入电商视频" },
];

function VideoHub({ workspaceId }: { workspaceId: string }) {
  // 无限画布开放了才在介绍里写它
  const canvas = useEcomModule(workspaceId, "canvas").state === "open";
  return <main className={styles.page}>
    <header className={styles.top}><Link href="/" className={styles.linkButton}>返回首页</Link><strong>视频创作</strong><span /></header>
    <section className={styles.hub}>
      <h1>想做哪一种视频</h1>
      <p>两个板块各自独立：口播视频以人和文案为主，电商视频以商品画面为主。</p>
      <div className={styles.hubGrid}>{BOARDS.map(board => <Link key={board.href} href={board.href} className={styles.hubCard}>
        <img className={styles.hubImage} src={withBasePath(board.image)} alt="" loading="lazy" decoding="async" />
        <div><small>{board.tag}</small><h2>{board.title}</h2></div>
        <ul>{board.points.filter(point => point !== CANVAS_POINT || canvas).map(point => <li key={point}>{point}</li>)}</ul>
        <span className={styles.enter}>{board.enter}<ArrowRight size={16} /></span>
      </Link>)}</div>
    </section>
  </main>;
}
