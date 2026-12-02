/**
 * 极光宿主：画布作为 iframe 嵌在极光页面里（同源），从地址栏读取工作区与接口前缀，
 * 请求统一走 hostFetch，和父页面互发消息。
 *
 * 地址格式：/canvas-studio/index.html?ws=<工作区id>[&api=<接口前缀>][&dev=<开发用户id>]#/canvas/<工程id>
 */

const params = new URLSearchParams(location.search);
const remembered = (() => {
    try { return JSON.parse(sessionStorage.getItem("polaris-canvas-host") || "{}") as Record<string, string>; }
    catch { return {}; }
})();

function pick(name: string) {
    const value = params.get(name) ?? remembered[name] ?? "";
    return value.trim();
}

export const host = {
    workspaceId: pick("ws"),
    apiBase: pick("api").replace(/\/+$/, ""),
    devUserId: pick("dev"),
    embedded: window.parent !== window,
};

try { sessionStorage.setItem("polaris-canvas-host", JSON.stringify({ ws: host.workspaceId, api: host.apiBase, dev: host.devUserId })); }
catch { /* 会话存储不可用时只影响刷新后的恢复 */ }

const canvasPrefix = () => `/api/v1/ecom-video/workspaces/${encodeURIComponent(host.workspaceId)}/canvas`;
const genPrefix = () => `/api/v1/gen/workspaces/${encodeURIComponent(host.workspaceId)}`;

export const paths = {
    storage: (collection: string, key?: string) => `${canvasPrefix()}/storage/${encodeURIComponent(collection)}${key === undefined ? "" : `/${encodeURIComponent(key)}`}`,
    templates: () => `${canvasPrefix()}/templates`,
    template: (id: string) => `${canvasPrefix()}/templates/${encodeURIComponent(id)}`,
    catalog: () => `${genPrefix()}/catalog`,
    jobs: () => `${genPrefix()}/jobs`,
    job: (id: string) => `${genPrefix()}/jobs/${encodeURIComponent(id)}`,
    assets: () => `${genPrefix()}/assets`,
    asset: (id: string) => `${genPrefix()}/assets/${encodeURIComponent(id)}`,
};

/** 页面直接使用的资产地址（img / video 的 src）：只需要 cookie，不需要防伪头。 */
export function assetFileUrl(assetId: string) {
    return `${host.apiBase}${paths.asset(assetId)}/file`;
}
export function assetThumbUrl(assetId: string) {
    return `${host.apiBase}${paths.asset(assetId)}/thumb`;
}

/**
 * 父页面已装好登录会话的拦截（会话续期、防伪头），同源时借用父页面的 fetch；
 * 响应体在本页重新包一层，避免跨页面对象在 instanceof 判断时失效。
 */
function parentFetch(): typeof fetch | null {
    if (!host.embedded) return null;
    try {
        const candidate = window.parent.fetch;
        return typeof candidate === "function" ? candidate.bind(window.parent) : null;
    } catch {
        return null;
    }
}

export async function hostFetch(path: string, init: RequestInit = {}): Promise<Response> {
    const headers = new Headers(init.headers);
    headers.set("X-Request-Id", crypto.randomUUID());
    if (host.devUserId) headers.set("X-User-Id", host.devUserId);
    const url = `${host.apiBase}${path}`;
    const viaParent = parentFetch();
    const response = await (viaParent ?? fetch)(url, { ...init, headers, credentials: "include" });
    if (!viaParent) return response;
    const body = response.status === 204 || response.status === 304 ? null : await response.arrayBuffer();
    return new Response(body, { status: response.status, statusText: response.statusText, headers: new Headers(response.headers) });
}

export class HostApiError extends Error {
    constructor(public status: number, public code: string, message: string) { super(message); }
}

/** 读取极光后端的错误体：{ error: { code, message } } 或 { detail } */
export async function readApiError(response: Response): Promise<HostApiError> {
    let code = `HTTP_${response.status}`, message = "请求失败，请稍后重试。";
    try {
        const body = await response.json();
        const error = body?.error ?? body?.detail?.error ?? body?.detail;
        if (error && typeof error === "object") {
            if (typeof error.code === "string") code = error.code;
            if (typeof error.message === "string") message = error.message;
        } else if (typeof error === "string") message = error;
    } catch { /* 非 JSON 错误体 */ }
    if (response.status === 401) message = "登录已过期，请刷新页面后重新登录。";
    return new HostApiError(response.status, code, message);
}

export async function hostJson<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await hostFetch(path, init);
    if (!response.ok) throw await readApiError(response);
    return (response.status === 204 ? null : await response.json()) as T;
}

/* ---------- 父子页面消息 ---------- */

export type CanvasHostMessage =
    | { type: "polaris-canvas:back" }
    | { type: "polaris-canvas:recharge"; reason?: string }
    | { type: "polaris-canvas:credits-changed" }
    | { type: "polaris-canvas:opened"; projectId: string; title: string }
    | { type: "polaris-canvas:ready" };

export function notifyHost(message: CanvasHostMessage) {
    if (!host.embedded) return;
    try { window.parent.postMessage(message, location.origin); }
    catch { /* 父页面已关闭 */ }
}
