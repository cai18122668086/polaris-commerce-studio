"use client";

import Link from "next/link";
import { useLayoutEffect, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import { LoaderCircle } from "lucide-react";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { canvasTargetFromQuery } from "@/features/canvas/api";
import { CanvasList } from "./canvas-list";
import { CanvasEditor } from "./canvas-editor";
import styles from "./canvas.module.css";

/** 与电商视频同一道权限闸门；页面自带浅色主题，全站主题层据 data-video-studio 跳过本页。 */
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

export function CanvasGate() {
  useStandalonePage();
  const grant = useVideoStudioGrantState();
  const { workspace } = useWorkspace();
  const query = useSearchParams();
  if (grant.status === "denied" || grant.status === "revoked") return <Status><div className={styles.center}><p>页面暂不可用</p><Link href="/" className={styles.linkButton}>返回首页</Link></div></Status>;
  if (grant.status === "error") return <Status><button type="button" className={styles.secondary} onClick={grant.retry}>连接中断，重新检查</button></Status>;
  if (!grant.userId || !workspace) return <Status><LoaderCircle size={22} className={styles.spin} /></Status>;
  const target = canvasTargetFromQuery(new URLSearchParams(query.toString()));
  const key = `${grant.userId}:${workspace.id}`;
  return target
    // 编辑页的 key 不带画布 id：新建后地址栏会换成 ?open=<id>，不能因此重载画布
    ? <CanvasEditor key={`${key}:editor`} workspaceId={workspace.id} target={target} />
    : <CanvasList key={key} workspaceId={workspace.id} />;
}
