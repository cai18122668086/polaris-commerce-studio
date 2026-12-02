"use client";

import { useEffect, useState } from "react";
import { tickClock } from "./rules";

const PREFIX = "ecom-video:wait:";

function read(key: string): Record<string, number> {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(key) || "{}");
    return value && typeof value === "object" ? value as Record<string, number> : {};
  } catch {
    return {};
  }
}

/**
 * 等待时钟：active 里的每个 key 从第一次出现开始计时，存在 localStorage（按 scope 分开），
 * 刷新页面或后端自动重提都不归零；有在跑的就每 15 秒更新一次。返回「某个 key 已经等了多久」。
 */
export function useWaitClock(scope: string, active: string[]) {
  const signature = active.join("|");
  const [clock, setClock] = useState<{ since: Record<string, number>; now: number }>({ since: {}, now: 0 });
  useEffect(() => {
    const storageKey = PREFIX + scope;
    const keys = signature ? signature.split("|") : [];
    const update = () => {
      const now = Date.now();
      const since = tickClock(read(storageKey), keys, now);
      try {
        if (keys.length) window.localStorage.setItem(storageKey, JSON.stringify(since));
        else window.localStorage.removeItem(storageKey);
      } catch { /* 隐私模式等存不了：只在本页计时 */ }
      setClock({ since, now });
    };
    const first = setTimeout(update, 0);
    const timer = keys.length ? setInterval(update, 15_000) : undefined;
    return () => { clearTimeout(first); if (timer) clearInterval(timer); };
  }, [scope, signature]);
  return (key: string) => {
    const since = clock.since[key];
    return since === undefined ? 0 : Math.max(0, clock.now - since);
  };
}
