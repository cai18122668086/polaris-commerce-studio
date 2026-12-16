import type { components } from "@/lib/api/generated/openapi";
import type { Job, JobStatus } from "@/lib/api/types";

/** 任务中心里的视频任务（12-12）：数字人口播 / 剪辑 / 成片（我的作品条目）、电商视频、视频复刻。
    它们不在图片任务接口里，这里转成任务列表同样的形状，点开进各自的页面，不打开图片任务详情。 */
export type VideoKind = "talking" | "editing" | "finishing" | "ecom" | "replica";
export type VideoJob = Job & { video: { kind: VideoKind; kindLabel: string; note: string; href: string; cover?: string } };

type WorkItem = Pick<components["schemas"]["WorkItemResponse"], "id" | "batch_id" | "stage" | "status" | "publish_title" | "script_text" | "error" | "created_at" | "updated_at">;
type EcomItem = Pick<components["schemas"]["EcomVideoProjectSummary"], "id" | "title" | "mode" | "scenario_title" | "final_status" | "plan_status" | "updated_at"> & { status?: string; cover?: string | null; queued?: boolean; clips_ready?: number; shot_count?: number };
type ReplicaItem = Pick<components["schemas"]["ReplicaSummary"], "id" | "title" | "status" | "updated_at" | "has_cover" | "batch_name">;

export type VideoLinks = {
  talking: (batchId: string) => string;
  editing: (batchId: string) => string;
  finishing: (itemId: string) => string;
  ecom: (id: string) => string;
  replica: (id: string) => string;
  ecomCover?: (id: string, name: string) => string | undefined;
  replicaCover?: (id: string) => string | undefined;
};

const STAGE_LABEL: Record<WorkItem["stage"], string> = { talking: "数字人口播", editing: "视频剪辑", finishing: "成片", done: "成片" };
const WORK_STATUS: Record<WorkItem["status"], JobStatus> = { pending: "draft", queued: "queued", running: "processing", succeeded: "completed", failed: "failed", canceled: "cancelled" };
const WORK_NOTE: Record<VideoKind, Partial<Record<JobStatus, string>>> = {
  talking: { draft: "口播还没开始生成。", queued: "口播排队中。", processing: "正在生成口播视频。", completed: "口播已生成，可以去剪辑。", failed: "口播生成失败，点开可重试。" },
  editing: { draft: "等待开始剪辑。", queued: "剪辑排队中。", processing: "正在剪辑。", completed: "剪辑完成，可以去成片。", failed: "剪辑失败，点开可重试或换模板。" },
  finishing: { draft: "待配封面和标题。", completed: "已完成，可在我的作品查看和下载。", failed: "成片失败，点开查看。", processing: "正在处理。" },
  ecom: {},
  replica: {},
};
const ECOM_STATUS: Record<string, JobStatus> = { planning: "planning", planned: "awaiting_confirmation", generating: "processing", ready: "completed", failed: "failed" };
const ECOM_NOTE: Record<string, string> = { planning: "正在规划分镜。", planned: "分镜已就绪，等待生成。", generating: "正在生成视频。", ready: "已出片。", failed: "有分镜生成失败，点开查看。" };
const REPLICA_STATUS: Record<ReplicaItem["status"], JobStatus> = { draft: "draft", planning: "planning", review: "awaiting_confirmation", producing: "processing", composing: "processing", ready: "completed", failed: "failed", reconciliation: "processing" };
const REPLICA_NOTE: Record<ReplicaItem["status"], string> = { draft: "还没开始复刻。", planning: "正在拆解原片。", review: "拆解完成，等你确认分镜。", producing: "正在生成分镜视频。", composing: "正在合成成片。", ready: "复刻完成。", failed: "复刻失败，点开查看。", reconciliation: "正在核对结果。" };

const RUNNING: JobStatus[] = ["queued", "planning", "processing"];

function record(base: { id: string; title: string; status: JobStatus; created_at: string; updated_at: string }, workspaceId: string, video: VideoJob["video"]): VideoJob {
  const done = base.status === "completed";
  return {
    id: base.id, workspace_id: workspaceId, type: "video" as unknown as Job["type"], display_name: base.title,
    created_at: base.created_at, updated_at: base.updated_at, status: base.status, stage: null,
    progress: done ? 100 : RUNNING.includes(base.status) ? 50 : 0,
    expected_item_count: 1, succeeded_item_count: done ? 1 : 0, failed_item_count: base.status === "failed" ? 1 : 0,
    output_asset_count: 0, primary_output_asset_id: null, history_expires_at: null, allowed_actions: [],
    cost: { actual: null, estimated_max: null, estimated_min: null, usage_completeness: "none", actual_credits: null, estimated_credits: null },
    video,
  } as VideoJob;
}

function workKind(stage: WorkItem["stage"]): VideoKind {
  return stage === "talking" ? "talking" : stage === "editing" ? "editing" : "finishing";
}

export function videoRecords(input: { workItems?: WorkItem[]; ecom?: EcomItem[]; replicas?: ReplicaItem[] }, workspaceId: string, links: VideoLinks): VideoJob[] {
  const work = (input.workItems ?? []).map(item => {
    const kind = workKind(item.stage);
    const status = WORK_STATUS[item.status] ?? "draft";
    const title = item.publish_title.trim() || item.script_text.trim().slice(0, 24) || STAGE_LABEL[item.stage];
    const href = kind === "talking" ? links.talking(item.batch_id) : kind === "editing" ? links.editing(item.batch_id) : links.finishing(item.id);
    const note = status === "failed" && item.error ? `${STAGE_LABEL[item.stage]}失败：${item.error}` : WORK_NOTE[kind][status] ?? "";
    return record({ id: `video-work:${item.id}`, title, status, created_at: item.created_at, updated_at: item.updated_at }, workspaceId, { kind, kindLabel: STAGE_LABEL[item.stage], note, href });
  });
  const ecom = (input.ecom ?? []).map(item => {
    const key = item.status ?? (item.final_status === "ready" ? "ready" : item.plan_status);
    const status = key === "generating" && item.queued ? "queued" : ECOM_STATUS[key] ?? "planning";
    const kindLabel = item.mode === "single" ? "自由创作" : item.scenario_title || "电商视频";
    return record({ id: `video-ecom:${item.id}`, title: item.title || kindLabel, status, created_at: item.updated_at, updated_at: item.updated_at }, workspaceId,
      { kind: "ecom", kindLabel, note: ECOM_NOTE[key] ?? "", href: links.ecom(item.id), cover: item.cover ? links.ecomCover?.(item.id, item.cover) : undefined });
  });
  const replicas = (input.replicas ?? []).map(item => record(
    { id: `video-replica:${item.id}`, title: item.title || "视频复刻", status: REPLICA_STATUS[item.status] ?? "planning", created_at: item.updated_at, updated_at: item.updated_at }, workspaceId,
    { kind: "replica", kindLabel: item.batch_name ? `视频复刻 · ${item.batch_name}` : "视频复刻", note: REPLICA_NOTE[item.status] ?? "", href: links.replica(item.id), cover: item.has_cover ? links.replicaCover?.(item.id) : undefined },
  ));
  return [...work, ...ecom, ...replicas];
}

export function isVideoJob(job: Job): job is VideoJob {
  return "video" in job && Boolean((job as VideoJob).video);
}

/** 有任务在跑时轮询。 */
export function videoRecordsRunning(jobs: VideoJob[]): boolean {
  return jobs.some(job => RUNNING.includes(job.status));
}
