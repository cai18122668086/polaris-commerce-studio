import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      "@next/next/no-img-element": "off",
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "backend/.venv/**",
    "backend/.data/**",
    "next-env.d.ts",
    // 开源画布（vendor/infinite-canvas）有自己的 tsconfig 和构建，不进主站检查
    "vendor/**",
  ]),
]);

export default eslintConfig;
