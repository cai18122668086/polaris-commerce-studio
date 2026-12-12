---
version: alpha
name: 极光商绘 · 墨夜极光
description: 面向中国电商卖家的 AI 出图工具。界面黑白灰，极光色（冰蓝、淡紫）只出现在 Logo、功能卡和生成状态上；按国内工具的视觉语言做得圆润、饱满，让成品图当主角。
colors:
  primary: "#14161C"
  primary-hover: "#2B2F38"
  on-primary: "#FFFFFF"
  background: "#F4F5F7"
  surface: "#FFFFFF"
  surface-tint: "#ECEEF2"
  text: "#14161C"
  text-secondary: "#555A66"
  text-tertiary: "#666B77"
  on-dark-secondary: "#D1D6E0"
  aurora-ice: "#8FD8FF"
  aurora-violet: "#B79CFF"
  aurora-night: "#1A2B4C"
  aurora-blue: "#2F5C8F"
  aurora-plum: "#3B2A66"
  aurora-teal: "#2C6A86"
  logo-top: "#1F232C"
  logo-bottom: "#0E1015"
  image-badge: "rgba(0, 0, 0, 0.62)"
  success: "#1F7A4D"
  danger: "#C2321F"
  scrim: "rgba(14, 16, 21, 0.5)"
typography:
  display:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 56px
    fontWeight: 700
    lineHeight: 1.12
    letterSpacing: -0.01em
  h1:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 32px
    fontWeight: 700
    lineHeight: 1.25
  h2:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 20px
    fontWeight: 700
    lineHeight: 1.4
  h3:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 16px
    fontWeight: 600
    lineHeight: 1.45
  body-lg:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 16px
    fontWeight: 400
    lineHeight: 1.7
  body:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.65
  label:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 14px
    fontWeight: 600
    lineHeight: 1.4
  caption:
    fontFamily: PingFang SC, HarmonyOS Sans SC, Microsoft YaHei, -apple-system, sans-serif
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.5
  number:
    fontFamily: -apple-system, PingFang SC, HarmonyOS Sans SC, sans-serif
    fontSize: 30px
    fontWeight: 700
    lineHeight: 1.1
    fontFeature: "\"tnum\" 1"
rounded:
  sm: 8px
  md: 14px
  lg: 20px
  xl: 24px
  pill: 999px
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
  2xl: 32px
  3xl: 48px
  4xl: 64px
motion:
  fast:
    duration: 160ms
    timingFunction: cubic-bezier(0.22, 0.8, 0.2, 1)
  base:
    duration: 240ms
    timingFunction: cubic-bezier(0.22, 0.8, 0.2, 1)
  enter:
    duration: 400ms
    timingFunction: cubic-bezier(0.16, 1, 0.3, 1)
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: 0 20px
    height: 38px
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
    textColor: "{colors.on-primary}"
  button-generate:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.h3}"
    rounded: "{rounded.pill}"
    padding: 0 22px
    height: 44px
  button-secondary:
    backgroundColor: "{colors.surface-tint}"
    textColor: "{colors.text}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: 0 18px
    height: 38px
  composer:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.body-lg}"
    rounded: "{rounded.xl}"
    padding: 20px
  composer-chip:
    backgroundColor: "{colors.background}"
    textColor: "{colors.text}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: 0 12px
    height: 32px
  feature-card:
    backgroundColor: "{colors.aurora-night}"
    textColor: "{colors.on-primary}"
    typography: "{typography.h3}"
    rounded: "{rounded.xl}"
    padding: 18px 16px
    height: 236px
  feature-card-subtitle:
    backgroundColor: "{colors.aurora-blue}"
    textColor: "{colors.on-dark-secondary}"
    typography: "{typography.caption}"
  tool-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.h3}"
    rounded: "{rounded.lg}"
    padding: 14px
  tool-icon:
    backgroundColor: "{colors.surface-tint}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    size: 44px
  case-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.label}"
    rounded: "{rounded.lg}"
  case-badge:
    backgroundColor: "{colors.image-badge}"
    textColor: "{colors.on-primary}"
    typography: "{typography.caption}"
    rounded: "{rounded.pill}"
    padding: 2px 9px
  same-style-button:
    backgroundColor: "{colors.surface-tint}"
    textColor: "{colors.text}"
    typography: "{typography.caption}"
    rounded: "{rounded.pill}"
    padding: 2px 10px
  tab:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-secondary}"
    typography: "{typography.body}"
    rounded: "{rounded.pill}"
    height: 34px
  tab-active:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.label}"
  sidebar:
    backgroundColor: "{colors.surface}"
    width: 88px
  sidebar-item:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-secondary}"
    typography: "{typography.caption}"
    rounded: "{rounded.md}"
    size: 68px x 64px
  sidebar-item-active:
    backgroundColor: "{colors.surface-tint}"
    textColor: "{colors.text}"
  benefit-badge:
    backgroundColor: "{colors.surface-tint}"
    textColor: "{colors.text}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: 0 14px
    height: 36px
  proof-number:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.number}"
    rounded: "{rounded.xl}"
  progress-bar:
    backgroundColor: "{colors.aurora-blue}"
    rounded: "{rounded.pill}"
    height: 4px
  status-success:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.success}"
    typography: "{typography.caption}"
  status-danger:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.danger}"
    typography: "{typography.caption}"
  dialog:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.xl}"
    padding: 24px
  scrim:
    backgroundColor: "{colors.scrim}"
  logo-tile:
    backgroundColor: "{colors.logo-top}"
    textColor: "{colors.aurora-ice}"
    rounded: "{rounded.md}"
    size: 44px
  logo-tile-end:
    backgroundColor: "{colors.logo-bottom}"
    textColor: "{colors.aurora-violet}"
  aurora-plum-stop:
    backgroundColor: "{colors.aurora-plum}"
    textColor: "{colors.on-primary}"
  aurora-teal-stop:
    backgroundColor: "{colors.aurora-teal}"
    textColor: "{colors.on-primary}"
  page:
    backgroundColor: "{colors.background}"
    textColor: "{colors.text-tertiary}"
    typography: "{typography.body}"
---

## Overview

极光商绘是给电商卖家用的 AI 出图工具：上传商品图，几十秒出主图、详情页、场景图和视频。用户大多是中国卖家（国内平台和跨境平台都有），他们每天用千牛、抖店、拼多多后台，做图用美图、稿定、创客贴，玩 AI 用即梦、可灵。所以界面要**先让他们觉得熟悉，再让他们觉得高级**。

三个关键词：**专业可信 · 出图高级 · 省事**。

- **骨架参考美图设计室和开拍**：首页就是工作台。左侧图标栏，标题下是独占一行的大输入框，再下面一行三张功能卡，然后是常用工具和案例广场。
- **视觉语言按国内工具来**：圆润、饱满、面性图标、粗标题、用色块而不是细线分层。2026-12-04 放大量过美图设计室和开拍（见附录），这是国内卖家熟悉的"好用的样子"。
- **品牌色是"墨夜极光"**：界面本身只用黑、白、灰，极光色只出现在三个地方：Logo、首屏功能卡、生成状态。像夜空，极光只在关键位置亮起来。国内同类几乎都用亮蓝色，我们用黑白加极光，一眼能区分。
- **成品图当主角**：首屏铺满真实成品图。界面越克制，商品图越显眼。

**这是一次全新设计**，现有页面（石膏灰白、熔光橙、Outfit 字体）不作为约束，以本文件为准。

**Logo**：深色圆角方块里，三条锥形光带（白、冰蓝、淡紫）从左下角收拢、向右上角散开，像极光，也像羽毛笔画出的一笔。方块是浅黑到深黑的斜向渐变（logo-top 到 logo-bottom）。2026-12-04 用站内生图出了 12 个方向，选定"锥形光带"（p1b → r1a），再手工描成 SVG。使用规则见 Shapes 一节。

## Colors

整页 90% 以上的面积是黑白灰。极光色加起来不超过一屏的 15%，并且只能出现在 Logo、功能卡、进度条这三处。

- **Primary 墨黑 (#14161C)**：标题、正文，以及所有主按钮（生成、登录、选中的分类）。悬停变成 primary-hover (#2B2F38)。
- **Background 浅灰 (#F4F5F7)**：页面底色。偏冷一点的浅灰，和美图设计室 (#F5F7F9) 是同一类，让白卡片浮起来。
- **Surface 白 (#FFFFFF)**：卡片、输入框、侧栏、弹窗。白卡放在灰底上，靠明度差分层，**不用 1px 细线**。
- **Surface-tint 浅灰块 (#ECEEF2)**：工具图标底块、侧栏选中块、"做同款"按钮、福利标签、次按钮。
- **Text-secondary (#555A66) / Text-tertiary (#666B77)**：说明文字和辅助信息。tertiary 在底色、白卡、浅灰块上对比度分别是 4.89、5.34、4.59，都达到 AA。
- **极光色**：
  - **aurora-ice 冰蓝 (#8FD8FF)、aurora-violet 淡紫 (#B79CFF)**：只用在深色底上（Logo 的光带、功能卡上的点缀）。放在深色底上对比度 11.57 和 7.93；**不能放在白底上当文字**。
  - **功能卡渐变**：三张卡分别是 墨黑 #14161C→#2B303C、夜蓝 aurora-night #1A2B4C→aurora-blue #2F5C8F、暗紫到青 aurora-plum #3B2A66→aurora-teal #2C6A86。卡上的白色标题对比度至少 5.98；副标题用 on-dark-secondary (#D1D6E0) 或 82% 白，最亮的渐变端也有 4.62。
  - **aurora-blue (#2F5C8F)**：生成进度条，在白卡和浅灰块上对比度 5.93 以上。
- **图片标签 (rgba(0,0,0,0.62))**：盖在成品图左上角的小标签（"2.3w 人做过""场景图"），白字对比度 6.19。原来 38% 黑太淡，在浅色图上看不清。
- **Success (#1F7A4D) / Danger (#C2321F)**：只用于任务状态，不做装饰。

## Typography

中文优先，用系统字体：苹方（Mac）、鸿蒙黑体、微软雅黑（Windows）。不加载网络字体，国内打开更快。数字跟随系统字体，开启等宽数字（tnum）。

- **字号只有 9 级**：display 56 / h1 32 / h2 20 / h3 16 / body-lg 16 / body 14 / label 14 / caption 12 / number 30。
- **字重只有 3 个**：400 正文、600 小标题和按钮、700 大标题和数字。**标题一律 700**：国内工具的标题都是粗的，细标题（400、500）显得没底气。不用 300 和更细的字重，在 Windows 上会发虚。
- **首屏标题 56px / 700**，字间距 -0.01em，行高 1.12。
- **正文行高 1.65 到 1.7**；中文正文不加字间距。
- **不用全大写英文小标签**做眉题（如 "AI POWERED"）。

## Layout

### 工作台外壳（首页和登录后的所有页面）

- **左侧图标栏 88px 宽**，白底。每项 68×64，面性图标 24px 在上，12px 文字在下；选中项是浅灰块加粗字。顺序：首页、工具、案例、视频、资产、历史，底部是客服。
- **顶部栏 68px 高**：左边 "极光商绘" 字标，右边福利标签、通知、登录按钮。
- **内容区**：左右各 40px，内容最大宽度 1240px，居中。

### 首页（C 形态：未登录先看工作台，再看证明）

从上到下：

1. **标题区**：一句标题（"让好商品，一眼出彩"）+ 一句副标题，居中。
2. **首屏操作区**：大输入框 composer 独占一行，最大宽度 960px、居中，紧跟在标题下面；下一行是三张功能卡（一键复刻、主图套图、模特上身），三等分横排，最小高度 168px，文字在左、成品图在右。2026-12-04 用户看画布后觉得左右并排太挤，改成上下两行。
   - 输入框里：已上传商品的缩略图（76px，14px 圆角）、"加图"按钮、提示文字；底部一排 composer-chip（平台、尺寸、玩法、张数）和右下角的"生成"按钮，按钮上写清楚消耗多少积分。
   - 功能卡：标题 + 一句说明 + 可选"热门"标签在左，右边嵌一张真实成品图（16px 圆角）。
3. **常用工具**：一行 6 个 tool-card，每个是 44px 图标块 + 名称 + 一句说明，右上角"全部 17 个工具 >"。
4. **案例广场**（"看看大家在做什么"）：品类分类标签（推荐、服饰、箱包、数码、宠物、户外），下面一行 6 张竖版成品图，每张左上角有标签（"2.3w 人做过"或图片类型），底部是名称和"做同款"。
5. **数据条**：服务商家数、累计出图量、适配平台数、平均出图时间，一行 4 个大数字。
6. **页脚**：客服、备案号、协议。

**登录后**首页保留 1 到 4，去掉数据条，案例区换成"我的最近作品"。

### 生成中和结果（2026-12-04 画布阶段补充）

- **不跳页**：在首页点"生成"后，功能卡收起，输入框占满一行，下面出现"本次结果"区，一行 5 格（1:1 方图）。
- **生成中**：输入框底部 4px progress-bar；按钮变成 surface-tint 底、text-secondary 字，写"生成中 3/5 · 约 20 秒"；未完成的格子用 surface-tint 底加扫光（减少动态效果时关闭），写"生成中…"或"排队中"。
- **结果**：标题直接说结果（"5 张主图做好了"），说明里写用时和实际消耗积分；每格右下角是下载、局部修改两个 30px 圆形按钮；下方一排"下一步"：一个 button-primary（全部下载）+ 若干 button-secondary（做详情页、做视频、换场景）。
- **失败**：失败的格子写原因和"重试"，并说明积分已退回；不弹窗。

### 移动端（≤ 640px）

- 侧栏换成底部 64px 标签栏（首页、工具、案例、资产、我的）。
- 首屏标题 32px、左对齐，副标题隐藏；顶栏文案缩短（"送 50 积分""登录"），所有按钮和标签不换行。
- 输入框只显示前 2 个选项；功能卡横向滑动（每张约 72% 宽）；工具 4 个一行、只留名称；案例 2 列、最多 4 张；数据条 2×2。

### 视频工作台（2026-12-06 阶段二画布定）

视频区的全部页面（视频首页、桌拍带货、口播带货、穿搭上身、数字人口播、视频剪辑、视频复刻、自由创作、无限画布列表、我的作品、形象、声音、文案库）都套下面三种模板，不再各自做外壳。画布 `video-canvas.html`，规则页 `video-tpl.html`。

- **外壳**：用主站外壳（左侧图标栏 + 顶栏），选中"视频"。内容区多一列 **196px 二级导航**：视频首页 / 电商视频（桌拍带货、口播带货、穿搭上身）/ 更多创作（数字人口播、视频剪辑、视频复刻、自由创作、无限画布）/ 我的（我的作品；任务记录在数字人口播页右上角「任务」，电商视频的项目在各创作页下面「最近生成」）/ 素材（形象、声音、文案库）。每项 42px 高、14px 圆角、20px 面性图标；选中项 primary 底白字；分组名 12px tertiary。可选"热门""新"小标签。不要自带顶栏、返回栏、旧 logo、"灰度测试"标签。
- **模板 A 创作页**：一行标题（32px/700）+ 一句说明 → **创作框**（白底、24 圆角、lift 阴影；上传格 96px、14 圆角；输入区 background 底、14 圆角、不加边框；底部一排参数药丸 36px 高 + 右侧积分说明 + 48px 主按钮，按钮写动作）→ **样片**"看看别人怎么拍"一行 3 张（9:16 封面 128 宽 + 标题 + 3 条说明 + "做同款"）→ **最近生成** 9:16 封面网格一行 6 张。不再有右侧文字历史栏、顶部插画横幅。
- **模板 B 流程页 / 结果页**：顶部步骤条（40px 胶囊，完成=绿色对勾、当前=primary 底）。下面左右两栏：左边白色设置面板（流程页 440px、结果页 340px，24 圆角，跟随滚动），一次只做当前一步，长表单收成"必填 3 项 + 更多设置"一行；右边是结果或预览（surface-tint 底舞台、手机框预览 300px）。结果统一为 **9:16 分镜网格一行 4 张**：左上角编号、右上角白色状态角标、右下角圆形"重做这一镜"；底部 **浮动操作条**（primary 胶囊，白色主按钮写清积分）。成片完成后顶部出成片卡：播放 + 下载 + 复制发布文案。
- **模板 C 库页**：标题 → 筛选药丸 + 分段（全部/未发布/已发布）+ 搜索 → 封面网格（视频 9:16 一行 6 张，形象 3:4 一行 5 张，画布 4:3 一行 4 张）。第一张可以是 primary 底的"新建 / 定制"卡。**空状态**统一：一张样片 + 一句话 + 一个主按钮 + 一个次按钮，不用插画。
- **封面卡状态角标**：左上角 22px 白底胶囊——已出片（success 字）、生成中（aurora-blue 字，封面盖 72% 浅灰 + 底部进度条）、待生成（secondary 字）、失败（danger 字）；时长在右下角 image-badge 胶囊。
- **图片**：功能卡和样片用品牌生成图（纯色背景、国内模特、无文字，见「图片」）；用户自己的作品、结果页用真实成片和首帧，不做美化。
- **手机**：二级导航变成顶部横滑胶囊（不显示图标和分组名）；创作框主按钮整行；样片 1 列；封面网格 2 列；结果页成片卡排在口播稿前面；顶栏面包屑只留最后一级。

#### 视频工作台 v2（2026-12-06 画布 `video-canvas2.html` 定，已落代码）

v2 改的是上面三种模板的骨架，以这里为准：

- **宽屏铺满**：视频区内容不设最大宽度（去掉 1600 / 1080 限宽），网格全部 `auto-fill`，屏越宽一行越多张。
- **顶栏**：左上角是面包屑「视频 › 功能 › 步骤」，和二级导航左对齐；logo 只在左侧图标栏出现一次。
- **标题**：只写功能名（桌拍带货、写文案、口播、剪辑、成片、我的作品…），下面一句说明；不写宣传语，不用大插画头图。
- **创作页一律左右两栏**（`CreateSplit`）：左边白色设置面板 400–480px、24 圆角、跟随滚动，主按钮整行黑色胶囊；右边是样片 / 预览 / 结果。窄于 1180px 叠成一列，设置在上。
  - 电商三个入口：左创作框，右「看看样片」大卡一行 4 张 +「最近生成」。
  - 写文案：左表单（必填 3 项 + 「更多设置」折叠），右 3 张示例文案卡 + 4 步流程。
  - 口播：左四步手风琴，右灰底舞台 = 手机框预览（第一条稿的数字人封面 + 第一句字幕）+「这次会生成」清单 +「生成后」说明。
  - 剪辑：左选视频 / 选模板 / 补充素材，右「生成」汇总卡跟随滚动（像结算栏）。
  - 视频复刻：左上传面板，右「复刻示例」原片→成片对照 +「我的复刻」；不再有页内导航，帮助是右上角问号气泡。
- **数字人口播首页**：4 张步骤大图卡（文案 / 口播 / 剪辑 / 成片）+ 进行中的批次 + 公共形象网格。
- **我的作品**：合并数字人口播、电商视频、视频复刻，顶部分段切换，「全部」下每类先给 12 张预览 +「全部 N 个」。
- **空状态**用真实示意图（成片页：三张示例封面 + 三步 + 去剪辑），不用线稿插画。
- **页头按钮**：「任务」和主按钮放在同一行右侧，不单独占一行。
- **图片**：`public/brand/v2-*.webp`（步骤卡、样片、复刻对照、成片封面），都是虚构人物和商品，无文字。

### 间距

以 4px 为基础：4 / 8 / 12 / 16 / 24 / 32 / 48 / 64。卡片之间 12px（比海外网站紧凑，国内用户习惯信息密一点），区块之间 28 到 32px。

## Elevation & Depth

层级靠**明度**：灰底上放白卡，白卡里放浅灰块。**不用 1px 细线分隔区块**，这是和第一版最大的区别。

阴影只有两档：

- **lift**：`0 2px 6px rgb(15 25 40 / 4%), 0 16px 40px -20px rgb(15 25 40 / 18%)`，用于首屏输入框和悬停的卡片。
- **float**：`0 6px 20px rgb(0 0 0 / 15%)`，用于下拉菜单和弹窗。

功能卡里的成品图可以有一层暗影 `0 10px 24px -12px rgb(0 0 0 / 45%)`，让图片浮在渐变上。不用发光、彩色阴影、玻璃模糊（图片标签的轻微模糊除外）。

## Shapes

### 圆角

圆角比第一版大一档，五档：

- **sm 8px**：输入框里的小控件
- **md 14px**：44px 图标块、侧栏选中块、上传缩略图、Logo 方块
- **lg 20px**：工具卡、案例卡
- **xl 24px**：大输入框、功能卡、数据条、弹窗
- **pill 999px**：所有按钮、分类标签、快捷选项、福利标签、图片标签

图片的圆角跟随所在卡片；嵌在卡片里的图片比卡片小一档（功能卡 24，里面的图 16）。

### Logo

文件：`mark.svg`（母版）、`mark-small.svg`（16 到 32px 用，光带加粗）、`mark-light.svg`（浅色版：白方块、墨黑/夜蓝/紫光带）、`mark-mono.svg`（单色剪影，用于水印、印章）、`mark-ondark.svg`（深色背景用）。

- **方块圆角是边长的 23%**，和 rounded.md 的比例一致（44px 方块约 10px 圆角，侧栏 Logo 直接用 SVG，不另设圆角）。
- **最小尺寸 16px**；32px 以下用 mark-small.svg。
- **四周留白至少是方块边长的 25%**，不贴边放。
- 浅色底上用母版或浅色版；深色底上用 `mark-ondark.svg`（方块外加 14% 白描边，否则方块和背景融在一起）；单色版只用在照片水印、印章、单色印刷上。
- **横版组合** `lockup.svg` / `lockup-ondark.svg`：字标"极光商绘"放在方块右侧，字号为方块边长的 54%（字形实际高度约 50%），间距 28%，垂直居中。字体是**思源黑体（Noto Sans SC）ExtraBold 800**，SIL OFL 开源协议，可商用；已转成轮廓，不依赖字体文件。界面里的普通文字仍用系统字体，只有 Logo 用转曲字标。
- **不要**：拉伸、旋转、改光带颜色、给光带加发光或渐变、把方块换成圆形、在花哨的图片上直接放 Logo。

### 图标

- **一律用面性（填充）图标**，来自 Remix Icon 的 `-fill` 系列（Apache-2.0，可商用）。2026-12-04 量过：美图设计室首屏 23 个图标、开拍首屏 60 个图标，全部是面性。
- 尺寸：侧栏和工具块 24px，输入框选项 16px，按钮内 18px。
- 箭头、加号、搜索这类本来就是线条的图标，用 Remix 的 `-line` 版本，但线宽不低于 2px。
- 图标颜色跟随文字颜色。不用彩色渐变图标块。

## Motion & Micro-interaction

- **fast 160ms**：按钮悬停、颜色变化
- **base 240ms**：卡片悬停上浮 2px 并加 lift 阴影，下拉展开
- **enter 400ms**：区块进入视口时淡入并上移 12px，同组依次延迟 40ms

**生成中**：输入框底部出现一条 4px 的 aurora-blue 进度条，按真实进度前进；不用旋转光圈或闪烁。支持"减少动态效果"：开启时取消位移，只保留淡入。

## Voice & Content Strategy

- **口语、短句、动词开头**："上传一张商品图""换成年轻女模特上身"。
- **标题不用句号**，国内工具的标题都不带句号："让好商品，一眼出彩"。
- **用数字说话**：几张图、几秒、几个平台、多少人做过。"2.3w 人做过"比"热门"更有说服力。
- **花多少钱要提前说**：生成按钮上直接写"消耗 10 积分"。
- **福利收进一处**：顶部一个 benefit-badge（"新人送 50 积分"），点开后在一个面板里展示签到、积分、会员。不在页面中间插横幅，首次访问不弹窗，公告放进"通知"。
- **不用 emoji** 做导航或标题装饰（"🔥" 用 Remix 的 fire-fill 图标代替）。
- **展示图**：用干净的成品图，不出现真实品牌的商标；带大字的促销海报只出现在"电商创意图"这类本身就是做海报的工具上。

### 图片（2026-12-04 对标美图设计室后定）

图片决定"专业"的第一印象。用户嫌旧展示图"看起来完全没有使用的欲望"，拆了美图设计室首页 40 张卡片图后，定下这几条：

1. **商品本身就让人想买**：用有设计感的商品。全站固定一组虚构品牌商品反复出现：樱桃红漆皮链条包、鼠尾草绿头戴耳机、LUMI 薄荷精华、MOCHI 猫粮、奶黄珍珠扣开衫、橙色真无线耳机、钴蓝风衣、LUMÉRIE 香水。不用普通淘宝款，不用真实品牌。
2. **人是杂志级**：年轻、有造型，有动作、有表情（转圈、大笑、托腮、迈步）；不拍居家站桩。
3. **一张图一个纯色背景**：只从这组色里挑：丁香紫 #C9B8F5、薄荷绿 #BFEBD8、橙 #FF7A2F、天蓝 #8EC9FF / #A9D8FF、柠檬绿 #C8F169、蜜桃 #FFC9A8、奶黄 #FFE08A、樱花粉 #FFC2D1。界面是黑白灰，图片负责带颜色。
4. **工具图把"前后对比"画进一张图**：左原图（随手拍、白底平铺、模糊图），右成图，中间一条白线；不靠代码拼小图。
5. **敢用特写**：五金、面料、颗粒、质地，构图裁满。
6. **同一件商品在不同图里必须一模一样**：先生成主角商品图，其余图拿它做参考图生成。
7. **品牌位不放商品**：登录、新人礼包、空状态用玻璃丝带品牌画面（墨夜底 + 冰蓝 / 淡紫光），和 Logo 同源。
8. **案例和作品也用这套图**：它们都是用站内同一类生图模型做的，可以当示例；上线后逐步换成真实用户授权的优秀作品。

生成方法：站内生图接口（gpt-image-2.6-flare），统一的风格描述写在 `brandgen.py` 的 POP / STYLE 两段里；所有原图在 `img/brand/`，对比和拆解见 `brand-img.html`。

## Components

- **按钮**：button-primary（墨黑胶囊）、button-generate（生成按钮，更大、字更粗，带积分说明）、button-secondary（浅灰块胶囊）。一屏只有一个墨黑的大按钮。
- **大输入框** composer：白底、24px 圆角、lift 阴影；里面有商品缩略图、加图按钮、多行输入、composer-chip 一排、右下角 button-generate。
- **功能卡** feature-card：渐变底（三种渐变见 Colors）、白色标题、副标题、嵌入的成品图、可选"热门"标签（20% 白底胶囊）。
- **工具卡** tool-card + tool-icon：白底 20px 圆角，左边 44px 浅灰图标块，右边名称加一句说明。
- **案例卡** case-card + case-badge + same-style-button：竖版成品图（约 3:4），左上角深色图片标签，底部名称和"做同款"。
- **分类标签** tab / tab-active：白底胶囊，选中是墨黑底白字。
- **左侧图标栏** sidebar / sidebar-item / sidebar-item-active。
- **福利标签** benefit-badge：浅灰块胶囊，礼物图标加文字。
- **数据条** proof-number：白底 24px 圆角大块，一行 4 个数字。
- **进度条** progress-bar；**任务状态** status-success / status-danger。
- **弹窗** dialog + scrim：白底 24px 圆角，标题用墨黑 h2，不用渐变标题栏。

## Do's and Don'ts

**Do**

- 先保证熟悉：输入框、功能卡、工具、案例、福利、客服都在国内卖家预期的位置。
- 首屏铺真实成品图；小样和设计稿也用真实图，不交灰色占位框。
- 用面性图标、粗标题、大圆角，用色块分层。
- 极光色只出现在 Logo、功能卡、进度条。
- 新页面先从本文件的 token 取值，取不到再讨论，不临时发明新颜色、圆角和字号。

**Don't**

- 不用海外"细线极简"的做法：1px 细线分区、细描边图标、400 字重的大标题、大片留白。
- 不把冰蓝、淡紫放在白底上当文字或按钮。
- 不用"AI 味"的套路：带发光圆点的状态胶囊、发光效果、彩色渐变图标块、星星闪光图标、渐变文字、等宽全大写英文眉题。
- 首次访问不弹公告；福利不做成横幅插在页面中间。
- 不用普通淘宝款和居家站桩模特当展示图；不出现真实品牌商标；促销海报只放在做海报的工具上。
- 不用半像素字号、300 及更细的字重、规范以外的圆角。

## 附录：对标测量记录

2026-12-04 用无头 Chrome 读取各网站实际渲染的样式（1440×900，中文环境，图标统计用 2 倍分辨率）。

| 项目 | 美图设计室 | 开拍 | 特赞 | 本文件 |
|:--|:--|:--|:--|:--|
| 页面底色 | #F5F7F9（冷灰） | 浅灰白 | #FFFFFF / #F1F0EC | #F4F5F7 |
| 首屏结构 | 侧栏 + 输入框 + 工具 + 案例 | 侧栏 + 输入框 + 3 张渐变功能卡 + 快捷入口 + 爆款复刻 | 营销长页 | 侧栏 + 独占一行的输入框 + 一行 3 张功能卡 + 工具 + 案例 + 数据 |
| 首屏标题 | 28px / 400 | 约 44px / 粗体 | 72px / 400 | 56px / 700 |
| 图标 | 23 个全部面性 | 60 个全部面性 | 细线 | 面性 |
| 工具入口 | 白块约 80px 高，12px 圆角 | 白块 72px 高，12px 圆角，带图标底块 | 无 | 白块，20px 圆角，44px 图标块 |
| 主按钮 | 墨黑圆形 | 蓝色 12px 圆角 | 墨黑胶囊 | 墨黑胶囊 |
| 分隔方式 | 色块 | 色块和阴影 | 细线 | 色块 |
| 左侧栏 | 80px 图标栏 | 约 215px 文字栏 | 无 | 88px 图标栏 |

第一版（石膏熔光，2026-12-04 上午）参考了特赞的细线和留白，和国内视觉语言冲突，已整体替换。旧版保存在 DESIGN-v1.md。
