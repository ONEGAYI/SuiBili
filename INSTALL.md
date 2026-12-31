# 用仓库地址安装 SuiBili

把下面一句话和仓库链接交给 Agent 即可。**先装程序，再按用户授权接入客户端**，不要替用户登录、开写入或批准提案。

> 从 https://github.com/ONEGAYI/SuiBili 安装当前 main 的 CLI、MCP 和 Windows 审批台，创建当前用户的开始菜单入口。把我指定的客户端接到同一安装，保留已有权限；收藏整理允许读收藏和提交提案，不允许代我批准。请做离线自检，列出实际生效位置和仍需我操作的步骤。

手机上由 Linux 引擎运行 Agent 时，先看[单手机安装](#mobile)。**区分安装来源**：v0.9.1 发布包只有 Windows 桌面审批台。Web、可信客户端登记及下述权限变化属于开发版；安装含这些功能的源码或对应 wheel，用 `suibili desk --help` 确认有 `web` 和 `web-stop`，不要只看版本号或假定远端 main 已包含改动。

**升级影响**：开发版 MCP 的 `favorites` 只读本人公开夹，Windows 旧配置也收紧。需要读私密夹时再由本人另授 `favorites_private`，不要替用户补开。旧版的 `favorites` 可能读到私密夹，回退前请看[隔离与回退](#rollback)。

## 1. 确定目标与安装方式

- Windows 桌面完整版：推荐 64 位 Python 3.13、[uv](https://docs.astral.sh/uv/getting-started/installation/)、Git 和 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。uv 可按需获取 Python。无权安装缺少的前置软件时先说明缺哪一项。
- 先看 `uv tool list --show-paths`，记录原始来源、Python 路径与注册方式。Windows 再看 `Get-Command suibili,suibili-mcp -All`，Linux 用 `command -v suibili suibili-mcp`。首次找不到命令很正常。
- 升级前确认没有正在执行的批次，关桌面窗口、暂停各宿主的 SuiBili，再用原安装的 `suibili desk web-stop` 停掉开发版管理台。关闭网页或断开 MCP 不会停止共享服务。保留原安装资料并私下备份完整数据目录，不向 Agent 展示内容。
- **Windows 额外检查占用**：用 `Get-Process suibili,suibili-mcp -ErrorAction SilentlyContinue` 检查启动器；使用 Python 模块启动的实例还要在对应宿主确认。若仍在用，暂缓重装，不要杀客户端或删除登录目录。uv 可能先移除部分旧文件，再因启动器被锁而报错。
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

已有 uv 安装且已解除占用时在 `tool install` 后加 `--reinstall`，尽量沿用原解释器。若使用现成的新版 wheel，可用其绝对路径替换 Git 地址。无需 npm、Node、项目虚拟环境或另装 Web 服务器。PATH 不生效时先用以上绝对路径；需要长期加入 PATH 时由用户决定是否运行 `uv tool update-shell`。

`desk check` 不弹窗、不登录。Windows 应为 `ready: true`、`writes_enabled: false`。若 `webview2` 为假，请安装或修复官方运行时；若 `ui_bundled`、`pythonw` 或 `pywebview` 为假，排查安装来源及解释器。没有 `desk` 命令通常是旧包或 PATH 指向另一份安装，不能只看版本号。创建的四个快捷方式位于开始菜单的 SuiBili 目录；前两个为演练，03 和 04 分别为真实收藏只读浏览、禁写核对。升级后重新运行 `desk shortcuts`。

<a id="mobile"></a>

### 单手机与无桌面 Linux（开发版）

在**运行 Agent 的 Linux 环境**中准备 Python 3.11+ 和 uv。浏览器须能直达该环境的 `127.0.0.1`；这不是连接远程服务器的方案。默认使用本机密钥，如需 Secret Service 请先看下方「数据与入口设置」。首次安装在含本功能的 SuiBili 源码根目录执行，或把 `.` 换成对应 wheel 的绝对路径：

```sh
uv tool install --python 3.13 . &&
bin=$(uv tool dir --bin) &&
"$bin/suibili" --version &&
"$bin/suibili" doctor &&
"$bin/suibili" desk --help &&
"$bin/suibili" desk web &&
printf '%s\n' "$bin/suibili-mcp"
```

1. 记下末行路径，用它配置本机 stdio。CLI、MCP 和管理台须使用同一系统用户、同一数据目录（默认 `~/.suibili`，覆盖时给三者设置同一个绝对路径 `SUIBILI_HOME`）。MCP 会启动或复用管理台，以后不必每次手动运行 `desk web`。
2. 确认启动成功后，**本人**用手机浏览器打开 `http://127.0.0.1:18765/`，发起登录并保存二维码 PNG 或截屏。切到哔哩哔哩「扫一扫 → 相册」选图确认，回原网页等待核验；过期才换码。自行清理相册里的图片，别把它发到对话。已有 CLI 登录或换浏览器时仍须验证同一账号。
3. 在「我的收藏」按需打开目录；在「Agent 管理」给指定客户端授权；在「审批中心」核对原单、明确确认并看结果。本人能浏览自己的全部收藏不等于 Agent 获得同样权限。安装 Agent 只做离线检查，不代办以上操作。

**真机验收待办**：DSH Go 的回环探针只证明网页可达。相册扫码与切回、重启 Agent / 引擎 / 手机后保持登录、本人审批及断线回查仍需本人在真机分别验证。

### 数据与入口设置（开发版）

Linux 使用私有目录（`0700`）和私有文件（`0600`）。新库默认在 Windows 用用户级 DPAPI，在 Linux 用本机随机密钥加密。Linux 如需 Secret Service，在首次建库前选装项目的 `secret-service` 额外依赖，确保会话 D-Bus 和已解锁的默认密钥集合可用，并在数据目录的 `config.toml` 设 `[credentials]` 的 `backend = "secret_service"`。已有库跟随原后端。缺钥、锁定或损坏时保留原件，先恢复原后端和一致备份，不能改用明文；需要重建时由本人明确指定新空目录。

管理台「设置」和 [config.toml 示例](config.example.toml)共用配置：

- **审批入口**：`[review]` 的 `mode` 默认 `"auto"`（可交互 Windows 优先桌面，否则 Web），可改为 `"web"` 或 `"desktop"`。下次提交并打开提案或重开原单时生效，不必重启。
- **Windows 常驻**：有些宿主会在断开时终止整个 MCP 进程树。若要在这种宿主退出后继续使用网页，请先在独立终端运行 `suibili desk web`，再连接 MCP。它会复用同一管理台。普通断开无需清除登录或重新授权。
- **管理台端口**：改动 `[review]` 的 `port`（1024–65535）后，依次运行 `suibili desk web-stop`、`suibili desk web`。按输出的新地址更新书签，本人重新扫码验证。端口被占用时不要打开占用者页面或终止进程，改在配置文件里选空闲端口。不要向局域网或公网开放。
- **智能选帧**：用 `suibili doctor` 的 `media.count` 核对默认上限；只影响后续未指定数量的 `media` 智能选帧。

<a id="clients"></a>

## 2. 注册已授权的客户端

使用上面取得的 **suibili-mcp 绝对路径**（Windows 的 `$mcp` 或 Linux 输出的末行），类型为本机 stdio，工作目录不指向仓库。先检查已有服务，仅备份并修改 `suibili` 项，不输出其他配置或密钥。

| 用户授权 | 启动参数 |
| --- | --- |
| 只看公开内容 | 无额外参数，并确保没有从环境继承私有权限 |
| 搜索并查看封面图片 | `--access media`（仅取链接不需要此权限；该权限也允许媒体提取） |
| 读取本人收藏（开发版仅公开夹） | `--access favorites` |
| 收藏整理、投递到核对台（开发版仅公开夹） | `--access favorites,favorite_proposals` |
| 另读私密夹（仅开发版，须本人授权） | `--access favorites,favorites_private`；提案另加 `favorite_proposals` |

`--access` 是唯一一份逗号分隔清单，**覆盖**而非叠加 `SUIBILI_MCP_ACCESS`。已有配置应先确认有效值，再按授权合并去重。不要把别人的历史、媒体、笔记或 ASR 权限当作安装默认值。禁止将 `--enable-writes` 写入 MCP、快捷方式、环境变量或自启项。

- **Codex**：没有同名项且已授权收藏整理时可运行 `codex mcp add suibili -- $mcp --access favorites,favorite_proposals`。已有服务只修改生效的配置，通常是 `~/.codex/config.toml`，用 `codex mcp get suibili` 核对。
- **ChatGPT 桌面端**：先确认是否为支持本地 stdio 的工作模式。与 Codex 共用同一运行时和配置时只改一次；若有独立的本地 MCP 设置，填入同一命令和参数。纯网页或只接受远程 URL 的入口不能直接使用本机 exe，不要开放公网端口。
- **其他宿主**：按其 stdio 配置格式填入相同值。以下 TOML 是示意路径，请替换成上一步的实际路径；如果宿主使用 `suibili.exe` 而非 `suibili-mcp.exe`，另在参数最前加 `mcp`。

```toml
[mcp_servers.suibili]
command = 'C:\Users\your-name\.local\bin\suibili-mcp.exe'
args = ["--access", "favorites,favorite_proposals"]
```

### 按客户端长期授权（开发版）

**旧式客户端**：`bili_doctor` 显示 `mcp_policy.source=legacy` 时，管理台清权不改宿主的启动清单。要收回权限，在宿主里修改 `--access` 或 `SUIBILI_MCP_ACCESS`。只删除 `--access` 会重新启用环境授权；全部撤销要同时移除两处授权，重启对应 MCP，再核对 `mcp_access`。

需要跨会话回查、在线授权与撤权时，请本人登记可信宿主：

1. 让宿主为这一个客户端生成并私存 32 个随机字节，编码为 64 位小写十六进制（如 `secrets.token_hex(32)`），每次启动只通过其私有环境 `SUIBILI_MCP_CLIENT` 注入同一值。不同客户端各用一份；不发给模型，不写命令行、仓库或共用环境。`SUIBILI_MCP_NAME` 仅供显示，不能单独用来绑定。宿主不能保密时不要登记。
2. 在**目标宿主的这条连接**调用 `bili_doctor`。将 `mcp_policy.client_marker` 这 10 位核对标记与「Agent 管理 → 客户端」中显示的标记比对。标记缺失或不符就先检查绑定；不要凭同名、相同参数或工具列表选客户端，更不要展示绑定值。
3. 待登记时只有匿名能力。标记相符后，点「登记」，核对启动清单后「登记并保存」。之后按**客户端和当前账号**分别授权，启动参数不再补权。宿主可用 `SUIBILI_MCP_LIMIT` 限制可授范围（逗号分隔，未设不限，空值或非法值拒绝全部额外权限；更改后重启）。
4. 本人在同处开关权限、处理申请或撤权，原连接生效。处理同名客户端的申请也要比对「授权申请」中的核对标记。回到目标对话用 `bili_doctor` 核对 `mcp_access`。工具结果可能传给远端模型；撤权不能撤回已发出的内容。

## 3. 验收与交接

1. 离开仓库，在普通目录确认 CLI 和所选入口仍可用（Windows 桌面自检或本机 Web 启动）。仅在用户同意打开窗口或隔离桌面时试用 `suibili desk sample`。不要用读取真实个人数据或写入来冒充安装检查。
2. 重新加载对应服务或新建会话。在**每个目标宿主**调用 `bili_doctor` 核对 `mcp_access`，允许提案时应看到 `bili_fav_propose`、`bili_fav_open` 和 `bili_fav_status`，没有批准工具。若仍是旧进程，明确标成“配置已改，等待重载”，不能把磁盘配置当作生效结果。若仅能独立启动配置做握手，也应注明。
3. 本人需要账号功能时才在 Windows 执行 `suibili login` 或用开发版管理台扫码。提案由本人在桌面系统窗口或已绑定的 Web 入口确认；重开用 `bili_fav_open`，不重新投递。没有登录不妨碍安装验收。操作详情见 `suibili help favorites`。
4. 截图、音轨和短片另需 PATH 中的 FFmpeg；OCR 依赖 Windows 语言组件。转写服务需另行配置，不自动安装模型或启动付费服务。用 `suibili doctor` 报告可用性，不把可选项缺失说成核心安装失败。
5. 交付实际安装来源、两条启动器路径、开始菜单或本机地址、每个宿主的权限和重载状态。区分程序可用、宿主生效、本人真机验收。

<a id="rollback"></a>

## 4. 隔离与回退

升级保留 Windows 的原始登录库和 `note-seed.dpapi`；同号登录后核对原笔记分区。若旧会话未绑定分区且已过期，请本人用 Windows 的 `suibili login` 重新登录原号，再绑定浏览器。Linux 默认密钥在 `.keys/master`，整目录备份往往同时含密钥与密文，须另行保护。不要把备份交给模型。

普通退出或过期后仍须同号验证。若本人已在受信浏览器成功「退出并清权」，核对旧式客户端的启动授权后，可直接扫码登录其他 B 站账号，不需要找回旧号或重建数据目录。详见 `suibili help account`。

回退前按第 1 节停服。新库原样隔离，未完成批次留给新版核实，不重投。按记录重装旧包，先用单独的空 `SUIBILI_HOME`、无额外授权做匿名检查。旧版不理解新版撤权、信任和在途记录，**不要直接恢复旧启动授权或接管新库**。必须恢复个人功能时，由本人核对升级前备份和权限变更，重新授权；保持新版数据可恢复。

卸载前也先停服，只移除对应 MCP 项、本工具创建的快捷方式并执行 `uv tool uninstall suibili`，保留笔记与账号数据。
