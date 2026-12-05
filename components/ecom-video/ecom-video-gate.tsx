"use client";

import Link from "next/link";
import { useLayoutEffect, type ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { VideoShowcase, type ShowcaseAsset } from "@/components/video-replica/video-showcase";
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

export function useVideoWorkspaceGate() {
  useStandalonePage();
  const grant = useVideoStudioGrantState();
  const { workspace } = useWorkspace();
  if (grant.status === "denied" || grant.status === "revoked") return { node: <Status><div><p>页面暂不可用</p><Link href="/" className={styles.linkButton}>返回首页</Link></div></Status> };
  if (grant.status === "error") return { node: <Status><button type="button" className={styles.secondary} onClick={grant.retry}>连接中断，重新检查</button></Status> };
  if (!grant.userId || !workspace) return { node: <Status><LoaderCircle size={22} className={styles.spin} /></Status> };
  return { userId: grant.userId, workspaceId: workspace.id };
}

export function EcomVideoGate() {
  const gate = useVideoWorkspaceGate();
  if (gate.node) return gate.node;
  return <EcomVideoStudio key={`${gate.userId}:${gate.workspaceId}`} workspaceId={gate.workspaceId!} />;
}

export function VideoHubGate({ assets }: { assets: ShowcaseAsset[] }) {
  const gate = useVideoWorkspaceGate();
  if (gate.node) return gate.node;
  return <VideoShowcase assets={assets} />;
}
