# Changelog

这里记录 SuiBili 使用方式的变化。开发中的条目写在顶部，正式版本按从新到旧排列。[格式和发布步骤](docs/release.md)

## Unreleased - 开发中

### 新增

- `bili_search` 可同时查历史、公开收藏、稍后再看、全站和热门，按发布者、分区、时长和发布时间筛选。同一视频合并显示，保留分 P 和收藏夹位置。新增 `bili_search_uploaders` 按昵称找 UP 主。
- 全站关键词搜索支持按播放、发布、弹幕或收藏排序。指定 `scopes` 即可查看发布者 UID、发布时间、分区、互动量与命中字段，按需附带标签和简介。
- 收藏审批台支持批量改名和删除普通收藏夹。删除前可查看并搜索夹内清单，选中的收藏夹及其收藏关系一并移除，视频作品和其他夹中的收藏保留。
- 同一时间段可用 `note --new-version` 或 `bili_note(new_version=true)` 另存新版笔记。默认保留原件，并说明新输入是否已保存。
- 用 `suibili logs --plan` 加审批台的 8 位编号，查看核对、封面、写入和回读的接口与请求次数，分辨限流时是否已发起写入。

### 改进

- 收藏整理不再要求每 20 项拆开提交。视频和收藏夹操作可放进一张清单，按操作与去向切换标签页，跨页勾选后一次确认。
- 待审清单不再倒计时，可同时保留多份。重开原单会恢复仍匹配的勾选，过时的建议单独标出。写入仍须用户在系统窗口确认。
- 只读预览先显示目录，点开哪个收藏夹才读哪个。目录续页、审批台展示和核对复用已读资料。
- 可以把搜索结果的 BV 号一次交给 `bili_covers`。超过 9 张会自动分图，编号接续。
- 个人列表按所需条数读取，自动翻页。遇到限流会保留已读部分和续读位置。在同一 MCP 中续读字幕、弹幕时复用已解析的内容。
- 笔记检索支持续页，`find --cursor` 和 `bili_find` 可以继续查找第 50 条之后的结果。

## [0.8.0] - 2026-12-30

只记得封面，也能让助手从一组视频里找出想看的那期。现在还可以直接问「哪些收藏夹是私密的」，无需打开夹内视频。

### 新增

**让助手按需看封面**（[MCP 与 CLI a1c9156](https://github.com/ONEGAYI/SuiBili/commit/a1c9156cbac290e454d2e4cd684b6ad742c06365)）

- 搜索、热门、UP 主投稿、收藏夹内的视频、历史、稍后再看和单条视频信息都提供 `cover_url`。没有可用封面时返回 `null`，浏览列表时不下载图片。
- 向 `bili_covers` 传入 1–9 个 BV 号。单张返回清晰封面，多张返回编号拼图和 BV 对照。部分封面不可用时保留原位置，避免认错视频。
- 支持图片的 MCP 宿主直接收到 JPEG；只读文本的宿主仍能取得链接和逐项状态。用 `bili_help(topic="covers")` 查看示例。

### 改进

**收藏夹列表显示可见性**（[MCP 与 CLI #11](https://github.com/ONEGAYI/SuiBili/pull/11)）

- `bili_list(source="favorites")` 和 `suibili list favorites` 在每个收藏夹条目中返回 `visibility`：`public` 表示公开，`private` 表示私密。平台标记缺失或无效时返回 `null`，不会误报为公开。
- 沿用现有的 `favorites` 权限，无需新参数或额外请求。

### 修复

- 视频搜索结果中夹有课堂等非视频卡片时，不再整页报 `BAD_RESPONSE`。跳过这些卡片后仍可继续翻页。

> **升级后请重载 SuiBili MCP**。获取封面链接不需要额外权限；让助手实际看图需授予已有的 `media` 权限，该权限也允许提取视频片段和音轨。

## [0.7.1] - 2026-12-30

修复了移动视频后原收藏夹仍保留副本，以及收藏变更已经生效、审批台却显示「待核实」的问题。

### 修复

**按实际收藏状态显示结果**（[收藏审批台与 MCP ee0f64b](https://github.com/ONEGAYI/SuiBili/commit/ee0f64b69b5d215e85d0c36244c636104484f4be)）

- 移动改用 B 站原生批量移动接口，不再分两步复制和移除。只有目标夹中有视频、原夹中没有时，才算移动完成；两边都有时显示「仅完成复制」。
- 批量操作成功返回 `data: 0` 时，不再误报 `BAD_RESPONSE`。
- 写入超时或回执无法解析时，审批台会重新读取收藏状态，不重复提交。个别视频无法核实时，其他已核实的视频仍显示各自的结果。

> **升级前已提交的提案**：如果旧版显示「待核实」，请先查看收藏夹里的实际结果，避免重复操作。

## [0.7.0] - 2026-12-30

现在可以让 AI 帮你整理 B 站收藏。助手提交建议后，Windows 会打开本机审批台，你看封面和去向，勾选要执行的视频，整批只需确认一次。

### 新增

**收藏审批台随安装包提供**（[Windows 与 MCP #8](https://github.com/ONEGAYI/SuiBili/pull/8)）

- 从开始菜单预览收藏，按标题或 UP 主搜索，也可以单独筛选平台标记的失效视频。
- 可以加入、复制、移动或移除视频，也可单独提交一批失效视频进行清理。每批最多 20 条，可拖选、框选、反选或按 Ctrl+A 全选。
- 本机 stdio 服务同时获得 `favorites,favorite_proposals` 权限后，助手可以提交提案和查询结果。输入 `suibili help favorites` 查看用法。

**按客户端配置权限**（[CLI 与 MCP #6](https://github.com/ONEGAYI/SuiBili/pull/6)）

- 客户端不传环境变量时，可用 `suibili-mcp --access favorites,asr` 指定权限。显式参数优先，不与环境变量合并。
- 调用 `bili_doctor`，从 `mcp_access` 查看当前服务的实际权限，无需试读个人数据。

### 改进

**批量整理，先看清单再加载封面**（[审批台与批量处理 1ff5259](https://github.com/ONEGAYI/SuiBili/commit/1ff525903ecc6145c931b8275434079128685e19)）

- 如果关掉了审批台，让助手按编号重开原提案即可，不必重新提交。
- 同一收藏夹的视频共用索引和列表页。相同来源、去向和操作的视频分组处理，移动时先确认目标夹已有视频，再从原夹移除。
- 封面加载期间就能勾选。结果页保留封面和时长，逐条显示已核实、跳过或待核实的状态。

### 修复

- 修复部分视频在 CDN 重定向后无法截图、取音频、剪短片或生成图文笔记的问题。遇到站外调度时可改用同一轨道的可信备用地址。（[媒体读取 #7](https://github.com/ONEGAYI/SuiBili/pull/7)）
- Windows 客户端未传入主目录变量时也能找到原来的 `~/.suibili`，解决了帮助可用、自检和视频读取却返回 `INTERNAL_ERROR` 的问题。（[主目录定位 #5](https://github.com/ONEGAYI/SuiBili/pull/5)）

> **Windows 升级**：先关闭审批台、暂停各客户端的 SuiBili 服务。升级后运行 `suibili desk check` 和 `suibili desk shortcuts`，再重载服务。写入默认关闭，只有你在系统窗口确认的本批勾选项才会执行。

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
[0.8.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/ONEGAYI/SuiBili/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/ONEGAYI/SuiBili/commits/v0.6.1
