"use client";

import Link from "next/link";
import { Ban, LoaderCircle } from "lucide-react";
import { useEffect, useRef, type RefObject } from "react";

import { useCancelJob, useRetryJob } from "@/features/jobs/api/jobs";
import { useCreationRecords } from "@/features/jobs/api/creation-records";
import { useRuntimeStatus } from "@/features/runtime/api/runtime";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { formatDate, jobCount, jobNote, jobTitle } from "@/lib/jobs/presentation";
import { allowsJobAction } from "@/lib/jobs/actions";
import { jobWorkspaceHref } from "@/lib/jobs/workspace-link";
import { StatusBadge } from "./status-badge";
import { useBodyScrollLock } from "@/lib/hooks/use-body-scroll-lock";
import { errorMessage, isSignedOutError } from "@/lib/api/request";
import { loginHref } from "@/lib/auth/return-to";
import { usePathname } from "next/navigation";
import { TaskWorkspaceLink } from "./task-workspace-link";
import { AuroraIcon } from "./aurora/aurora-icon";
import { JobRecordCover } from "@/features/jobs/components/job-record-cover";

const stageLabels: Record<string, string> = {
  draft: "草稿",
  queued: "排队中",
  planning: "正在规划",
  awaiting_confirmation: "等待确认",
  awaiting_final_review: "等待整组确认",
  awaiting_user_final_review: "等待整组确认",
  awaiting_local_edit_review: "等待确认修改效果",
  set_audit_failed: "整组审核未通过",
  processing: "正在生成",
  generating: "正在生成",
  retry: "正在重试",
  retrying: "正在重试",
  reused: "已复用",
  partial: "部分完成",
  completed: "已完成",
  failed: "生成失败",
  planning_failed: "生成方案规划失败",
  cancelling: "正在取消",
  cancelled: "已取消",
};

function presentJobStage(stage: string | null | undefined, status: string) {
  return stageLabels[stage ?? ""] ?? stageLabels[status] ?? "处理中";
}

const focusableSelector = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

export function TaskDrawer({
  open,
  onClose,
  triggerRef,
}: {
  open: boolean;
  onClose: () => void;
  triggerRef: RefObject<HTMLButtonElement | null>;
}) {
  const drawerRef = useRef<HTMLElement>(null);
  useBodyScrollLock(open);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const restoreFocusRef = useRef(false);
  const { workspace, error: workspaceError } = useWorkspace();
  const pathname = usePathname();
  const signedOut = isSignedOutError(workspaceError);
  const jobs = useCreationRecords(open ? workspace?.id : undefined, { includeVideo: true });
  const runtime = useRuntimeStatus();
  const cancel = useCancelJob(workspace?.id);
  const retry = useRetryJob(workspace?.id);
  const allJobs = jobs.data?.items ?? [];
  const visibleJobs = allJobs.slice(0, 4);
  const processingCount = allJobs.filter((job) => ["queued", "planning", "processing", "cancelling"].includes(job.status)).length;
  const attentionCount = allJobs.filter((job) => ["failed", "partial", "awaiting_confirmation", "awaiting_final_review"].includes(job.status)).length;
  const { refetch: refetchJobs } = jobs;
  useEffect(() => {
    if (open) void refetchJobs();
  }, [open, refetchJobs]);
  const runCancel = (job: (typeof visibleJobs)[number]) => {
    if (!allowsJobAction(job.allowed_actions, "cancel")) return;
    cancel.mutate({ jobId: job.id, allowedActions: job.allowed_actions });
  };
  const runRetry = (job: (typeof visibleJobs)[number]) => {
    if (!allowsJobAction(job.allowed_actions, "retry")) return;
    retry.mutate({ jobId: job.id, allowedActions: job.allowed_actions });
  };

  useEffect(() => {
    if (open) {
      restoreFocusRef.current = true;
      const frame = requestAnimationFrame(() => closeButtonRef.current?.focus());
      return () => cancelAnimationFrame(frame);
    }
    if (restoreFocusRef.current) {
      restoreFocusRef.current = false;
      triggerRef.current?.focus();
    }
  }, [open, triggerRef]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== "Tab" || !drawerRef.current) return;
      const focusable = Array.from(
        drawerRef.current.querySelectorAll<HTMLElement>(focusableSelector),
      ).filter((element) => !element.hasAttribute("disabled"));
      const first = focusable[0];
      const last = focusable.at(-1);
      if (!first || !last) {
        event.preventDefault();
        drawerRef.current.focus();
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      } else if (!drawerRef.current.contains(document.activeElement)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [onClose, open]);

  return (
    <>
      {open && (
        <button
          className="drawer-overlay"
          onClick={onClose}
          aria-label="关闭任务抽屉"
          tabIndex={-1}
        />
      )}
      <aside
        ref={drawerRef}
        id="task-drawer"
        className={`task-drawer ${open ? "open" : ""}`}
        role="dialog"
        aria-modal={open ? true : undefined}
        aria-labelledby="task-drawer-title"
        aria-hidden={!open}
        inert={open ? undefined : true}
        tabIndex={-1}
      >
        <div className="drawer-head">
          <div><p>创作进度与历史</p><h2 id="task-drawer-title">任务中心</h2></div>
          <button ref={closeButtonRef} className="icon-button" onClick={onClose} aria-label="关闭任务抽屉"><AuroraIcon name="close" size={18} /></button>
        </div>
        <div className="drawer-summary">
          <div>{processingCount > 0 && <span className="live-dot" aria-hidden="true" />}<p>正在处理</p><strong>{processingCount}</strong></div>
          <div><p>已完成</p><strong>{allJobs.filter((job) => job.status === "completed").length}</strong></div>
          <div><p>需处理</p><strong className={attentionCount > 0 ? "danger-text" : undefined}>{attentionCount}</strong></div>
        </div>
        <div className="drawer-list">
          {signedOut && <div className="api-state drawer-signed-out"><p><strong>登录后查看任务进度</strong><span>生成记录、进度和结果会保存在你的账户里。</span></p><Link className="primary-button" href={loginHref(pathname)}>登录 / 注册</Link></div>}
          {!signedOut && (workspaceError || jobs.error || cancel.error || retry.error) && <div className="api-state api-state--error" role="alert"><p>{errorMessage(workspaceError ?? jobs.error ?? cancel.error ?? retry.error)}</p><button className="secondary-button" onClick={() => void jobs.refetch()}>重新加载任务</button></div>}
          {!signedOut && jobs.isPending && <div className="api-state"><LoaderCircle className="spin" /><p>加载任务中…</p></div>}
          {!workspaceError && !jobs.error && !jobs.isPending && visibleJobs.length === 0 && <div className="api-state"><p>暂无生成任务。</p></div>}
          {visibleJobs.map((job) => (
            <article key={job.id} className="drawer-job drawer-job--api">
              <div className="drawer-job__body">
                <TaskWorkspaceLink href={jobWorkspaceHref(job)} onClick={onClose} className="drawer-job__link">{workspace && <JobRecordCover workspaceId={workspace.id} job={job} />}<span className="drawer-job__text"><span className="drawer-job__top"><strong>{jobTitle(job)}</strong><small>{formatDate(job.created_at)}</small></span><p>{job.type === "domestic_main_image" && job.status === "completed" && runtime.data?.capabilities.features?.domestic_main_image?.execution === "mock" ? "Mock 流程已结束，没有生成真实图片。" : jobNote(job)}</p></span></TaskWorkspaceLink>
                {["processing", "queued", "planning"].includes(job.status) && <div className="mini-progress"><i style={{ width: `${job.progress}%` }} /></div>}
                <div className="drawer-job__meta">
                  <StatusBadge status={job.status} jobType={job.type} />
                  <span>{job.type === "domestic_main_image" && job.status === "completed" && runtime.data?.capabilities.features?.domestic_main_image?.execution === "mock" ? "0 / 6 张图片" : jobCount(job)}</span>{(() => { const stage = job.type === "domestic_main_image" && job.status === "completed" && runtime.data?.capabilities.features?.domestic_main_image?.execution === "mock" ? "未生成图片" : presentJobStage(job.stage, job.status); return stage === stageLabels[job.status] ? null : <span>{stage}</span>; })()}
                  {allowsJobAction(job.allowed_actions, "cancel") && <button aria-label={`取消任务 ${jobTitle(job)}`} onClick={() => runCancel(job)}><Ban size={14} /></button>}
                  {allowsJobAction(job.allowed_actions, "retry") && !(job.type === "local_edit" && job.status === "awaiting_final_review") && <button aria-label={`重试失败项 ${jobTitle(job)}`} onClick={() => runRetry(job)}><AuroraIcon name="redo" size={16} /></button>}
                </div>
              </div>
            </article>
          ))}
        </div>
        <Link href="/jobs" className="drawer-footer-link" onClick={onClose}>查看全部生成记录<AuroraIcon name="right" size={18} /></Link>
      </aside>
    </>
  );
}
