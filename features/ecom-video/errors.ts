"use client";

import { ApiError } from "@/lib/api/api-error";
import { errorMessage, isInsufficientCreditsError } from "@/lib/api/request";
import { reportCreditShortfall } from "@/lib/billing/insufficient-credits";

export const CREDIT_SHORTFALL_TEXT = "积分不足，这次没有提交。充值后回到本页继续，已填的内容和已出的画面都还在。";

/**
 * 接口失败 → 页面上显示的一句话。
 * 积分不足（402）时同时拉起全站的「充值积分」提示条（app/providers 里的 CreditShortfallNotice）。
 */
export function failureText(reason: unknown): string {
  if (isInsufficientCreditsError(reason)) {
    reportCreditShortfall(reason instanceof ApiError ? reason.details : undefined);
    return CREDIT_SHORTFALL_TEXT;
  }
  return errorMessage(reason);
}
