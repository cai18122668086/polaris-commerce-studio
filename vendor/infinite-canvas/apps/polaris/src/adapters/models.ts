/**
 * 极光模型适配器：画布的图片 / 视频 / 文本 / 音频请求 → 生成底座任务（合同 1，source.kind = "canvas"）。
 * 任务状态映射回画布的 ModelTask；画布自己生成的 taskId 与任务 id 的对应关系存在 tasks 集合，刷新后能续查。
 * 积分不足时通知父页面去充值；任务结束后通知父页面刷新积分。
 */
import { ModelExecutionError, type ModelAsset, type ModelMediaInput, type ModelTask, type ModelTaskTarget } from "@infinite-canvas/shared/model-http";
import type { ModelCall } from "@infinite-canvas/shared/model-execution";
import { storedAssetFromUrl } from "@workbench/lib/media-source";
import type { ModelAdapter, ModelRequestOptions } from "@workbench/services/api/models/types";
import { observeModels } from "@workbench/services/api/models/observe";
import { setTaskHint } from "@workbench/lib/canvas/task-hints";
import { hostFetch, hostJson, notifyHost, paths, readApiError } from "../host";
import { assetIdForKey, uploadAsset } from "./storage";
import { catalogModel, nearestSeconds, pickAspect, pickResolution, type CatalogModel } from "./catalog";

type JobStatus = "queued" | "running" | "ready" | "failed" | "canceled";
type GenAsset = { id: string; kind: "image" | "video" | "audio" | "text"; text?: string | null; meta?: { mime?: string } | null };
type GenJob = {
    id: string; kind: "text" | "image" | "video" | "audio"; model: string; status: JobStatus; stage: string | null;
    error_code: string | null; error: string | null; outputs: string[]; output_assets?: GenAsset[];
    created_at: string; started_at: string | null; finished_at: string | null;
};
type GenInput = { role: "first_frame" | "last_frame" | "reference_image" | "reference_video" | "reference_audio" | "text"; asset_id?: string; text?: string };
type TaskLink = { job_id: string; action: ModelTask["action"]; model: string; target?: ModelTaskTarget; created_at: number };

const TASKS = "tasks";

/* ---------- taskId ↔ 任务 ---------- */

const links = new Map<string, TaskLink>();
async function saveLink(taskId: string, link: TaskLink) {
    links.set(taskId, link);
    // 任务已经建好并扣了积分：对应关系写不进去的话刷新后就续查不到了，多试几次
    for (let attempt = 0; attempt < 4; attempt += 1) {
        try {
            const response = await hostFetch(paths.storage(TASKS, taskId), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ value: link }) });
            if (response.ok) return;
        } catch { /* 网络抖动，下面重试 */ }
        await new Promise((resolve) => setTimeout(resolve, 800 * (attempt + 1)));
    }
}
async function readLink(taskId: string): Promise<TaskLink> {
    const cached = links.get(taskId);
    if (cached) return cached;
    const response = await hostFetch(paths.storage(TASKS, taskId));
    if (response.ok) {
        const row = await response.json() as { value: TaskLink | null; deleted_at: string | null };
        if (row.value && !row.deleted_at) { links.set(taskId, row.value); return row.value; }
    }
    throw new ModelExecutionError("MODEL_TASK_MISSING");
}

/* ---------- 任务快照 ---------- */

function mimeOf(asset: GenAsset) {
    if (asset.meta?.mime) return asset.meta.mime;
    return asset.kind === "image" ? "image/png" : asset.kind === "video" ? "video/mp4" : asset.kind === "audio" ? "audio/mpeg" : "text/plain";
}
function modelAsset(asset: GenAsset): ModelAsset {
    return { collection: asset.kind === "image" ? "images" : "media", key: asset.id, mimeType: mimeOf(asset) };
}

/** 等待从任务建好时算起：服务器自动重提不会新建任务，所以重提期间不归零 */
function updateHint(taskId: string, link: TaskLink, job: GenJob) {
    const running = job.status === "queued" || job.status === "running";
    const since = Date.parse(/(?:[zZ]|[+-]\d\d:?\d\d)$/.test(job.created_at) ? job.created_at : `${job.created_at}Z`);
    setTaskHint(taskId, running && Number.isFinite(since) ? { action: link.action, since, queued: job.status === "queued" } : null);
}

function snapshot(taskId: string, link: TaskLink, job: GenJob): ModelTask {
    updateHint(taskId, link, job);
    const status: ModelTask["status"] = job.status === "ready" ? "completed" : job.status === "failed" ? "failed" : job.status === "canceled" ? "cancelled" : "running";
    const base: ModelTask = {
        taskId, action: link.action, status, model: link.model, target: link.target,
        revision: `${job.status}:${job.stage ?? ""}:${job.finished_at ?? job.started_at ?? ""}`,
        createdAt: link.created_at, updatedAt: Date.parse(job.finished_at ?? job.started_at ?? job.created_at) || link.created_at,
    };
    if (status === "failed") return { ...base, code: "MODEL_FAILED", message: job.error || "生成失败，积分已退回，请调整内容后重试。" };
    if (status === "cancelled") return { ...base, code: "MODEL_TASK_CANCELLED", message: "已取消本次生成，积分已退回。" };
    if (status !== "completed") return base;
    const assets = job.output_assets ?? [];
    if (link.action === "text") return { ...base, result: assets.find((asset) => asset.kind === "text")?.text ?? "", text: assets.find((asset) => asset.kind === "text")?.text ?? "" };
    if (link.action === "image") return { ...base, result: assets.filter((asset) => asset.kind === "image").map(modelAsset) };
    const media = assets.find((asset) => asset.kind === link.action);
    if (!media) return { ...base, status: "failed", code: "MODEL_RESULT_MISSING" };
    return { ...base, result: modelAsset(media) };
}

async function readTask(taskId: string, signal?: AbortSignal) {
    const link = await readLink(taskId);
    const job = await hostJson<GenJob>(paths.job(link.job_id), { signal });
    return snapshot(taskId, link, job);
}

/* ---------- 批量轮询（合同 1：3 秒一次，一次最多 100 个） ---------- */

type Watcher = { taskId: string; jobId: string; revision: string; resolve: (task: ModelTask) => void; reject: (reason: unknown) => void };
const watchers = new Set<Watcher>();
let pollTimer: number | undefined;
const finished = new Set<string>();

function schedulePoll() {
    if (pollTimer !== undefined || !watchers.size) return;
    pollTimer = window.setTimeout(async () => {
        pollTimer = undefined;
        const batch = [...watchers].slice(0, 100);
        try {
            const ids = [...new Set(batch.map((item) => item.jobId))];
            const jobs = await hostJson<GenJob[]>(`${paths.jobs()}?ids=${ids.map(encodeURIComponent).join(",")}`);
            const byId = new Map(jobs.map((job) => [job.id, job]));
            for (const item of batch) {
                const job = byId.get(item.jobId);
                if (!job) { watchers.delete(item); item.reject(new ModelExecutionError("MODEL_TASK_MISSING")); continue; }
                const link = links.get(item.taskId);
                if (!link) continue;
                const next = snapshot(item.taskId, link, job);
                if (next.revision === item.revision) continue;
                watchers.delete(item);
                if (next.status !== "running" && !finished.has(job.id)) { finished.add(job.id); notifyHost({ type: "polaris-canvas:credits-changed" }); }
                item.resolve(next);
            }
        } catch {
            // 网络抖动：下一轮再查
        } finally { schedulePoll(); }
    }, 3000);
}

function waitForChange(task: ModelTask, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const link = links.get(task.taskId);
    if (!link) return Promise.reject(new ModelExecutionError("MODEL_TASK_MISSING"));
    const { promise, resolve, reject } = Promise.withResolvers<ModelTask>();
    const watcher: Watcher = { taskId: task.taskId, jobId: link.job_id, revision: task.revision, resolve, reject };
    watchers.add(watcher);
    const abort = () => { watchers.delete(watcher); reject(signal?.reason); };
    signal?.addEventListener("abort", abort, { once: true });
    schedulePoll();
    return promise.finally(() => signal?.removeEventListener("abort", abort));
}

const tasks: NonNullable<ModelAdapter["tasks"]> = {
    read: readTask,
    async wait(taskId, { signal, onText, onTerminalFailure } = {}) {
        let current = await readTask(taskId, signal);
        for (;;) {
            signal?.throwIfAborted();
            if (current.text !== undefined) onText?.(current.text, current);
            if (current.status === "completed") return current;
            if (current.status !== "running") {
                onTerminalFailure?.(current);
                throw new ModelExecutionError(current.code ?? "MODEL_FAILED", current.message);
            }
            current = await waitForChange(current, signal);
        }
    },
    async cancel(taskId, _target, signal) {
        const link = await readLink(taskId);
        await hostFetch(`${paths.job(link.job_id)}/cancel`, { method: "POST", signal });
        return readTask(taskId, signal);
    },
};

/* ---------- 提交 ---------- */

async function assetFor(input: ModelMediaInput, fallbackName: string, signal?: AbortSignal): Promise<string> {
    signal?.throwIfAborted();
    if (input.storageKey) {
        const id = await assetIdForKey(input.storageKey);
        if (id) return id;
    }
    if (input.url) {
        const stored = storedAssetFromUrl(input.url);
        if (stored) {
            const id = await assetIdForKey(stored.key);
            if (id) return id;
        }
        try {
            const response = await fetch(input.url, { signal });
            if (response.ok) return await uploadAsset(await response.blob(), fallbackName);
        } catch { signal?.throwIfAborted(); }
    }
    throw new ModelExecutionError("MODEL_REFERENCE_MISSING", "参考素材已被删除或无法读取，请重新连接素材后再试。");
}

async function modelFor(call: ModelCall): Promise<CatalogModel> {
    const model = await catalogModel(call.model);
    if (!model) throw new ModelExecutionError("MODEL_CONFIG_MISSING", `模型「${call.model}」已下线，请在节点上重新选择模型。`);
    return model;
}

async function submit(taskId: string, action: TaskLink["action"], call: ModelCall, body: { params: Record<string, unknown>; inputs: GenInput[] }, options?: ModelRequestOptions): Promise<ModelTask> {
    await options?.beforeSubmit?.();
    options?.signal?.throwIfAborted();
    const target = options?.target;
    const source = target?.page === "canvas" ? { kind: "canvas", id: target.projectId, ref: target.nodeId } : { kind: "canvas", id: "canvas", ref: taskId };
    const response = await hostFetch(paths.jobs(), {
        method: "POST", headers: { "content-type": "application/json" }, signal: options?.signal,
        body: JSON.stringify({ kind: action, model: call.model, params: body.params, inputs: body.inputs, source }),
    });
    if (!response.ok) {
        const error = await readApiError(response);
        options?.onTerminal?.();
        if (response.status === 402 || error.code === "GEN_CREDITS_INSUFFICIENT") {
            notifyHost({ type: "polaris-canvas:recharge", reason: error.message });
            throw new ModelExecutionError("MODEL_LIMITED", error.message || "积分不足，请先充值后再生成。");
        }
        throw new ModelExecutionError("MODEL_FAILED", error.message);
    }
    const job = await response.json() as GenJob;
    const link: TaskLink = { job_id: job.id, action, model: call.model, target, created_at: Date.now() };
    await saveLink(taskId, link);
    notifyHost({ type: "polaris-canvas:credits-changed" });
    return snapshot(taskId, link, job);
}

async function run<T>(action: TaskLink["action"], call: ModelCall, body: { params: Record<string, unknown>; inputs: GenInput[] }, options?: ModelRequestOptions & { onText?: (text: string) => void }): Promise<T> {
    const taskId = options?.taskId ?? crypto.randomUUID();
    const submission = submit(taskId, action, call, body, options);
    options?.onTaskSubmission?.(submission);
    const submitted = await submission;
    if (action === "video") return { id: taskId } as T;
    const done = await tasks.wait(taskId, {
        signal: options?.signal, target: options?.target,
        onTerminalFailure: () => options?.onTerminal?.(),
        onText: (text) => options?.onText?.(text),
    });
    void submitted;
    return done.result as T;
}

export function createPolarisModels(): ModelAdapter {
    return observeModels({
        tasks,
        async generateImages(request, options) {
            const model = await modelFor(request.call);
            const inputs: GenInput[] = [];
            for (const image of request.images) inputs.push({ role: "reference_image", asset_id: await assetFor(image, "reference", options?.signal) });
            const count = Math.max(1, Math.min(request.options.count || 1, model.max_count ?? 1));
            const params: Record<string, unknown> = { prompt: request.prompt, count };
            const aspect = pickAspect(model, request.options.ratio);
            if (aspect) params.aspect = aspect;
            const assets = await run<ModelAsset[]>("image", request.call, { params, inputs }, options);
            return assets.map((asset) => `/api/assets/images/${encodeURIComponent(asset.key)}`);
        },
        async generateText(request, options) {
            const system = request.messages.filter((message) => message.role === "system").map((message) => typeof message.content === "string" ? message.content : message.content.map((part) => part.type === "text" ? part.text : "").join("\n")).join("\n\n");
            const inputs: GenInput[] = [];
            const lines: string[] = [];
            for (const message of request.messages) {
                if (message.role === "system") continue;
                if (typeof message.content === "string") { lines.push(message.content); continue; }
                for (const part of message.content) {
                    if (part.type === "text") lines.push(part.text);
                    else inputs.push({ role: "reference_image", asset_id: await assetFor(part.image_url, "reference", options.signal) });
                }
            }
            const params: Record<string, unknown> = { prompt: lines.join("\n\n").slice(0, 4000) };
            if (system) params.system = system.slice(0, 4000);
            const text = await run<string>("text", request.call, { params, inputs }, { ...options, onText: (value) => options.onEvent({ type: "text", text: value }) });
            options.onEvent({ type: "text", text });
            return text;
        },
        async generateAudio(request, options) {
            const model = await modelFor(request.call);
            const params: Record<string, unknown> = { prompt: request.prompt };
            if (request.options.voice) params.voice = request.options.voice;
            if (model.seconds.length) params.seconds = model.seconds[0];
            const asset = await run<ModelAsset>("audio", request.call, { params, inputs: [] }, options);
            return `/api/assets/media/${encodeURIComponent(asset.key)}`;
        },
        async createVideoTask(request, options) {
            const model = await modelFor(request.call);
            const inputs: GenInput[] = [];
            const images = await Promise.all(request.images.map((image) => assetFor(image, "reference", options?.signal)));
            if (request.options.mode === "frames") {
                if (images[0]) inputs.push({ role: "first_frame", asset_id: images[0] });
                if (images[1]) inputs.push({ role: "last_frame", asset_id: images[1] });
                for (const id of images.slice(2)) inputs.push({ role: "reference_image", asset_id: id });
            } else {
                for (const id of images) inputs.push({ role: "reference_image", asset_id: id });
            }
            for (const video of request.videos ?? []) inputs.push({ role: "reference_video", asset_id: await assetFor(video, "reference", options?.signal) });
            for (const audio of request.audios ?? []) inputs.push({ role: "reference_audio", asset_id: await assetFor(audio, "reference", options?.signal) });
            const params: Record<string, unknown> = { prompt: request.prompt, count: 1 };
            const seconds = nearestSeconds(model, Number(request.options.seconds) || 5);
            if (seconds) params.seconds = seconds;
            const aspect = pickAspect(model, request.options.ratio);
            if (aspect) params.aspect = aspect;
            const resolution = pickResolution(model, request.options.resolution);
            if (resolution) params.resolution = resolution;
            if (model.caps.audio_out) params.audio = request.options.generateAudio;
            else params.audio = false;
            return run<{ id: string }>("video", request.call, { params, inputs }, options);
        },
        async queryVideoTask(request, options) {
            const task = await tasks.wait(request.taskId, { signal: options?.signal, target: options?.target, onTerminalFailure: options?.onTerminal });
            const asset = task.result as ModelAsset;
            return { status: "completed", result: { url: `/api/assets/media/${encodeURIComponent(asset.key)}`, mimeType: asset.mimeType } };
        },
        async fetchText() {
            throw new ModelExecutionError("MODEL_UNAVAILABLE", "对话助手暂未开放。");
        },
    });
}
