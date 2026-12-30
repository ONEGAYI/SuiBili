# SuiBili

![SuiBili：记得一个词，就能找回那一秒。右侧是能跳到 02:14 的图文笔记。](docs/images/hero.jpg)

**不用再沿着进度条，一页一页找课件。**

SuiBili 把 B 站视频整理成 Markdown 笔记。点截图或时间就能回到原片；以后只记得一句话、一个图里的术语，也能在本地查找。可以直接用命令行，也可以交给 Codex 等 AI 助手。

[交给 Agent 安装](INSTALL.md) · [看效果](#demo) · [让 AI 做笔记](#workflow) · [三步上手](#start) · [连接 Codex](#codex) · [完整教程](src/suibili/tutorial.md) · [更新日志](CHANGELOG.md)

**想让 AI 帮你整理收藏**？把仓库链接和[安装清单](INSTALL.md)交给它即可。AI 一次提交整份清单，Windows 会自动打开[审批台](prototypes/favorites/README.md)。左侧按操作和视频去向切换标签页，勾选会保留。点「已勾选」核对全部选择，在系统窗口一次确认。

**只记得封面**？试试问「帮我搜天文入门课，找出封面上有星图的那一期」。搜索结果带封面链接。授予 `media` 权限后，助手可以一次看整页候选封面。每张拼图最多放 9 格，多张拼图连续编号，也可以单独放大一张。用 `suibili help covers` 查看示例。

<a id="demo"></a>

## 字幕里没有的词，也能在图里找到

![以前只好拖动进度条；现在，在笔记里搜“空气透视”，命中第二集 02:14 的画面文字。](docs/images/search.jpg)

这节自制绘画课里，老师只说了“注意山脊的边缘”。**空气透视**四个字只写在画面上。对示例视频实际抽帧、识别并导出后，检索结果指向 P2 的 02:14。

上图按实际导出的笔记与检索结果排版。SuiBili 提供命令行和 AI 工具，不需要安装播放器或浏览器插件。

| 原来 | 现在 | 试着这样问 |
| --- | --- | --- |
| 昨天看到一半，找不到链接 | 从观看历史拿到分集和进度 | “接着讲我上次停下来的地方。” |
| 忘了收藏在哪儿，还是只看了一遍 | 一次查历史、公开收藏和稍后再看，保留同一视频的各个位置 | “帮我找何同学讲手机的那期，只查我的这三处。” |
| 同一页讲了很久，截了好几张重复图 | 选出不同画面，保留可放大的单帧 | “只留题目、关键步骤和最终效果。” |
| 只记得课件上的词，搜字幕找不到 | 跨笔记查字幕、截图中的字和批注 | “在哪一集讲过空气透视？给我时间链接。” |

<a id="workflow"></a>

## 把一条教程读成自己的笔记

### 接着上次的进度读

手机上看了一半，换到电脑不用重新找视频。

- 授权后从历史、稍后再看或收藏夹找回原片。
- 保留分 P 和进度，不把第二集当成第一集。
- 先看附近的字幕和章节，有需要再取图。

> 查我最近看的那节绘画课，先确认分集，再解释暂停位置前后各 30 秒讲了什么。

### 先看图，再写解读

只抄字幕容易漏掉演示；光看截图，又不知道老师为什么这么做。

- 看一张带时间的拼图，选出真正有变化的页面。
- 核对字幕和画面正文，分清“正在讲”和“同一页稍后讲到”。
- 把解读放在图前，原字幕留在后面。点击任一时间标签或截图回看。

> 先读 SuiBili 的 workflow 教程。按题面、演示、结果挑图。每张图用一句话解释为什么值得留，标明哪些是作者判断，写好后一次性导出。

**谁写帧摘要？** 你或 AI 助手写。SuiBili 负责取材、核对、排版和保存。单独运行 `note --frames` 会选图，不会替你编出观点。

想另做一份精排阅读版？让助手读 `bili_help(topic="layout")`，或在终端看 `suibili help layout`。告诉它你想用手机跟着做，还是想在大屏上对照两次实验。SuiBili 负责保留原始笔记，助手根据用途另做排版。

### 只凭一个词回到原片

忘记了标题也没关系，搜的是已经存下来的内容。

- 支持单字、双字和被拆成相邻两句的短语。
- 结果区分字幕、画面正文和批注，保留各自的时间。
- 能离线翻页检索。重建索引不用重下视频。
- 同一段视频再做一版笔记，用 `note --new-version` 另存，保留原件和手改内容。

> 在我的笔记里搜“空气透视”。先给我截图里的命中，再列出口播中提过它的地方。

<a id="start"></a>

## 三步上手

| 想做什么 | 需要什么 |
| --- | --- |
| 安装并读公开文字 | Python 3.11+、uv；推荐 Windows |
| 读本人历史、使用账号字幕 | Windows 本机登录，手机上的哔哩哔哩 App |
| 截图和识别画面文字 | PATH 中的 FFmpeg；识字需 Windows 中文 OCR |

**第一步 · 安装**。准备好 Python 3.11 或更高版本和 uv，直接安装 [GitHub Release](https://github.com/ONEGAYI/SuiBili/releases/latest) 的 Python 包。Windows 收藏审批台已随包提供，需要 WebView2，无需 Node.js。

```powershell
uv tool install https://github.com/ONEGAYI/SuiBili/releases/download/v0.9.0/suibili-0.9.0-py3-none-any.whl
suibili --version
suibili doctor
```

Windows 用户再运行以下命令检查审批台、创建开始菜单入口：

```powershell
suibili desk check
suibili desk shortcuts
```

开始菜单的 SuiBili 里可选「体验收藏整理」「真实收藏（只读）」或「真实提案核对（禁写）」。只读预览先列目录，点开才读取夹内视频。待审清单关窗后仍能重开，原来勾选且内容没变的项会保留。查看 `suibili help favorites` 了解接入方法。升级、回退和宿主验证见 [INSTALL.md](INSTALL.md)。

<details>
<summary>需要安装仓库 main 分支？</summary>

已安装 Git 时也可用下面的命令替代上面的安装命令。升级前先关闭审批台并暂停各客户端的 SuiBili 服务。

```powershell
uv tool install --python 3.13 "git+https://github.com/ONEGAYI/SuiBili.git@main"
```

</details>

**第二步 · 选一条视频**。多分 P 请保留链接中的 `?p=`。公开试读不需要登录。

```powershell
$url = Read-Host "粘贴 B 站视频链接"
suibili read $url --limit 6
```

**第三步 · 导出再查**。从返回的 `path` 打开笔记。只要文字，去掉 `--frames` 即可。

```powershell
suibili note $url --frames --count 6
$word = Read-Host "输入刚才画面或字幕里的词"
suibili find $word
```

如果需要账号字幕，先在本机运行 `suibili login`，再给 `read`、`note`、`find` 都加上 `--account`。只想快速翻用法？运行 `suibili help`。

<a id="codex"></a>

## 连接 Codex

<details>
<summary>注册 MCP、按需开放权限、让 AI 读教程</summary>

先用上面的方式安装。首次注册时从两种方式中选一种，不需要把 Cookie 交给模型。

```powershell
$mcp = (Get-Command suibili-mcp -ErrorAction Stop).Source
# 只读公开内容和帮助
codex mcp add suibili -- $mcp
```

需要读个人历史、用账号字幕并保存图文笔记时，上面的注册命令换成：

```powershell
codex mcp add suibili --env SUIBILI_MCP_ACCESS=history,content,media,notes -- $mcp
```

**客户端不传环境变量时**，可以在已有服务的启动参数中指定权限。例如，只允许读取收藏和使用语音识别：

```toml
# 在现有 [mcp_servers.suibili] 的 command 下添加
args = ["--access", "favorites,asr"]
```

先用 `suibili mcp --help` 确认安装版支持 `--access`。该参数覆盖环境变量，不合并。重启服务后，请助手调用 `bili_doctor`，查看 `mcp_access` 是否符合预期。`[]` 表示未授予额外权限；字段缺失时检查是否仍在运行旧版。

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
| 收藏整理 | [suibili desk](prototypes/favorites/README.md) | bili_fav_propose、bili_fav_open、bili_fav_status（默认不注册） |
| 评论、弹幕 | comments、danmaku | bili_comments、bili_danmaku |
| 取图、音轨和本地转写 | media、transcribe | bili_media、bili_transcribe |
| 保存与检索 | note、find | bili_note、bili_find |

登录、退出、查看日志、导出教程文件和重建索引只在 CLI 操作。用 `suibili help --export ".\SuiBili-教程.md"` 保存完整教程，已有同名文件不会被覆盖。

</details>

<details>
<summary>更新、开发、语音识别与排错</summary>

**升级已安装的工具**：退出正在使用 SuiBili 的 MCP 客户端，把上面安装命令的 `uv tool install` 换成 `uv tool install --reinstall`，后面保留新版的完整链接。用 `suibili --version` 确认版本，再重启客户端。命令找不到时，用 `uv tool dir --bin` 查看安装位置。

**从源码安装**：在仓库根目录运行 `uv tool install .`，更新源码后用 `uv tool install --reinstall .`。开发与测试使用项目虚拟环境：

```powershell
uv sync --locked
uv run --frozen pytest -q
uv run --frozen ruff check src tests scripts
```

转写默认关闭。可在[个人配置](docs/asr.md)注册多个命令行程序或本机 HTTP 服务。用 `suibili doctor` 查看注册名，`suibili transcribe $url --provider studio` 只指定这一次。省略名称用默认项，失败不换服务。

遇到错误先用 `suibili logs --level error --limit 1` 找请求编号。审批台报错可用窗口里的 8 位提案编号查询，例如 `suibili logs --plan A1B2C3D4`，核对失败接口、请求次数和是否已发起写入。日志保留七天，字段说明见 `suibili help troubleshooting`。

</details>

## 使用前知道这几件事

- 默认只读 B 站。审批台的系统确认仅授权本次勾选项；MCP 能打开窗口、查询结果，不能代为批准。请只处理有权使用的内容。
- 图文导出一次最多十分钟，长课请按章分段。OCR 可能漏字或认错，重要词请回看原图。
- 笔记保存在本机，默认不接入你的外部笔记库。分享 Markdown 时记得带上 `images/`，并检查内容是否适合公开。
- 账号与匿名笔记分区保存。登录态与真实收藏提案受 Windows 用户级保护，笔记和图片本身是可读文件。

| 接下来想做什么 | 文档 |
| --- | --- |
| 从第一条视频到掌握整套流程 | [完整使用教程](src/suibili/tutorial.md) |
| 了解选帧和互证判据 | [智能画面](docs/v04-contract.md) |
| 手写批注、导入已有笔记、重建索引 | [图文笔记和中文检索](docs/v05-contract.md) |
| 记录变更、预览发布说明、发布新版本 | [发布指南](docs/release.md) |
| 查开发约定 | [路线图](docs/roadmap.md) · [账号](docs/v01-contract.md) · [阅读](docs/v02-contract.md) · [媒体](docs/v03-contract.md) |

SuiBili 基于 [agy-bili](https://github.com/HFZL4444/agy-bili/tree/cbdb805d065aa26f4f13d5e6f32c4fe28260188a) 开发，采用 [MIT 许可](LICENSE)。[上游快照](reference/agy-bili/) 仅供参考，不是安装入口。
