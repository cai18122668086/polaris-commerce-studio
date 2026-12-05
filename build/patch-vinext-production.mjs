import assert from "node:assert/strict";
import { readFile, realpath, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { patchPicomatchSecurity } from "./patch-picomatch-security.mjs";

const root = path.resolve(fileURLToPath(new URL("..", import.meta.url)));
const defaultVinextRoot = path.join(root, "node_modules", "vinext");

export async function patchVinextProduction(vinextRoot = defaultVinextRoot) {
  const packageJsonPath = path.join(vinextRoot, "package.json");
  const packageJson = JSON.parse(await readFile(packageJsonPath, "utf8"));

  assert.equal(
    packageJson.version,
    "0.0.50",
    `Review the production static compatibility patch before using vinext ${packageJson.version}.`,
  );

  await patchFile(
    path.join(vinextRoot, "dist", "server", "static-file-cache.js"),
    [
      {
        before: "allFiles.set(relativePath, {",
        after: 'allFiles.set(relativePath.split(path.sep).join("/"), {',
      },
      {
        before: 'const isHashed = relativePath.startsWith("assets/");',
        alternatives: [
          'const isHashed = relativePath.startsWith("assets/") || relativePath.startsWith("_polaris-static/");',
          'const isHashed = relativePath.startsWith("assets/") || relativePath.startsWith("_polaris-static/") || relativePath.startsWith("images/display/");',
        ],
        after:
          'const isHashed = relativePath.startsWith("assets/") || relativePath.startsWith("_polaris-static/") || relativePath.startsWith("images/display/") || relativePath.startsWith("canvas-studio/assets/");',
      },
      {
        // 无限画布（public/canvas-studio）的入口页每次都回源校验，发版后马上用上新版本；其资源带内容哈希，长期缓存
        before: 'const cacheControl = isHashed ? "public, max-age=31536000, immutable" : "public, max-age=3600";',
        after:
          'const cacheControl = relativePath === "canvas-studio/index.html" ? "no-cache" : isHashed ? "public, max-age=31536000, immutable" : "public, max-age=3600";',
      },
      {
        before: 'const pathname = "/" + relativePath;',
        after:
          'const pathname = "/" + relativePath.split(path.sep).join("/");',
      },
    ],
  );

  await patchFile(
    path.join(vinextRoot, "dist", "server", "prod-server.js"),
    [
      {
        before:
          'if (pathname.startsWith("/assets/") && await tryServeStatic(req, res, clientDir, pathname, compress, staticCache)) return;',
        after:
          'if ((pathname.startsWith("/assets/") || pathname.startsWith("/_polaris-static/")) && await tryServeStatic(req, res, clientDir, pathname, compress, staticCache)) return;',
      },
    ],
  );
}

async function patchFile(filePath, replacements) {
  let source = await readFile(filePath, "utf8");
  let changed = false;

  for (const { before, after, alternatives = [] } of replacements) {
    if (source.includes(after)) continue;
    const original = [before, ...alternatives].find(value => source.includes(value));
    assert.ok(
      original,
      `Expected vinext source was not found in ${path.relative(root, filePath)}.`,
    );
    source = source.replace(original, after);
    changed = true;
  }

  if (changed) await writeFile(filePath, source, "utf8");
}

if (
  process.argv[1] &&
  await realpath(path.resolve(process.argv[1])) === await realpath(fileURLToPath(import.meta.url))
) {
  patchPicomatchSecurity(root);
  await patchVinextProduction();
}
