# Changelog

这里记录 SuiBili 使用方式的变化。开发中的条目写在顶部，正式版本按从新到旧排列。[格式和发布步骤](docs/release.md)

## Unreleased - 开发中

### 新增

- Windows 安装包带有收藏审批台和开始菜单入口，可查真实封面、筛选失效候选，支持拖选、框选、反选与批量核对。按仓库地址安装时可直接使用内置界面。
- 授予 `favorites,favorite_proposals` 后，Agent 提交提案会自动打开本机审批台，也可按编号重开。用户看封面和去向、勾选后一次确认，仅执行本次选中的视频。
- 收藏核对共用同一收藏夹的索引和视频页，同路径的移动、复制、移除和失效清理改为批量处理，结果页保留缩略图和逐项回执。
- 当客户端不传环境变量时，可用 `suibili-mcp --access favorites,asr` 或 `suibili mcp --access favorites,asr` 指定权限。显式参数优先，不与原环境变量合并。
- `bili_doctor` 新增 `mcp_access`，无需读取个人数据就能确认当前服务实际获得的权限。

### 修复

- 修复部分视频遇到 CDN 重定向时无法截图、取音频、剪短片或生成图文笔记的问题。仅跟随合规的同路径跳转；遇到站外调度时，可使用播放接口提供的同轨可信备址，不访问站外目标。
- 在 Windows 上，即使 MCP 客户端没有传入用户主目录变量，SuiBili 也能通过系统找到原来的 `~/.suibili` 目录。解决了帮助可用、自检和视频读取却返回 `INTERNAL_ERROR` 的问题。

## [0.6.1] - 2026-12-28

这是 SuiBili 首次在 GitHub 发布安装包。用一条命令就能装好命令行工具和 MCP 服务，不必先下载源码。

### 改进

**直接安装，随包查教程**

- 准备好 Python 3.11 或更高版本和 uv，运行 `uv tool install https://github.com/ONEGAYI/SuiBili/releases/download/v0.6.1/suibili-0.6.1-py3-none-any.whl`。已经装过的用户可以在 `install` 后加 `--reinstall`。
- 附件 `SuiBili-tutorial.md` 由同一个安装包导出。想先了解怎么用，可以直接下载阅读；安装后用 `suibili help` 按章节查阅。
- 每次发布前，Windows 和 Linux 都会从同一个安装包启动 CLI 和 MCP，检查命令、工具和内置教程是否可用。

**第一次用 SuiBili，可以从这里开始**

- 从观看进度接着读，挑出关键画面，导出能跳回原片的 Markdown 笔记。只记得截图里的几个字，也能用 `suibili find` 找回来。（[图文笔记与中文检索 #1](https://github.com/ONEGAYI/SuiBili/pull/1)）
- 运行 `suibili help layout`，让助手按跟练、对照或复习的需要另做精排版，保留原笔记。（[精排指南 #2](https://github.com/ONEGAYI/SuiBili/pull/2)）
- 遇到没有字幕的视频，可以选用自己配置的命令行程序或本机 HTTP 服务来转写。转写默认关闭。（[语音识别配置 #3](https://github.com/ONEGAYI/SuiBili/pull/3)）

> **安装范围**：截图需要另装 FFmpeg，语音识别模型不随包下载。账号登录及本机画面识字需要 Windows。

<!-- 变更链接 -->
[0.6.1]: https://github.com/ONEGAYI/SuiBili/commits/v0.6.1
