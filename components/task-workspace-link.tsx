"use client";

import type { AnchorHTMLAttributes } from "react";
import { withBasePath } from "@/lib/base-path";

/** Open saved tasks in a fresh document, including same-workspace links. */
// 整页跳转不经过 Next 路由，站点挂在子路径（如预览的 /site）时要自己补前缀；正式环境前缀为空，地址不变。
export function TaskWorkspaceLink({ children, href, ...props }: AnchorHTMLAttributes<HTMLAnchorElement> & { href: string }) {
  return <a {...props} href={withBasePath(href)}>{children}</a>;
}

export function openTaskWorkspace(href: string) {
  window.location.assign(new URL(withBasePath(href), window.location.origin).href);
}

export function replaceTaskWorkspace(href: string) {
  window.location.replace(new URL(withBasePath(href), window.location.origin).href);
}
