"""无限画布 e2e 检查：在和正式站一样的 CSP 下，把三个模板的上传位都传上图，再看下游节点能拿到参考图。

正式站网关给 /canvas-studio/* 加了严格 CSP（connect-src 只放 'self'，fetch data:/blob: 会被拦），
dev 预览站没有这个头。本脚本在浏览器里给页面补上同样的头，所以在 dev 上也能测出 CSP 问题。

不改 dev 网关、不出片、不扣积分（只上传素材）。用 Playwright（Python）：
    python upload_csp_check.py --base http://127.0.0.1:3130 \
        --product /path/product.png --person /path/person.png [--canvas-dist apps/polaris/dist] [--keep]
--canvas-dist：/canvas-studio/* 直接用本地构建产物（没部署前先测新代码）。
退出码 0 = 全部通过；有 CSP 拦截、页面报错、上传位没传上、下游拿不到参考图都算失败。
"""
import argparse, json, mimetypes, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

# 和正式网关（caddy-ecom-patch.py）给 /canvas-studio/* 的头保持一致；主站页面只差 frame-ancestors。
PROD_CSP = ("default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'self'; form-action 'self'; "
            "img-src 'self' data: blob: https://alicdn.com https://*.alicdn.com https://taobaocdn.com https://*.taobaocdn.com https://tbcdn.cn https://*.tbcdn.cn https://360buyimg.com https://*.360buyimg.com; "
            "font-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self' http://localhost:8765/v1/enrollment http://127.0.0.1:8765/v1/enrollment; worker-src 'self' blob:; manifest-src 'self'; media-src 'self' blob:")
# 模板标题 → (上传位 → 用哪张图, 上传后要检查参考图的下游节点)
TEMPLATES = {
    "四镜头带货短片": ({"product": "product"}, "frame-1"),
    "商品图 + 模特图 → 上身图 → 展示视频": ({"product": "product", "model": "person"}, "wear"),
    "商品图 → 多场景图 → 商拍视频": ({"product": "product"}, "scene-bath"),
}
WATCH_CSP = """document.addEventListener("securitypolicyviolation", (e) => console.error("CSP-VIOLATION " + e.effectiveDirective + " " + e.blockedURI + " @" + location.pathname));"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:3130")
    ap.add_argument("--product", required=True)
    ap.add_argument("--person", required=True)
    ap.add_argument("--canvas-dist")
    ap.add_argument("--templates", nargs="*", default=list(TEMPLATES))
    ap.add_argument("--shots")
    ap.add_argument("--keep", action="store_true", help="保留测试画布（默认测完删掉）")
    ap.add_argument("--dev-user", default="usr_development", help="删测试画布时带的开发用户头（只对 dev 有效）")
    a = ap.parse_args()
    files = {"product": a.product, "person": a.person}
    problems, created = [], []
    log = lambda *x: print(time.strftime("%H:%M:%S"), *x, flush=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, locale="zh-CN")
        ctx.add_init_script(WATCH_CSP)
        dist = Path(a.canvas_dist).resolve() if a.canvas_dist else None

        def handle(route):
            req = route.request
            path = req.url.split(a.base, 1)[-1].split("?")[0].split("#")[0]
            if dist and path.startswith("/canvas-studio/"):
                rel = path[len("/canvas-studio/"):] or "index.html"
                f = dist / rel
                if not f.is_file():
                    return route.fulfill(status=404, body="not found")
                headers = {"content-type": mimetypes.guess_type(f.name)[0] or "application/octet-stream"}
                if req.resource_type == "document":
                    headers["content-security-policy"] = PROD_CSP
                return route.fulfill(status=200, body=f.read_bytes(), headers=headers)
            if req.resource_type != "document":
                return route.continue_()
            r = route.fetch()
            h = dict(r.headers)
            h["content-security-policy"] = PROD_CSP if path.startswith("/canvas-studio/") else PROD_CSP.replace("frame-ancestors 'self'", "frame-ancestors 'none'")
            return route.fulfill(response=r, headers=h)

        ctx.route(lambda url: url.startswith(a.base), handle)
        page = ctx.new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text[:300]) if m.type == "error" and ("CSP-VIOLATION" in m.text or "Content Security Policy" in m.text) else None)
        page.on("pageerror", lambda e: errors.append("pageerror " + str(e)[:300]))
        page.on("response", lambda r: errors.append(f"{r.status} {r.request.method} {r.url[len(a.base):][:120]}") if r.status >= 400 and "/api/" in r.url and not r.url.endswith("/library/state") else None)

        for title in a.templates:
            slots, downstream = TEMPLATES[title]
            errors.clear()
            log("模板", title)
            page.goto(a.base + "/ecom-video/canvas", wait_until="networkidle", timeout=90000)
            # 列表加载完再点；确认弹出的是这个模板再「使用」（列表还在排版时偶尔会点到别的卡片）
            page.wait_for_timeout(1000)
            for _ in range(3):
                page.locator(f"text={title}").last.click()
                dialog = page.get_by_role("dialog")
                try:
                    dialog.get_by_text(title).first.wait_for(timeout=5000)
                    break
                except Exception:
                    page.keyboard.press("Escape"); page.wait_for_timeout(800)
            page.get_by_role("dialog").get_by_text("使用此模板").click(timeout=15000)
            frame = None
            for _ in range(60):
                frame = next((f for f in page.frames if "/canvas-studio/" in f.url), None)
                if frame and frame.locator("[data-upload-slot]").count() >= len(slots):
                    break
                page.wait_for_timeout(500)
            if not frame:
                problems.append(f"{title}: 画布没打开"); continue
            project = frame.url.rsplit("/", 1)[-1]
            created.append(project)
            found = sorted(frame.locator("[data-upload-slot]").evaluate_all("els => els.map(e => e.dataset.uploadSlot)"))
            if found != sorted(slots):
                problems.append(f"{title}: 上传位 {found}，应为 {sorted(slots)}")
            if a.shots:
                page.wait_for_timeout(800)
                page.screenshot(path=str(Path(a.shots) / f"template-{list(TEMPLATES).index(title) + 1}-upload-area.png"))
            for slot, kind in slots.items():
                button = frame.locator(f'[data-upload-slot="{slot}"]')
                if not button.count():
                    continue
                try:
                    with page.expect_response(lambda r: r.request.method == "POST" and "/gen/workspaces/" in r.url and r.url.endswith("/assets"), timeout=30000) as resp:
                        with page.expect_file_chooser(timeout=10000) as chooser:
                            button.click(timeout=10000)
                        chooser.value.set_files(files[kind])
                except Exception as error:
                    problems.append(f"{title}: {slot} 的上传按钮点不到：{str(error).splitlines()[0][:160]}")
                    if a.shots:
                        page.screenshot(path=str(Path(a.shots) / f"upload-blocked-{slot}.png"))
                    continue
                ok = resp.value.ok
                try:
                    frame.locator(f'[data-node-id="{slot}"] img').first.wait_for(timeout=20000)
                except Exception:
                    ok = False
                log("  上传", slot, "成功" if ok else "失败", resp.value.status)
                if not ok:
                    problems.append(f"{title}: {slot} 没传上")
            page.wait_for_timeout(1500)
            frame.locator(f'[data-node-id="{downstream}"]').click()
            try:
                frame.locator('div[tabindex="0"][aria-label] img').first.wait_for(timeout=10000)
                refs = frame.locator('div[tabindex="0"][aria-label] img').count()
                log("  下游", downstream, "参考图", refs)
                if refs < len(slots):
                    problems.append(f"{title}: {downstream} 只看到 {refs} 张参考图")
            except Exception:
                problems.append(f"{title}: {downstream} 面板里没有参考图")
            if a.shots:
                page.screenshot(path=str(Path(a.shots) / f"template-{list(TEMPLATES).index(title) + 1}-uploaded.png"))
            if errors:
                problems.append(f"{title}: " + " | ".join(errors[:6]))
        if not a.keep:
            for project in created:
                r = ctx.request.delete(f"{a.base}/api/v1/ecom-video/workspaces/ws_development/canvas/storage/projects/{project}", headers={"X-User-Id": a.dev_user})
                log("删测试画布", project, r.status)
        browser.close()
    print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False, indent=1))
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
