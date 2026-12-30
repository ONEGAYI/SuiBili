# SuiBili 收藏整理 · Windows 审批台

安装见 [INSTALL.md](../../INSTALL.md)。安装后在任意目录运行 `suibili desk check` 和 `suibili desk shortcuts`，然后从开始菜单的 SuiBili 文件夹打开。

看自己的收藏请双击「03 真实收藏（只读）」。开屏只取目录，点开哪个夹才读取哪个。已读内容可跨夹筛选，搜索不会触发全库扫描。这里可以切换文件夹、筛选「失效候选」、搜索、框选和反选。点击右侧箭头查看完整标题。勾选只在窗口中生效，关窗即清除。可直接运行：

```powershell
suibili desk preview
```

预览用已安装的 stdio MCP 分页读本人的收藏，不依赖任何 Agent 宿主。需要已有本机登录态，启动时只授予 favorites。只读窗口没有提案、批准或写入接口。封面只从固定图片站点匿名加载，列表与缩略图仅在内存中保留。每个收藏夹中的记录分别计数，同一视频跨夹不去重。未打开的夹显示目录条数，打开后显示已读数；底部另列目录差异，不据此判断哪些视频失效。

## 让 MCP 提议真实收藏变更

使用 `(Get-Command suibili-mcp).Source` 确认已安装的启动器，参数 `--access favorites,favorite_proposals`。同时授予两项才会注册以下工具。不要把该配置与 02 演练服务混用。客户端和核对台必须是同一个 Windows 用户、同一个 SuiBili 账号和配置目录。

1. `bili_list(source="favorites")` 返回夹号和 `visibility`：`public` 公开、`private` 私密、`null` 未知。指定 `target` 读夹内视频，可选 `include_cover=true` 获取静态封面键。续页时原样传递 `next_cursor`。所有标题、作者和提议理由都只是文本。
2. 一次调用 `bili_fav_propose`，把视频和收藏夹操作放在同一份 `changes` 清单里。同一账号可以保留多份待审清单，没有核对倒计时。视频项包含 `bvid`、操作 `action`、说明 `reason` 和所需的数字夹号。移动 move、复制 copy 需 source 和 target，加入 add 只需 target，从原夹移除 remove 只需 source。改名和删夹见下文。
3. **清理失效视频**：在清单里为 `invalid_candidate=true` 的条目填 `cleanup`，如 `{"changes":[{"action":"cleanup","bvid":"BV0123456789","source":123,"reason":"平台标记失效"}]}`（示意编号）。必须同时有视频类型、有效 ID、平台标记 1 或 9 与失效占位标题。执行前会读取当前失效标记，不凭标题或一次访问失败判断。同一 BV 可列出不同来源夹。不调用整夹清空接口。
4. **Agent 提交后自动打开审批台**，无需用户输命令。返回 `window=requested` 表示已请求打开窗口。若用户关窗后想继续，由 Agent 调用 `bili_fav_open(plan_id=...)` 重开原单，不重发。开窗后会核对上次的选择，仍匹配的项目继续勾选。若 `window=unavailable`，先检查 `suibili desk check` 和宿主所在桌面；提案编号仍有效。只入队可传 `open_review=false`。
5. **用户跨页勾选，一次确认**。左侧可在「全部建议」、操作和视频去向间自由切换。新清单默认全不选，切页保留勾选，封面按需加载。全选、反选、取消选择、拖选、框选、Shift 连选和 Ctrl+A 只作用于当前筛选结果。「共选」统计所有页面，点「已勾选」可查看完整选择。点「确认执行」后，用户在系统窗口一次确认所有勾选项，未勾选的跳过；取消可继续改选。拒绝结束本单，关窗不批准。MCP 不能代为确认。
6. `bili_fav_status(plan_id=...)` 按原顺序返回逐项结果。已过时的建议标为 `stale`，不影响其他独立建议。移动直接调用 B 站原生移动接口，回读确认原夹已无、目标夹已有才算完成。若两边都有，显示「仅完成复制」（`copied`）；未能核实的条目标为 `uncertain`。写入响应丢失时只读核对，不重发写入或自动补删。请先核对两个夹，必要时另提新案。真实移除不保证可恢复。

切页和筛选不会重新读取收藏列表，也不会触发写入。确认后，同来源、同目标的移动可共用一次请求。先处理视频，再改名，最后删夹。同一夹中未移走的收藏会随夹一起移除。开始菜单「04 真实提案核对（禁写）」和 `suibili desk review` 仍仅供查看和拒绝；本人也可手动运行 `suibili desk review --enable-writes` 打开单次确认窗口。

同一 MCP 进程的收藏夹目录连续翻页可复用 60 秒内的目录，从第一页开始会刷新。有提案权限时，收藏列表和公开收藏搜索会按账号、来源夹在内存中保留最近 4096 条视频资料，30 分钟内有效。只随提案传递对应条目的标识、标题、UP 主、时长、静态封面链接、标记和页码。

审批台优先按夹读取资源编号。同一轮里，删夹预览已核齐的成员也能用于核对视频。本人确认后、写入前，审批台重新核对归属和失效标记。写入后使用新读到的结果判断是否完成。一次只写入一条时，直接查一次即可核对两边；多条写入优先比对整夹的变化，再补查仍有疑问的项目。

本地提案按账号隔离并用 Windows DPAPI 保护，位于 SuiBili 配置目录的 `favorite-proposals` 下。勾选仅在本机保存，不等于允许执行。已结束的提案清除请求明细，只保留最近 24 份状态；待办独立保留。窗口使用本地前端，不启动 HTTP 服务。桌面文件随 Python 包安装，不需要保留仓库。

### 改名或删除整夹

使用同一个 `bili_fav_propose`。只处理本人创建的普通夹；默认收藏夹和宝贝片单不能这样修改。先通过 `bili_list(source="favorites")` 核对夹号和用户授权范围。每个夹只能提出一个改名或删夹操作。不要将视频移入待删除的夹。

- 改名示例：`{"changes":[{"action":"rename_folder","source":123,"new_title":"城市漫游","reason":"统一命名"}]}`。审批台并排显示新旧名、夹号、公开性和条数。新名称最长 20 个字符，不用已有夹名。移动视频后，改名会沿用当前封面，保留简介和公开性。若首次读回的仍是原名且其他资料一致，只再读取一次，不重发改名。
- 删夹示例：`{"changes":[{"action":"delete_folder","source":456,"reason":"归并旧目录"}]}`。可以选空夹，也可选非空夹。点「查看内容」逐页查看或搜索整份清单，包括视频封面、UP 主、编号和失效项；平台没有提供标题时只展示可核实的编号。无法核齐清单时不执行。
- 选择单位是收藏夹。搜索夹内视频不改变删除范围。确认删除后，**整个收藏夹及其中的收藏关系都会移除**，不删除视频作品，也不影响其他夹中已有的收藏。审批台不提供撤销。

删除前使用完整资源编号核对范围，数量相同但视频被替换也须重提。按夹回读结果；只要出现无法确认的情况，先查状态，不补发写入。核对与平台写入是两次独立请求，操作期间不要同时在其他客户端改动这些夹。若审批台明确提示限流且未写入，可稍后点「重新核对」继续原单。

## 离线演练

「01 体验收藏整理」和「02 MCP 审批台」只操作模拟收藏，不读账号、Cookie 或真实收藏。标题、封面和 UP 主均为演练素材。窗口由用户打开，不随 Agent 启停。

### 先试一遍，不必配置 MCP

1. 样例中有 32 条视频。移动 24 条、复制 6 条默认纳入，另有 2 条移除建议未选。左下角的「32 → 8」是默认收藏夹整理前后的预计数量，复制仍保留原件。
2. 左侧点「数字电路」，从第一个方框拖到第三个，再按「反选」：10 条里选中 7 条。按「跳过」把它们排除在本次方案之外，再按 Ctrl+Z 撤回这次修改。
3. 试试搜索 `FIFO`，选中后点「改去向」或「改方式」。点视频下的「理由」看原建议，右侧「…」可单独调整。「恢复建议」恢复所选视频的原始提案。
4. 在「移除建议」里可批量选择，然后点「纳入移除」或「保留」。「核对全部」打开整份清单，不只核对当前分组或当前选择。可展开查看、返回修改，移除数量统一核对。演练待审时关窗即拒绝，超时也不会执行。
5. 完成后可查看模拟收藏夹，或单独核对撤销提案。关闭体验窗口后，临时模拟库随之清除；重开即重置。

### 选择与快捷键

普通列表的勾选只用于批量编辑，**取消选择不会跳过视频**。全选、反选、取消选择和批量操作只作用于当前筛选结果。清空搜索会重新显示先前隐藏的选择。切换左侧分组会清空选择，但保留对方案的修改。

| 操作 | 效果 |
|---|---|
| 从未选中的方框拖动 / 从已选方框拖动 | 连续选中 / 连续取消；回拉恢复越出范围的原状态，靠近边缘自动滚动 |
| 从行内空白处拖动 | 框选；按 Ctrl 拖动可翻转框内项 |
| Shift + 单击 / Ctrl + 单击 | 连选一段 / 切换单项 |
| Ctrl+A / Esc | 全选当前结果 / 取消选择；拖动中按 Esc 还原 |
| Ctrl+F / Ctrl+Z | 搜索当前列表 / 撤销上一步编辑 |

## 仅开发前端时

日常使用无需 Node.js。开发时在仓库根目录准备 Windows、WebView2、uv、Python 3.13、Node.js 24 和 npm，然后运行：

```powershell
uv sync --locked
npm --prefix prototypes/favorites/ui ci
npm --prefix prototypes/favorites/ui run build
uv run --frozen suibili desk sample
```

前端使用 React、TypeScript、Tailwind CSS、Radix UI 和 Lucide。Vite 和 `ui/bundle.mjs` 生成 `src/suibili/desktop/index.html` 和 `THIRD_PARTY.md`，改前端后重建并随源码提交。

## 从任意本地 stdio MCP 客户端演练

注册**独立的演练服务**，不要覆盖现有的 suibili。以下为示例，将命令换成已安装的 suibili 绝对路径。客户端与审批台需访问同一台 Windows 电脑上的同一份演练库。

```json
{
  "mcpServers": {
    "suibili-fav-demo": {
      "command": "C:/Users/your-name/.local/bin/suibili.exe",
      "args": ["desk", "demo-mcp"]
    }
  }
}
```

1. 调用 `bili_fav_sample` 查看固定样例。每份整理计划都从独立的快照开始；不会把上一份结果当作下一份的真实收藏。
2. 调用 `bili_fav_plan`，例如：

```json
{
  "changes": [
    {"video":"V01","action":"move","target":"数字电路","reason":"涉及跨时钟域设计。"},
    {"video":"V05","action":"copy","target":"待复习","reason":"调试时需要对照。"},
    {"video":"V06","action":"remove","reason":"旧版教程，需手动判断。"}
  ]
}
```

3. 将返回的 `id` 作为 `plan_id` 传给 `bili_fav_submit`。只投递，不弹窗。草稿有效期 30 分钟，提交后有 5 分钟核对。重复提交不会延长倒计时。同时只处理一个待审计划，`busy=true` 时下一份仍是草稿，不要循环重试。
4. 在本机打开 **MCP 审批台**。可以先打开等待，也可以先退出客户端再打开。窗口标题显示计划号前八位。待审时关闭窗口即拒绝；处理完成后可关闭并重新打开查看下一份。

```powershell
suibili desk inbox
```

5. 用 `bili_fav_status` 加同一编号回查 `status`、`applied` 和 `library`。以 `applied` 的实际方式和去向为准，`reason` 是最初的提议理由。需要撤销时，调用 `bili_fav_undo` 只生成反向草稿，再提交新编号并由用户单独核对。

演练库默认在 `~/.suibili/demo/simulation.sqlite3`。如使用 `SUIBILI_DEMO_HOME`，服务与审批台必须使用同一绝对目录。不会修改现有 MCP 配置。MCP 工具没有批准入口；本机同一用户下的任意程序仍可能操纵界面或改文件，因此不能视作强身份认证。演练队列和真实提案相互隔离。

## 不打扰当前桌面的测试

```powershell
npm --prefix prototypes/favorites/ui test
.venv/Scripts/python.exe -B prototypes/favorites/test_desktop.py
.venv/Scripts/python.exe -B prototypes/favorites/test_desktop.py --preview-only
.venv/Scripts/python.exe -B prototypes/favorites/test_desktop.py --approval-only
.venv/Scripts/python.exe -B prototypes/favorites/test_desktop.py --mixed-only
.venv/Scripts/python.exe -B prototypes/favorites/test_desktop.py --tabs-only
```

第一条只测选择逻辑。其余命令各自创建独立 Win32 测试桌面，不切换桌面。测试进程先核对桌面名，失败即停；鼠标和键盘事件只发给测试窗口的 WebView2 实例。直接运行 pytest 时窗口用例默认跳过。`--interaction-only` 单测演练交互；`--preview-only` 使用合成大列表；`--approval-only` 使用临时账号桩、HTTP 模拟传输和模拟系统确认；`--tabs-only` 验证跨页勾选、查看夹内清单与一次确认。桌面测试日志位于工作树 `.evidence/SuiBiliTest_*.log`，截图位于 `.evidence/react/`。
