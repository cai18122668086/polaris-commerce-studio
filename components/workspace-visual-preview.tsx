import { DisplayImage } from "./display-image";
import { ArrowRight, Sparkles } from "@/components/aurora/filled-icons";
import { WORKSPACE_REPLICA_EXAMPLES } from "@/lib/workspace-replica-examples";

export function WorkspaceVisualPreview({ method = "exact" }: { method?: "exact" | "style" }) {
  const style = method === "style";
  const { product, reference, result } = WORKSPACE_REPLICA_EXAMPLES[method];
  return <div className="workspace-visual-preview" aria-label="产品原图加构图参考得到商品视觉的示例">
    <figure><DisplayImage src={product.src} width={product.width} height={product.height} style={{ objectPosition: product.objectPosition }} alt="示例：白底商品原图" /><figcaption>你的产品图</figcaption></figure><span>＋</span>
    <figure><DisplayImage src={reference.src} width={reference.width} height={reference.height} style={{ objectPosition: reference.objectPosition }} alt="示例：喜欢的风格参考" /><figcaption>{style ? "喜欢的风格参考" : "想模仿的构图"}</figcaption></figure><ArrowRight size={20} />
    <figure><DisplayImage src={result.src} width={result.width} height={result.height} style={{ objectPosition: result.objectPosition }} alt="示例：复刻后的商品图" /><figcaption><Sparkles size={11} /> {style ? "风格模仿结果" : "一比一复刻结果"}</figcaption></figure>
  </div>;
}
