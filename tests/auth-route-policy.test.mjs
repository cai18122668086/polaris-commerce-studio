import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { build } from "esbuild";

const root = path.resolve(fileURLToPath(new URL("..", import.meta.url)));
const utf8 = (relativePath) => readFile(path.join(root, relativePath), "utf8");

async function importBundled(entry) {
  const directory = await mkdtemp(path.join(os.tmpdir(), "polaris-auth-test-"));
  const output = path.join(directory, "module.mjs");
  await build({
    absWorkingDir: root,
    entryPoints: [entry],
    bundle: true,
    format: "esm",
    platform: "node",
    outfile: output,
    logLevel: "silent",
  });
  const importedModule = await import(`${pathToFileURL(output).href}?t=${Date.now()}`);
  await rm(directory, { recursive: true, force: true });
  return importedModule;
}

test("auth and legal routes are public and account does not require a workspace", async () => {
  const routes = await importBundled("lib/auth/routes.ts");
  assert.equal(routes.isPublicRoute("/auth/login"), true);
  assert.equal(routes.isPublicRoute("/auth/register"), true);
  assert.equal(routes.isPublicRoute("/legal/terms"), true);
  assert.equal(routes.isPublicRoute("/legal/privacy"), true);
  // 商用站点：首页（含价格）、帮助中心、灵感专区对未登录访客公开
  assert.equal(routes.isPublicRoute("/"), true);
  assert.equal(routes.isPublicRoute("/help"), true);
  assert.equal(routes.isPublicRoute("/inspiration"), true);
  assert.equal(routes.routeRequiresWorkspace("/"), false);
  assert.equal(routes.isPublicRoute("/assets"), false);
  // 不存在的页面显示 404，不跳登录；需要登录的目录下的未知子路径仍要登录
  assert.equal(routes.isPublicRoute("/helpdesk"), true);
  assert.equal(routes.isPublicRoute("/no-such-page-xyz"), true);
  assert.equal(routes.isPublicRoute("/pricing"), true);
  assert.equal(routes.isPublicRoute("/workspace/no-such"), false);
  assert.equal(routes.isPublicRoute("/video-studio/x"), false);
  assert.equal(routes.isPublicRoute("/admin"), false);
  assert.equal(routes.isPublicRoute("/commerce-crawler"), false);
  assert.equal(routes.routeRequiresWorkspace("/account"), false);
  assert.equal(routes.routeRequiresWorkspace("/legal/privacy"), false);
  assert.equal(routes.routeRequiresWorkspace("/assets"), true);
});

test("every top-level app route is either public or listed as signed-in", async () => {
  const { readdir } = await import("node:fs/promises");
  const routes = await importBundled("lib/auth/routes.ts");
  const publicRoots = new Set(["auth", "legal", "help", "inspiration", "pricing"]);
  const entries = await readdir(path.join(root, "app"), { withFileTypes: true });
  const roots = entries.filter((entry) => entry.isDirectory() && !/^[(_@[]/.test(entry.name)).map((entry) => entry.name);
  for (const name of roots) {
    if (publicRoots.has(name)) continue;
    assert.ok(routes.SIGNED_IN_ROUTE_ROOTS.includes(name), `app/${name} 需要加进 SIGNED_IN_ROUTE_ROOTS`);
    assert.equal(routes.isPublicRoute(`/${name}`), false, name);
  }
});

test("rate-limited auth requests show a friendly message", async () => {
  const { rateLimitMessage } = await importBundled("features/auth/api/auth.ts");
  assert.equal(rateLimitMessage("30"), "操作太频繁了，请 1 分钟后再试。");
  assert.equal(rateLimitMessage(null), "操作太频繁了，请 1 分钟后再试。");
  assert.equal(rateLimitMessage("1800"), "操作太频繁了，请 30 分钟后再试。");
});

test("auth checks terminate stalled SDK work and abort slow requests", async () => {
  const { withAuthTimeout, authRequestInit } = await importBundled("lib/auth/request-timeout.ts");
  await assert.rejects(withAuthTimeout(new Promise(() => {}), 20), /AUTH_CHECK_TIMEOUT/);
  assert.equal(await withAuthTimeout(Promise.resolve(true), 20), true);
  const pending = authRequestInit({ credentials: "include" }, 20);
  await withAuthTimeout(new Promise((resolve) => pending.signal.addEventListener("abort", resolve)), 2000);
  assert.equal(pending.signal.aborted, true);
  assert.equal(pending.credentials, "include");
  const caller = new AbortController();
  const combined = authRequestInit({ signal: caller.signal });
  caller.abort();
  assert.equal(combined.signal.aborted, true);
});

test("registration requires explicit agreement and opens legal documents without leaving the form", async () => {
  const [registerForm, registerPage, authApi, globalStyles] = await Promise.all([
    utf8("features/auth/components/register-form.tsx"),
    utf8("app/auth/register/page.tsx"),
    utf8("features/auth/api/auth.ts"),
    utf8("app/globals.css"),
  ]);
  assert.match(registerForm, /if \(!acceptedAgreements\)/);
  assert.doesNotMatch(registerForm, /acceptedCrossBorder/);
  assert.doesNotMatch(registerPage, /description=/);
  assert.match(registerForm, /signUpWithEmailPassword\(email, password\)/);
  assert.ok(registerForm.indexOf("if (!acceptedAgreements)") < registerForm.indexOf("signUpWithEmailPassword(email, password)"));
  assert.match(registerForm, /target="_blank"/);
  assert.match(registerForm, /rel="noreferrer"/);
  assert.match(registerForm, /password\.length > 0/);
  assert.match(registerForm, /password\.length >= 8 && password\.length < 100/);
  assert.match(registerForm, /\/\[A-Za-z\]\//);
  assert.match(registerForm, /\/\[0-9\]\//);
  assert.match(registerForm, /密码要求/);
  assert.match(registerForm, /至少包含一个英文字母/);
  assert.doesNotMatch(registerForm, /建议使用未在其他网站使用过的密码/);
  assert.match(authApi, /"Password must contain at least one alphabet": "密码至少需要包含一个英文字母。"/);
  assert.match(authApi, /"Password must contain at least one number": "密码至少需要包含一个数字。"/);
  assert.match(globalStyles, /\.auth-password-rule--invalid/);
});

test("legal documents use confirmed operator details and actual data flows", async () => {
  const terms = await utf8("app/legal/terms/page.tsx");
  const privacy = await utf8("app/legal/privacy/page.tsx");

  for (const document of [terms, privacy]) {
    assert.match(document, /揭阳市腾利科技服务有限公司/);
    assert.match(document, /人工智能处理环境/);
    assert.match(document, /一个月/);
    assert.doesNotMatch(document, /蕉点AI|武汉光瞳科技有限公司/);
  }

  assert.match(terms, /用于模型训练/);
  assert.match(privacy, /1474953130@qq\.com/);
  assert.match(privacy, /广东省揭阳市揭东区新亨商务中心1407/);
  assert.match(privacy, /中国香港/);
  assert.match(privacy, /用于模型训练/);
});

test("returnTo accepts internal business routes and rejects open redirects or auth loops", async () => {
  const { sanitizeReturnTo } = await importBundled("lib/auth/return-to.ts");
  assert.equal(sanitizeReturnTo("/assets?kind=image#recent"), "/assets?kind=image#recent");
  for (const unsafe of [
    "https://evil.example/steal",
    "//evil.example/steal",
    "/\\evil.example/steal",
    "/%5cevil.example/steal",
    "/auth/login",
    "/auth/register?returnTo=/assets",
  ]) {
    assert.equal(sanitizeReturnTo(unsafe), "/", unsafe);
  }
});

test("final API 401 is centralised without browser token storage", async () => {
  const [client, boundary, sessionEvents, providers] = await Promise.all([
    utf8("lib/api/client.ts"),
    utf8("components/auth/auth-boundary.tsx"),
    utf8("lib/auth/session-events.ts"),
    utf8("app/providers.tsx"),
  ]);

  assert.match(client, /response\.status !== 401/);
  assert.match(client, /emitAuthUnauthorised\("api-401"\)/);
  assert.match(client, /credentials: "include"/);
  assert.match(client, /globalThis\.fetch\(request\)/);
  assert.match(client, /fetch: runtimeFetch/);
  assert.match(boundary, /queryClient\.clear\(\)/);
  assert.match(boundary, /onAuthUnauthorised\(redirectToLogin\)/);
  assert.match(boundary, /if \(!developmentAuth\) initializeAuthClient/);
  assert.match(boundary, /if \(publicRoute \|\| developmentAuth\) return;\s*return onAuthUnauthorised/);
  assert.match(boundary, /if \(publicRoute \|\| developmentAuth\) return;\s*let cancelled = false/);
  assert.match(sessionEvents, /polaris:auth:unauthorised/);
  assert.match(providers, /<AuthBoundary>\{children\}<\/AuthBoundary>/);

  const authSources = await Promise.all([
    utf8("lib/auth/client.ts"),
    utf8("features/auth/api/auth.ts"),
    utf8("components/auth/auth-boundary.tsx"),
  ]);
  for (const source of authSources) {
    assert.doesNotMatch(source, /localStorage\s*\./);
    assert.doesNotMatch(source, /sessionStorage\s*\./);
    assert.doesNotMatch(source, /Authorization\s*:/i);
  }
});

test("returnTo keeps public marketing pages so login can come back to /inspiration", async () => {
  const { sanitizeReturnTo, loginHref } = await importBundled("lib/auth/return-to.ts");
  assert.equal(sanitizeReturnTo("/inspiration"), "/inspiration");
  assert.equal(sanitizeReturnTo("/help"), "/help");
  assert.equal(sanitizeReturnTo("/legal/terms"), "/");
  assert.match(loginHref("/inspiration"), /returnTo=%2Finspiration/);
});
