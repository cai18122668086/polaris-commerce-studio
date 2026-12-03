import { startPolaris } from "./startup";
import { notifyHost } from "./host";

// 石膏灰白：固定浅色主题
try {
    const key = "infinite-canvas-v1:theme_store";
    const saved = JSON.parse(localStorage.getItem(key) || "{}");
    localStorage.setItem(key, JSON.stringify({ ...saved, state: { ...(saved.state ?? {}), baseTheme: "light", selection: null }, version: 1 }));
} catch { /* 本地存储不可用时沿用默认 */ }

void startPolaris().then(() => import("./bootstrap")).catch((error) => {
    console.error("[polaris-canvas] startup failed", error);
    const root = document.getElementById("root")!;
    root.className = "polaris-startup-error";
    const message = document.createElement("p");
    message.textContent = error instanceof Error && error.message === "WORKSPACE_MISSING"
        ? "缺少工作区信息，请从极光的「无限画布」页面打开。"
        : "暂时无法打开画布，请检查网络或重新登录后重试。";
    const retry = document.createElement("button");
    retry.textContent = "重试";
    retry.onclick = () => location.reload();
    const back = document.createElement("button");
    back.textContent = "返回画布列表";
    back.onclick = () => notifyHost({ type: "polaris-canvas:back" });
    root.replaceChildren(message, retry, back);
});
