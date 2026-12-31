# SuiBili

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/hero.jpg">
  <img src="docs/images/hero.webp" width="100%" alt="SuiBili：和你的 Agent 一起逛 B 站。海上的纸船里，心把视频分享给芯，两个小伙伴一起抬头看鲸跃出海面。">
</picture>

玩《鸣潮》的时候，我经常拉着 GPT 一起猜剧情，还得叮嘱它别上网偷看答案。

关掉游戏，在 B 站刷到二创，我顺手把链接发回了刚才那个对话框。毕竟，这段剧情我俩刚过完。

「**给你看个东西**。」发完，还得多问一句：「你能看到吗？」

巧的是，我又在 B 站刷到了 [agy-bili](https://github.com/HFZL4444/agy-bili/tree/cbdb805d065aa26f4f13d5e6f32c4fe28260188a)。为了省下第二句，我在它的基础上做了 SuiBili。

现在，你也可以带上平时聊得来的 Agent 一起逛 B 站。丢条链接过去，聊聊某个镜头，看看弹幕是不是跟你笑在了同一秒。

[交给 Agent 安装](INSTALL.md) · [单手机与 Linux](INSTALL.md#mobile) · [一起逛逛](#demo) · [收藏与笔记](#workflow) · [三步上手](#start) · [连接 Codex](#codex) · [完整教程](src/suibili/tutorial.md) · [更新日志](CHANGELOG.md)

> **开发版升级提醒**：本机 Web 管理台和以下权限变化不在 v0.9.1 发布包中。新版 MCP 的 `favorites` 只读本人公开夹，Windows 旧配置也一样。要让某个 Agent 读私密夹，请另授 `favorites_private`。本人在管理台或 Windows「03 真实收藏」里仍能查看自己的全部收藏。

<a id="demo"></a>

## 先别看弹幕

发完视频链接，可以这么问：

> 00:17 这一帧，你第一眼注意到了什么？不许偷看弹幕啊。

等它答完，再问：

> 好，现在看看这几秒的弹幕。是不是只有我在盯着右下角那只猫？

SuiBili 可以接到支持本地 MCP 的 Agent 上，也能直接在命令行用。公开字幕、评论和弹幕默认可读。要一起看截图，还得装好 FFmpeg、授予 `media` 权限，并确认 Agent 能打开本机图片。

| 想看点什么 | 试着这样问 |
| --- | --- |
| 饭到了，视频还没挑好 | 翻翻热门，挑两条下饭的。你会先点哪条？ |
| 这期没看够 | 看看这位 UP 主以前的投稿，还有这种风格的吗？ |
| 只记得封面 | 找几期天文入门课，看看哪张封面上有星图。 |
| 上次那节画山的课 | 只查我的历史、公开收藏和稍后再看。那期讲远山的，我看到哪儿了？ |

<details>
<summary>怎么看封面、找回分 P 和进度？</summary>

搜索结果带封面链接。授予 `media` 权限后，Agent 可以一次看整页封面，每张拼图最多 9 格，跨图连续编号，还能单独放大一张。示例见 `suibili help covers`。

查个人列表需本人登录并分别授权：历史 `history`、收藏 `favorites`、稍后再看 `toview`。即使已授权私密夹，开发版也能用 `public_only=true` 限定本次只搜公开夹。同一视频合并展示，保留收藏位置和历史里的分 P、观看进度。示例见 `suibili help search`。

</details>

<a id="workflow"></a>

## 收藏了，这次真学

> 帮我把默认收藏夹里的绘画课挑出来，准备挪到我建好的「学画画」里。拿不准的先留着。

登录并授权后，Agent 提交一张清单。Windows 桌面会打开[收藏审批台](prototypes/favorites/README.md)。按去向切换标签，勾选会保留。点「已勾选」核对全部选择，由你在系统窗口确认。关窗后让它重开原单，没变的勾选还在。

**只有一部手机**？开发版可让 Agent 在手机里的 Linux 环境运行。用同一部手机打开本机管理台，保存登录码，切到哔哩哔哩「扫一扫 → 相册」确认，再回浏览器核对提案。你可以把「移动」改成「复制」，删夹要逐夹确认。[安装与首次登录](INSTALL.md#mobile)列出了仍需本人真机验证的步骤。

挑节没看完的课，接着聊：

> 从历史里找回上次那一 P。对照我暂停前后各 30 秒的字幕和画面，讲讲为什么山画得越淡，看起来反而越远。

> 先读 SuiBili 的 workflow 教程。从带时间的拼图里挑出有变化的几帧。每张写一句批注，分清老师的说法和你的观察，连同原字幕一起存下来。

**解读由你或 Agent 来写**。SuiBili 把批注、截图和字幕排成 Markdown 笔记，存在本机。点时间或截图就能回到原片。单独运行 `note --frames` 会选图，不会代写解读。

![以前只能来回拖进度条；现在搜笔记里的「空气透视」，就能找到 P2 的 02:14。](docs/images/search.jpg)

这节自制绘画课里，老师说的是「注意山脊的边缘」，**空气透视**四个字只出现在画面上。上图按实际导出的笔记和检索结果排版，搜到的是 P2 **02:14** 的截图。

<details>
<summary>离线查笔记、另存新版，或做一份适合跟着画的阅读版</summary>

- 做笔记时可以放大单帧核对原图。注意区分老师正在讲的内容和同一页稍后才讲到的内容。
- 在已保存的笔记里，单字、双字、跨相邻两句字幕的短语都能查。字幕、画面文字和批注分开列出，各带时间。可离线翻页，重建索引不用重下视频。
- 同一分 P 的同一时间段默认返回原笔记。用 `note --new-version` 另存一份，原件和手改的内容都保留。
- 想在手机上跟着画，或在大屏上对照两次演示？让 Agent 读 `bili_help(topic="layout")`，按用途另做一份精排阅读版。命令行可用 `suibili help layout` 查看指南。

</details>

<a id="start"></a>

## 三步上手

| 想做什么 | 需要什么 |
| --- | --- |
| 安装并读公开文字 | Python 3.11+、uv；从 Git 地址安装另需 Git |
| 读本人历史、使用账号字幕、整理收藏 | 本机登录和哔哩哔哩 App；v0.9.1 用 Windows 桌面和 WebView2，开发版另有 Linux / Windows 本机 Web |
| 截图和识别画面文字 | PATH 中的 FFmpeg；识字需 Windows 中文 OCR |

**第一步 · 接上你常用的 Agent**。填入支持本地 MCP（stdio）的客户端名称，把这段话发给能在本机安装软件的 Agent：

```text
请按 INSTALL.md 安装当前 main 分支：
https://github.com/ONEGAYI/SuiBili
接入【客户端名称】。
首次接入只读公开内容。
如果已经配置过，保留现有权限。
```

**第二步 · 确认连上了**。重载服务或新开会话，让 Agent 调用 `bili_doctor` 核对版本和权限。首次只读公开内容时，`mcp_access` 应为 `[]`，不用登录。

**第三步 · 给它看个东西**。贴一条 B 站链接，多分 P 记得保留 `?p=`。比如问：「翻翻热评，有人跟 UP 主意见不一样吗？他们分歧在哪儿？」

<details>
<summary>自己安装发布版或 main 分支，在命令行试读</summary>

**安装发布版**。推荐 Windows。用 uv 安装 [GitHub Release](https://github.com/ONEGAYI/SuiBili/releases/latest) 的 Python 包，已含 Windows 收藏审批台。不用另装播放器、浏览器插件或 Node.js。

```powershell
uv tool install https://github.com/ONEGAYI/SuiBili/releases/download/v0.9.1/suibili-0.9.1-py3-none-any.whl
suibili --version
suibili doctor
```

**从 main 分支安装**。装好 Git，用下面这行替代上面的 `uv tool install`。升级前先按[安装清单](INSTALL.md)停服。要用开发版 Web，先确认安装来源含该功能，装好后运行 `suibili desk --help` 检查是否有 `web` 和 `web-stop`。

```powershell
uv tool install --python 3.13 "git+https://github.com/ONEGAYI/SuiBili.git@main"
```

**Windows 自检和开始菜单**。两种安装方式都适用：

```powershell
suibili desk check
suibili desk shortcuts
```

开始菜单的 SuiBili 文件夹里，前两项供离线演练，选「体验收藏整理」即可试用。后两项是「真实收藏（只读）」和「真实提案核对（禁写）」。只读预览先列目录，点开才读取夹内视频。详情见 `suibili help favorites`。升级、回退和客户端验证见[安装清单](INSTALL.md)。

**试读公开视频**。不用登录，多分 P 请保留链接中的 `?p=`。

```powershell
$url = Read-Host "粘贴 B 站视频链接"
suibili read $url --limit 6
```

**导出再查**。从返回的 `path` 打开笔记。只要文字，去掉 `--frames --count 6` 即可。

```powershell
suibili note $url --frames --count 6
$word = Read-Host "输入刚才画面或字幕里的词"
suibili find $word
```

如果需要账号字幕，先在本机运行 `suibili login`，再给 `read`、`note`、`find` 都加上 `--account`。只想快速翻用法？运行 `suibili help`。

</details>

<details>
<summary>更新、开发、语音识别与排错</summary>

**升级已安装的工具**：先按[安装清单](INSTALL.md)停服、保留回退资料。把手动安装命令的 `uv tool install` 换成 `uv tool install --reinstall`，后面保留新版的完整链接。用 `suibili --version` 确认版本，Windows 上再运行 `suibili desk check` 和 `suibili desk shortcuts`，然后重载服务。命令找不到时，用 `uv tool dir --bin` 查看安装位置。

**从源码安装**：在仓库根目录运行 `uv tool install .`，更新源码后用 `uv tool install --reinstall .`。开发与测试使用项目虚拟环境：

```powershell
uv sync --locked
uv run --frozen pytest -q
uv run --frozen ruff check src tests scripts
```

转写默认关闭。可在[个人配置](docs/asr.md)注册多个命令行程序或本机 HTTP 服务，是否联网取决于所选服务。用 `suibili doctor` 查看注册名，`suibili transcribe $url --provider studio` 只指定这一次。省略名称用默认项，失败不换服务。

遇到错误先用 `suibili logs --level error --limit 1` 找请求编号。审批台报错可用窗口里的 8 位提案编号查询，例如 `suibili logs --plan A1B2C3D4`，核对失败接口、请求次数和是否已发起写入。日志保留七天，字段说明见 `suibili help troubleshooting`。

</details>

<a id="codex"></a>

## 连接 Codex

<details>
<summary>注册 MCP、按需开放权限、让 AI 读教程</summary>

已有同名服务就修改原配置。首次手动注册时，在 PowerShell 里找到启动程序，再从下面三种方式中选一种：

```powershell
$mcp = (Get-Command suibili-mcp -ErrorAction Stop).Source
```

**读公开内容**。确认服务没有继承 `SUIBILI_MCP_ACCESS` 环境变量：

```powershell
codex mcp add suibili -- $mcp
```

想看封面或截图，在 `$mcp` 后加 `--access media`。这也允许提取音轨和短片。还想保存图文笔记，改用 `--access media,notes`。

**从历史接着看，用账号字幕做图文笔记**。可以用环境变量一次授权：

```powershell
codex mcp add suibili --env SUIBILI_MCP_ACCESS=history,content,media,notes -- $mcp
```

**整理收藏**。同时授予读收藏和提建议两项权限。开发版以下配置只覆盖本人公开夹；旧版 `favorites` 可能读到私密夹。

```powershell
codex mcp add suibili -- $mcp --access "favorites,favorite_proposals"
```

需要账号时，由你在 Windows 运行 `suibili login` 扫码，或在开发版的本机管理台登录。不要把 Cookie 或登录码交给模型。

**客户端不传环境变量时**，可以在已有服务的启动参数中指定权限。例如，只额外授权读收藏和语音识别：

```toml
# 在现有 [mcp_servers.suibili] 的 command 下添加
args = ["--access", "favorites,asr"]
```

先用 `suibili mcp --help` 确认安装版支持 `--access`。该参数覆盖环境变量，不合并。重启服务后，请助手调用 `bili_doctor`，查看 `mcp_access` 是否符合预期。`[]` 表示未授予额外权限；字段缺失时检查是否仍在运行旧版。

以上是未登记客户端的启动授权。开发版想按客户端随时授权、收回或跨会话回查提案，请先[登记可信宿主](INSTALL.md#clients)。登记后以管理台保存的当前账号授权为准，原启动参数不再补回已撤权限。

其他客户端也可用 `suibili mcp --access favorites,asr`。只给可信客户端开放权限：工具返回的文字会进入客户端上下文。MCP 不负责扫码、续期或注销。

做笔记时让助手调用 `bili_help(topic="workflow")`。支持资源的客户端也可以直接读 `suibili://guide/tutorial`，精排指南见 `suibili://guide/layout`。

</details>

<details>
<summary>常用命令与工具怎么对应？</summary>

| 用途 | CLI | MCP |
| --- | --- | --- |
| 完整教程、版本和状态 | help、doctor、status | bili_help、bili_doctor、bili_status |
| 视频信息、章节和字幕 | video、read | bili_video、bili_extract |
| 个人列表、站内搜索 | list、search、uploads、popular | bili_list、bili_search |
| 跨列表查视频、筛选发布者 | 用 `suibili help search` 查看示例 | bili_search（scopes、uploader_ids）、bili_search_uploaders |
| 看视频封面 | 列表及 video 返回 cover_url | bili_covers（单张或编号拼图） |
| 本机管理台与授权申请（开发版） | suibili desk web、suibili desk web-stop | bili_access_request、bili_access_status（须绑定客户端） |
| 收藏整理 | [suibili desk](prototypes/favorites/README.md) | bili_fav_propose、bili_fav_open、bili_fav_status（需授权） |
| 评论、弹幕 | comments、danmaku | bili_comments、bili_danmaku |
| 取图、音轨和本地转写 | media、transcribe | bili_media、bili_transcribe |
| 保存与检索 | note、find | bili_note、bili_find |

登录和退出由本人操作。查看日志、导出教程文件和重建索引用 CLI。用 `suibili help --export ".\SuiBili-教程.md"` 保存完整教程，已有同名文件不会被覆盖。

</details>

## 使用前知道这几件事

- 默认只读 B 站。本人确认仅授权本次勾选的最终方案；MCP 能提建议、查结果，不能代为批准。请只处理有权使用的内容。
- 图文导出一次最多十分钟，长课请按章分段。OCR 可能漏字或认错，重要词请回看原图。
- 笔记保存在本机，默认不接入你的外部笔记库。分享 Markdown 时记得带上 `images/`，并检查内容是否适合公开。
- 账号与匿名笔记分区保存。登录态与真实提案在 Windows 使用用户级 DPAPI，开发版 Linux 默认用本机密钥加密。笔记和图片本身是可读文件。

| 接下来想做什么 | 文档 |
| --- | --- |
| 从第一条视频到掌握整套流程 | [完整使用教程](src/suibili/tutorial.md) |
| 了解选帧和互证判据 | [智能画面](docs/v04-contract.md) |
| 手写批注、导入已有笔记、重建索引 | [图文笔记和中文检索](docs/v05-contract.md) |
| 记录变更、预览发布说明、发布新版本 | [发布指南](docs/release.md) |
| 了解无桌面环境下的登录、授权与审批设计 | [跨平台与本地 Web 管理台规格](docs/headless-management-spec.md) |
| 查开发约定 | [路线图](docs/roadmap.md) · [账号](docs/v01-contract.md) · [阅读](docs/v02-contract.md) · [媒体](docs/v03-contract.md) |

SuiBili 基于 agy-bili 开发，采用 [MIT 许可](LICENSE)。[上游快照](reference/agy-bili/) 仅供参考，不是安装入口。
