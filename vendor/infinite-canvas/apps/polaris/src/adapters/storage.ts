/**
 * 极光存储适配器：业务记录写到极光后端（合同 4，按「工作区 + 用户」隔离），
 * 图片 / 音视频原件上传为生成底座的资产（合同 2），画布里的键与资产 id 的对应关系存在 blobs 集合。
 */
import localforage from "localforage";
import { toast } from "sonner";
import type { StorageAdapter, StorageCollection } from "@infinite-canvas/shared/storage";
import type { CanvasDocument } from "@infinite-canvas/shared/canvas/schema/canvas";
import { applyAssetEdits, assetLibraryEditsSchema, assetLibraryKey } from "@infinite-canvas/shared/sync-records";
import { serializeCanvasDocument, serializeStandaloneWork, serializeStorageData, storedChatSyncRecord, storedWorkSyncRecord, StorageError } from "@infinite-canvas/shared/storage-data";
import { appDatabase } from "@workbench/utils/indexed-db";
import { reportStorageError } from "@workbench/services/storage/status";
import { COMING_SOON, modelDisplayName, swapComingSoon } from "@workbench/lib/canvas/model-caps";
import { HostApiError, hostFetch, paths, readApiError } from "../host";
import { fallbackModels } from "./catalog";

/** 后端返回的一条记录 */
type CanvasRecord = { key: string; value: unknown; digest: string; updated_at: string; deleted_at: string | null };
type BlobLink = { asset_id: string; kind: string };

export const ASSET_KEY = /^ast_[A-Za-z0-9]+$/;

const MIME_SUFFIX: Record<string, string> = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mp4": ".m4a", "audio/aac": ".aac", "audio/ogg": ".ogg", "audio/webm": ".webm",
};

let conflictNoticeShown = false;
function reportConflict() {
    if (conflictNoticeShown) return;
    conflictNoticeShown = true;
    toast.error("这个画布在别的窗口里改过了。为避免互相覆盖，本窗口的改动没有保存，请刷新页面后继续。", { duration: 15000 });
}

async function request(path: string, init?: RequestInit, allowNotFound = false) {
    let response: Response;
    try { response = await hostFetch(path, init); }
    catch {
        init?.signal?.throwIfAborted();
        const reason = new StorageError("STORAGE_UNAVAILABLE");
        reportStorageError(reason);
        throw reason;
    }
    if (response.ok || (allowNotFound && response.status === 404)) return response;
    const error = await readApiError(response);
    if (error.code === "CANVAS_VERSION_CONFLICT") reportConflict();
    else if (response.status === 400 || response.status === 422) throw new StorageError("STORAGE_INVALID");
    const reason = new StorageError("STORAGE_UNAVAILABLE");
    if (error.code !== "CANVAS_VERSION_CONFLICT") reportStorageError(reason);
    throw reason;
}

/* ---------- 资产（原件） ---------- */

const blobLinks = new Map<string, BlobLink>();
let blobLinksLoaded: Promise<void> | null = null;
function loadBlobLinks() {
    blobLinksLoaded ??= (async () => {
        const rows = await (await request(paths.storage("blobs"))).json() as CanvasRecord[];
        for (const row of rows) if (row.value) blobLinks.set(row.key, row.value as BlobLink);
    })().catch((error) => { blobLinksLoaded = null; throw error; });
    return blobLinksLoaded;
}

/** 画布键 → 资产 id；生成结果直接以资产 id 为键 */
export async function assetIdForKey(key: string): Promise<string | null> {
    if (ASSET_KEY.test(key)) return key;
    if (!blobLinks.has(key)) await loadBlobLinks();
    return blobLinks.get(key)?.asset_id ?? null;
}

export async function uploadAsset(blob: Blob, name = "file"): Promise<string> {
    const type = blob.type || "application/octet-stream";
    const suffix = MIME_SUFFIX[type] ?? (type.startsWith("image/") ? ".png" : type.startsWith("video/") ? ".mp4" : type.startsWith("audio/") ? ".mp3" : "");
    const form = new FormData();
    form.append("file", blob, `${name}${suffix}`);
    const response = await hostFetch(paths.assets(), { method: "POST", body: form });
    if (!response.ok) {
        const error = await readApiError(response);
        toast.error(error.message || "素材上传失败，请重试。");
        throw new StorageError("STORAGE_UNAVAILABLE");
    }
    const asset = await response.json() as { id: string };
    return asset.id;
}

async function readAssetBlob(assetId: string, thumb = false): Promise<Blob | null> {
    const response = await hostFetch(`${paths.asset(assetId)}/${thumb ? "thumb" : "file"}`);
    if (response.status === 404) return null;
    if (!response.ok) throw new StorageError("STORAGE_UNAVAILABLE");
    return response.blob();
}

function binaryCollection(name: "images" | "media"): StorageCollection {
    return {
        async getItem<T>(key: string) {
            const assetId = await assetIdForKey(key);
            return (assetId ? await readAssetBlob(assetId) : null) as T | null;
        },
        async setItem<T>(key: string, value: T) {
            if (ASSET_KEY.test(key) || value === null) return value;
            if (blobLinks.has(key)) return value; // 原件写入后不再覆盖
            const assetId = await uploadAsset(value as Blob, name === "images" ? "image" : "media");
            const link: BlobLink = { asset_id: assetId, kind: name };
            await request(paths.storage("blobs", key), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ value: link }) });
            blobLinks.set(key, link);
            return value;
        },
        async removeItem(key) {
            // 业务删除只移除对应关系，不删除资产原件
            if (ASSET_KEY.test(key)) return;
            blobLinks.delete(key);
            await request(paths.storage("blobs", key), { method: "DELETE" });
        },
        async clear() { /* 原件由资产库管理 */ },
        async iterate() { return undefined; },
    };
}

/** 缩略图：内存缓存；缺失时取资产缩略图 */
function previewCollection(): StorageCollection {
    const cache = new Map<string, Blob>();
    return {
        async getItem<T>(key: string) {
            if (cache.has(key)) return cache.get(key) as T;
            const assetId = await assetIdForKey(key).catch(() => null);
            if (!assetId) return null;
            const blob = await readAssetBlob(assetId, true).catch(() => null);
            if (blob) cache.set(key, blob);
            return blob as T | null;
        },
        async setItem<T>(key: string, value: T) { if (value instanceof Blob) cache.set(key, value); return value; },
        async removeItem(key) { cache.delete(key); },
        async clear() { cache.clear(); },
        async iterate() { return undefined; },
    };
}

/* ---------- 业务记录 ---------- */

function recordCollection(name: string, serialize: (key: string, value: unknown) => unknown = (_key, value) => serializeStorageData(value)) {
    const digests = new Map<string, string>();
    const writes = { chain: Promise.resolve() as Promise<unknown> };
    function inOrder<T>(action: () => Promise<T>) {
        const next = writes.chain.then(action);
        writes.chain = next.catch(() => undefined);
        return next;
    }
    async function list(includeDeleted = false) {
        const rows = await (await request(`${paths.storage(name)}${includeDeleted ? "?include_deleted=true" : ""}`)).json() as CanvasRecord[];
        for (const row of rows) digests.set(row.key, row.digest);
        return rows;
    }
    async function read(key: string) {
        const response = await request(paths.storage(name, key), undefined, true);
        if (response.status === 404) { digests.delete(key); return null; }
        const row = await response.json() as CanvasRecord;
        digests.set(row.key, row.digest);
        return row;
    }
    async function put(key: string, value: unknown) {
        const expected = digests.get(key);
        const response = await request(paths.storage(name, key), {
            method: "PUT", headers: { "content-type": "application/json" },
            body: JSON.stringify({ value, ...(expected ? { expected_digest: expected } : {}) }),
        });
        const row = await response.json() as CanvasRecord;
        digests.set(key, row.digest);
        return row;
    }
    async function remove(key: string) {
        await request(paths.storage(name, key), { method: "DELETE" });
        digests.delete(key);
    }
    const collection: StorageCollection & { list: typeof list; put: typeof put } = {
        list, put,
        async getItem<T>(key: string) {
            const row = await read(key);
            return (row && row.deleted_at === null ? row.value : null) as T | null;
        },
        async setItem<T>(key: string, value: T) {
            if (value === null) { await inOrder(() => remove(key)); return value; }
            const snapshot = serialize(key, value);
            await inOrder(() => put(key, snapshot));
            return value;
        },
        async removeItem(key) { await inOrder(() => remove(key)); },
        async clear() {
            const rows = await list();
            for (const row of rows) await inOrder(() => remove(row.key));
        },
        async iterate<T, R>(iterator: (value: T, key: string, index: number) => R) {
            const rows = await list();
            let index = 0;
            for (const row of rows) {
                if (row.value === null || row.deleted_at) continue;
                const returned = iterator(row.value as T, row.key, ++index);
                if (returned !== undefined) return returned;
            }
        },
        async tombstones() {
            return (await list(true)).filter((row) => row.deleted_at).map((row) => ({ key: row.key, deletedAt: row.deleted_at! }));
        },
    };
    return collection;
}

/* ---------- 即将上线的模型 ---------- */

const swapNotices = new Set<string>();
/**
 * 读出来的画布里，节点选的模型现在「即将上线」：换成同类的默认模型并提示一句（同一句一次会话只提示一次）。
 * 只改读出来的这一份，节点下次保存时写回；目录读不到时原样返回（提交时后端照样会拒绝）。
 */
async function withOpenModels<T>(value: T): Promise<T> {
    const document = value as CanvasDocument | null;
    if (!document || !Array.isArray(document.nodes)) return value;
    let fallback: Awaited<ReturnType<typeof fallbackModels>>;
    try { fallback = await fallbackModels(); } catch { return value; }
    const { nodes, swapped } = swapComingSoon(document.nodes, fallback);
    if (!swapped.length) return value;
    const targets = [...new Set(nodes.filter((node, index) => node !== document.nodes[index]).map((node) => modelDisplayName(node.metadata?.model ?? "")))];
    const notice = `${swapped.join("、")} ${COMING_SOON}，暂不可用；画布里用到它的节点已换成 ${targets.join("、")}。`;
    if (!swapNotices.has(notice)) { swapNotices.add(notice); toast.info(notice, { duration: 8000 }); }
    return { ...document, nodes } as T;
}

function projectCollection(collection: ReturnType<typeof recordCollection>): typeof collection {
    return {
        ...collection,
        async getItem<T>(key: string) { return withOpenModels(await collection.getItem<T>(key)); },
        async iterate<T, R>(iterator: (value: T, key: string, index: number) => R) {
            const documents: [T, string][] = [];
            await collection.iterate<T, void>((value, key) => { documents.push([value, key]); });
            let index = 0;
            for (const [value, key] of documents) {
                const returned = iterator(await withOpenModels(value), key, ++index);
                if (returned !== undefined) return returned;
            }
        },
    };
}

/** 关闭的功能（插件、作品包导入）的存储：只在内存里，刷新即清空 */
function memoryCollection(): StorageCollection {
    const items = new Map<string, unknown>();
    return {
        async getItem<T>(key: string) { return (items.get(key) ?? null) as T | null; },
        async setItem<T>(key: string, value: T) { items.set(key, value); return value; },
        async removeItem(key) { items.delete(key); },
        async clear() { items.clear(); },
        async iterate<T, R>(iterator: (value: T, key: string, index: number) => R) {
            let index = 0;
            for (const [key, value] of items) { const result = iterator(value as T, key, ++index); if (result !== undefined) return result; }
        },
    };
}

export function createPolarisStorage(): StorageAdapter {
    const projects = projectCollection(recordCollection("projects", (_key, value) => serializeCanvasDocument(value as CanvasDocument)));
    const works = recordCollection("works", (key, value) => serializeStandaloneWork(key, value));
    const chats = recordCollection("chats", (_key, value) => structuredClone(value));
    const library = recordCollection("library", (_key, value) => structuredClone(value));
    // 调用脚本目录不落库：极光不执行页面上的脚本，刷新后由外壳重新注入
    const scripts = memoryCollection();
    const stateCollections: Record<string, StorageCollection> = { [assetLibraryKey]: library, "infinite-canvas:call_scripts": scripts };
    const state: StorageCollection = {
        async getItem<T>(key: string) {
            const target = stateCollections[key];
            if (!target) return null;
            const value = await target.getItem("state");
            return value === null ? null : JSON.stringify(value) as T;
        },
        async setItem<T>(key: string, value: T) {
            const target = stateCollections[key];
            if (target) await target.setItem("state", JSON.parse(value as string));
            return value;
        },
        async removeItem(key) { await stateCollections[key]?.removeItem("state"); },
        async clear() { for (const target of Object.values(stateCollections)) await target.clear(); },
        async iterate<T, R>(iterator: (value: T, key: string, index: number) => R) {
            let index = 0;
            for (const key of Object.keys(stateCollections)) {
                const value = await state.getItem<T>(key);
                if (value !== null) { const result = iterator(value, key, ++index); if (result !== undefined) return result; }
            }
        },
    };
    // 设备偏好（视角、面板开关）沿用浏览器本地保存，与上游一致
    const preferences = localforage.createInstance({ name: appDatabase, storeName: "device_preferences", driver: localforage.INDEXEDDB });
    const pluginStores = new Map<string, StorageCollection>();
    const pluginStore = (name: string) => {
        if (!pluginStores.has(name)) pluginStores.set(name, memoryCollection());
        return pluginStores.get(name)!;
    };
    void loadBlobLinks().catch(() => undefined);

    return {
        kind: "server",
        state,
        async editAssetLibrary(edits) {
            const patch = assetLibraryEditsSchema.safeParse(structuredClone(edits));
            if (!patch.success) throw new StorageError("STORAGE_INVALID");
            const raw = await state.getItem<string>(assetLibraryKey);
            await state.setItem(assetLibraryKey, JSON.stringify(applyAssetEdits(raw === null ? null : JSON.parse(raw), patch.data)));
        },
        projects,
        works: {
            ...works,
            async syncRecords() {
                const rows = await works.list();
                return rows.filter((row) => row.value !== null).map((row) => storedWorkSyncRecord(row.key, row.value, row.updated_at));
            },
            async compareSync() { return false; },
            async create(work) {
                const existing = await works.getItem(work.workId);
                if (existing) return false;
                await works.setItem(work.workId, work);
                return true;
            },
        },
        preferences,
        images: binaryCollection("images"),
        previews: previewCollection(),
        media: binaryCollection("media"),
        imageRecords: recordCollection("imageRecords"),
        videoRecords: recordCollection("videoRecords"),
        audioRecords: recordCollection("audioRecords"),
        agentRecords: recordCollection("agentRecords"),
        chats: {
            ...chats,
            async syncRecords() {
                const rows = await chats.list();
                return rows.map((row) => storedChatSyncRecord({ key: row.key, value: row.value }));
            },
            async compareSync() { return false; },
            async deleteThread(id) { await chats.removeItem(id); },
        },
        async installArchive() { throw new StorageError("STORAGE_INVALID"); },
        pluginFiles: (id) => pluginStore(`files:${id}`),
        pluginData: (id) => pluginStore(`data:${id}`),
        async comparePluginSyncData() { return false; },
    };
}

export { HostApiError };
