# agy-bili

**面向 Google Antigravity、Claude Code 与 Codex 的「100% 只读 · 先文稿、按需看画」B 站深度阅读插件（Python / MCP）**

[![CI](https://github.com/HFZL4444/agy-bili/actions/workflows/ci.yml/badge.svg)](https://github.com/HFZL4444/agy-bili/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/HFZL4444/agy-bili)](https://github.com/HFZL4444/agy-bili/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[English](README.md) | 简体中文

![agy-bili 工作流架构图](docs/architecture.svg)

平时直接把 `b23.tv` 或 `bilibili.com` 链接甩给 AI Agent，往往会撞上三堵墙：未登录状态下只能试看 30 秒且评论区被折叠、开着国外节点代理频繁访问 B 站容易触发 `-352` / `-412` 限流、直接喂整条视频又极其烧多模态额度。

`agy-bili` 借鉴 `dsh-bilibili` 的「先读文稿、按需看画」思路，用纯 Python 为 **Google Antigravity**（同时兼容标准 MCP 客户端）打造了一套省流、稳健的 B 站视频阅读工作流：

- **默认 B 站直连（防海外代理风控）**：API 与 FFmpeg 拉流默认绕过系统海外代理（`trust_env=False`），开着 Clash / VPN 用 AI 也不容易撞 B 站限流；如需改走代理，可随时通过环境变量 `AGY_BILI_PROXY=system` 或 `AGY_BILI_PROXY=http://127.0.0.1:7897` 切换。
- **一次扫码，长期自动续期**：调用 B 站官方 Web 二维码登录，将 `SESSDATA`、`bili_jct` 与 `refresh_token`（`ac_time_value`）仅保存在本机 `~/.agy-bili/login-state.json`，每次调用自动静默检测并通过 RSA-OAEP-SHA256 `cookie/refresh` 无感续期，彻底告别 F12 抠 Cookie 和反复重登。
- **官方 AI 摘要 + 游标分页字幕（`bili_extract`）**：支持直接粘贴含中文标题的手机分享文案、`b23.tv` 短链、`BV`/`av` 号与多 P 分集（`?p=2`）；自动附带 B 站官方 WBI 签名 AI 视频要点总结（`ai_summary`）、章节分段与多语种 CC/AI 字幕，支持概览采样（`overview`）、分页游标（`cursor`）、按时间点定位（`at_time`）与关键词检索（`query`）。
- **热评与最新评论避坑雷达（`bili_comments`）**：支持连续翻页（最高 50 条）抓取置顶评论、高赞热评（自动并发补齐热评接口省略的楼中楼回复）与**按最新时间排序的评论**，帮 AI 一眼揪出“教程已失效 / 某步有暗坑”的真实反馈。
- **Antigravity原生可视化侧边栏（`sidecars/bili_pane/`）与本地工作台（`agy-bili ui`）**：直接在Antigravity右侧辅助栏打开`[AGY Bili](sidecar://agy-bili/bili_pane/)`，可视化扫码登录、卡片流浏览观看历史/稍后再看/收藏夹、速览官方AI摘要与最新评论避坑雷达、预览高能6宫格故事板并一键导出Obsidian笔记；纯Python标准库本地回环服务+CSRF令牌校验，零Node依赖。
- **按需FFmpeg弹幕高能故事板、均匀拼图、精准抽帧、纯音频与短片段（`bili_media`）**：
  - `mode="peaks"`：分析全片弹幕密度曲线（并对“高能/截图/记笔记/总结/PPT”等高信息词做轻量加权），通过HTTP Range-Seek精准跳帧直击6个间距合理的最高能时刻，贴上时间戳与弹幕热度标签拼成**单张约130KB的高能6宫格故事板**，并附带各高能点代表弹幕。
  - `mode="storyboard"`：通过HTTP Range-Seek等间隔抽取6张关键帧、贴上`MM:SS`时间戳标签并拼成**单张约130KB的省流缩略图拼图**，AI只需看1张图就能扫清整条视频的画面结构，再精准定位抽高清原帧。
  - `mode="frames"`：直接对 B 站 DASH 流按时间戳 Range-Seek 精准抽帧（如 `["03:20", "08:45"]`），无需下载整条视频。
  - `mode="audio"`：遇到无字幕视频时提取轻量 `.m4a` 音轨，Antigravity 原生 `read_file` 可直接听懂，无需额外折腾本地 Whisper。
  - `mode="clip"`：按需截取不超过 120 秒的短片供原生视频理解。
- **只读站内搜索、免复制链接看历史、稍后再看与笔记导出（`bili_search`、`bili_list`、`agy-bili note`）**：
  - 支持直接让 AI 搜 B 站视频（按综合/最新/播放量/收藏排序）并串联字幕与最新评论避坑。
  - 支持读取本人**最近观看历史（`history`）**（看完视频连链接都不用复制，直接说“总结我刚才看的视频”）、**稍后再看（`toview`）**、**收藏夹（`fav`）**与指定 **UP 主近期投稿（`user`）**。
  - CLI 支持 `agy-bili note <链接> -o note.md` 一键导出带 YAML 头信息、B 站官方 AI 摘要、章节导航、完整时间轴文稿与精选评论的 Obsidian / Notion 笔记。
- **零门槛自动引导与 100% 只读安全**：自带自动引导启动器（`scripts/run_mcp.py`），即使通过 `git clone` 或 AGY Market 直接从 GitHub 链接安装也能首次启动自动建好隔离 `.venv`；绝不包含点赞、投币、评论等写操作，常驻路由规则 `rules/AGENTS.md` 不足 500 字节。

### 实机 3×2 时间戳拼图抽帧效果预览（`bili_media(mode="storyboard", count=6)`）

![6 宫格时间戳拼图实测效果](docs/storyboard-demo.jpg)

## 快速安装（Google Antigravity）

环境要求：**Python 3.10+**（如需使用抽帧/音频/片段提取，需本机 `PATH` 中有 `ffmpeg`）。

**Windows（PowerShell 一行安装）：**
```powershell
irm https://raw.githubusercontent.com/HFZL4444/agy-bili/main/install.ps1 | iex
```

**macOS / Linux（一行安装）：**
```bash
curl -fsSL https://raw.githubusercontent.com/HFZL4444/agy-bili/main/install.sh | sh
```

**或者手动克隆安装：**
```bash
git clone https://github.com/HFZL4444/agy-bili.git
cd agy-bili
python scripts/install.py install
```

随后在终端完成一次性扫码登录（或在 Antigravity 对话中让 Agent 调用 `bili_login(action="start")`）：

```bash
# Windows
~/.gemini/config/plugins/agy-bili/.venv/Scripts/agy-bili login

# macOS / Linux
~/.gemini/config/plugins/agy-bili/.venv/bin/agy-bili login
```

用手机 B 站 App 扫一下码并确认登录，之后即可在聊天中直接把 B 站链接发给 Antigravity。

## 核心 MCP 工具一览

| 工具名 | 作用 |
| :--- | :--- |
| `bili_login` | `start`（生成本地二维码）、`poll`（完成登录）、`status`、`refresh`、`logout` |
| `bili_extract` | 提取元数据、章节分段与有界字幕切片（支持 `overview` / `cursor` / `at_time` / `query`） |
| `bili_comments` | 抓取置顶、`hot`（热评）或 `latest`（最新评论）及高赞楼中楼 |
| `bili_danmaku` | 均匀采样带时间戳的弹幕时间轴 |
| `bili_media` | 按需调用FFmpeg提取弹幕高能拼图（`peaks`）、均匀时间戳拼图（`storyboard`）、关键帧（JPG）、轻量音频（`.m4a`）或短视频片段（`.mp4`） |
| `bili_search` | WBI 签名站内视频搜索（支持综合 / 最新 / 播放 / 收藏排序） |
| `bili_list` | 只读拉取观看历史（`history`）、稍后再看（`toview`）、收藏夹（`fav`）与 UP 主投稿（`user`） |
| `bili_doctor` | 检查本地登录态、WBI 签名连通性、FFmpeg 与缓存状态 |

## 隐私与合规声明

- 所有登录凭证仅存储于你个人电脑的 `~/.agy-bili/login-state.json`，请勿上传至公开仓库或贴进聊天截图。
- 本工具仅读取 B 站公开视频接口及你本人授权登录态下正常可见的字幕与评论，不涉及任何 DRM 破解、付费内容绕过或反爬验证码绕过，仅供个人学习与效率辅助使用。

## 开源许可

本项目基于 [MIT License](LICENSE) 开源发布。
