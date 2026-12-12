"use client";

import { useCallback, useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useJobs } from "./jobs";
import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import { mergeCreationRecords, type ReplicaCreationRecord } from "@/lib/jobs/creation-records";
import type { Job, JobStatus } from "@/lib/api/types";
import { useVideoRecords } from "./video-records";

/** includeVideo：任务中心（抽屉和页面）同时列出视频任务（口播/剪辑/成片、电商视频、视频复刻）。 */
export function useCreationRecords(workspaceId: string | undefined, filters: { statuses?: JobStatus[]; limit?: number; includeVideo?: boolean } = {}) {
  const jobs = useJobs(workspaceId, { limit: 100, allPages: true });
  const video = useVideoRecords(filters.includeVideo ? workspaceId : undefined);
  const replicas = useQuery({
    queryKey: ["replica-creation-records", workspaceId],
    enabled: Boolean(workspaceId),
    queryFn: async ({ signal }): Promise<ReplicaCreationRecord[]> => {
      return unwrapApiResponse(await apiClient.GET("/api/v1/workspaces/{workspace_id}/replica/records", {
        params: { path: { workspace_id: workspaceId! } }, signal,
      }));
    },
    refetchInterval: 5000,
  });
  const { refetch } = jobs;
  const { refetch: refetchReplicas } = replicas;
  const known = new Set(jobs.data?.items.map(job => job.id));
  const oldest = jobs.data?.items.at(-1)?.created_at ?? "";
  const missingJobIds = [...new Set((replicas.data ?? [])
    .filter(record => record.created_at >= oldest)
    .flatMap(record => record.job_ids).filter(id => !known.has(id)))].sort().join(",");
  useEffect(() => {
    if (missingJobIds) void refetch();
  }, [missingJobIds, refetch]);
  const { refetch: refetchVideo } = video;
  const refetchRecords = useCallback(async () => { await Promise.all([refetch(), refetchReplicas(), refetchVideo()]); }, [refetch, refetchReplicas, refetchVideo]);
  const images = mergeCreationRecords(jobs.data?.items ?? [], replicas.data ?? [], workspaceId ?? "");
  const merged: Job[] = filters.includeVideo
    ? [...images, ...video.items].sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id))
    : images;
  const filtered = filters.statuses ? merged.filter(job => filters.statuses!.includes(job.status)) : merged;
  return {
    ...jobs,
    data: { items: filters.limit ? filtered.slice(0, filters.limit) : filtered, total: filtered.length, next_cursor: null, has_more: filters.limit ? filtered.length > filters.limit : false },
    isPending: jobs.isPending || replicas.isPending,
    error: jobs.error ?? replicas.error,
    refetch: refetchRecords,
  };
}
