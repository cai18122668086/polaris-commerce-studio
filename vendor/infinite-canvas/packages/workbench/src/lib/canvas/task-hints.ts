/**
 * polaris: 生成任务的等待提示。外壳的模型适配器按任务写入「从什么时候开始等」，节点读出来换文案：
 * 线路繁忙时服务器会自动重提，一个视频可能等 5–10 分钟，不能一直只显示「生成中」让人以为卡死。
 * 上游独立运行时没人写入，节点照旧显示「生成中」。
 */
import { useEffect, useState, useSyncExternalStore } from "react";
import type { ReadonlyCanvasNode } from "@infinite-canvas/plugin-sdk";

/** retries：服务器已经自动重提了几次（线路繁忙、文字回复式拒绝），不重复扣积分 */
export type TaskHint = { action: "image" | "video" | "text" | "audio"; since: number; queued: boolean; retries: number };

const hints = new Map<string, TaskHint>();
const listeners = new Set<() => void>();
let revision = 0;
const emit = () => { revision += 1; for (const listener of listeners) listener(); };

export function setTaskHint(taskId: string, hint: TaskHint | null) {
    const current = hints.get(taskId);
    if (!hint) { if (current) { hints.delete(taskId); emit(); } return; }
    if (current && current.since === hint.since && current.queued === hint.queued && current.retries === hint.retries && current.action === hint.action) return;
    hints.set(taskId, hint);
    emit();
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => listeners.delete(listener); };

const MINUTE = 60_000;
const BUSY_AFTER = 4 * MINUTE;
const SLOW_AFTER = 8 * MINUTE;
const waited = (elapsed: number) => `已等 ${Math.floor(elapsed / MINUTE)} 分钟`;

/** 与设定功能页（E3）同一套文案：4 分钟后提示线路繁忙、自动重试，8 分钟后提示可以先离开 */
export function taskHintLabel(hint: TaskHint, now: number) {
    const elapsed = Math.max(0, now - hint.since);
    if (hint.action === "video") {
        if (elapsed >= SLOW_AFTER) return `比平时慢，仍在自动重试 · ${waited(elapsed)}，可以先离开`;
        if (hint.retries > 0) return `线路繁忙，正在自动重试（第 ${hint.retries} 次）${elapsed >= MINUTE ? ` · ${waited(elapsed)}` : ""}`;
        if (elapsed >= BUSY_AFTER) return `线路繁忙，正在自动重试 · ${waited(elapsed)}`;
        const base = hint.queued ? "排队中" : "视频生成中，通常 2–4 分钟";
        return elapsed >= MINUTE ? `${base} · ${waited(elapsed)}` : base;
    }
    if (elapsed >= BUSY_AFTER) return `线路繁忙，仍在生成 · ${waited(elapsed)}`;
    return elapsed >= MINUTE ? `生成中 · ${waited(elapsed)}` : "";
}

/** 节点上正在等的任务里最早开始的那个，算出文案；没有提示时返回空串 */
export function useNodeTaskHint(node: ReadonlyCanvasNode) {
    useSyncExternalStore(subscribe, () => revision);
    const ids = node.metadata?.tasks?.map((binding) => binding.taskId) ?? [];
    const found = ids.map((id) => hints.get(id)).filter((hint): hint is TaskHint => !!hint);
    const hint = found.sort((a, b) => a.since - b.since)[0];
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        if (!hint) return;
        setNow(Date.now());
        const timer = window.setInterval(() => setNow(Date.now()), 15_000);
        return () => window.clearInterval(timer);
    }, [hint]);
    return hint ? taskHintLabel(hint, now) : "";
}
