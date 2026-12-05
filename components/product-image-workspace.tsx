"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { LoaderCircle } from "lucide-react";

import { useDraftState } from "@/lib/hooks/use-creation-draft";
import { CreditCostHint } from "@/features/billing/components/credit-account";
import {
  presentWorkflow,
  resolveRuntimeCapability,
  useRuntimeStatus,
} from "@/features/runtime/api/runtime";
import { JobProgressFeedback } from "@/components/job-progress-feedback";
import { AppShell } from "@/components/app-shell";
import { WorkspaceJobGate, WorkspaceJobInputs } from "@/components/workspace-job-gate";
import { useWorkspaceJobId } from "@/lib/jobs/use-workspace-job-id";
import { workspaceJobSnapshot } from "@/lib/jobs/workspace-restore";
import { AssetLibraryDialog } from "@/components/asset-library-picker";
import { ResultGrid } from "@/components/result-grid";
import { StatusBadge } from "@/components/status-badge";
import { WorkspaceHeader } from "@/components/workspace-header";
import { TaskWorkspaceLink } from "@/components/task-workspace-link";
import { AuroraIcon } from "@/components/aurora/aurora-icon";
import {
  AssetTiles, BeforeAfterExample, ChipChoice, PromptPresets, StageEmpty, StageHead,
  SubmitBar, ToolField, ToolLayout, ToolPanel, toolStyles as ui,
} from "@/components/aurora/tool/tool-ui";
import { JobRecordCover } from "@/features/jobs/components/job-record-cover";
import { useUploadAsset } from "@/features/assets/api/assets";
import { useCreateJob, useJob, useJobs, useRetryJob } from "@/features/jobs/api/jobs";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { errorMessage } from "@/lib/api/request";
import type { ProductImageJobCreate } from "@/lib/api/types";
import { getProductImageFeatureByPresetSlug } from "@/lib/feature-registry";
import { selectJobResultAssets } from "@/lib/jobs/results";
import { allowsJobAction } from "@/lib/jobs/actions";
import { jobWorkspaceHref } from "@/lib/jobs/workspace-link";
import { COMPARISON_FEATURE_IDS, FEATURE_BRAND_IMAGES } from "@/lib/brand-images";
import { PRODUCT_INPUT_EXAMPLES } from "@/lib/workspace-input-examples";
import { COLOR_SWATCHES, PROMPT_PRESETS } from "@/lib/tool-presets";
import { PRODUCT_IMAGE_INPUT_GUIDES, productImageInputIssue } from "@/lib/product-image-input-guide";

/**
 * 单图工具工作台（8 个预设共用，2026-12-04 墨夜极光按画布 t3–t5 重做）：
 * 左边一列设置（素材 → 快捷描述 → 补充描述 → 平台/尺寸/张数 → 生成），右边结果区
 * （未开始：效果示例和原图要求；生成中：进度和占位；完成：结果、下一步、历史记录）。
 */
type AspectRatio = "1:1" | "3:4" | "4:3" | "9:16" | "16:9";

const aspectRatios: { value: AspectRatio; label: string; note: string }[] = [
  { value: "1:1", label: "1:1 主图", note: "方形主图" },
  { value: "3:4", label: "3:4", note: "电商竖图" },
  { value: "4:3", label: "4:3", note: "横向展示" },
  { value: "9:16", label: "9:16", note: "短视频封面" },
  { value: "16:9", label: "16:9", note: "横屏视觉" },
];

const platforms = [
  { value: "tmall", label: "天猫 / 淘宝" },
  { value: "jd", label: "京东" },
  { value: "douyin", label: "抖音电商" },
  { value: "xiaohongshu", label: "小红书" },
  { value: "amazon-us", label: "Amazon US" },
  { value: "generic", label: "通用渠道" },
];

const imageCounts = [1, 2, 3, 4] as const;

export function ProductImageWorkspace({ preset }: { preset: string }) {
  const feature = getProductImageFeatureByPresetSlug(preset);
  const [jobId, setJobId] = useWorkspaceJobId(feature?.route ?? `/workspace/product-image/${preset}`);
  const { workspace, error: workspaceError } = useWorkspace();
  const upload = useUploadAsset(workspace?.id);
  const [draftProductAssetIds, setProductAssetIds] = useDraftState<string[]>(workspace?.id, feature?.id ?? "product-image", "draftProductAssetIds", []);
  const [draftReferenceAssetIds, setReferenceAssetIds] = useDraftState<string[]>(workspace?.id, feature?.id ?? "product-image", "draftReferenceAssetIds", []);
  const [productLibraryOpen, setProductLibraryOpen] = useState(false);
  const [referenceLibraryOpen, setReferenceLibraryOpen] = useState(false);
  const [draftPlatformCode, setPlatformCode] = useDraftState(workspace?.id, feature?.id ?? "product-image", "draftPlatformCode", "tmall");
  const [draftAspectRatio, setAspectRatio] = useDraftState<AspectRatio>(workspace?.id, feature?.id ?? "product-image", "draftAspectRatio", "1:1");
  const [draftImageCount, setImageCount] = useDraftState(workspace?.id, feature?.id ?? "product-image", "draftImageCount", 1);
  const [draftInstruction, setInstruction] = useDraftState(workspace?.id, feature?.id ?? "product-image", "draftInstruction", "");
  const [draftTargetColor, setTargetColor] = useDraftState(workspace?.id, feature?.id ?? "product-image", "draftTargetColor", "");
  const [uiError, setUiError] = useState<string>();
  const runtime = useRuntimeStatus();
  const capability = resolveRuntimeCapability(runtime.data, feature?.runtimeCapability ?? "product_image");
  const workflow = presentWorkflow(capability);
  const createJob = useCreateJob(workspace?.id);
  const retryJob = useRetryJob(workspace?.id);
  const job = useJob(workspace?.id, jobId);
  const saved = workspaceJobSnapshot(job.data);
  const productAssetIds = jobId ? saved.ids("product_asset_ids") : draftProductAssetIds;
  const referenceAssetIds = jobId ? saved.ids("reference_asset_ids") : draftReferenceAssetIds;
  const platformCode = jobId ? saved.text("platform_code") : draftPlatformCode;
  const aspectRatio = jobId ? saved.choice("aspect_ratio", aspectRatios.map((ratio) => ratio.value), "1:1") : draftAspectRatio;
  const imageCount = jobId ? saved.number("image_count", job.data?.expected_item_count ?? 1) : draftImageCount;
  const instruction = jobId ? saved.text("instruction") : draftInstruction;
  const targetColor = jobId ? saved.text("target_color") : draftTargetColor;
  const resultAssets = selectJobResultAssets(job.data);
  const recentJobs = useJobs(workspace?.id, { type: "product_image", limit: 30 });
  const history = (recentJobs.data?.items ?? []).filter((item) => item.task_preset === feature?.taskPreset).slice(0, 8);
  const requestError = workspaceError ?? upload.error ?? job.error ?? retryJob.error;

  const progressText = useMemo(() => {
    if (!job.data) return "正在准备生成";
    return `${job.data.succeeded_item_count} / ${job.data.expected_item_count} 张已完成`;
  }, [job.data]);

  if (!feature) return null;

  const inputGuide = PRODUCT_IMAGE_INPUT_GUIDES[feature.taskPreset];
  const inputIssue = productImageInputIssue(feature.taskPreset, productAssetIds.length, referenceAssetIds.length);

  const addUploadedAssets = async (files: File[], role: "product" | "reference") => {
    setUiError(undefined);
    const uploadedIds: string[] = [];
    const failures: string[] = [];
    for (const file of files.slice(0, 8)) {
      try {
        const asset = await upload.mutateAsync({ file, mediaKind: "image" });
        uploadedIds.push(asset.id);
      } catch (error) {
        failures.push(`${file.name || "所选图片"}：${errorMessage(error)}`);
      }
    }
    if (uploadedIds.length) {
      if (role === "product") {
        setProductAssetIds((current) =>
          [...new Set([...current, ...uploadedIds])].slice(0, 8),
        );
        setReferenceAssetIds((current) =>
          current.filter((id) => !uploadedIds.includes(id)),
        );
      } else {
        setReferenceAssetIds((current) =>
          [...new Set([...current, ...uploadedIds])].slice(0, 8),
        );
        setProductAssetIds((current) =>
          current.filter((id) => !uploadedIds.includes(id)),
        );
      }
    }
    if (failures.length) {
      const uploadedNote = uploadedIds.length ? `已成功上传 ${uploadedIds.length} 张；` : "";
      const remaining = failures.length > 1 ? `，另有 ${failures.length - 1} 张上传失败` : "";
      setUiError(`${uploadedNote}${failures[0]}${remaining}`);
    }
  };

  const targetColorMissing = feature.taskPreset === "change_color" && !targetColor.trim();
  const canSubmit = Boolean(
    !jobId && workspace &&
    !inputIssue &&
    !targetColorMissing &&
    workflow.canSubmit &&
    !runtime.isPending &&
    !upload.isPending &&
    !createJob.isPending,
  );

  const retryFailedImages = async () => {
    if (!job.data || !allowsJobAction(job.data.allowed_actions, "retry")) return;
    setUiError(undefined);
    try {
      const retried = await retryJob.mutateAsync({
        jobId: job.data.id,
        allowedActions: job.data.allowed_actions,
        scope: "failed",
      });
      setJobId(retried.id);
    } catch (error) {
      setUiError(errorMessage(error));
    }
  };

  const submit = async () => {
    if (!canSubmit) return;
    setUiError(undefined);
    const body: ProductImageJobCreate = {
      type: "product_image",
      intent: "submit",
      display_name: feature.title,
      input: {
        product_asset_ids: productAssetIds,
        reference_asset_ids: referenceAssetIds,
      },
      configuration: {
        task_type: feature.taskPreset,
        platform_code: platformCode,
        aspect_ratio: aspectRatio,
        image_count: imageCount,
        instruction: instruction.trim(),
        ...(feature.taskPreset === "change_color"
          ? { target_color: targetColor.trim() }
          : {}),
      },
    };
    try {
      const created = await createJob.mutateAsync(body);
      setJobId(created.id);
    } catch (error) {
      setUiError(errorMessage(error));
    }
  };

  const resetTask = () => {
    setJobId(undefined);
    setUiError(undefined);
    createJob.reset();
    retryJob.reset();
  };

  const presets = PROMPT_PRESETS[feature.taskPreset];
  const examples = PRODUCT_INPUT_EXAMPLES[feature.taskPreset];
  const busy = Boolean(jobId);
  const failure = uiError ?? (requestError || createJob.error ? errorMessage(requestError ?? createJob.error) : undefined);
  const note = failure ?? (!workflow.canSubmit ? workflow.message : inputIssue ?? (targetColorMissing ? "商品换色必须填写目标颜色。" : undefined));
  const percent = job.data?.expected_item_count ? Math.round((job.data.succeeded_item_count / job.data.expected_item_count) * 100) : 0;
  const running = Boolean(job.data && ["queued", "planning", "processing", "awaiting_confirmation"].includes(job.data.status));

  const panel = (
    <ToolPanel footer={busy ? (
      <SubmitBar note={progressText} action={
        <button type="button" className={ui.secondary} onClick={resetTask}><AuroraIcon name="add" size={18} />新建任务</button>
      } />
    ) : (
      <SubmitBar
        tone={failure || !workflow.canSubmit ? "error" : note ? "info" : "ready"}
        note={note ?? "素材与参数已就绪。"}
        cost={<CreditCostHint jobType="product_image" taskPreset={feature.taskPreset} count={imageCount} />}
        action={
          <button type="button" className={ui.primary} disabled={!canSubmit} onClick={() => void submit()}>
            {createJob.isPending ? <LoaderCircle className="spin" size={18} /> : <AuroraIcon name="magic" size={18} />}
            {createJob.isPending ? "正在创建" : `生成 ${imageCount} 张`}
          </button>
        } />
    )}>
      <ToolField label={inputGuide.product.title} required hint={inputGuide.product.description}>
        <AssetTiles workspaceId={workspace?.id} title={inputGuide.product.title} ids={productAssetIds} uploading={upload.isPending}
          disabled={!workspace || busy} onFiles={(files) => addUploadedAssets(files, "product")}
          onRemove={(id) => setProductAssetIds((current) => current.filter((item) => item !== id))}
          onOpenLibrary={() => setProductLibraryOpen(true)} />
      </ToolField>
      <ToolField label={inputGuide.reference.title} required={inputGuide.referenceRequired} optional={!inputGuide.referenceRequired} hint={inputGuide.reference.description}>
        <AssetTiles workspaceId={workspace?.id} title={inputGuide.reference.title} ids={referenceAssetIds} uploading={upload.isPending}
          disabled={!workspace || busy} onFiles={(files) => addUploadedAssets(files, "reference")}
          onRemove={(id) => setReferenceAssetIds((current) => current.filter((item) => item !== id))}
          onOpenLibrary={() => setReferenceLibraryOpen(true)} />
      </ToolField>
      {feature.taskPreset === "change_color" ? (
        <ToolField label="目标颜色" required hint="可输入色名、色号或颜色描述，例如 Pantone 186 C、#B31942。">
          <div className={ui.chips} role="group" aria-label="常用颜色">
            {COLOR_SWATCHES.map((swatch) => (
              <button key={swatch.value} type="button" aria-pressed={targetColor === swatch.value} disabled={busy} onClick={() => setTargetColor(swatch.value)}>
                <i style={{ display: "inline-block", width: 12, height: 12, marginRight: 6, borderRadius: "50%", background: swatch.hex, verticalAlign: -1, boxShadow: "inset 0 0 0 1px rgb(0 0 0 / 12%)" }} />{swatch.label}
              </button>
            ))}
          </div>
          <input className={ui.input} style={{ marginTop: 10 }} value={targetColor} onChange={(event) => setTargetColor(event.target.value)}
            placeholder="或输入颜色，例如：哑光酒红色" disabled={busy} aria-label="目标颜色" aria-invalid={targetColorMissing} />
        </ToolField>
      ) : null}
      {presets ? (
        <ToolField label={presets.title} optional>
          <PromptPresets label={presets.title} presets={presets.presets} text={instruction} onChange={setInstruction} disabled={busy} />
        </ToolField>
      ) : null}
      <ToolField label="补充描述" optional action={<span className={ui.count}>{instruction.length} / 4000</span>}>
        <textarea className={ui.textarea} value={instruction} onChange={(event) => setInstruction(event.target.value)}
          placeholder={feature.guidance} rows={4} maxLength={4000} disabled={busy} aria-label="补充描述" />
      </ToolField>
      <ToolField label="目标平台">
        <ChipChoice label="目标平台" value={platformCode} options={platforms} onChange={setPlatformCode} disabled={busy} />
      </ToolField>
      <ToolField label="尺寸">
        <ChipChoice label="画面比例" value={aspectRatio} options={aspectRatios} onChange={(value) => setAspectRatio(value)} disabled={busy} />
      </ToolField>
      <ToolField label="张数">
        <ChipChoice label="生成数量" value={imageCount} options={imageCounts.map((value) => ({ value, label: String(value) }))} onChange={setImageCount} disabled={busy} />
      </ToolField>
    </ToolPanel>
  );

  return (
    <WorkspaceJobGate jobId={jobId} job={job.data} error={job.error} onRetry={() => void job.refetch()} expectedType="product_image" expectedPreset={feature.taskPreset}>
    <AppShell flush sidebar={false}>
      <div className="aurora-tool-page">
        <WorkspaceHeader jobId={jobId} eyebrow="单图工具" title={feature.title} description={feature.description} />
        <JobProgressFeedback pending={createJob.isPending && !jobId} />
        <ToolLayout panel={panel}>
          {!jobId ? (
            <>
              <StageEmpty title={`上传${inputGuide.product.title}，就能开始${feature.shortTitle}`} text={inputGuide.change} />
              <div className={ui.showcase}>
              <section className={ui.section} aria-label="效果示例">
                <h3>效果示例<small>{COMPARISON_FEATURE_IDS.has(feature.id) ? "左边是原图，右边是生成的成品" : "用这个工具做出来的成品"}</small></h3>
                <BeforeAfterExample image={FEATURE_BRAND_IMAGES[feature.id]} caption={`${feature.title} · ${feature.description}`} comparison={COMPARISON_FEATURE_IDS.has(feature.id)} />
              </section>
              <section className={ui.section} aria-label="原图怎么准备">
                <h3>原图怎么准备<small>示例只帮你判断图片放哪一格，请上传自己的素材</small></h3>
                <div className={ui.guide}>
                  <figure><img src={examples.product} alt={`${inputGuide.product.title}示例`} loading="lazy" /><figcaption><strong>{inputGuide.product.title} · 必填</strong><span>{inputGuide.product.description}</span></figcaption></figure>
                  {examples.reference ? <figure><img src={examples.reference} alt={`${inputGuide.reference.title}示例`} loading="lazy" /><figcaption><strong>{inputGuide.reference.title} · {inputGuide.referenceRequired ? "必填" : "选填"}</strong><span>{inputGuide.reference.description}</span></figcaption></figure> : null}
                </div>
              </section>
              </div>
            </>
          ) : (
            <>
              <StageHead title="本次结果"
                meta={job.data ? <>{progressText}{job.data.cost?.actual_credits ? ` · 消耗 ${job.data.cost.actual_credits} 积分` : ""}</> : "正在读取任务…"}
                action={job.data ? <StatusBadge status={job.data.status} /> : null} />
              {job.isPending ? (
                <StageEmpty icon="time" title="正在读取任务…" text="稍等片刻，结果会显示在这里。" />
              ) : job.error && !job.data ? (
                <StageEmpty icon="alert" title="任务读取失败" text={errorMessage(job.error)} />
              ) : job.data ? (
                <>
                  {running && <div className={ui.progress} role="progressbar" aria-label="生成进度" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${Math.max(6, percent)}%` }} /></div>}
                  <JobProgressFeedback job={job.data} error={job.error} lastSyncedAt={job.dataUpdatedAt} refreshing={job.isFetching} onRefresh={() => void job.refetch()} />
                  {resultAssets.length ? (
                    <ResultGrid workspaceId={workspace?.id} assets={resultAssets} expectedCount={job.data.expected_item_count} title={`${feature.title}结果`} />
                  ) : (
                    <div className={ui.slots}>
                      {job.data.items.map((item, index) => <span key={item.id} data-status={item.status}>{item.status === "failed" ? <AuroraIcon name="alert" size={20} /> : <AuroraIcon name="image" size={20} />}第 {index + 1} 张</span>)}
                    </div>
                  )}
                  <div className={ui.actions}>
                    {allowsJobAction(job.data.allowed_actions, "retry") && ["failed", "partial", "completed"].includes(job.data.status) ? (
                      <button type="button" className={ui.pill} onClick={() => void retryFailedImages()} disabled={retryJob.isPending}>
                        {retryJob.isPending ? <LoaderCircle className="spin" size={16} /> : <AuroraIcon name="redo" size={16} />}重试失败的图片
                      </button>
                    ) : null}
                    {resultAssets.length ? <Link className={ui.pill} href="/workspace/detail-pack"><AuroraIcon name="detail" size={16} />用这组做详情页</Link> : null}
                    {resultAssets.length ? <Link className={ui.pill} href="/ecom-video"><AuroraIcon name="video" size={16} />做成商品视频</Link> : null}
                  </div>
                  <section className={ui.section} aria-label="本次任务的素材"><WorkspaceJobInputs workspaceId={workspace?.id} job={job.data} /></section>
                </>
              ) : null}
            </>
          )}
          {history.length ? (
            <section className={ui.section} aria-label="历史记录">
              <StageHead title="历史记录" action={<Link href="/jobs">全部<AuroraIcon name="right" size={16} /></Link>} />
              <div className={ui.history}>
                {history.map((item) => (
                  <TaskWorkspaceLink key={item.id} href={jobWorkspaceHref(item)} aria-label={`查看 ${item.display_name ?? feature.title} 的结果`} aria-current={item.id === jobId || undefined}>
                    {workspace ? <JobRecordCover workspaceId={workspace.id} job={item} /> : null}
                  </TaskWorkspaceLink>
                ))}
              </div>
            </section>
          ) : null}
        </ToolLayout>

        {productLibraryOpen ? (
          <AssetLibraryDialog
            workspaceId={workspace?.id}
            title={`选择${inputGuide.product.title}`}
            description={inputGuide.product.description}
            selectedIds={productAssetIds}
            excludedIds={referenceAssetIds}
            onClose={() => setProductLibraryOpen(false)}
            onConfirm={(assetIds) => {
              setProductAssetIds(assetIds);
              setReferenceAssetIds((current) => current.filter((id) => !assetIds.includes(id)));
              setProductLibraryOpen(false);
            }}
            disabled={busy}
          />
        ) : null}

        {referenceLibraryOpen ? (
          <AssetLibraryDialog
            workspaceId={workspace?.id}
            title={`选择${inputGuide.reference.title}`}
            description={inputGuide.reference.description}
            selectedIds={referenceAssetIds}
            excludedIds={productAssetIds}
            onClose={() => setReferenceLibraryOpen(false)}
            onConfirm={(assetIds) => {
              setReferenceAssetIds(assetIds);
              setProductAssetIds((current) => current.filter((id) => !assetIds.includes(id)));
              setReferenceLibraryOpen(false);
            }}
            disabled={busy}
          />
        ) : null}
      </div>
    </AppShell>
    </WorkspaceJobGate>
  );
}
