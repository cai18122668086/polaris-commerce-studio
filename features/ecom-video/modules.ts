"use client";

import { useCallback, useEffect, useState } from "react";
import { ecomVideoApi } from "./api";

/** 板块里单独开关的两块：爆款复刻、无限画布（后端 POLARIS_ECOM_REFERENCE_ENABLED / POLARIS_ECOM_CANVAS_ENABLED）。 */
export type EcomModule = "reference" | "canvas";
export type EcomModuleState = "loading" | "open" | "soon" | "error";

export const MODULE_TITLES: Record<EcomModule, string> = { reference: "爆款复刻", canvas: "无限画布" };

/** 没开的那一块：直接输地址进来也只显示「即将上线」。读不到目录时不放行，给重试。 */
export function useEcomModule(workspaceId: string | undefined, module: EcomModule) {
  const [result, setResult] = useState<{ key: string; state: EcomModuleState }>();
  const [attempt, setAttempt] = useState(0);
  const key = `${workspaceId ?? ""}:${attempt}`;
  useEffect(() => {
    if (!workspaceId) return;
    let alive = true;
    void ecomVideoApi(workspaceId).catalog()
      .then(catalog => { if (alive) setResult({ key, state: (module === "canvas" ? catalog.canvas_enabled : catalog.reference_enabled) ? "open" : "soon" }); })
      .catch(() => { if (alive) setResult({ key, state: "error" }); });
    return () => { alive = false; };
  }, [workspaceId, module, key]);
  const retry = useCallback(() => setAttempt(value => value + 1), []);
  return { state: result?.key === key ? result.state : "loading" as EcomModuleState, retry };
}
