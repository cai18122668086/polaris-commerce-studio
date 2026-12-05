import { withBasePath } from "@/lib/base-path";

/** 面性图标（Remix fill），来自 public/aurora/icons.svg，名字见 design/DESIGN.md「图标」。 */
export function AuroraIcon({ name, size = 24, className }: { name: string; size?: number; className?: string }) {
  return (
    <svg className={className} width={size} height={size} aria-hidden="true" focusable="false" style={{ fill: "currentColor", flex: "none" }}>
      <use href={`${withBasePath("/aurora/icons.svg")}#i-${name}`} />
    </svg>
  );
}
