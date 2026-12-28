# 换语音识别后端，不改视频阅读流程

V0.3 内置本机 SenseVoiceDesktop（SVD）适配器。默认关闭。无需将 Python 语音模型装进 SuiBili 环境，也不必把音频发往云端。

## 接入已安装的 SenseVoiceDesktop

将 [config.example.toml](../config.example.toml) 复制为 `~/.suibili/config.toml`（若设置了 `SUIBILI_HOME`，则放在该绝对目录下），用 `suibili doctor` 校验。视频内容、MCP 参数和项目当前目录都不能指定后端。省略配置时默认禁用 ASR，配置文件无效会报错。

1. 在 `[asr.providers.desktop]` 中填入自己的 `executable` 绝对路径，保持 `type = "local_cli"` 和 `adapter = "sensevoice_desktop"`。移动程序时只需改路径。旧配置仍能加载，但缺少 `adapter` 不会按别名或路径猜测程序。
2. 设置 `device` 为 `cpu`、`cuda` 或 `cuda:0` 等设备，也可省略来使用 SVD 自己的默认值。`timeout_sec` 是单次超时的正整数秒。此版 SVD 的时间戳模式固定使用 `iic/SenseVoiceSmall`，可省略 `model` 或使用示例值；其他模型请另接适配器。
3. 确认目标 SVD 环境已备齐离线模型和依赖后，才将该后端的 `model_ready` 和 `[asr]` 的 `enabled` 都设为 `true`。前者是用户确认，不是自动探测。若切换环境、清空缓存或无法确认，保持 `false`，避免外部程序首次启动时自动下载。SuiBili 不负责安装、下载或联网检查模型。
4. 沿用 `when_no_subtitles` 时已有字幕会跳过转写。要比较已有字幕和语音识别结果，可在单次 CLI 转写时使用 `--force`，不用修改长期策略。它不会代替启用开关或模型确认。

适配器在输入音轨所在目录下创建独占临时子目录，使用固定文件名运行 `cli input.wav -f srt --timestamp segment -l auto -o out.srt`，可选 `--device`。Windows 经 BAT 转发至 WSL 时，请确保程序和临时音轨所在卷都可访问。路径可含中英文、数字、空格、点、连字符、下划线；禁用命令模板、网络共享路径及 shell 特殊字符。输出为 UTF-8 SRT，转换为毫秒后删除临时副本；SRT 没有语言标识，因此返回 `language = "und"`。

## 预留其他后端

示例中的 HTTP 配置仅供开发适配器时参考。V0.3 没有内置 HTTP 或云转写器，单改地址不会发起请求。

- **本机 HTTP 服务**：保留 `route = "local_only"`，改成 `preferred = "loop"`，填入注册的 `adapter`、服务的 `endpoint` 和 `protocol`。只有回环 IP 字面量（例如 `127.0.0.1`、`[::1]`）算本地，主机名和局域网地址都不算。
- **切到远端**：远端包含局域网、自建或付费云服务。要求 HTTPS，地址不含用户名、密码、查询或片段。只填 `credential_ref` 指向独立的密钥条目标识，不能使用 API Key 原文或 B 站凭据。适配器不应透传 B 站会话、跟随重定向或让代理改变本地边界。还须确认受信任的本地程序、回环服务本身不会转发音频。

配置标识由字母、数字、下划线和连字符组成，最长 64 个字符。修改相同协议的部署路径只需改配置；更换协议需注册对应的适配器。配置不负责动态加载 Python 代码。

## 严格限制转写和回退

`enabled = false` 或 `route = "disabled"` 均停止转写。启用时，`trigger = "when_no_subtitles"` 仅在确认没有可用字幕（`has_subtitles=False`）时触发；获取字幕失败或权限未知时传 `None`，不触发。设为 `always` 才允许在已有字幕或状态未知时转写。

| route | 首选后端 | 回退 |
| --- | --- | --- |
| `local_only` | 本地 | 仅限本地 |
| `cloud_only` | 远端 | 仅限远端 |
| `prefer_local` | 本地 | 仅在明确授权时可切远端 |
| `prefer_cloud` | 远端 | 仅在明确授权时可切本地 |

`preferred` 指明首选后端，`fallback` 按顺序列出备选，默认为空；其他已配置后端一律不尝试。跨本地/远端还必须设置 `allow_cross_domain = true`，该开关不能覆盖两个 `_only` 策略。配置冲突、名称未知或重复直接报错。

例如，日后注册 `loop` 对应的本机服务适配器后，本地程序不可用时可以仅换本机服务：

```toml
[asr]
enabled = true
trigger = "when_no_subtitles"
route = "local_only"
preferred = "desktop"
fallback = ["loop"]
allow_cross_domain = false
```

仅 `BackendUnavailable` 或超时允许尝试下一项。已取消、没有适配器、服务异常或输出不合法立即停止。不要将鉴权失败、拒绝授权、配额不足等永久错误映射为可重试错误。远端调用超时不保证服务端未计费，涉及付费的备选默认留空。

## 接入适配器

1. `load_config(path)` 解析 TOML 的 `[asr]`；`describe(config)` 只输出是否启用、策略和后端数量，不输出地址、路径、别名或密钥引用。
2. `build_backends(config)` 按 `adapter` 选择工厂，以配置里的别名为键返回后端。受信任的宿主可通过 `build_backends(config, factories={"other": OtherAdapter})` 注册无参构造器。实现异步 `transcribe(audio: Path, *, config: ProviderConfig) -> Recognition`，分别处理 `LocalCli` 或 `HttpService` 设置。适配器负责在取消时释放资源。
3. 调用 `await transcribe(config, audio, backends, has_subtitles=...)`。跳过时返回 `None`，成功时由路由器标记来源和实际后端。片段用相对输入音频起点的整数毫秒，按起点升序，满足 `0 ≤ start_ms < end_ms`；提取片段的调用方负责加回视频偏移量。

```json
{"source":"asr","provider":"desktop","language":"und","segments":[{"start_ms":500,"end_ms":1950,"text":"这里是转写内容。"}]}
```

配置报错先检查文件位置（`asr_config_missing` / `asr_config_unreadable`）、TOML 语法和编码（`asr_config_syntax`）、是否包含 `[asr]`（`asr_config_missing_section`），最后核对字段、后端名称和路由授权（`asr_config_invalid`）。

运行时，`asr_backend_missing` 表示未注册指定适配器；`asr_model_not_ready` 表示尚未确认离线模型；`asr_unsafe_path` 表示路径不能安全转交 BAT；`asr_result_invalid` 表示未生成有效且非空的 SRT。
