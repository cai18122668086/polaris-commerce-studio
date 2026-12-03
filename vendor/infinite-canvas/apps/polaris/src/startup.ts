/**
 * 极光启动：注入极光的存储 / 渠道 / 模型适配器，其余（插件、同步、对象存储、存储检查）关闭。
 */
import type { CallScript } from "@infinite-canvas/shared/models";
import { initializePlugins } from "@workbench/services/plugins/runtime";
import { initializeStorage } from "@workbench/services/storage/runtime";
import { initializeChannels } from "@workbench/services/channels/runtime";
import { initializeModels } from "@workbench/services/api/models/runtime";
import { initializeNetwork } from "@workbench/services/network/runtime";
import { initializeWorkspaceConfig } from "@workbench/services/workspace-config/runtime";
import { initializeStorageInspection } from "@workbench/services/storage-inspection/runtime";
import { loadWorkspaceConfig } from "@workbench/stores/use-workspace-config-store";
import { polarisHiddenIds } from "@workbench/lib/polaris-hidden";
import { host } from "./host";
import { createPolarisStorage } from "./adapters/storage";
import { createPolarisChannels, loadCatalog, POLARIS_SCRIPT_ID } from "./adapters/catalog";
import { createPolarisNetwork, createPolarisPlugins, createPolarisStorageInspection, createPolarisWorkspaceConfig } from "./adapters/runtime-misc";

const polarisScripts: CallScript[] = (Object.entries(POLARIS_SCRIPT_ID) as [CallScript["capability"], string][]).map(([capability, id]) => ({
    id, capability, name: "极光", description: "由极光服务器调用模型并按任务扣积分",
    source: "// 极光托管：模型调用在服务器上执行，页面不保存任何密钥。",
}));

/** 嵌入极光时隐藏的入口：渠道/密钥配置、插件与扩展、调用脚本、同步与对象存储、Agent、上游文档与版本、主题切换 */
const HIDDEN = [
    "builtin:docs", "builtin:config", "builtin:theme", "builtin:version", "builtin:github", "builtin:agent",
    "builtin:extensions", "builtin:home", "builtin:appearance", "builtin:appearance:separator",
    "builtin:prompts",
];

export async function startPolaris() {
    if (!host.workspaceId) throw new Error("WORKSPACE_MISSING");
    for (const id of HIDDEN) polarisHiddenIds.add(id);
    await loadCatalog();
    initializeStorage(createPolarisStorage());
    initializeStorageInspection(createPolarisStorageInspection());
    initializeWorkspaceConfig(createPolarisWorkspaceConfig());
    await loadWorkspaceConfig();
    initializeNetwork(createPolarisNetwork());
    initializeChannels(createPolarisChannels());
    const { useCallScriptStore, callScriptsReady } = await import("@workbench/stores/use-call-script-store");
    await callScriptsReady.catch(() => undefined);
    // 放在普通脚本目录（不落库，见 storage.ts）：插件加载时会重置 pluginScripts，放那里会被清掉
    useCallScriptStore.setState({ scripts: polarisScripts, removedBuiltinIds: [] });
    const { loadChannelConfig } = await import("@workbench/stores/use-config-store");
    await loadChannelConfig();
    const { createPolarisModels } = await import("./adapters/models");
    initializeModels(createPolarisModels());
    initializePlugins(createPolarisPlugins());
    // 提示词库的定时更新会从第三方网站拉数据，嵌入时关掉
    const { usePromptSourceStore } = await import("@workbench/stores/use-prompt-source-store");
    usePromptSourceStore.setState((state) => ({ schedule: { ...state.schedule, intervalMinutes: 0 } }));
}
