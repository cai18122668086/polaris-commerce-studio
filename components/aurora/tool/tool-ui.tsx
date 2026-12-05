"use client";

/**
 * 墨夜极光 · 单图工具通用部件（2026-12-04，画布 t3–t5）。
 * 左侧一列设置面板（ToolPanel）+ 右侧结果区（ToolStage）；面板里的字段、上传格、胶囊选项、
 * 场景卡和底部生成条都在这里，工作台组件只管业务逻辑。样式见 tool-ui.module.css（不走主题生成器）。
 */
import type { ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import { AuroraIcon } from "@/components/aurora/aurora-icon";
import { ImageDropZone } from "@/components/image-drop-zone";
import { useAssetAccessUrl } from "@/features/assets/api/assets";
import { usePreviewVisibility } from "@/features/assets/hooks/use-preview-visibility";
import styles from "./tool-ui.module.css";

export { styles as toolStyles };

export function ToolLayout({ panel, children }: { panel: ReactNode; children: ReactNode }) {
  return <div className={styles.layout}>{panel}<section className={styles.stage} aria-label="生成结果">{children}</section></div>;
}

export function ToolPanel({ children, footer, label = "生成设置" }: { children: ReactNode; footer: ReactNode; label?: string }) {
  return <aside className={styles.panel} aria-label={label}>{children}<div className={styles.submit}>{footer}</div></aside>;
}

export function ToolField({ label, required, optional, hint, action, children }: {
  label: string; required?: boolean; optional?: boolean; hint?: ReactNode; action?: ReactNode; children: ReactNode;
}) {
  return <div className={styles.field}>
    <div className={styles.fieldHead}>
      <span>{label}{required && <em>必填</em>}{optional && <i>选填</i>}</span>
      {action}
    </div>
    {children}
    {hint && <p className={styles.hint}>{hint}</p>}
  </div>;
}

function AssetTile({ workspaceId, assetId, onRemove, disabled, label }: { workspaceId?: string; assetId: string; onRemove?: () => void; disabled?: boolean; label: string }) {
  const { ref, visible } = usePreviewVisibility<HTMLSpanElement>();
  const access = useAssetAccessUrl(workspaceId, visible ? assetId : undefined, "thumbnail");
  return <span ref={ref} className={styles.tile}>
    {access.data?.url ? <img src={access.data.url} alt={label} loading="lazy" decoding="async" /> : <LoaderCircle className="spin" size={18} aria-label="正在加载预览" />}
    {onRemove && !disabled && <button type="button" className={styles.tileRemove} onClick={onRemove} aria-label={`移除${label}`}><AuroraIcon name="close" size={12} /></button>}
  </span>;
}

/** 已选素材缩略图 + 「加图」格（可拖拽、可点选），下面一行「从素材库选」。 */
export function AssetTiles({ workspaceId, title, ids, max = 8, uploading, disabled, onFiles, onRemove, onOpenLibrary }: {
  workspaceId?: string; title: string; ids: string[]; max?: number; uploading: boolean; disabled: boolean;
  onFiles: (files: File[]) => void | Promise<void>; onRemove: (id: string) => void; onOpenLibrary?: () => void;
}) {
  const room = Math.max(0, max - ids.length);
  return <ImageDropZone label={title} className={styles.drop} multiple maxFiles={room} disabled={disabled} busy={uploading} onFiles={onFiles} showHint={false}>
    {({ openFileDialog, disabled: blocked, busy }) => <>
      <div className={styles.tiles}>
        {ids.map((id, index) => <AssetTile key={id} workspaceId={workspaceId} assetId={id} disabled={disabled} label={`${title} ${index + 1}`} onRemove={() => onRemove(id)} />)}
        {room > 0 && !disabled && <button type="button" className={styles.addTile} onClick={openFileDialog} disabled={blocked}>
          {busy ? <LoaderCircle className="spin" size={20} /> : <AuroraIcon name="add" size={22} />}
          <span>{busy ? "上传中" : ids.length ? "加图" : "上传"}</span>
        </button>}
      </div>
      {onOpenLibrary && !disabled && <button type="button" className={styles.linkButton} aria-haspopup="dialog" onClick={onOpenLibrary} disabled={busy}>
        <AuroraIcon name="folder" size={16} />从素材库选
      </button>}
    </>}
  </ImageDropZone>;
}

export function ChipChoice<T extends string | number>({ label, value, options, onChange, disabled }: {
  label: string; value: T; options: readonly { value: T; label: string }[]; onChange: (value: T) => void; disabled?: boolean;
}) {
  return <div className={styles.chips} role="radiogroup" aria-label={label}>
    {options.map(option => <button key={String(option.value)} type="button" role="radio" aria-checked={option.value === value} disabled={disabled} onClick={() => onChange(option.value)}>{option.label}</button>)}
  </div>;
}

/** 快捷描述：点一下把这段话写进描述框，再点一下拿掉。图片卡（场景）和文字胶囊两种样子。 */
export function PromptPresets({ presets, text, onChange, disabled, label }: {
  presets: readonly { label: string; prompt: string; image?: string }[]; text: string; onChange: (text: string) => void; disabled?: boolean; label: string;
}) {
  const toggle = (prompt: string) => {
    const parts = text.split(/[；;\n]/).map(part => part.trim()).filter(Boolean);
    const next = parts.includes(prompt) ? parts.filter(part => part !== prompt) : [prompt, ...parts];
    onChange(next.join("；"));
  };
  const withImages = presets.some(preset => preset.image);
  return <div className={withImages ? styles.presetCards : styles.chips} role="group" aria-label={label}>
    {presets.map(preset => {
      const active = text.split(/[；;\n]/).map(part => part.trim()).includes(preset.prompt);
      return <button key={preset.label} type="button" aria-pressed={active} disabled={disabled} onClick={() => toggle(preset.prompt)} title={preset.prompt}>
        {preset.image && <img src={preset.image} alt="" loading="lazy" decoding="async" />}
        <span>{preset.label}</span>
      </button>;
    })}
  </div>;
}

export function SubmitBar({ cost, note, tone = "info", action }: { cost?: ReactNode; note?: ReactNode; tone?: "info" | "error" | "ready"; action: ReactNode }) {
  return <>
    {(cost || note) && <div className={styles.submitMeta}>
      {note && <p data-tone={tone} role={tone === "error" ? "alert" : undefined}>{note}</p>}
      {cost && <span>{cost}</span>}
    </div>}
    {action}
  </>;
}

export function StageEmpty({ icon = "image", title, text }: { icon?: string; title: string; text: string }) {
  return <div className={styles.empty}>
    <span><AuroraIcon name={icon} size={24} /></span>
    <strong>{title}</strong>
    <p>{text}</p>
  </div>;
}

export function StageHead({ title, meta, action }: { title: string; meta?: ReactNode; action?: ReactNode }) {
  return <div className={styles.stageHead}><h2>{title}{meta && <small>{meta}</small>}</h2>{action}</div>;
}

/** 效果示例：一张「原图 → 成品」对比图，左半是原图。 */
export function BeforeAfterExample({ image, caption, comparison = true }: { image: string; caption: string; comparison?: boolean }) {
  return <figure className={styles.example}>
    <span><img src={image} alt={comparison ? `${caption}：原图和成品对比` : `${caption}：成品示例`} loading="lazy" decoding="async" width={1200} height={800} />{comparison && <><i>原图</i><i>成品</i></>}</span>
    <figcaption>{caption}</figcaption>
  </figure>;
}
