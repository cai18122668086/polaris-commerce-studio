"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { ArrowLeft, History } from "@/components/aurora/filled-icons";
import { analysisBusy, failureText, referenceApi } from "@/features/ecom-reference/api";
import { replicaHistoryPath, REPLICA_HOME, type ReferenceTarget } from "@/features/video-replica/routes";
import { AnalysisView } from "./analysis-view";
import { ProjectView } from "./project-view";
import { HistoryPanel, type HistoryTab } from "./side-panels";
import styles from "./ecom-reference.module.css";

export function ReferenceStudio({ userId, workspaceId, target }: { userId: string; workspaceId: string; target: ReferenceTarget }) {
  const api = useMemo(() => referenceApi(workspaceId), [workspaceId]);
  const router = useRouter();
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<HistoryTab>(target.kind === "project" ? "projects" : "analyses");
  const [drawer, setDrawer] = useState(false);
  const scope = useMemo(() => ["legacy-reference", userId, workspaceId], [userId, workspaceId]);

  const catalog = useQuery({
    queryKey: [...scope, "catalog"],
    queryFn: api.catalog,
  });
  const record = useQuery({
    queryKey: [...scope, target.kind, target.id],
    enabled: catalog.data?.enabled === true,
    queryFn: async () => target.kind === "project"
      ? { kind: "project" as const, value: await api.project(target.id) }
      : { kind: "analysis" as const, value: await api.analysis(target.id) },
  });
  const historyKey = useMemo(() => [...scope, "history"], [scope]);
  const history = useQuery({
    queryKey: historyKey,
    enabled: drawer && catalog.data?.enabled === true,
    queryFn: async () => {
      const [projects, analyses] = await Promise.all([api.projects(), api.analyses()]);
      return { projects, analyses };
    },
    refetchInterval: query => {
      const data = query.state.data;
      const running = data?.analyses.some(analysisBusy) || data?.projects.some(
        item => item.plan_status === "planning" || item.final_status === "running",
      );
      return drawer && running ? 6000 : false;
    },
  });
  const refreshLists = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: historyKey, exact: true });
  }, [historyKey, queryClient]);
  const openRecord = (kind: ReferenceTarget["kind"], id: string) => {
    setDrawer(false);
    if (kind === target.kind && id === target.id) return;
    router.push(replicaHistoryPath({ kind, id }));
  };
  const error = catalog.error ?? record.error;

  return <main className={`${styles.page} ${styles.app}`}>
    <header className={styles.top}>
      <Link href={REPLICA_HOME} className={styles.linkButton}><ArrowLeft size={15} />返回视频复刻</Link>
      <strong>历史复刻记录</strong>
      {catalog.data?.enabled
        ? <button type="button" className={styles.linkButton} aria-expanded={drawer} onClick={() => setDrawer(value => !value)}>
          <History size={15} />历史记录</button>
        : <span />}
    </header>
    {error && <div className={styles.pageRetry} role="alert">
      <p>{failureText(error)}</p>
      <button type="button" className={styles.secondary}
        onClick={() => void (catalog.error ? catalog.refetch() : record.refetch())}>重新加载</button>
    </div>}
    {!error && (catalog.isPending || (catalog.data?.enabled && record.isPending)) &&
      <div className={styles.loading} role="status" aria-label="正在读取历史记录"><LoaderCircle size={22} className={styles.spin} /></div>}
    {catalog.data?.enabled === false && <div className={styles.loading}><p>历史复刻记录暂不可用。</p></div>}
    {catalog.data?.enabled && <>
      {record.data?.kind === "project" && <ProjectView initial={record.data.value} api={api}
        onChanged={refreshLists} paused={!catalog.data.generate_enabled} />}
      {record.data?.kind === "analysis" && <AnalysisView initial={record.data.value} api={api} onChanged={refreshLists} />}
      <HistoryPanel api={api} projects={history.data?.projects ?? []} analyses={history.data?.analyses ?? []}
        loaded={!history.isPending} failed={history.isError} open={drawer} tab={tab} onTab={setTab}
        onClose={() => setDrawer(false)} onChanged={refreshLists}
        onOpenProject={id => openRecord("project", id)} onOpenAnalysis={id => openRecord("analysis", id)} />
    </>}
  </main>;
}
