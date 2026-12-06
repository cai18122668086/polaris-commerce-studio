"use client";

import Link from "next/link";
import { LoaderCircle } from "lucide-react";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { VideoShowcase, type ShowcaseAsset } from "@/components/video-replica/video-showcase";
import { VideoShell, VideoStatus } from "@/components/video-shell/video-shell";
import shell from "@/components/video-shell/video-shell.module.css";
import { EcomVideoStudio } from "./ecom-video-studio";

/** 与视频创作同一道权限闸门；外壳（主站侧栏 + 视频二级导航）始终显示，闸门只决定内容区。 */
export function useVideoWorkspaceGate() {
  const grant = useVideoStudioGrantState();
  const { workspace } = useWorkspace();
  if (grant.status === "denied" || grant.status === "revoked") return { node: <VideoStatus><p>页面暂不可用</p><Link href="/" className={shell.statusButton}>返回首页</Link></VideoStatus> };
  if (grant.status === "error") return { node: <VideoStatus><button type="button" className={shell.statusButton} onClick={grant.retry}>连接中断，重新检查</button></VideoStatus> };
  if (!grant.userId || !workspace) return { node: <VideoStatus><LoaderCircle size={22} className={shell.spin} /></VideoStatus> };
  return { userId: grant.userId, workspaceId: workspace.id };
}

export function EcomVideoGate() {
  const gate = useVideoWorkspaceGate();
  return <VideoShell>{gate.node ?? <EcomVideoStudio key={`${gate.userId}:${gate.workspaceId}`} workspaceId={gate.workspaceId!} />}</VideoShell>;
}

export function VideoHubGate({ assets }: { assets: ShowcaseAsset[] }) {
  const gate = useVideoWorkspaceGate();
  return <VideoShell>{gate.node ?? <VideoShowcase assets={assets} />}</VideoShell>;
}
