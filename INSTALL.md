# 用仓库地址安装 SuiBili

把下面一句话和仓库链接交给 Agent 即可。**先装程序，再按用户授权接入客户端**，不要替用户登录、开写入或批准提案。

> 从 https://github.com/ONEGAYI/SuiBili 安装当前 main 的 CLI、MCP 和 Windows 审批台，创建当前用户的开始菜单入口。把我指定的客户端接到同一安装，保留已有权限；收藏整理允许读收藏和提交提案，不允许代我批准。请做离线自检，列出实际生效位置和仍需我操作的步骤。

## 1. 确定目标与安装方式

- Windows 桌面完整版：推荐 64 位 Python 3.13、[uv](https://docs.astral.sh/uv/getting-started/installation/)、Git 和 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。uv 可按需获取 Python。无权安装缺少的前置软件时先说明缺哪一项。其他系统只装 CLI/MCP，不承诺桌面和登录功能。
- 先看 `uv tool list --show-paths` 和 `Get-Command suibili,suibili-mcp -All`，记录原始来源、Python 路径与注册方式。首次找不到命令很正常。
- **Windows 升级前先停用相关服务**。保留原安装来源用于回退，请用户关闭审批台并停止各宿主的 SuiBili 服务，用 `Get-Process suibili,suibili-mcp -ErrorAction SilentlyContinue` 检查是否仍有占用；使用 Python 模块启动的实例还要在对应宿主确认。若仍在用，暂缓重装，不要杀客户端或删除登录目录。uv 可能先移除部分旧文件，再因启动器被锁而报错，不能靠重试解决占用。
- **确认安装来源**。从 v0.7.0 起，[正式版 wheel](https://github.com/ONEGAYI/SuiBili/releases/latest) 已包含 Windows 审批台。要装仓库当前版则用下面的 Git 地址；指定提交时把 `main` 换成核实过的提交号。仓库已克隆时也可在根目录将 Git 地址换成 `.`，不是 `reference/` 或 `prototypes/`。不要用 editable 安装。

```powershell
uv tool install --python 3.13 "git+https://github.com/ONEGAYI/SuiBili.git@main"
if ($LASTEXITCODE) { throw "安装失败，不改 MCP" }
$bin = (uv tool dir --bin).Trim()
$cli = Join-Path $bin "suibili.exe"
$mcp = Join-Path $bin "suibili-mcp.exe"
if (!(Test-Path $cli) -or !(Test-Path $mcp)) { throw "缺少启动器" }
& $cli --version
& $cli doctor
& $cli desk check
if ($LASTEXITCODE) { throw "请先修复审批台依赖" }
& $cli desk shortcuts
```

已有 uv 安装且已解除占用时在 `tool install` 后加 `--reinstall`，尽量沿用原解释器。若使用现成的新版 wheel，可用其绝对路径替换 Git 地址。无需 npm、Node、项目虚拟环境或常驻网页服务。PATH 不生效时先用以上绝对路径；需要长期加入 PATH 时由用户决定是否运行 `uv tool update-shell`。

`desk check` 不弹窗、不登录。Windows 应为 `ready: true`、`writes_enabled: false`。若 `webview2` 为假，请安装或修复官方运行时；若 `ui_bundled`、`pythonw` 或 `pywebview` 为假，排查安装来源及解释器。没有 `desk` 命令通常是旧包或 PATH 指向另一份安装，不能只看版本号。创建的四个快捷方式位于开始菜单的 SuiBili 目录；前两个为演练，03 和 04 分别为真实收藏只读浏览、禁写核对。升级后重新运行 `desk shortcuts`。

## 2. 注册已授权的客户端

使用上面的 **$mcp 实际绝对路径**，类型为本机 stdio，工作目录不指向仓库。先检查已有服务，仅备份并修改 `suibili` 项，不输出其他配置或密钥。

| 用户授权 | 启动参数 |
| --- | --- |
| 只看公开内容 | 无额外参数，并确保没有从环境继承私有权限 |
| 搜索并查看封面图片 | `--access media`（仅取链接不需要此权限；该权限也允许媒体提取） |
| 读取本人收藏 | `--access favorites` |
| 收藏整理、投递到核对台 | `--access favorites,favorite_proposals` |

`--access` 是唯一一份逗号分隔清单，**覆盖**而非叠加 `SUIBILI_MCP_ACCESS`。已有配置应先确认有效值，再按授权合并去重。不要把别人的历史、媒体、笔记或 ASR 权限当作安装默认值。禁止将 `--enable-writes` 写入 MCP、快捷方式、环境变量或自启项。

- **Codex**：没有同名项且已授权收藏整理时可运行 `codex mcp add suibili -- $mcp --access favorites,favorite_proposals`。已有服务只修改生效的配置，通常是 `~/.codex/config.toml`，用 `codex mcp get suibili` 核对。
- **ChatGPT 桌面端**：先确认是否为支持本地 stdio 的工作模式。与 Codex 共用同一运行时和配置时只改一次；若有独立的本地 MCP 设置，填入同一命令和参数。纯网页或只接受远程 URL 的入口不能直接使用本机 exe，不要开放公网端口。
- **其他宿主**：按其 stdio 配置格式填入相同值。以下 TOML 是示意路径，请替换成上一步的实际路径；如果宿主使用 `suibili.exe` 而非 `suibili-mcp.exe`，另在参数最前加 `mcp`。

```toml
[mcp_servers.suibili]
command = 'C:\Users\your-name\.local\bin\suibili-mcp.exe'
args = ["--access", "favorites,favorite_proposals"]
```

## 3. 验收与交接

1. 离开仓库，在普通目录确认 CLI 与桌面自检仍可运行。仅在用户同意打开窗口或隔离桌面时试用 `suibili desk sample`。不要用读取真实个人数据或写入来冒充安装检查。
2. 重新加载对应服务或新建会话。在**每个目标宿主**调用 `bili_doctor` 核对 `mcp_access`，允许提案时应看到 `bili_fav_propose`、`bili_fav_open` 和 `bili_fav_status`，没有批准工具。若仍是旧进程，明确标成“配置已改，等待重载”，不能把磁盘配置当作生效结果。若仅能独立启动配置做握手，也应注明。
3. 提交提案默认在 MCP 所在的 Windows 桌面打开审批台。用户需要重开时，由 Agent 用 `bili_fav_open` 打开原单，不让用户输入命令。写入默认关闭，系统确认只授权当次勾选项。仅在用户需要账号功能时由本人运行 `suibili login` 扫码；没有登录不妨碍安装验收。操作详情见 `suibili help favorites`。
4. 截图、音轨和短片另需 PATH 中的 FFmpeg；OCR 依赖 Windows 语言组件。转写服务需另行配置，不自动安装模型或启动付费服务。用 `suibili doctor` 报告可用性，不把可选项缺失说成核心安装失败。
5. 交付实际安装来源、两条启动器路径、开始菜单位置、每个宿主的权限和重载状态。升级失败先恢复原注册项并按记录的安装来源重装旧包。卸载时只移除对应 MCP 项、本工具创建的快捷方式和 `uv tool uninstall suibili`，保留笔记与账号数据。
