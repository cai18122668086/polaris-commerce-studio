"use client";

import { useCallback, useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import { ecomVideoApi } from "@/features/ecom-video/api";
import { videoReplicaApi } from "@/features/video-replica/api";
import { REPLICA_HOME } from "@/features/video-replica/routes";
import { editingHref, finishHref, stepHref } from "@/features/video-studio/flow-params";
import { videoRecords, videoRecordsRunning, type VideoJob } from "@/lib/jobs/video-records";

const POLL = 6000;

/** 视频三类任务（口播/剪辑/成片条目、电商视频、视频复刻）。任一接口读不到时其余照常显示。 */
export function useVideoRecords(workspaceId: string | undefined) {
  const enabled = Boolean(workspaceId);
  const ecomApi = useMemo(() => (workspaceId ? ecomVideoApi(workspaceId) : null), [workspaceId]);
  const replicaApi = useMemo(() => (workspaceId ? videoReplicaApi(workspaceId) : null), [workspaceId]);
  const poll = (running: boolean) => (running ? POLL : false as const);
  const workItems = useQuery({
    queryKey: ["task-center", "video-work-items", workspaceId],
    enabled,
    queryFn: async ({ signal }) => unwrapApiResponse(await apiClient.GET("/api/v1/video-studio/workspaces/{workspace_id}/work-items", {
      params: { path: { workspace_id: workspaceId! }, query: { limit: 60 } }, signal,
    })),
    refetchInterval: query => poll(query.state.data?.some(item => item.status === "queued" || item.status === "running") ?? false),
  });
  const ecom = useQuery({
    queryKey: ["task-center", "ecom-video", workspaceId],
    enabled,
    queryFn: () => ecomApi!.list(),
    refetchInterval: query => poll(query.state.data?.some(item => item.status === "generating" || item.status === "planning") ?? false),
  });
  const replicas = useQuery({
    queryKey: ["task-center", "video-replica", workspaceId],
    enabled,
    queryFn: () => replicaApi!.projects(),
    refetchInterval: query => poll(query.state.data?.some(item => !["draft", "ready", "failed", "review"].includes(item.status)) ?? false),
  });
  const items: VideoJob[] = useMemo(() => videoRecords(
    { workItems: workItems.data, ecom: ecom.data, replicas: replicas.data },
    workspaceId ?? "",
    {
      talking: batch => stepHref("voice", { batch }),
      editing: batch => editingHref(batch),
      finishing: item => finishHref({ item }),
      ecom: id => `/ecom-video?p=${encodeURIComponent(id)}`,
      replica: id => `${REPLICA_HOME}/projects/${encodeURIComponent(id)}`,
      ecomCover: (id, name) => ecomApi?.file(id, name),
      replicaCover: id => replicaApi?.cover(id),
    },
  ), [workItems.data, ecom.data, replicas.data, workspaceId, ecomApi, replicaApi]);
  const { refetch: refetchWork } = workItems;
  const { refetch: refetchEcom } = ecom;
  const { refetch: refetchReplicas } = replicas;
  const refetch = useCallback(async () => {
    if (enabled) await Promise.all([refetchWork(), refetchEcom(), refetchReplicas()]);
  }, [enabled, refetchWork, refetchEcom, refetchReplicas]);
  return {
    items,
    running: videoRecordsRunning(items),
    isPending: enabled && (workItems.isPending || ecom.isPending || replicas.isPending),
    refetch,
  };
}
