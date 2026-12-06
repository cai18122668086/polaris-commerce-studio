"use client";

import { useEffect, useState } from "react";
import { ArrowRight } from "lucide-react";
import { useAutoWriting } from "@/features/video-studio/use-auto-writing";
import { AUTO_PLATFORM_LABEL, lanesOf } from "@/features/video-studio/auto-writing-plan";
import { isBriefRun } from "@/features/video-studio/writing-brief";
import { useVideoCredits } from "@/features/video-studio/credits";
import type { ToastTone } from "./studio-toast";
import type { useProjectSession } from "@/features/video-studio/use-project-session";
import { coverSrc } from "./benchmark-cover";
import { AutoWritingForm } from "./auto-writing-form";
import { AutoWritingProgress, type Pick } from "./auto-writing-progress";
import { AutoWritingResults } from "./auto-writing-results";
import { LegacyProgress, LegacyResults } from "./auto-writing-legacy";
import studio from "./video-studio.module.css";
import css from "./auto-writing.module.css";
import { CreateSplit } from "@/components/video-shell/video-parts";
import { WritingExamples } from "./writing-examples";

type ProjectSession = ReturnType<typeof useProjectSession>["session"];

/**
 * 全自动爆款文案：表单 → 进度 → 结果。有内容简报（第三轮）的 run 走新的进度和结果页；
 * 改版前的 run 和开关关闭时的 run 没有 brief，走 auto-writing-legacy.tsx 的旧展示。
 */
export function AutoWriting({ workspaceId, projectId, session, productFacts, copyText, notify, onUseScripts, onManual, onPhase }: {
  workspaceId: string; projectId: string; session: ProjectSession; productFacts: string;
  copyText: (text: string) => void; notify?: (text: string, tone?: ToastTone) => void;
  onUseScripts: (ids: string[]) => void; onManual?: () => void;
  /** 告诉外层当前是表单还是结果：结果页把页头收成一行，首屏留给文案。 */
  onPhase?: (phase: "form" | "progress" | "results") => void;
}) {
  const flow = useAutoWriting({ workspaceId, projectId, session });
  const credits = useVideoCredits(workspaceId);
  const [form, setForm] = useState(false);
  const run = flow.run;
  const inputs = run?.result.request;
  const laneList = run ? lanesOf(run.result) : [];
  const briefRun = isBriefRun(run?.result);
  const picks: Pick[] = laneList.flatMap(lane => {
    const candidates = flow.candidates(lane.search_task_id);
    const prefix = lane.platform && laneList.length > 1 ? `${AUTO_PLATFORM_LABEL[lane.platform]} · ` : "";
    const list: { platform_id: string; reason: string; fit?: { reason?: string } }[] = lane.benchmarks?.length ? lane.benchmarks.filter(b => !b.rejected) : briefRun ? [] : lane.ranked?.slice(0, 3) || [];
    return list.map(p => ({
      key: `${lane.platform || ""}:${p.platform_id}`, title: prefix + (candidates.get(p.platform_id)?.title || p.platform_id),
      reason: p.fit?.reason || p.reason, cover: coverSrc(workspaceId, lane.search_task_id, p.platform_id), platform: lane.platform ? AUTO_PLATFORM_LABEL[lane.platform] : "",
    }));
  });
  const showForm = form || !run;
  const phase = showForm ? "form" : flow.running ? "progress" : "results";
  useEffect(() => { onPhase?.(phase); }, [onPhase, phase]);
  const prices = { search: credits.note(["benchmark_search"]).credits, write: credits.note(["writing_generate"]).credits };
  return <div className={css.page}>
    {showForm ? <CreateSplit label="写文案" panel={<>
      <AutoWritingForm workspaceId={workspaceId} initial={inputs} productFacts={productFacts} busy={flow.busy === "start"} prices={prices}
        onCancel={run ? () => setForm(false) : undefined}
        onStart={input => void flow.start(input).then(() => setForm(false))} />
      {onManual && <button type="button" className={css.textButton} onClick={onManual}>想自己挑对标、一步步来？</button>}
    </>} stage={<WritingExamples />} />
      : flow.running ? (briefRun ? <AutoWritingProgress run={run} picks={picks} onEdit={() => setForm(true)} /> : <LegacyProgress run={run} picks={picks} />)
      : run.status === "completed" ? (briefRun
        ? <AutoWritingResults flow={flow} run={run} copyText={copyText} notify={notify} onUseScripts={onUseScripts} onEdit={() => setForm(true)} onManual={onManual} />
        : <LegacyResults flow={flow} run={run} copyText={copyText} notify={notify} onUseScripts={onUseScripts} onRestart={() => setForm(true)} onManual={onManual} />)
      : <div className={css.problem}>
          <b>{run.status === "awaiting_resume" ? "处理中断了" : "这次没有写完"}</b>
          <p>{run.result.message || "可以点「继续」从断点接着做，已经完成的步骤不会重新扣费。"}</p>
          <div className={css.actions}>
            <button type="button" className={studio.outlineButton} onClick={() => setForm(true)}>换个方向重来</button>
            <button type="button" className={studio.primaryButton} disabled={!!flow.busy} onClick={() => void flow.resume(run.id)}>继续<ArrowRight size={15} /></button>
          </div>
        </div>}
    {flow.error && <p className={css.error} role="alert">{flow.error}</p>}
  </div>;
}
