"use client";

import { useEffect, useState } from "react";
import type { EcomVideoApi, TalkPersonSource } from "@/features/ecom-video/api";
import { PERSON_KIND_NAMES, TALK_GENDERS, genderName, personLabel, type PersonChoice, type TalkGender } from "@/features/ecom-video/rules";
import { mediaUrl } from "@/lib/api/base-url";
import { Options, Pill } from "./create-box";
import styles from "./ecom-video.module.css";
import own from "./person-source.module.css";

/** 形象库里能选的（我的形象、固定形象）。读不到就当没有，不挡创建。 */
function useSources(api: EcomVideoApi) {
  const [items, setItems] = useState<TalkPersonSource[]>([]);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    let alive = true;
    void api.talkPersonSources().then(list => { if (alive) setItems(list); }).catch(() => undefined).finally(() => { if (alive) setLoaded(true); });
    return () => { alive = false; };
  }, [api]);
  return { items, loaded };
}

/** 口播带货创建页的「出镜人物」：虚构的普通人（选女 / 男），或从形象库选一个（我的形象、固定形象；公共数字人不接）。
    上传了人物照时以照片为准，这里只显示「上传的照片」。 */
export function PersonSource({ api, uploaded, choice, gender, onChoice, onGender }: {
  api: EcomVideoApi; uploaded: boolean; choice: PersonChoice; gender: TalkGender; onChoice: (choice: PersonChoice) => void; onGender: (gender: TalkGender) => void;
}) {
  const sources = useSources(api);
  const label = personLabel(choice, gender, uploaded);
  if (uploaded) return <span className={styles.pill} data-static title="上传了人物照，出镜的人就是照片里这位"><span>出镜人物</span><b>{label}</b></span>;
  return <Pill label="出镜人物" value={label} wide>{close => <div className={own.panel}>
    <section className={own.section}>
      <h4>虚构的普通人</h4>
      <Options items={[...TALK_GENDERS]} value={choice.kind === "fiction" ? gender : ("" as TalkGender)} render={item => `虚构 · ${genderName(item)}`}
        onPick={item => { onGender(item); onChoice({ kind: "fiction" }); close(); }} />
    </section>
    {(["avatar", "persona"] as const).map(kind => {
      const list = sources.items.filter(item => item.kind === kind);
      return <section key={kind} className={own.section}>
        <h4>{PERSON_KIND_NAMES[kind]}</h4>
        {list.length ? <div className={own.grid}>{list.map(item => {
          const picked = choice.kind === kind && choice.id === item.id;
          return <button key={item.id} type="button" className={own.item} aria-pressed={picked} title={item.name}
            onClick={() => { onChoice({ kind, id: item.id, name: item.name, voice: item.voice }); close(); }}>
            <img src={mediaUrl(item.cover_url)} alt={item.name} loading="lazy" /><span>{item.name}</span>
          </button>;
        })}</div> : <p className={own.empty}>{sources.loaded ? `还没有${PERSON_KIND_NAMES[kind]}，可以去视频创作的形象库添加，或者直接上传人物照。` : "读取中"}</p>}
      </section>;
    })}
  </div>}</Pill>;
}
