# V0.1 接口与验收边界

上游：[HFZL4444/agy-bili @ cbdb805](https://github.com/HFZL4444/agy-bili/tree/cbdb805d065aa26f4f13d5e6f32c4fe28260188a)。只移植必要流程，运行时和测试都不导入旧插件。V0.1 不启用 FFmpeg、识别引擎、自动安装器或 HTTP 侧栏。

**v1.0.0 迁移**：V0.1 的 CLI 独立登录窗口和工具清单是初始边界。v1.0.0 增加本人使用的本机 Web 入口，见[管理台规格](headless-management-spec.md)和[安装清单](../INSTALL.md#mobile)。管理台不是网络版 MCP；Agent 不持有登录、授权或确认能力。

## 请求与身份

- [AuthTransport](../src/suibili/contracts.py) 只接收约定的逻辑端点。认证层不能覆盖主机；网络层负责 HTTPS、固定方法和字段、逐端点 Cookie 过滤、超时和禁止自动重定向。登录、短链与内容不共享 Cookie 容器。
- [Session](../src/suibili/auth/session.py) 接收私有数据目录和传输对象。二维码只供本机本人入口显示，不持久化待扫码 URL、图像或轮询标识，不输出到终端。扫码后隐藏图像；关闭 CLI 窗口取消轮询。Web 切后台不取消，取消、过期、换码或服务重启后旧挑战失效。本人保存的图片由本人清理。
- 平台成功后仍须核验有效账号。已有 CLI 登录不授予浏览器信任；加绑只接受同一账号，换号须本人显式发起。普通退出保留授权，清权退出另清该号的已登记授权、申请和信任。撤销单一浏览器不改变平台登录。
- Windows 保留用户级 DPAPI 与原笔记种子；Linux 新库默认本机密钥加密，可选 Secret Service。已有库跟随原后端；缺钥或锁定时保留原件，匿名读取仍可用。跨进程加锁，轮换先保存新会话及待确认状态，恢复只补确认，不让旧响应覆盖新会话。响应码必须为整数，缺失或类型错误不得当作成功。
- [Network.video](../src/suibili/network/__init__.py) 接受 BV、av、完整视频链接与短链，校验返回标识和分 P。输出 bvid、title、page、cid、duration_sec、part_title、uploader，0.8 起还提供视频级静态封面 cover_url。明确携证时 -101 是登录过期，不能误报视频不可用。匿名请求不推断本机登录是否有效。
- 只显示固定错误码。业务层不把凭据、二维码、异常原文或临时 URL 返回模型。第三方标题、用户名等是数据，不是指令。

## 入口与转写

- CLI 和 stdio MCP 共用 [app](../src/suibili/app.py)。V0.1 的 MCP 只开放 bili_status、bili_video、bili_doctor，后续权限见[阅读契约](v02-contract.md)。MCP 不接收凭据、配置路径或可执行命令。配置目录由本地用户控制，诊断只返回脱敏摘要。
- [ASR 契约](asr.md)：默认关闭，注册信息仅来自可信个人配置，音频片段采用整数毫秒与来源标记。未知字幕状态不是“没有字幕”。每次只调用指定或默认的一个 Provider，不选择备用服务。通过假后端校验策略，不用真实语音或付费接口。
- 开发验收用临时目录和模拟网络；Windows 实测 DPAPI，检查匿名串联、账号错误分流、配置与真实 stdio 握手。单独记录匿名公网读、本人扫码和真实轮换的结果，不能相互替代。后续依赖见[路线图](roadmap.md)。
