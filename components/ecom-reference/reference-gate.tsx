"use client";

import Link from "next/link";
import { useLayoutEffect, type ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import { useVideoStudioGrantState } from "@/features/video-studio/access";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { useEcomModule } from "@/features/ecom-video/modules";
import { REPLICA_HOME, type ReferenceTarget } from "@/features/video-replica/routes";
import { ReferenceStudio } from "./reference-studio";
import styles from "./ecom-reference.module.css";

/** 与电商视频生成同一道权限闸门；页面自带浅色主题，全站主题层据 data-video-studio 跳过本页。 */
function Status({ children }: { children: ReactNode }) {
  return <main className={styles.page}><div className={styles.loading}>{children}</div></main>;
}

export function ReferenceGate({ target }: { target: ReferenceTarget }) {
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-video-studio", "");
    return () => root.removeAttribute("data-video-studio");
  }, []);
  const grant = useVideoStudioGrantState();
  const { workspace } = useWorkspace();
  const access = useEcomModule(grant.userId ? workspace?.id : undefined, "reference");
  if (grant.status === "denied" || grant.status === "revoked") return <Status><div><p>页面暂不可用</p><Link href="/" className={styles.linkButton}>返回首页</Link></div></Status>;
  if (grant.status === "error") return <Status><button type="button" className={styles.secondary} onClick={grant.retry}>连接中断，重新检查</button></Status>;
  if (!grant.userId || !workspace) return <Status><LoaderCircle size={22} className={styles.spin} /></Status>;
  if (access.state === "loading") return <Status><LoaderCircle size={22} className={styles.spin} /></Status>;
  if (access.state === "error") return <Status><button type="button" className={styles.secondary} onClick={access.retry}>连接中断，重新检查</button></Status>;
  if (access.state === "soon") return <Status><div><p>历史复刻记录暂不可用</p><Link href={REPLICA_HOME} className={styles.linkButton}>前往视频复刻</Link></div></Status>;
  return <ReferenceStudio key={`${grant.userId}:${workspace.id}:${target.kind}:${target.id}`}
    userId={grant.userId} workspaceId={workspace.id} target={target} />;
}
