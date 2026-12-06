"use client";

import Link from "next/link";
import { useLayoutEffect, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import { LoaderCircle } from "lucide-react";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { canvasTargetFromQuery } from "@/features/canvas/api";
import { MODULE_TITLES, useEcomModule } from "@/features/ecom-video/modules";
import { VideoShell, VideoStatus } from "@/components/video-shell/video-shell";
import shell from "@/components/video-shell/video-shell.module.css";
import { CanvasList } from "./canvas-list";
import { CanvasEditor } from "./canvas-editor";

/** 画布编辑器是满屏工作区，自带浅色主题：全站主题层据 data-video-studio 跳过它（列表页在视频外壳里，不跳过）。 */
function StandaloneEditor({ children }: { children: ReactNode }) {
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-video-studio", "");
    return () => root.removeAttribute("data-video-studio");
  }, []);
  return <>{children}</>;
}

export function CanvasGate() {
  const grant = useVideoStudioGrantState();
  const { workspace } = useWorkspace();
  const query = useSearchParams();
  const access = useEcomModule(grant.userId ? workspace?.id : undefined, "canvas");
  const target = canvasTargetFromQuery(new URLSearchParams(query.toString()));
  const status = (node: ReactNode) => <VideoShell><VideoStatus>{node}</VideoStatus></VideoShell>;
  const spinner = <LoaderCircle size={22} className={shell.spin} />;
  if (grant.status === "denied" || grant.status === "revoked") return status(<><p>页面暂不可用</p><Link href="/" className={shell.statusButton}>返回首页</Link></>);
  if (grant.status === "error") return status(<button type="button" className={shell.statusButton} onClick={grant.retry}>连接中断，重新检查</button>);
  if (!grant.userId || !workspace || access.state === "loading") return status(spinner);
  if (access.state === "error") return status(<button type="button" className={shell.statusButton} onClick={access.retry}>连接中断，重新检查</button>);
  // 没开放：直接输地址进来也只显示即将上线
  if (access.state === "soon") return status(<><p>{MODULE_TITLES.canvas}即将上线</p><Link href="/ecom-video" className={shell.statusButton}>返回电商视频</Link></>);
  const key = `${grant.userId}:${workspace.id}`;
  return target
    // 编辑页的 key 不带画布 id：新建后地址栏会换成 ?open=<id>，不能因此重载画布
    ? <StandaloneEditor><CanvasEditor key={`${key}:editor`} workspaceId={workspace.id} target={target} /></StandaloneEditor>
    : <VideoShell><CanvasList key={key} workspaceId={workspace.id} /></VideoShell>;
}
