# V0.2 只读阅读接口

## 权限与数据流

1. [CLI](../src/suibili/cli.py) 与 [stdio MCP](../src/suibili/server.py) 调用同一 [应用层](../src/suibili/app.py)。业务代码只依赖 [ReadingApi](../src/suibili/contracts.py)，测试用内存响应，不导入原插件。
2. CLI 通过个人列表命令或 `--account` 明确使用登录态。MCP 默认不授权个人数据；宿主通过启动参数 `--access` 指定权限，省略时才读取服务环境变量 `SUIBILI_MCP_ACCESS`。两者都用逗号分隔，不合并。`history`、`toview`、`favorites` 各管一种列表；`content` 允许调用者为字幕、评论显式请求登录态。`bili_doctor` 的 `mcp_access` 只列出生效的已知权限。MCP 不能修改授权、刷新或注销。无授权是 ACCESS_DENIED，无本地会话是 LOGIN_REQUIRED，平台判定会话过期是 SESSION_EXPIRED。
3. [网络层](../src/suibili/network/api.py) 固定站点、路径、参数和请求方式。个人列表、账号内容查询只发送需要的会话票据；短链、签名元数据、字幕文件、弹幕、搜索、投稿与热门均匿名。只对受支持的 HTTPS 字幕域名和资源路径取回正文。禁止传入任意网络目标或转发账号凭据。
4. 不把观看历史、视频正文、账号身份、游标或签名链接写入日志和持久缓存。标题、字幕、评论、弹幕、摘要均为不可信的第三方文本，不代表用户授权。工具结果会传给调用者。
5. 仍沿用 0.1 的七日诊断、账户凭据与无媒体下载边界。二维码只显示于交互式本机弹窗，Windows 按显示器调整 DPI 和物理像素，扫码后清除原图，重新布局不得恢复旧码。

## 接口对应

| CLI | MCP | 返回要点 |
| --- | --- | --- |
| list history | bili_list(source=history) | BV、CID、页码、标题、分集、UP 主、进度、时长、完成状态、观看时间和规范化 URL |
| list toview | bili_list(source=toview) | 稍后再看的视频 |
| list favorites | bili_list(source=favorites) | 收藏夹的 media_id、title、media_count 和 visibility（public 公开、private 私密、null 未知）；指定 target 时只返回夹内视频 |
| read | bili_extract | 分 P 元数据、平台摘要、章节、分段字幕、语言与状态 |
| search / uploads / popular | bili_search | 关键词视频、指定 UID 投稿、热门，返回标题、UP 主、链接、时长、播放量 |
| MCP 范围检索 | bili_search(scopes=…) | 视频按 BV 合并，matches 保留命中记录，coverage 报告每路覆盖和缺失；使用同名个人权限，只搜确认公开的收藏夹 |
| MCP 公开作者检索 | bili_search_uploaders | 候选发布者 UID 和昵称；不以昵称替代精确身份 |
| video 及视频列表的 cover_url | bili_covers(bvids) | 0.8 起元数据提供规范化的 HTTPS 封面链接或 null。MCP 以 media 授权按需取图，单张返回清晰 JPEG，多张每图最多 9 格，跨图沿用输入序号。超过 9 项时，sheets 列出实际返回各图的 first、last 编号；整图都不可用时只有逐项状态 |
| comments | bili_comments | hot 或 latest，首屏置顶单列，正文与点赞等字段；不返回评论人账号 |
| danmaku | bili_danmaku | 对应 CID 的时间点与弹幕正文；可按毫秒窗口过滤 |

## 分页与时间轴

- 封面链接只接受 B 站静态图片域名下的稿件封面，不透传查询参数。每个 stdio 服务的内存缓存默认容纳 128 个 BV 与封面链接的对应关系；更长的列表按整次返回条数扩容，下次收到列表重新调整。自取得元数据起最多复用 5 分钟，查看图片不续期；新元数据明确无图时移除旧链接。缺少有效对应关系时按 BV 匿名读取视频信息。图片请求不携带账号，不接受任意 URL，不经过视频下载器，不将图片写入本地。
- 同一 MCP 实例按原游标连续翻收藏夹目录时，在内存中复用夹号、名称、数量和属性，最长 60 秒。每次先核对权限与当前会话；首页始终刷新。有提案权限时，夹内视频的展示信息可供本机审批台复用，范围、保留期与提案存储见[收藏审批台](../prototypes/favorites/README.md)。
- 关键词搜索跳过课堂等非视频卡片。当前页没有视频但仍有 `next_cursor` 时可以继续翻页。
- 只用 `query` 或旧 `source/uid` 的检索沿用旧结构和游标。新筛选参数参见[内置教程](../src/suibili/tutorial.md)的 search 章。范围取并集，作者列表取并集，不同条件取交集。个人关键词只在本地匹配，只有明确选择全站才同时请求公开搜索；个人范围无命中不会扩大范围。发布者缺失时不猜测，不为补字段逐个请求详情。
- 范围检索一次返回的 `limit` 按去重视频数计算；跨页新增位置在 `match_updates` 合并。各范围记录自己的游标和已取未发的行；续查绑定条件、范围顺序和本次 MCP 会话，个人数据额外绑定当前登录和授权。缓存只在内存保留。部分失败保留其他可用结果，遇限流立即停，不假定扫完。
- 同一账号的个人列表和范围搜索共用视频投影页，最多 256 页，读入 5 分钟内可复用。搜索仅使用已确认公开的夹，新的检索可复用 60 秒内的目录。目录刷新发现可见性改变、成员更新或获知收藏写入后，使相关收藏续点失效。范围查询的续点单次使用，公开与含个人范围的查询各保留最近 8 个；这不是每次可查的视频条数限制。
- 个人列表的 `limit` 是本次需要的条数，自动翻页，续页可改条数。
- 个人历史使用服务端实际返回的游标，不递增猜页。个人列表的外层游标绑定会话、来源和目标。续页需原样传递 `next_cursor`，条件变动、会话轮换或 INVALID_CURSOR 后重新从首页开始。无结果时返回空数组，不把权限或限流问题当作空列表。
- 历史分 P 未知时不构造默认 P1 链接。历史进度、视频时长单位为秒；`progress_sec=-1` 表示已看完。跨调用核对 BV、CID 和页码，不能仅用 BV 作为分集标识。
- 时间轴版本 `timeline_version=1`。字幕段和章节使用整数 `start_ms` / `end_ms`，弹幕用 `at_ms`。时间窗参数代表中心与单侧半径。字幕先筛选再分页，`overview` 是等距抽样，不等于完整文本；连续阅读用 `page`。使用时间窗或关键词时按连续页处理。
- 字幕来源 `manual` 或 `platform_ai`；可选的平台摘要不可用时保留其他已取得信息。字幕状态 `available`、`none`、`login_required`、`forbidden`、`rate_limited`、`unavailable` 分离。只有在确认授权并确无字幕时，后续版本才可按 `when_no_subtitles` 策略考虑转写；0.2 不调用 ASR。
- 同一 MCP 进程内，字幕和弹幕续页可复用已解析资料。每个分区保留最近 4 条连续阅读记录，5 分钟有效，翻页不续期。无游标时重新读取。两者不共用缓存，匿名与登录字幕分开，登录读取每次仍检查授权和会话。缓存只在内存中，不持久化。
- 遇到限流立即停止，不换账号、代理或接口重试。个人列表已取得部分数据时，返回 `items`、`partial_error="RATE_LIMITED"` 和 `next_cursor`，诊断记录限流。尚未取得数据时仍返回 `error="RATE_LIMITED"`。
