import Link from "next/link";
import { BrandMark } from "@/components/brand-mark";
import { withBasePath } from "@/lib/base-path";

export function AuthShell({ title, description, children, footer }: { title: string; description?: string; children: React.ReactNode; footer?: React.ReactNode }) {
  return (
    <main className="auth-page">
      <aside className="auth-visual" aria-hidden="true">
        <img src={withBasePath("/brand/kv-glass2.webp")} alt="" />
        <img className="auth-visual__lockup" src={withBasePath("/aurora/lockup-ondark.svg")} alt="" />
        <div className="auth-visual__copy"><strong>让好商品，一眼出彩</strong><span>主图、详情页、场景图和视频，一个工作台做完</span></div>
      </aside>
      <section className="auth-card" aria-labelledby="auth-title">
      <Link className="auth-card__brand" href="/" aria-label="极光商绘"><BrandMark /></Link>
      <div className="auth-card__heading"><p className="auth-card__eyebrow">极光商绘账号</p><h1 id="auth-title">{title}</h1>{description ? <p>{description}</p> : null}</div>
      {children}{footer ? <div className="auth-card__footer">{footer}</div> : null}
    </section></main>
  );
}
