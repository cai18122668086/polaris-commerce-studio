/* 创建页的参考图：商品图之外，用户可以另外放一张出镜人物照、一张场景照（穿搭上身），
   或一张包装照（桌拍带货：放了就从开箱开始），都可选。
   各功能共用：哪个功能收、有哪几个位置、各叫什么，看 rules.ts 里 talkCopy(功能).refs
   （只出现登记了名字的位置）。后端对应 backend/app/ecom_talk_refs.py：
   建项目时 roles 和图片一一对应；POST /talk/image-roles 自动判断每张图是什么。 */

export type RefRole = "product" | "person" | "scene" | "package";
export const REF_ROLES: readonly RefRole[] = ["product", "person", "scene", "package"];

/** 各个位置在页面上叫什么（例如穿搭上身：服装或鞋 / 模特 / 场景；桌拍带货：商品图 / 包装照）。
    没写名字的位置这个功能不收。 */
export type RefLabels = { product: string } & Partial<Record<Exclude<RefRole, "product">, string>>;

/** 这个功能收的位置（商品图在最前） */
export const refRoles = (labels: RefLabels): RefRole[] => REF_ROLES.filter(role => role === "product" || Boolean(labels[role]));
const nameOf = (labels: RefLabels, role: RefRole) => labels[role] ?? labels.product;

/** 放进来的一张图。how：pending 正在自动判断、auto 自动判断的、user 用户放进指定位置或改过的 */
export type RefPick<F = File> = { key: string; file: F; role: RefRole; how: "pending" | "auto" | "user" };

/** 人物照、场景照、包装照各最多一张 */
export const REF_SINGLE: readonly RefRole[] = ["person", "scene", "package"];

export const countRole = (picks: readonly Pick<RefPick<unknown>, "role">[], role: RefRole) => picks.filter(pick => pick.role === role).length;

/** 自动判断回来了：给还在判断的那几张写上结果（结果不认识的、这个功能不收的按商品图）。
    人物、场景、包装位置已经有图（用户放的、前一批认出的），或者这一批认出了好几张同一种，
    多的按商品图：自动判断不会把用户卡在「只能放一张」上（12-06），那句提示只留给用户自己改出第二张时。 */
export function applyGuesses<F>(picks: RefPick<F>[], keys: string[], roles: readonly string[], allowed: readonly RefRole[] = REF_ROLES): RefPick<F>[] {
  const guess = new Map(keys.map((key, index) => [key, (allowed as readonly string[]).includes(roles[index] ?? "") ? roles[index] as RefRole : "product"]));
  const fresh = (pick: RefPick<F>) => pick.how === "pending" && guess.has(pick.key);
  const taken = new Set(picks.filter(pick => !fresh(pick) && REF_SINGLE.includes(pick.role)).map(pick => pick.role));
  return picks.map(pick => {
    if (!fresh(pick)) return pick;
    let role = guess.get(pick.key)!;
    if (REF_SINGLE.includes(role)) {
      if (taken.has(role)) role = "product";
      else taken.add(role);
    }
    return { ...pick, role, how: "auto" };
  });
}

/** 自动判断失败：还在判断的按商品图，用户可以自己改。 */
export const settleGuesses = <F>(picks: RefPick<F>[], keys: string[]): RefPick<F>[] =>
  picks.map(pick => pick.how === "pending" && keys.includes(pick.key) ? { ...pick, how: "auto" } : pick);

/** 还不能提交的原因（商品图有没有由 talkMissing 管）；空串表示可以。 */
export function refProblem(picks: readonly Pick<RefPick<unknown>, "role" | "how">[], labels: RefLabels) {
  if (picks.some(pick => pick.how === "pending")) return "正在识别图片";
  for (const role of REF_SINGLE) {
    if (countRole(picks, role) > 1) return `${nameOf(labels, role)}只能放一张，多的请删掉或改成${labels.product}`;
  }
  return "";
}

/** 自动判断把哪几张放到了人物、场景位置：告诉用户一声，不对可以改。 */
export function guessNote(picks: readonly Pick<RefPick<unknown>, "role" | "how">[], labels: RefLabels) {
  const moved = REF_SINGLE.filter(role => labels[role] && picks.some(pick => pick.how === "auto" && pick.role === role));
  if (!moved.length) return "";
  const photo = (name = "") => name.endsWith("照") ? name : `${name}照`;
  return `自动认出了${moved.map(role => photo(labels[role])).join("和")}，已放到对应位置；不对可以在图下面改。`;
}

/** 框下面那句「出镜的人、场景、开箱从哪来」：按有没有上传来说，只说这个功能收的位置。 */
export function refNote(picks: readonly Pick<RefPick<unknown>, "role">[], labels: RefLabels) {
  const person = labels.person ? (countRole(picks, "person") ? `${labels.person}就是你上传的这位。` : `${labels.person}是虚构的普通人形象。`) : "";
  const scene = labels.scene && countRole(picks, "scene") ? `${labels.scene}用你上传的照片。` : "";
  const unbox = labels.package ? (countRole(picks, "package") ? "放了包装照，片子从开箱开始。" : "放一张包装实拍照，片子会从开箱开始。") : "";
  return person + scene + unbox;
}
