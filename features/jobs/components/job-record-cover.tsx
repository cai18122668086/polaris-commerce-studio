"use client";

import { LoaderCircle } from "lucide-react";
import { AlertTriangle } from "@/components/aurora/filled-icons";
import { useState } from "react";
import { usePreviewVisibility } from "@/features/assets/hooks/use-preview-visibility";
import { useAssetAccessUrl } from "@/features/assets/api/assets";
import type { Job } from "@/lib/api/types";
import { jobTypeLabel } from "@/lib/jobs/presentation";
import { isVideoJob, type VideoJob } from "@/lib/jobs/video-records";
import { AuroraIcon } from "@/components/aurora/aurora-icon";

export function JobRecordCover({ workspaceId, job }: { workspaceId: string; job: Job }) {
  if (isVideoJob(job)) return <VideoRecordCover job={job} />;
  return <ImageRecordCover workspaceId={workspaceId} job={job} />;
}

function VideoRecordCover({ job }: { job: VideoJob }) {
  const [failed, setFailed] = useState(false);
  const title = job.display_name?.trim() || job.video.kindLabel;
  const processing = ["queued", "planning", "processing"].includes(job.status);
  return (
    <div className="record-cover api-job-cover" aria-label={`${title}视频预览`}>
      {job.video.cover && !failed ? (
        <img loading="lazy" decoding="async" src={job.video.cover} alt={`${title}封面`} onError={() => setFailed(true)} />
      ) : processing ? (
        <LoaderCircle className="spin" size={20} aria-label="正在处理" />
      ) : job.status === "failed" ? (
        <span className="record-cover__empty record-cover__empty--failed"><AlertTriangle size={15} />{job.video.kindLabel}失败</span>
      ) : (
        <span className="record-cover__empty"><AuroraIcon name="video" size={18} />{job.video.kindLabel}</span>
      )}
    </div>
  );
}

function ImageRecordCover({ workspaceId, job }: { workspaceId: string; job: Job }) {
  const { ref, visible } = usePreviewVisibility<HTMLDivElement>();
  const access = useAssetAccessUrl(workspaceId, visible ? job.primary_output_asset_id ?? undefined : undefined, "thumbnail");
  const [failedUrl, setFailedUrl] = useState<string>();
  const title = job.display_name?.trim() || jobTypeLabel(job.type);
  const processing = ["queued", "planning", "awaiting_confirmation", "processing", "cancelling"].includes(job.status);

  return (
    <div ref={ref} className="record-cover api-job-cover" aria-label={`${title}生成结果预览`}>
      {access.data?.url && failedUrl !== access.data.url ? (
        <img data-growth-asset={job.primary_output_asset_id ?? undefined} loading="lazy" decoding="async" src={access.data.url} alt={`${title}生成结果`} onError={() => setFailedUrl(access.data?.url)} />
      ) : access.isFetching || processing ? (
        <LoaderCircle className="spin" size={20} aria-label="正在加载结果预览" />
      ) : job.status === "failed" ? (
        <span className="record-cover__empty record-cover__empty--failed"><AlertTriangle size={15} />生成失败</span>
      ) : (
        <span className="record-cover__empty">暂无结果</span>
      )}
      {job.output_asset_count > 1 ? (
        <span className="record-cover__count">+{job.output_asset_count - 1}</span>
      ) : null}
    </div>
  );
}
