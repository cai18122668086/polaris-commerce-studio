"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { apiClient } from "@/lib/api/client";
import { unwrapApiResponse } from "@/lib/api/request";
import type { FillStatus, LibraryEdit, LibraryEntry, LibraryPage, LibraryPlatform, LibrarySource } from "./script-library-format";
import type { LibraryGroup } from "./writing-brief";

/**
 * 文案库接口（/script-library）。读、改、删，按文稿批量存入、批量删除、按生成批次分组。
 * 列表可搜索、按平台筛选、分页；也可以按条目 id 或文稿 id 批量取。
 */

const root = "/api/v1/video-studio/workspaces/{workspace_id}" as const;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const api = apiClient as any;
export const LIBRARY_PAGE_SIZE = 20;

export function scriptLibraryApi(workspaceId: string) {
  const opts = (query?: Record<string, string | number>) => ({ params: { path: { workspace_id: workspaceId }, ...(query ? { query } : {}) }, signal: AbortSignal.timeout(15000), cache: "no-store" as const });
  const entry = (id: string) => ({ ...opts(), params: { path: { workspace_id: workspaceId, entry_id: id } } });
  return {
    list: async (query: { q?: string; platform?: LibraryPlatform | ""; source?: LibrarySource | ""; run_id?: string; limit?: number; offset?: number }) =>
      unwrapApiResponse(await api.GET(`${root}/script-library`, opts({
        q: query.q || "", platform: query.platform || "", limit: query.limit || LIBRARY_PAGE_SIZE, offset: query.offset || 0,
        ...(query.source ? { source: query.source } : {}), ...(query.run_id ? { run_id: query.run_id } : {}),
      }))) as LibraryPage,
    /** 一次存入多条（按文稿 id，幂等）；返回的条目与 document_ids 同序。 */
    batch: async (documentIds: string[], runId?: string | null) =>
      unwrapApiResponse(await api.POST(`${root}/script-library/batch`, { ...opts(), body: { document_ids: documentIds, run_id: runId ?? null } })) as { items: LibraryEntry[]; created: number; restored: number },
    /** 一次删除多条（只删自己的），一个请求。 */
    batchDelete: async (ids: string[]) =>
      unwrapApiResponse(await api.POST(`${root}/script-library/batch-delete`, { ...opts(), body: { ids } })) as { deleted: number; ids: string[]; missing_ids: string[] },
    /** 按生成批次分组；「更早的」固定在最后。 */
    runs: async () => unwrapApiResponse(await api.GET(`${root}/script-library/runs`, opts())) as { groups: LibraryGroup[] },
    byIds: async (ids: string[]) => ids.length ? unwrapApiResponse(await api.GET(`${root}/script-library`, opts({ ids: ids.join(",") }))) as LibraryPage : { items: [], total: 0, limit: 0, offset: 0, missing_ids: [] } as LibraryPage,
    byDocuments: async (ids: string[]) => ids.length ? unwrapApiResponse(await api.GET(`${root}/script-library`, opts({ documents: ids.join(",") }))) as LibraryPage : { items: [], total: 0, limit: 0, offset: 0, missing_ids: [] } as LibraryPage,
    get: async (id: string) => unwrapApiResponse(await api.GET(`${root}/script-library/{entry_id}`, entry(id))) as LibraryEntry,
    update: async (row: LibraryEntry, edit: LibraryEdit) => unwrapApiResponse(await api.PUT(`${root}/script-library/{entry_id}`, { ...entry(row.id), body: { expected_revision: row.revision, publish_title: edit.publish_title.trim(), publish_body: edit.publish_body.trim(), script: edit.script.trim(), platform: row.platform } })) as LibraryEntry,
    /** 手动存一条；同一个 request_id 只存一条。带 writing_document_id（旧版本「存入文案库」）时按文稿只存一条。 */
    create: async (body: { request_id: string; script: string; platform: LibraryPlatform | ""; publish_title?: string; publish_body?: string; writing_document_id?: string; source?: "manual" | "auto_writing" }) =>
      unwrapApiResponse(await api.POST(`${root}/script-library`, { ...opts(), body: { publish_title: "", publish_body: "", ...body } })) as LibraryEntry,
    remove: async (id: string) => { unwrapApiResponse(await api.DELETE(`${root}/script-library/{entry_id}`, entry(id))); },
    /** 补写标题和正文：one small paid call; a failure is not charged. */
    fill: async (id: string, platform: LibraryPlatform, requestId: string) => unwrapApiResponse(await api.POST(`${root}/script-library/{entry_id}/publish-fill`, { ...entry(id), body: { request_id: requestId, platform } })) as FillStatus,
    fillStatus: async (id: string, taskId: string) => unwrapApiResponse(await api.GET(`${root}/script-library/{entry_id}/publish-fill/{task_id}`, { ...opts(), params: { path: { workspace_id: workspaceId, entry_id: id, task_id: taskId } } })) as FillStatus,
  };
}

const message = (caught: unknown, fallback: string) => caught instanceof Error && caught.message ? caught.message : fallback;

/** The library page: query, page, selection across pages, one open entry. */
export function useScriptLibrary(workspaceId: string) {
  const client = useRef(scriptLibraryApi(workspaceId));
  useEffect(() => { client.current = scriptLibraryApi(workspaceId); }, [workspaceId]);
  const [query, setQuery] = useState("");
  const [platform, setPlatform] = useState<LibraryPlatform | "">("");
  const [source, setSource] = useState<LibrarySource | "">("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<LibraryPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const ticket = ++latest.current;
    setLoading(true);
    try {
      const next = await client.current.list({ q: query.trim(), platform, source, offset });
      if (ticket !== latest.current) return;
      if (!next.items.length && offset > 0 && next.total > 0) { setOffset(Math.max(0, offset - LIBRARY_PAGE_SIZE)); return; }
      setPage(next); setError("");
    } catch (caught) {
      if (ticket === latest.current) setError(message(caught, "文案库暂时读不到，请稍后重试。"));
    } finally {
      if (ticket === latest.current) setLoading(false);
    }
  }, [query, platform, source, offset]);

  useEffect(() => {
    const timer = setTimeout(() => { void reload(); }, query ? 250 : 0);
    return () => clearTimeout(timer);
  }, [reload, query]);

  const search = (value: string) => { setQuery(value); setOffset(0); };
  const filter = (value: LibraryPlatform | "") => { setPlatform(value); setOffset(0); };
  const filterSource = (value: LibrarySource | "") => { setSource(value); setOffset(0); };
  const save = async (row: LibraryEntry, edit: LibraryEdit) => {
    setBusy("save");
    try {
      const next = await client.current.update(row, edit);
      setPage(current => current && { ...current, items: current.items.map(item => item.id === next.id ? next : item) });
      return next;
    } finally { setBusy(""); }
  };
  const remove = async (id: string) => {
    setBusy("remove");
    try { await client.current.remove(id); await reload(); } finally { setBusy(""); }
  };
  /** 批量删除：一个请求删完，再刷新当前页。 */
  const removeMany = async (ids: string[]) => {
    setBusy("remove");
    try { const res = await client.current.batchDelete(ids); await reload(); return res; } finally { setBusy(""); }
  };
  /** Puts a changed entry (e.g. after 补写) back into the current page. */
  const replace = (next: LibraryEntry) => setPage(current => current && { ...current, items: current.items.map(item => item.id === next.id ? next : item) });
  const fill = async (row: LibraryEntry, platform: LibraryPlatform) => {
    setBusy("fill");
    try {
      let status = await client.current.fill(row.id, platform, crypto.randomUUID());
      for (let i = 0; i < 60 && status.status === "running"; i += 1) {
        await new Promise(resolve => setTimeout(resolve, 2500));
        status = await client.current.fillStatus(row.id, status.task_id);
      }
      if (status.entry) replace(status.entry);
      return status;
    } finally { setBusy(""); }
  };
  return { query, platform, source, offset, page, loading, error, busy, search, filter, filterSource, setOffset, reload, save, remove, removeMany, fill, replace };
}
