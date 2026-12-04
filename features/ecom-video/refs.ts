/* 创建页的参考图：商品图之外，用户可以另外放一张出镜人物照、一张场景照（都可选）。
   各功能共用（现在是穿搭上身；口播带货接入时同样用）：哪个功能收、几个位置叫什么，
   看 rules.ts 里 talkCopy(功能).refs。后端对应 backend/app/ecom_talk_refs.py：
   建项目时 roles 和图片一一对应；POST /talk/image-roles 自动判断每张图是什么。 */

export type RefRole = "product" | "person" | "scene";
export const REF_ROLES: readonly RefRole[] = ["product", "person", "scene"];

/** 三个位置在页面上叫什么（例如穿搭上身：服装或鞋 / 模特 / 场景） */
export type RefLabels = Record<RefRole, string>;

/** 放进来的一张图。how：pending 正在自动判断、auto 自动判断的、user 用户放进指定位置或改过的 */
export type RefPick<F = File> = { key: string; file: F; role: RefRole; how: "pending" | "auto" | "user" };

/** 人物照、场景照各最多一张 */
export const REF_SINGLE: readonly RefRole[] = ["person", "scene"];

export const countRole = (picks: readonly Pick<RefPick<unknown>, "role">[], role: RefRole) => picks.filter(pick => pick.role === role).length;

/** 自动判断回来了：给还在判断的那几张写上结果（结果不认识的按商品图）。 */
export function applyGuesses<F>(picks: RefPick<F>[], keys: string[], roles: readonly string[]): RefPick<F>[] {
  const guess = new Map(keys.map((key, index) => [key, (REF_ROLES as readonly string[]).includes(roles[index] ?? "") ? roles[index] as RefRole : "product"]));
  return picks.map(pick => pick.how === "pending" && guess.has(pick.key) ? { ...pick, role: guess.get(pick.key)!, how: "auto" } : pick);
}

/** 自动判断失败：还在判断的按商品图，用户可以自己改。 */
export const settleGuesses = <F>(picks: RefPick<F>[], keys: string[]): RefPick<F>[] =>
  picks.map(pick => pick.how === "pending" && keys.includes(pick.key) ? { ...pick, how: "auto" } : pick);

/** 还不能提交的原因（商品图有没有由 talkMissing 管）；空串表示可以。 */
export function refProblem(picks: readonly Pick<RefPick<unknown>, "role" | "how">[], labels: RefLabels) {
  if (picks.some(pick => pick.how === "pending")) return "正在识别图片";
  for (const role of REF_SINGLE) {
    if (countRole(picks, role) > 1) return `${labels[role]}只能放一张，多的请删掉或改成${labels.product}`;
  }
  return "";
}

/** 自动判断把哪几张放到了人物、场景位置：告诉用户一声，不对可以改。 */
export function guessNote(picks: readonly Pick<RefPick<unknown>, "role" | "how">[], labels: RefLabels) {
  const moved = REF_SINGLE.filter(role => picks.some(pick => pick.how === "auto" && pick.role === role));
  if (!moved.length) return "";
  return `自动认出了${moved.map(role => labels[role]).join("和")}照，已放到对应位置；不对可以在图下面改。`;
}

/** 框下面那句「出镜的人、场景从哪来」：按有没有上传来说。 */
export function refNote(picks: readonly Pick<RefPick<unknown>, "role">[], labels: RefLabels) {
  const person = countRole(picks, "person") ? `${labels.person}就是你上传的这位。` : `${labels.person}是虚构的普通人形象。`;
  const scene = countRole(picks, "scene") ? `${labels.scene}用你上传的照片。` : "";
  return person + scene;
}
