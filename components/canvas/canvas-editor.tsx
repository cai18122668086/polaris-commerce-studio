"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, X } from "@/components/aurora/filled-icons";
import { useCreditAccount } from "@/features/billing/api/credits";
import { CANVAS_LIST_ROUTE, canvasRoute, canvasStudioUrl, type CanvasHostMessage, type CanvasTarget } from "@/features/canvas/api";
import styles from "./canvas.module.css";

const RECHARGE_ROUTE = "/account#credits";

function isHostMessage(data: unknown): data is CanvasHostMessage {
  return typeof data === "object" && data !== null && typeof (data as { type?: unknown }).type === "string"
    && (data as { type: string }).type.startsWith("polaris-canvas:");
}

/** 画布编辑页：整屏 iframe 嵌入 /canvas-studio/，上方一条细栏负责返回、积分和充值提示。 */
export function CanvasEditor({ workspaceId, target }: { workspaceId: string; target: CanvasTarget }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const frame = useRef<HTMLIFrameElement>(null);
  const [src] = useState(() => canvasStudioUrl(workspaceId, target));
  const [opened, setOpened] = useState<{ id: string; title: string } | null>(null);
  const [recharge, setRecharge] = useState<string | null>(null);
  const credits = useCreditAccount(workspaceId);
  const available = credits.data?.available_credits;

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      // 只认同源、且来自本页 iframe 的消息
      if (event.origin !== window.location.origin || event.source !== frame.current?.contentWindow || !isHostMessage(event.data)) return;
      const message = event.data;
      if (message.type === "polaris-canvas:opened") {
        setOpened({ id: message.projectId, title: message.title });
        document.title = `${message.title || "画布"} · 无限画布`;
        // 新建或从模板建好后，地址栏换成这张画布，刷新能回来；不经过路由，避免重载画布
        window.history.replaceState(window.history.state, "", canvasRoute({ kind: "open", id: message.projectId }));
      } else if (message.type === "polaris-canvas:back") {
        router.push(CANVAS_LIST_ROUTE);
      } else if (message.type === "polaris-canvas:recharge") {
        setRecharge(message.message || "积分不足，充值后再生成。");
        void queryClient.invalidateQueries({ queryKey: ["credits", workspaceId] });
      } else if (message.type === "polaris-canvas:credits-changed") {
        void queryClient.invalidateQueries({ queryKey: ["credits", workspaceId] });
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [queryClient, router, workspaceId]);

  // 浏览器前进/后退换到了另一张画布：让 iframe 跟过去
  const wanted = target.kind === "open" ? target.id : null;
  useEffect(() => {
    if (!wanted || !opened || wanted === opened.id || !frame.current) return;
    frame.current.src = canvasStudioUrl(workspaceId, { kind: "open", id: wanted });
  }, [opened, wanted, workspaceId]);

  return <main className={styles.editor}>
    <header className={styles.editorBar}>
      <Link href={CANVAS_LIST_ROUTE} className={styles.linkButton}><ArrowLeft size={15} />我的画布</Link>
      <span className={styles.editorTitle}>{opened?.title || "无限画布"}</span>
      <span className={styles.editorCredits}>
        {typeof available === "number" && <span title="工作区可用积分">积分 {available.toLocaleString("zh-CN")}</span>}
        <a href={RECHARGE_ROUTE} target="_blank" rel="noreferrer" className={styles.linkButton}>充值</a>
      </span>
    </header>
    {recharge && <div className={styles.rechargeBar} role="alert">
      <span>{recharge}</span>
      <a href={RECHARGE_ROUTE} target="_blank" rel="noreferrer" className={styles.inkButton}>去充值</a>
      <span className={styles.hint}>充值页在新窗口打开，画布已自动保存。</span>
      <button type="button" className={styles.iconButton} aria-label="关闭提示" onClick={() => setRecharge(null)}><X size={15} /></button>
    </div>}
    <iframe ref={frame} src={src} title="无限画布" className={styles.frame} allow="clipboard-read; clipboard-write; fullscreen" />
  </main>;
}
