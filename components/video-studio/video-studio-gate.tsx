"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { reconnectDelay } from "@/features/video-studio/reconnect";
import { CircleHelp, LoaderCircle, WifiOff } from "lucide-react";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { InternalToolsContext } from "@/features/video-studio/internal-tools";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { VideoStudio, type StudioScreen } from "./video-studio";
import { VideoShell } from "@/components/video-shell/video-shell";
import styles from "./video-studio.module.css";
import workflow from "./studio-workflow.module.css";

export function VideoStudioGate({ screen }: { screen: StudioScreen }) {
  // 2026-12-06 视频工作台：页面在主站外壳里，跟全站墨夜极光主题走，不再补熔光暗色、也不再让全站主题层跳过本页。
  const grant = useVideoStudioGrantState();
  const workspaceQuery = useWorkspace();
  const workspace = workspaceQuery.workspace;
  const userId = grant.userId;
  const error = grant.status === "error" || workspaceQuery.workspaceState === "error";
  const waiting = !userId || !workspace;
  // After an API restart the page reconnects by itself (2, 4, 8, 16 s, then every
  // 30 s) and refreshes the studio's data once the connection is back.
  const queryClient = useQueryClient();
  const [attempt, setAttempt] = useState(0);
  const wasDown = useRef(false);
  const retryRef = useRef(() => { grant.retry(); void workspaceQuery.refetch(); });
  useEffect(() => { retryRef.current = () => { grant.retry(); void workspaceQuery.refetch(); }; });
  useEffect(() => {
    if (!error) {
      if (!wasDown.current) return;
      wasDown.current = false;
      void queryClient.invalidateQueries({ queryKey: ["video-studio"] });
      // The next outage starts again from the short delays.
      const reset = setTimeout(() => setAttempt(0), 0);
      return () => clearTimeout(reset);
    }
    wasDown.current = true;
    const timer = setTimeout(() => { setAttempt(value => value + 1); retryRef.current(); }, reconnectDelay(attempt));
    return () => clearTimeout(timer);
  }, [error, attempt, queryClient]);
  const reconnectNote = `正在自动重连${attempt ? `（已重试 ${attempt} 次）` : ""}，也可以手动重新检查。`;
  if (grant.status === "denied" || grant.status === "revoked") return <VideoShell><main className={`${styles.studio} ${styles.statusPage}`}>
    <section className={styles.statusCard}><CircleHelp size={32} /><h1>页面暂不可用</h1><p>请返回首页继续使用。</p><Link className={styles.primaryButton} href="/">返回首页</Link></section>
  </main></VideoShell>;
  return <VideoShell>
    {waiting && <main className={`${styles.studio} ${styles.statusPage}`} aria-busy={!error}>
      <section className={styles.statusCard}>{error ? <WifiOff size={32} /> : <LoaderCircle className={workflow.spin} size={32} />}<h1>{error ? "连接暂时未能恢复" : "正在准备视频空间"}</h1>
      <p>{error ? `连接暂时中断，已保存内容保留。${reconnectNote}` : "正在载入你的创作工作区，请稍候。"}</p>
      {error && <button type="button" className={styles.primaryButton} onClick={() => { grant.retry(); void workspaceQuery.refetch(); }}>重新检查</button>}
      {workspaceQuery.workspaceState === "empty" && <Link className={styles.outlineButton} href="/account">查看工作区</Link>}</section>
    </main>}
    {!waiting && error && <div role="alert" className={styles.connectionNotice}>
      <WifiOff size={15} />连接暂时中断，已载入的内容仍保留。{reconnectNote}<button type="button" className={styles.textButton} onClick={() => { grant.retry(); void workspaceQuery.refetch(); }}>重新检查</button>
    </div>}
    {userId && workspace && <div>
      <InternalToolsContext.Provider value={grant.internalTools === true}>
        <VideoStudio key={`${userId}:${workspace.id}`} screen={screen} userId={userId} workspaceId={workspace.id} />
      </InternalToolsContext.Provider>
    </div>}
  </VideoShell>;
}
