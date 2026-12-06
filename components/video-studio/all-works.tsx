"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { CoverCard, CoverEmpty, CoverGrid, PageBar, VideoSection, type CoverTone } from "@/components/video-shell/video-parts";
import { ecomVideoApi } from "@/features/ecom-video/api";
import { cardStatus } from "@/features/ecom-video/rules";
import { isReplicaRunning, replicaStatus, videoReplicaApi, type ReplicaSummary } from "@/features/video-replica/api";
import { REPLICA_HOME } from "@/features/video-replica/routes";
import css from "./all-works.module.css";

/** 我的作品（2026-12-06）：数字人口播、电商视频（含自由创作）、视频复刻三类合在一页，按类型筛。
    数字人口播沿用原来的作品区（WorksHome，带时间、发布状态、批次筛选和手机预览）；电商视频和复刻是封面网格，点开进各自的项目页。 */
type Kind = "all" | "dh" | "ecom" | "replica";
const PREVIEW = 12;
const ECOM_TONES: Record<string, CoverTone> = { ready: "ok", generating: "run", planning: "run", failed: "err" };
const replicaTone = (status: ReplicaSummary["status"]): CoverTone => status === "ready" ? "ok" : status === "failed" ? "err" : isReplicaRunning(status) ? "run" : "wait";
const shortDate = (value: string) => { const time = new Date(value); return Number.isNaN(time.getTime()) ? "" : `${time.getMonth() + 1}-${String(time.getDate()).padStart(2, "0")}`; };

export function AllWorks({ workspaceId, dh, actions }: { workspaceId: string; dh: ReactNode; actions?: ReactNode }) {
  const router = useRouter();
  const [kind, setKind] = useState<Kind>("all");
  const ecomApi = useMemo(() => ecomVideoApi(workspaceId), [workspaceId]);
  const replicaApi = useMemo(() => videoReplicaApi(workspaceId), [workspaceId]);
  const ecom = useQuery({
    queryKey: ["ecom-video", workspaceId, "works"], queryFn: ecomApi.list,
    refetchInterval: query => query.state.data?.some(item => item.status === "generating" || item.status === "planning") ? 6000 : false,
  });
  const replica = useQuery({
    queryKey: ["video-replica", workspaceId, "projects"], queryFn: replicaApi.projects,
    refetchInterval: query => query.state.data?.some(item => isReplicaRunning(item.status)) ? 4000 : false,
  });
  const ecomItems = ecom.data ?? [];
  const replicaItems = replica.data ?? [];
  const kinds: { key: Kind; label: string; count?: number }[] = [
    { key: "all", label: "全部" }, { key: "dh", label: "数字人口播" },
    { key: "ecom", label: "电商视频", count: ecom.data?.length }, { key: "replica", label: "视频复刻", count: replica.data?.length },
  ];
  const all = kind === "all";
  const more = (next: Kind, total: number) => all && total > PREVIEW
    ? <button type="button" className={css.more} onClick={() => { setKind(next); window.scrollTo({ top: 0 }); }}>全部 {total} 个</button> : undefined;

  return <div className={css.page}>
    <PageBar title="我的作品" description="所有视频功能做出来的都在这里：点开看手机上的效果，复制文案直接去发布。" actions={actions}>
      <div className={css.kinds} role="radiogroup" aria-label="作品类型">
        {kinds.map(item => <button key={item.key} type="button" role="radio" aria-checked={kind === item.key} onClick={() => setKind(item.key)}>
          {item.label}{item.count !== undefined && <em>{item.count}</em>}
        </button>)}
      </div>
    </PageBar>

    {(all || kind === "dh") && <section className={css.block} aria-label="数字人口播作品">{dh}</section>}

    {(all || kind === "ecom") && <VideoSection id="works-ecom" title="电商视频" note="桌拍带货、口播带货、穿搭上身、自由创作" action={more("ecom", ecomItems.length)}>
      {ecom.isPending && <CoverEmpty>正在读取…</CoverEmpty>}
      {ecom.isError && !ecomItems.length && <CoverEmpty><p role="alert">电商视频暂时读不到。</p><button type="button" onClick={() => void ecom.refetch()}>重新读取</button></CoverEmpty>}
      {ecom.isSuccess && !ecomItems.length && <CoverEmpty><p>还没有电商视频。</p><Link href="/ecom-video?f=desk" className={css.go}>去做一条</Link></CoverEmpty>}
      {ecomItems.length > 0 && <CoverGrid>{(all ? ecomItems.slice(0, PREVIEW) : ecomItems).map(item => {
        const { status, label, spinning } = cardStatus(item);
        const type = item.mode === "single" ? "自由创作" : item.scenario_title || "电商视频";
        return <CoverCard key={item.id} cover={item.cover ? ecomApi.file(item.id, item.cover) : undefined} title={item.title}
          tone={ECOM_TONES[status] ?? "wait"} label={label} spinning={spinning} onOpen={() => router.push(`/ecom-video?p=${encodeURIComponent(item.id)}`)}
          meta={<>{type}<time dateTime={item.updated_at}>{shortDate(item.updated_at)}</time></>} />;
      })}</CoverGrid>}
    </VideoSection>}

    {(all || kind === "replica") && <VideoSection id="works-replica" title="视频复刻" note="照着爆款原片做的同款" action={more("replica", replicaItems.length)}>
      {replica.isPending && <CoverEmpty>正在读取…</CoverEmpty>}
      {replica.isError && !replicaItems.length && <CoverEmpty><p role="alert">复刻项目暂时读不到。</p><button type="button" onClick={() => void replica.refetch()}>重新读取</button></CoverEmpty>}
      {replica.isSuccess && !replicaItems.length && <CoverEmpty><p>还没有复刻项目。</p><Link href={REPLICA_HOME} className={css.go}>上传一条原片</Link></CoverEmpty>}
      {replicaItems.length > 0 && <CoverGrid>{(all ? replicaItems.slice(0, PREVIEW) : replicaItems).map(item =>
        <CoverCard key={item.id} cover={item.has_cover ? replicaApi.cover(item.id) : undefined} title={item.title}
          tone={replicaTone(item.status)} label={replicaStatus[item.status]} spinning={isReplicaRunning(item.status)}
          onOpen={() => router.push(`${REPLICA_HOME}/projects/${encodeURIComponent(item.id)}`)}
          meta={<>{item.batch_name ? `批量 · ${item.batch_name}` : "视频复刻"}<time dateTime={item.updated_at}>{shortDate(item.updated_at)}</time></>} />)}</CoverGrid>}
    </VideoSection>}
  </div>;
}
