import type { ReactNode } from "react";
import { useMatch } from "react-router-dom";
import { useEffect } from "react";
import { useCanvasStore } from "@workbench/stores/canvas/use-canvas-store";
import { notifyHost } from "./host";

/** 极光外壳：只有画布本身，不挂上游的导航、设置弹窗、插件、对话助手 */
export function PolarisLayout({ children }: { children: ReactNode }) {
    const match = useMatch("/canvas/:id");
    const projectId = match?.params.id;
    const title = useCanvasStore((state) => projectId ? state.projects.find((project) => project.id === projectId)?.title : undefined);
    useEffect(() => {
        if (projectId && title !== undefined) notifyHost({ type: "polaris-canvas:opened", projectId, title });
    }, [projectId, title]);
    return <div className="polaris-canvas-shell flex h-dvh overflow-hidden bg-background text-foreground">
        <div className="h-full min-w-0 flex-1 overflow-hidden">{children}</div>
    </div>;
}
