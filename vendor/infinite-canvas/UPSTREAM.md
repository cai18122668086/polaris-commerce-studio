# infinite-canvas（第三方开源，MIT）

- 上游：https://github.com/basketikun/infinite-canvas
- 固定提交：a848b4694c81409992bff6950a188a8c97ec6e1b（2026-11-27 19:20 +0800）
- 许可：MIT，版权 (c) 2026 basketikun，原文见同目录 LICENSE（必须随代码保留）。
- 取法：上述提交的源码原样复制，去掉 .git、README 截图目录 assets/、.agents/、.github/。
- 只分叉、不跟上游：上游声明存储格式可能调整且不保证兼容旧数据。
- 极光的改动：
  - 新增 apps/polaris/（嵌入极光用的外壳与适配器），不改上游其它外壳；
  - packages/workbench 里的改动都标注了「polaris:」注释，便于对照上游。
  - packages/workbench 里极光新增的文件：lib/canvas/task-hints.ts（等待提示）、lib/canvas/model-caps.ts（模型能力：界面和适配器只按它判断，不按模型名）、tests/polaris-model-caps.test.ts。
- 依赖安装：在本目录 corepack pnpm@12.6.0 install --filter "@infinite-canvas/polaris..." --ignore-scripts --frozen-lockfile
