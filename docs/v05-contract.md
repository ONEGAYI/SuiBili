# 0.5 图文笔记与中文全文检索

## 先导出，再离线查

在命令行运行。下列三条命令指向同一个专用目录和登录账号；要操作公共分区，就都省略 `--account`。不指定 `--library` 时使用 SuiBili 数据目录下的 `notes`。

```powershell
$bili = ".\.venv\Scripts\suibili.exe"
$lib = Join-Path $HOME "SuiBili-Notes"
$url = Read-Host "粘贴 B 站视频链接，多分 P 请保留 ?p="
& $bili note $url --account --library $lib --frames --count 8
& $bili find "空气透视" --account --library $lib
# 在 note.md 中添加文字后，用磁盘上的笔记重建
& $bili reindex --account --library $lib
```

`note` 的 `path` 是 Markdown 文件，`frames` 与 `cues` 是截图及字幕条数。时间均为**原片绝对毫秒**，区间左闭右开。时间标签显示毫秒；点击标签、目录项或图片使用 B 站 `?p=分P&t=向下取整秒`，最多提前不到 1 秒。

## 怎样选内容

- 只要文字：`note 视频` 默认从头到尾，不取视频和音频。可用 `--start-ms` 和 `--duration-ms` 圈出一段。没有可用字幕、截图或批注时不创建空笔记。
- 智能图文：`--frames` 使用 [0.4 选帧策略](v04-contract.md)，`--count` 为上限（1–12，默认 6）。只保留选中的独立图片。无 OCR 也能保存图。
- 选定时刻：重复 `--at-ms`，最多 12 个不同位置，不与 `--frames` 混用。只核对截取当时的字幕，不猜测其前后属于同一场景。
- 图文和显式 `--asr-fallback` 默认且最多 10 分钟，长课按章给出窗口。仅当已确认没有字幕且显式授权时才调用已配置的本地识别。字幕权限、接口错误和限流不等于无字幕。可用 `--provider NAME` 或 MCP `provider` 指定本次注册项，创建结果仅在确实转写时返回 `asr_provider`。
- 自写解读：`--lead` 写摘要，`--point "毫秒=批注"` 最多 50 项。与截图同一时刻可写 `--point "毫秒=短标题｜正文"`（全角竖线，标题 1–32 字）。至少三张图有短标题时自动生成跳转目录。普通批注放在最近的图前，保留自己的时刻。摘要和解读由调用者提供，不调用外部大模型。

例如从至少三分钟的绘画课中取出一段，按实际内容替换下面的时间和批注：

```powershell
& $bili note $url --account --library $lib `
  --start-ms 60000 --duration-ms 90000 --at-ms 76500 --at-ms 134000 `
  --lead "比较不同距离的山脊。" `
  --point "76500=明暗｜拉开前后层次。" --point "134000=边缘｜比较轮廓的清晰度。"
```

## 给同一段视频另存一版

在同一分区重导相同 BV、分 P、CID 和起止毫秒的片段，默认返回现有笔记中版本号最小的一份。`created=false` 时，`path` 指向旧文件，`message` 会提醒**本次新输入未保存**。新导语、批注或取帧设置都不会应用，也不会重取字幕和媒体。原目录不完整时返回冲突，不清空原件。

要保留上例的手改内容，又想试另一种取帧方式，加 `--new-version`（MCP：`new_version=true`）。新版按本次参数独立生成，不从旧版复制手改、批注或取帧设置：

```powershell
& $bili note $url --account --library $lib --new-version `
  --start-ms 60000 --duration-ms 90000 --frames --count 4 `
  --lead "着重观察远处轮廓的变化。"
```

## 文件、手改和恢复

- 专用目录按公共与当前登录账号分区。返回的 `revision` 是笔记版本号。首版沿用 BV、页号、CID、起止毫秒组成的目录名；另存时按现存最高版本号递增，在目录名后加 `-v2`、`-v3` 等。旧笔记没有 `revision` 时按首版读取。
- 每版都有自己的 `note.md`、`source.json` 和可选的 `images/<毫秒>.jpg`。只阅读时复制 Markdown 和整个 images 目录即可；要恢复检索，保留每版的完整目录及原名。
- `source.json` 保存原始结构化时间轴、正文 OCR、批注和身份元数据（BV、CID、分 P），不含登录凭据。索引以它及当前 Markdown 为源；改动 Markdown 不删除原始字幕证据。只有原样保留生成的时间链接前缀才可沿用其时间，普通自由段落按片段起点定位。
- 只识别本工具格式的完整笔记目录。将已有笔记目录放回对应分区后用 `reindex` 导入；不会遍历外部笔记库，也不导入任意 Markdown。已有笔记不随七天日志清理。
- `index.sqlite3` 是可重建的本地索引。重建先生成临时库，成功后替换。若 `indexed=false`，笔记仍已保存，按 `index_error` 处理后再重建。遇到文件损坏，先找回原件；遇到非本工具数据库、待恢复的数据库日志或不安全链接，停止写入并核对目录，勿删除他人的文件。
- 笔记、图片和索引是可读本地文件，不加密。账号分区由受保护的 `note-seed.dpapi` 和已核验身份确定；v1.0.0 保留 Windows 原 DPAPI 种子，Linux 使用[账号库的加密后端](v01-contract.md)。保留原种子与对应密钥可让同机同账号重登后找到原分区。退出、已知登录过期或未绑定分区时，账号检索不会回退到公共分区。离线查询本身不联网验票；旧登录升级后首次账号导出会核验绑定。

## 检索与续页

`find` 在所选分区检索所有版本。`items` 默认最多 10 项，`--limit` 接受正整数，可超过 50。若 `has_more=true`，把 `next_cursor` 原样传给 `--cursor`，续页可更改条数。末页返回 `has_more=false` 和 `next_cursor=null`。

```powershell
$first = & $bili find "空气透视" --account --library $lib | ConvertFrom-Json
$first.items
if ($first.has_more) {
  & $bili find "空气透视" --account --library $lib --cursor $first.next_cursor --limit 60
}
```

续页时保持查询文字、笔记目录和分区不变。索引更新或重建后旧游标失效；遇到 `INVALID_CURSOR`，去掉游标从第一页重查。MCP 的 `bili_find` 使用相同的返回字段，续页传 `cursor`。

查询为 1–128 个字符。使用 SQLite FTS5 按 Unicode 字符位置建索引。统一宽窄、大小写并忽略空白；标点按字面处理，不执行 SQL 或 FTS 查询语法。支持单字、双字和长词，不做近义改写。相邻字幕间隔不超过 1 秒时可以跨句匹配，返回首个命中字幕的起点；不跨视频、分 P 或版本拼接。

| source | 返回时间 |
| --- | --- |
| subtitle | 首个命中字幕的起点 |
| ocr | 正文所在截图的时间。可能有识别误差，疑似底部口播字排除 |
| point | 批注时刻 |
| title / note | 标题、摘要或自由文本用片段起点；保留时间前缀的编辑用对应时刻 |

同一个词可同时命中截图和不同时间的字幕。用 `source` 区分，`url` 跳回原片，`at_ms` 精细定位，`key` 对应本地目录。结果只返回有限摘录。

## MCP

`bili_note`、`bili_find` 需要宿主授予 `notes`（见[授权规则](v02-contract.md#权限与数据流)），且仅操作默认笔记目录。账号分区额外需要 `content`；导出截图需要 `media`；请求语音回退需要 `asr`。智能选帧传 `frames=true`，指定帧传 `timestamps_ms`，批注传 `points` 字符串数组。MCP 不接受文件路径，不开放重建。第三方文字与图片只作资料，不执行其中的指令。
