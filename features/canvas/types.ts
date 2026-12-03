/* 无限画布（合同 4）的前端类型。openapi 重新生成前手写，集成时由总控替换。 */

/** GET /storage/projects?summary=true 每一项的 value */
export type CanvasProjectSummary = {
  id: string;
  title: string;
  createdAt: string | null;
  updatedAt: string | null;
  node_count: number;
  node_kinds: Record<string, number>;
  cover_key: string | null;
  cover_asset_id: string | null;
};

export type CanvasRecord<T> = {
  key: string;
  value: T;
  digest: string;
  updated_at: string;
  deleted_at: string | null;
};

/** GET /templates */
export type CanvasTemplate = {
  id: string;
  title: string;
  category: string;
  summary: string;
  steps: string[];
  node_count: number;
  cover: string | null;
};

/** 画布页（iframe）发给父页面的消息，见 vendor/infinite-canvas/apps/polaris/src/host.ts */
export type CanvasHostMessage =
  | { type: "polaris-canvas:ready" }
  | { type: "polaris-canvas:opened"; projectId: string; title: string }
  | { type: "polaris-canvas:back" }
  | { type: "polaris-canvas:recharge"; message?: string }
  | { type: "polaris-canvas:credits-changed" };

/** 编辑页打开什么：已有画布、空白新画布、或从模板新建 */
export type CanvasTarget = { kind: "open"; id: string } | { kind: "new" } | { kind: "template"; id: string };
