import { ArrowRight } from "lucide-react";
import styles from "./video-studio.module.css";

/** 数字人口播首页页头（2026-12-06 视频工作台，模板 A）：标题 + 一句话 + 主按钮，右侧不放插画。
    数字必须是真实数量（C9）：形象/声音还在加载或读取失败时传 null，不显示数字，也不显示 0。 */
export function StudioIntro({ avatarCount, voiceCount, onCreate }: { avatarCount: number | null; voiceCount: number | null; onCreate: () => void }) {
  const facts = [avatarCount !== null && `${avatarCount} 个可用形象`, voiceCount !== null && `${voiceCount} 个系统音色`].filter(Boolean);
  return <section className={styles.studioIntro} aria-label="数字人口播">
    <div>
      <h1>数字人口播</h1>
      <p>一条好文案，变成一批能发的视频：文案、口播、剪辑、成片四步走完，封面、标题、正文一起备好。</p>
      {facts.length > 0 && <p className={styles.introFacts}>{facts.join(" · ")}</p>}
    </div>
    <button type="button" className={styles.primaryButton} onClick={onCreate}>从文案开始<ArrowRight size={17} /></button>
  </section>;
}
