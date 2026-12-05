/**
 * polaris: 嵌入极光时要隐藏的入口（渠道/密钥配置、插件、调用脚本、同步、Agent 等）。
 * 外壳启动时写入；上游独立运行时为空集合，行为不变。
 */
export const polarisHiddenIds = new Set<string>();
export function polarisHidden(id: string) {
    return polarisHiddenIds.has(id);
}
