import { FEATURE_REGISTRY } from "@/lib/feature-registry";
import type { Job, JobDetail } from "@/lib/api/types";
import { resolveJobWorkspaceHref } from "@/lib/jobs/workspace-link-resolution";
import { isVideoJob } from "@/lib/jobs/video-records";

export function jobWorkspaceHref(
  job: Pick<Job, "id" | "type" | "task_preset"> & Partial<Pick<JobDetail, "configuration" | "display_name">>,
): string {
  if (isVideoJob(job as Job)) return (job as Job & { video: { href: string } }).video.href;
  return resolveJobWorkspaceHref(job, FEATURE_REGISTRY);
}
