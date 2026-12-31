# Changelog

这里记录 SuiBili 使用方式的变化。开发中的条目写在顶部，正式版本按从新到旧排列。[格式和发布步骤](docs/release.md)

## Unreleased - 开发中

## [1.0.0] - 2026-12-31

没有 Windows 桌面，也能让 Agent 帮你整理收藏了。Agent 提建议，你在本机浏览器核对去向、修改方案，最后亲自确认。

### 新增

**用同一部手机登录和审批**（[本机 Web 管理台 #16](https://github.com/ONEGAYI/SuiBili/pull/16)）

- 在运行 Agent 的 Linux 环境启动 MCP，或执行 `suibili desk web`。用同机浏览器打开管理台，查看收藏、搜索已读内容、筛选失效候选。
- 可以保存登录二维码或截屏，切到哔哩哔哩「扫一扫 → 相册」确认。有效登录和授权在重启后保留，不用另设密码。
- Linux 默认用本机密钥加密保存登录态。Windows 保留原来的登录库、快捷方式和系统确认窗口，也可以选用 Web。

**给不同的 Agent 分别授权**（[客户端权限 a723b1e](https://github.com/ONEGAYI/SuiBili/commit/a723b1edb09ce665047c6ed0986cfdd5f8a3524f)）

- 在「Agent 管理」用核对标记区分同名客户端。登记后，你可以直接调整权限或处理申请。授权和收回对原连接生效，换号不继承权限。
- 在「设置」选择审批入口、设置默认选帧数和已注册的转写服务。用 `suibili doctor` 核对生效值。

**核对前可以改主意**（[收藏提案 f9c9e35](https://github.com/ONEGAYI/SuiBili/commit/f9c9e350ebd983e8a194839e108c2977625a0b19)）

- 按目标夹整组选中，再排除例外。可以更换目标夹，或把「移动」改成「复制」，确认前逐项对照原建议。
- 删除整夹要逐夹确认。成员发生变化、依赖的移出操作未完成或结果不明时，不删除对应收藏夹。
- 已受理的批次关页后继续执行。按原编号回查实际结果，不确定的操作只核实、不重发。本人可查看或清除近 30 天的加密历史。

### 改进

- 收藏搜索标明实际查询范围，区分没有命中、没有查完和无权访问。相同状态下不重复提示扩权。
- 回执按当前权限显示实际操作。本人改投私密夹时，没有相应权限的 Agent 看不到目标夹号。
- [首页示例 #15](https://github.com/ONEGAYI/SuiBili/pull/15) 从分享视频开始，展示如何接着看分 P、整理收藏和做图文笔记。

> **升级注意**：现在所有平台的 MCP `favorites` 仅含确认公开的本人收藏夹。需要私密收藏时须另授 `favorites_private`。旧式客户端仍从宿主启动参数或环境变量取得授权，收回时也要改宿主配置。
> **单手机验证**：DSH Go 已确认回环可达，相册扫码、重启保持和审批仍待真机验证。详见[安装与首次登录](https://github.com/ONEGAYI/SuiBili/blob/v1.0.0/INSTALL.md#mobile)。

## [0.9.1] - 2026-12-30

整理大量收藏时，审批台优先按夹核对视频。改名遇到平台属性更新或名称显示延迟时，能更准确地判断是否成功，避免无关操作被一并搁置。

### 改进

**减少整理收藏时的请求**（[审批台 60d25a2](https://github.com/ONEGAYI/SuiBili/commit/60d25a29b72354d652c946e1c3ea82a0d38e9c85)）

- 多条视频优先按夹核对，目录计数滞后时先复核有差异的夹。单独写入一条时，用一次查询核实来源和目标。
- 同一次预览中，视频操作与删夹建议共用已经核齐的成员清单。只改名和删夹时，删除前只需核对一次成员编号。
- 在 `suibili logs --plan` 的 `reconciliation` 中可按阶段查看补查和改名复核的原因与次数。

**连续翻页和查看封面**（[MCP 60d25a2](https://github.com/ONEGAYI/SuiBili/commit/60d25a29b72354d652c946e1c3ea82a0d38e9c85)）

- 同一 MCP 会话连续翻看收藏、搜索结果、UP 主候选和评论时复用已读页。搜过的公开收藏也能为审批台提供展示资料。
- 重复查看同一规格的封面时可复用图片，旧页面不再覆盖较新的封面记录。

### 修复

**改名与执行回执**（[收藏夹 f83e57f](https://github.com/ONEGAYI/SuiBili/commit/f83e57f33463894cb872c77e96d5de48d94f06c6)）

- 先移动视频再改名时，正确处理计数延迟和随视频移动变化的封面。改名后按实际名称、公开性、简介和封面核实结果，避免因平台重算属性位而误报。
- 首次仍读到原名且其余资料一致时，只读复查一次，不重复写入。已收到成功响应但名称仍未更新的项目会保留为待核实，不再阻断无关操作。
- 查到审批结果后，目录续页不再沿用写入前的旧名称。重复查询同一张最终回执，不会再清掉刚读过的收藏页。

## [0.9.0] - 2026-12-30

找视频时，可以一次查观看历史、公开收藏夹和稍后再看，按 UP 主筛出想找的那期。整理收藏时，助手一次提交整份清单，你在本机切换标签、看封面和去向，最后统一确认。

### 新增

**按范围和 UP 主找视频**（[MCP 搜索 ae60bc5](https://github.com/ONEGAYI/SuiBili/commit/ae60bc51c62345445edc73d0b53998c31aa27e68)）

- `bili_search` 用 `scopes` 选择全站、热门、历史、公开收藏或稍后再看，用 `uploader_ids` 筛发布者。只选个人列表时，关键词留在本地。只记得昵称时，用 `bili_search_uploaders` 先查候选人。
- 全站关键词搜索可组合分区、时长和发布时间，按播放、发布、弹幕或收藏排序。指定范围后可看到作者 UID、分区、互动量和命中字段，标签与简介按需返回。
- 同一视频只占一个结果位，保留各个分 P 的观看进度和收藏夹位置。换词可复用近期读页，遇到限流可从断点继续。查看 `suibili help search` 获取示例。

**一张清单整理视频和收藏夹**（[Windows 审批台 d8307e0](https://github.com/ONEGAYI/SuiBili/commit/d8307e0171205082c541cabb81af2a3038845514)）

- 视频操作、收藏夹改名和删除可以一起提交，不再要求每 20 项拆单。按操作和去向切换左侧标签，拖选、反选及跨页勾选后，在系统窗口确认所有选中项。
- 改名保留简介、封面和公开状态。删除非空夹前可搜索并查看受影响的视频；若同时选了移出操作，先移动，再删除夹和其中剩余的收藏关系。作品本身和其他夹中的收藏不受影响。
- 待审清单不再倒计时。关闭后可让助手重开原单，恢复仍然匹配的勾选，标出已过时的建议。
- 用 `suibili logs --plan` 加审批台上的 8 位编号，查看哪个接口触发限流、已发送多少请求、是否开始写入。

### 改进

**减少重复读取，保留阅读进度**（[列表与笔记 71883f2](https://github.com/ONEGAYI/SuiBili/commit/71883f279272b8ff4f8bfd91234fff6159dd162b)）

- 收藏预览先显示目录，点开才读取夹内视频。审批台复用已读的展示资料，写入前核对当前收藏状态。
- 个人列表按请求条数自动翻页；同一 MCP 会话续读字幕和弹幕可复用已解析的内容。`bili_covers` 可一次接收整页 BV 号，自动分图并连续编号。
- 同一时间段默认复用原笔记；用 `note --new-version` 或 `bili_note(new_version=true)` 另存新版。`find --cursor` 和 `bili_find` 支持续查第 50 条之后的结果。

> **升级后请重载 SuiBili MCP**。旧搜索调用仍可用。检索个人范围沿用各自的读取权限，搜索不会修改收藏。审批台写入默认关闭，只有你在本机确认的勾选项才会执行。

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
[1.0.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.9.1...v1.0.0
[0.9.1]: https://github.com/ONEGAYI/SuiBili/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/ONEGAYI/SuiBili/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/ONEGAYI/SuiBili/commits/v0.6.1
