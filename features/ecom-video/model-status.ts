/**
 * 视频型号的上线状态（catalog 每个型号的 availability）。
 * coming_soon = 照常列出，灰掉写「即将上线」，不能选、不能当默认；后端提交也会拒绝。
 * 状态由后端登记表 + 运行时覆盖文件决定，页面不按型号名判断。
 */

export const COMING_SOON = "即将上线";

type Status = { id: string; label: string; availability?: string | null; availability_note?: string | null };

export const comingSoon = (model: Status | null | undefined) => model?.availability === "coming_soon";

/** 即将上线的型号下面那一句（后端没给说明时用通用的一句）。 */
export const soonNote = (model: Status) => model.availability_note?.trim() || `${COMING_SOON}，暂不可用`;

/** 默认型号：catalog 顺序（后端把默认的排第一）里第一个能用的；accept 是额外要求（比如要收首帧），都不满足时退到第一个能用的。 */
export function defaultModel<T extends Status>(models: T[], accept?: (model: T) => boolean): T | undefined {
  const open = models.filter(model => !comingSoon(model));
  return (accept && open.find(accept)) || open[0];
}

/**
 * 旧项目 / 旧草稿里存的型号现在是「即将上线」：换成哪个、提示哪句。
 * stored 是存下来的型号 id（可重复、可空）；没有要换的、或者没有能用的型号可换时返回 null。
 */
export function staleSwitch<T extends Status>(models: T[], stored: (string | null | undefined)[], accept?: (model: T) => boolean): { from: T[]; to: T; notice: string } | null {
  const from = models.filter(model => comingSoon(model) && stored.includes(model.id));
  const to = defaultModel(models, accept);
  if (!from.length || !to) return null;
  return { from, to, notice: `${from.map(model => model.label).join("、")} ${COMING_SOON}，暂不可用，已换成 ${to.label}。` };
}
