# 剪辑模板竖版封面与开拍系列

剪辑工作区的快捷选择和完整模板库优先显示 `kaipai-01` 至 `kaipai-08`。已在本站登记的模板可通过独立的 `cover_url` 使用 384×512 WebP，预览视频继续使用原来的 9:16 首图和媒体权限。

## 安装案例与字体

- 将现有例库挂载目录复制到新版本目录，保留原 `manifest.json` 和已安装文件。运行 `python tools/install_editing_portrait_gallery.py --source <海宇已审展示目录> --output <新版例库>` 后核对版本，再切换例库挂载。示例目录以 `compose.editing-examples.yaml` 的只读挂载方式提供。已有案例的视频和首图继续取自当前例库。
- 按 `backend/app/bihuo_suite/kaipai/font-contract.json` 为 API 和剪辑 worker 提供获准使用的原字体，逐文件核对名称与 SHA256。开发环境使用 `compose.editing-portraits.yaml` 设置只读挂载。腾利现有的独立剪辑服务使用 `deploy/video_studio/upgrade_editing.py prepare --portrait-fonts <授权字体目录>` 配置只读挂载。准备和切换前会用新镜像校验 8 套字体及渲染文件，切换后再从 3 个容器复核。字体包独立部署。字体不齐时，仅隐藏受影响的开拍套件；恢复准确字体后才能接受新任务。
- 渲染接到已有的整稿规划、词级字幕、预览与导出流程。开拍 01、02 的英文与中文词区由同一次规划返回，验证后按原时钟绘制。八套使用清晰的无烧字竖屏口播，输出保留输入原声。

发布候选应验证工作区权限、快捷区与完整模板库顺序、WebP 和视频分别加载、旧样片哈希，以及 8 套用新口播的实际编码和回读。
