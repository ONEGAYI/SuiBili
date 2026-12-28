# 语音识别：注册多个 Provider，每次只用一个

例如平时用桌面程序，今天想用正在运行的本机服务处理一段课程：

```powershell
suibili doctor
suibili transcribe $url --provider studio --start-ms 12000 --duration-ms 60000
suibili transcribe $url
```

第一个转写请求使用 `studio`，第二个仍用默认的 `desktop`。两次都遵守字幕条件。名称不存在、程序报错、超时或取消时，本次请求结束，不试其他 Provider。

## 注册

将 [示例](../config.example.toml) 中的 `[asr]` 配置放到 `~/.suibili/config.toml`；设置了 `SUIBILI_HOME` 时使用该绝对目录。只注册可信程序或服务。填好路径、参数或地址后再将 `enabled` 改为 true。没有配置时默认关闭，普通阅读不依赖语音识别。

```toml
[asr]
enabled = false
trigger = "when_no_subtitles"
default = "desktop"

[asr.providers.desktop]
type = "cli"
executable = "D:/Tools/Speech/transcriber.exe"
args = ["recognize", "{audio}", "--json"]

[asr.providers.studio]
type = "http"
endpoint = "http://127.0.0.1:9100/v1/audio/transcriptions"
fields = { response_format = "verbose_json" }
```

名称区分大小写，限 1–64 个英文字母、数字、下划线或连字符。可用同一种协议注册多个名称。启用时必须明确指定一个已注册的 `default`，不会取列表第一项。每项均可指定 `timeout_sec`（正整数，默认 600 秒）。

- **CLI**：`executable` 是本机程序的绝对路径，Windows 使用 exe。参数是字符串数组，独立的 `{audio}` 必须恰好出现一次；省略 args 时只传这个参数。按原样传递其他项，不拼 shell 命令。SuiBili 将本地 WAV 临时副本交给程序，从标准输出读取一个 UTF-8 JSON 对象；诊断请写到标准错误。
- **HTTP**：仅支持回环 IP 字面量（如 127.0.0.1、[::1]）。向完整 endpoint 发送一次 multipart POST，`file` 是文件名固定为 input.wav 的音轨。fields 可填写协议要求的固定字符串表单项，不能覆盖 file。禁用环境代理和重定向，地址不得含凭据、查询或片段。
- **隐私**：只向选定的程序或服务提供音频，不转发 B 站登录态、原媒体 URL 或账号目录。CLI 和回环地址只说明接入方式，不保证程序内部不联网。有离线要求时，使用能保证离线的程序，并在其个人配置参数中明确限制。不要把密钥放进参数或表单。普通 CLI 或服务不符合下列协议时，可在外部做格式转换。

## 返回格式

```json
{"language":"zh","segments":[{"start_ms":500,"end_ms":1950,"text":"这里是转写内容。"}]}
```

- 必须有 segments，静音可为空数组。时间相对输入片段起点。支持整数毫秒 start_ms/end_ms，也支持数字秒 start/end；同时返回时，两组须一致。时间段应为正长度、按顺序且不重叠。原片偏移量由 SuiBili 只加一次。
- language 缺失或为 auto 时标记为 und。如果包含 duration_ms 或 text，将分别检查末段不越界、正文与分段去除空白后一致。拒绝重复 JSON 键和超过 4 MiB 的结果。
- 可为某个注册项声明 `expect = { scope = "offline" }`，要求结果顶层包含匹配的字符串元数据。不匹配则拒收。这是返回值校验，不是外发控制。展示的 Provider 名称始终来自注册表，不采用后端自报的名称。

## 在哪些入口指定

| 用途 | CLI | MCP |
|---|---|---|
| 转写 | `transcribe $url --provider studio` | `bili_transcribe` 传 `provider` |
| 智能选帧 | `media $url --mode smart --asr-fallback --provider studio` | `bili_media` 传 `mode="smart", asr_fallback=true, provider="studio"` |
| 笔记 | `note $url --asr-fallback --provider studio` | `bili_note` 传 `asr_fallback=true, provider="studio"` |

直接转写默认仅在确认无字幕时执行；字幕不可读或登录状态不明不算无字幕。`trigger = "always"` 或 CLI 单次 `--force` 可跳过直接转写的字幕判断，不能绕过总开关。智能选帧和笔记仍要求显式允许 `--asr-fallback` 且确认无字幕；这个标志不代表在 Provider 之间回退。已有笔记按原规则复用，不因换名称覆盖。

MCP 需保留相应的 media 或 notes 权限，使用转写还需 asr 权限。CLI 的 `doctor` 和获 asr 授权的 `bili_doctor` 返回注册名及默认值，不读取模型，不发起转写。请求只能传已注册的名称，不能传可执行文件、参数模板、网络地址或密钥。

## 从旧配置迁移

用上面的结构重新填写 `[asr]` 及注册项。移除原路由、顺序回退、适配器和模型就绪字段，将原首选名称写到 `default`，具体程序的参数只放在个人注册项中。旧配置不会被猜测执行。确认 `suibili doctor` 的默认名称和注册列表后再转写。

| 错误码 | 处理 |
|---|---|
| asr_config_invalid / asr_config_syntax | 核对示例、重复字段和默认名称 |
| asr_disabled / asr_provider_unknown | 检查开关，或用 doctor 核对名称 |
| asr_unsafe_path / asr_unavailable | 核对本机路径、服务状态和超时 |
| asr_backend_error / asr_result_invalid | 核对程序退出码、HTTP 状态和分段 JSON |
