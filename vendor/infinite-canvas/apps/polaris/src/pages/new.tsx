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
            // 画布列表在启动时读取，整页重新载入后直接打开新工程
            location.replace(`${location.pathname}${location.search}#/canvas/${encodeURIComponent(id)}`);
            location.reload();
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
