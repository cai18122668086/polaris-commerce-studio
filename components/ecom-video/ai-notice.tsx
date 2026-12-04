import { AI_CONTENT_NOTE } from "@/features/ecom-video/rules";
import styles from "./ai-notice.module.css";

/** 发布提醒「发布时按平台规则标注 AI 生成内容」。电商视频各功能共用（口播带货先接，桌拍带货复用）：
    放在成片旁边、创建页框下面。inline 时只是一行小字，不加图标和底色。 */
export function AiNotice({ inline }: { inline?: boolean }) {
  return <p className={styles.notice} data-inline={inline || undefined}>{AI_CONTENT_NOTE}</p>;
}
