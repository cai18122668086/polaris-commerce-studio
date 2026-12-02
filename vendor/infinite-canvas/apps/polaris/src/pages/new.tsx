import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { nanoid } from "nanoid";
import type { CanvasDocument } from "@infinite-canvas/shared/canvas/schema/canvas";
import { createProject } from "@workbench/lib/canvas/project-actions";
import { storage } from "@workbench/services/storage/runtime";
import { useCanvasStore } from "@workbench/stores/canvas/use-canvas-store";
import { hostJson, notifyHost, paths } from "../host";

/** 新建画布：空白（/new）或从模板复制（/new?template=<id>） */
export default function NewCanvasPage() {
    const [params] = useSearchParams();
    const navigate = useNavigate();
    const hydrated = useCanvasStore((state) => state.hydrated);
    const started = useRef(false);
    const [error, setError] = useState("");
    useEffect(() => {
        if (!hydrated || started.current) return;
        started.current = true;
        const template = params.get("template");
        const title = params.get("title")?.trim();
        void (async () => {
            if (!template) {
                const id = await createProject(title || `画布 ${useCanvasStore.getState().projects.length + 1}`);
                navigate(`/canvas/${id}`, { replace: true });
                return;
            }
            const source = await hostJson<CanvasDocument>(paths.template(template));
            const id = nanoid();
            const now = new Date().toISOString();
            await storage.projects.setItem(id, { ...source, id, title: title || source.title, createdAt: now, updatedAt: now });
            // 模板一般比一屏大：按节点范围算好缩放，打开就能看到全貌（视角是设备偏好，存在本机）
            await storage.preferences.setItem(id, { viewport: fitViewport(source.nodes), backgroundMode: "lines", showImageInfo: false }).catch(() => undefined);
            // 从存储把新工程读进画布状态再跳转（不能先改地址再整页刷新：改地址的瞬间
            // 旧页面找不到这个工程，会退回列表并通知父页面「返回」）
            await useCanvasStore.getState().receiveProject(id);
            navigate(`/canvas/${encodeURIComponent(id)}`, { replace: true });
        })().catch((reason) => {
            console.error("[polaris-canvas] create", reason);
            setError(reason instanceof Error && reason.message ? reason.message : "暂时无法新建画布，请重试。");
        });
    }, [hydrated, navigate, params]);
    return <div className="grid h-full place-items-center text-sm text-muted-foreground">
        {error ? <div className="grid justify-items-center gap-3">
            <p>{error}</p>
            <button type="button" className="rounded-md border px-3 py-1.5" onClick={() => notifyHost({ type: "polaris-canvas:back" })}>返回画布列表</button>
        </div> : "正在准备画布…"}
    </div>;
}

function fitViewport(nodes: CanvasDocument["nodes"]) {
    if (!nodes.length) return { x: 0, y: 0, k: 1 };
    const left = Math.min(...nodes.map((node) => node.position.x));
    const top = Math.min(...nodes.map((node) => node.position.y));
    const right = Math.max(...nodes.map((node) => node.position.x + node.width));
    const bottom = Math.max(...nodes.map((node) => node.position.y + node.height));
    // 上方留出标题栏、下方留出工具栏
    const width = window.innerWidth - 120, height = window.innerHeight - 200;
    const k = Math.max(0.2, Math.min(1, width / (right - left), height / (bottom - top)));
    return { x: (window.innerWidth - (right - left) * k) / 2 - left * k, y: 80 + (height - (bottom - top) * k) / 2 - top * k, k };
}
