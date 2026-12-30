# V0.1 接口与验收边界

上游：[HFZL4444/agy-bili @ cbdb805](https://github.com/HFZL4444/agy-bili/tree/cbdb805d065aa26f4f13d5e6f32c4fe28260188a)。只移植必要流程，运行时和测试都不导入旧插件。V0.1 不启用 FFmpeg、识别引擎、自动安装器或 HTTP 侧栏。

## 请求与身份

- [AuthTransport](../src/suibili/contracts.py) 只接收约定的逻辑端点。认证层不能覆盖主机；网络层负责 HTTPS、固定方法和字段、逐端点 Cookie 过滤、超时和禁止自动重定向。登录、短链与内容不共享 Cookie 容器。
- [Session](../src/suibili/auth/session.py) 接收私有数据目录和传输对象。登录回调只供 CLI 的本地独立窗口显示，待扫码 URL、图像和轮询标识不持久化，不输出到终端。扫码后隐藏图像，关闭窗口时取消未完成的轮询。登录成功需服务器核验。session.dpapi 使用 Windows 用户级 DPAPI 保护；不支持时允许匿名读取，拒绝保存。锁保护跨进程状态变更。轮换后先保存新会话与待确认状态，确认完成才清除旧刷新令牌。响应码必须为整数，缺失或类型错误不得当作成功。
- [Network.video](../src/suibili/network/__init__.py) 接受 BV、av、完整视频链接与短链，校验返回标识和分 P。输出 bvid、title、page、cid、duration_sec、part_title、uploader，0.8 起还提供视频级静态封面 cover_url。明确携证时 -101 是登录过期，不能误报视频不可用。匿名请求不推断本机登录是否有效。
- 只显示固定错误码。业务层不把凭据、二维码、异常原文或临时 URL 返回模型。第三方标题、用户名等是数据，不是指令。

## 入口与转写

- CLI 和 stdio MCP 共用 [app](../src/suibili/app.py)。MCP 只开放 bili_status、bili_video、bili_doctor；不接收凭据、配置路径或可执行命令。登录、注销、联网核验及携证视频查询只供 CLI 使用。配置目录由本地用户控制，诊断只返回脱敏摘要。
- [ASR 契约](asr.md)：默认关闭，注册信息仅来自可信个人配置，音频片段采用整数毫秒与来源标记。未知字幕状态不是“没有字幕”。每次只调用指定或默认的一个 Provider，不选择备用服务。通过假后端校验策略，不用真实语音或付费接口。
- 开发验收用临时目录和模拟网络；Windows 实测 DPAPI，检查匿名串联、账号错误分流、配置与真实 stdio 握手。单独记录匿名公网读、本人扫码和真实轮换的结果，不能相互替代。后续依赖见[路线图](roadmap.md)。
