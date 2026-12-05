"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ImagePlus, X } from "@/components/aurora/filled-icons";
import type { EcomVideoApi } from "@/features/ecom-video/api";
import { acceptImages } from "@/features/ecom-video/rules";
import { applyGuesses, countRole, REF_ROLES, refRoles, settleGuesses, type RefLabels, type RefPick, type RefRole } from "@/features/ecom-video/refs";
import styles from "./ecom-video.module.css";
import own from "./ref-slots.module.css";

/** 创建页的参考图状态：商品图 + 可选的人物照、场景照或包装照（各功能共用，见 features/ecom-video/refs.ts）。
    放进商品位置的图会自动判断一次是商品、人物还是场景（不扣费），结果显示在图下面，用户可以改；
    判断出来的位置这个功能不收（roles 里没有）时按商品图。 */
export function useRefPicks(api: Pick<EcomVideoApi, "talkImageRoles">, maxImages: number, roles: readonly RefRole[] = REF_ROLES) {
  const [picks, setPicks] = useState<RefPick[]>([]);
  const [fileNote, setFileNote] = useState("");
  const serial = useRef(0);
  const add = (list: FileList | File[] | null, slot: RefRole) => {
    if (!list) return;
    const incoming = Array.from(list);
    // 人物、场景位置各一张；商品位置按功能的上限（人物、场景另算）
    const room = slot === "product" ? maxImages - countRole(picks, "product") : 1 - countRole(picks, slot);
    const { taken, note } = acceptImages(0, incoming, Math.max(0, room));
    setFileNote(room <= 0 && incoming.length ? (slot === "product" ? `最多 ${maxImages} 张` : "这个位置只能放一张，先删掉原来的") : note);
    if (!taken.length) return;
    const fresh: RefPick[] = taken.map(file => ({ key: `ref-${++serial.current}`, file, role: slot, how: slot === "product" ? "pending" : "user" }));
    setPicks(current => [...current, ...fresh]);
    if (slot !== "product") return;
    const keys = fresh.map(pick => pick.key);
    api.talkImageRoles(taken)
      .then(guessed => setPicks(current => applyGuesses(current, keys, guessed, roles)))
      .catch(() => setPicks(current => settleGuesses(current, keys)));
  };
  const setRole = (key: string, role: RefRole) => setPicks(current => current.map(pick => pick.key === key ? { ...pick, role, how: "user" } : pick));
  const remove = (key: string) => { setFileNote(""); setPicks(current => current.filter(pick => pick.key !== key)); };
  return { picks, add, setRole, remove, fileNote };
}

export type RefPicksState = ReturnType<typeof useRefPicks>;

function useUrls(picks: RefPick[]) {
  const urls = useMemo(() => new Map(picks.map(pick => [pick.key, URL.createObjectURL(pick.file)])), [picks]);
  useEffect(() => () => urls.forEach(url => URL.revokeObjectURL(url)), [urls]);
  return urls;
}

/** 各个位置：商品图（必填，可多张），加上这个功能收的人物、场景或包装（可选，各一张）。每张图下面可以改它是什么。 */
export function RefSlots({ state, labels, maxImages }: { state: RefPicksState; labels: RefLabels; maxImages: number }) {
  const urls = useUrls(state.picks);
  const group = (role: RefRole) => {
    const items = state.picks.filter(pick => pick.role === role);
    const limit = role === "product" ? maxImages : 1;
    return <div className={own.group} key={role}>
      <span className={own.label}>{labels[role]}{role === "product" ? <small>必填</small> : <small>可选</small>}</span>
      <div className={own.row}>
        {items.map(pick => <figure key={pick.key} className={styles.slot} data-pending={pick.how === "pending" || undefined}>
          <img src={urls.get(pick.key)} alt={labels[pick.role] ?? labels.product} />
          <select className={own.role} value={pick.role} disabled={pick.how === "pending"} aria-label="这张图是"
            title={pick.how === "pending" ? "正在识别" : pick.how === "auto" ? "自动识别的，不对可以改" : undefined}
            onChange={event => state.setRole(pick.key, event.target.value as RefRole)}>
            {refRoles(labels).map(item => <option key={item} value={item}>{pick.how === "pending" ? "识别中" : labels[item]}</option>)}
          </select>
          <button type="button" aria-label={`移除这张${labels[pick.role] ?? labels.product}`} onClick={() => state.remove(pick.key)}><X size={11} /></button>
        </figure>)}
        {items.length < limit && <label className={`${styles.slot} ${styles.slotAdd}`}>
          <ImagePlus size={18} /><span>{labels[role]}</span><small>{role === "product" ? `${items.length}/${maxImages}` : "选填"}</small>
          <input type="file" accept="image/jpeg,image/png,image/webp" multiple={role === "product"} hidden
            onChange={event => { state.add(event.target.files, role); event.target.value = ""; }} />
        </label>}
      </div>
    </div>;
  };
  return <div className={own.groups}>{refRoles(labels).map(group)}</div>;
}

