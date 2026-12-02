/**
 * 其余运行时适配器：网络地址映射、工作区配置（同步/对象存储，已关闭）、插件（已关闭）、存储检查（已关闭）。
 */
import { defaultWorkspaceConfig, type WorkspaceConfig } from "@infinite-canvas/shared/workspace-config";
import { PluginError, type PluginAdapter } from "@infinite-canvas/shared/plugins";
import type { NetworkAdapter } from "@workbench/services/network/runtime";
import type { WorkspaceConfigAdapter } from "@workbench/services/workspace-config/runtime";
import type { StorageInspectionAdapter } from "@workbench/services/storage-inspection/runtime";
import { assetFileUrl } from "../host";

const MODEL_ASSET = /^\/api\/assets\/(?:images|media)\/(ast_[A-Za-z0-9]+)$/;

/** 画布内部用 /api/assets/<集合>/<键> 表示已保存的生成结果，这里换成极光资产文件地址 */
export function createPolarisNetwork(): NetworkAdapter {
    return {
        kind: "server",
        url(url) {
            const match = MODEL_ASSET.exec(url);
            return match ? assetFileUrl(match[1]) : url;
        },
    };
}

export function createPolarisWorkspaceConfig(): WorkspaceConfigAdapter {
    let current: WorkspaceConfig = structuredClone(defaultWorkspaceConfig);
    return {
        async load() { return current; },
        async save(config) { current = structuredClone(config); },
        async update() { return false; },
    };
}

export function createPolarisPlugins(): PluginAdapter {
    const disabled = () => Promise.reject(new PluginError("PLUGIN_OPERATION_FAILED"));
    return {
        list: async () => [],
        config: async () => ({ registry: "", skipThirdPartyPlugins: true }) as Awaited<ReturnType<PluginAdapter["config"]>>,
        index: async () => ({ plugins: [] }) as unknown as Awaited<ReturnType<PluginAdapter["index"]>>,
        configure: disabled,
        install: disabled,
        inspectPackage: disabled,
        installPackage: disabled,
        remove: disabled,
        enable: disabled,
        source: disabled,
        asset: disabled,
    };
}

export function createPolarisStorageInspection(): StorageInspectionAdapter {
    return {
        async usage() { return { categories: [], total: 0 } as unknown as Awaited<ReturnType<StorageInspectionAdapter["usage"]>>; },
        async entries() { return []; },
        async references() { return []; },
        async read() { throw new Error("STORAGE_INSPECTION_DISABLED"); },
        async preview() { return null; },
        async cleanup() { return { files: 0, bytes: 0 }; },
    };
}
