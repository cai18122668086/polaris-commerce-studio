import { redirect } from "next/navigation";

/** /pricing 没有单独页面，跳到首页价格区。 */
export default function PricingRedirect() {
  redirect("/#pricing");
}
