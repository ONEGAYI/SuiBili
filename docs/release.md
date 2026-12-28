# 从变更日志发布 SuiBili

合并到 `main` 只运行 CI。要正式发布，在 GitHub Actions 手动运行 **Release**，选择 `main` 并填写版本号，例如 `0.6.1`。不要先打标签。工作流负责创建 `v0.6.1` 和同名版本的 GitHub Release。

## 平时把条目写在哪里

将用户能感受到的变化写入 [CHANGELOG.md](../CHANGELOG.md) 顶部的 `## Unreleased - 开发中`。例如：

```markdown
## Unreleased - 开发中

### 改进

- 从搜索结果打开笔记时，直接定位到命中的截图。
```

按「新增、改进、修复」的顺序使用三级标题。没有内容的分类不写，同一分类只出现一次。每条以 `- ` 开头，说明用户现在能做什么或哪个问题得到修复。大主题可以单独写一行粗体小标题，空行后列出相关条目。引用 PR 用完整的 Markdown 内联链接，避免发布页找不到链接定义。

## 发版 PR 要改什么

1. 将开发段转为 `## [x.y.z] - YYYY-MM-DD`，在第一个分类之前用一段话概括本版，在它上面重新留出空的 `## Unreleased - 开发中`。有升级注意事项时放在本版末尾，用 `> ` 引用块。不要改已发布的内容。
2. 版本从新到旧排列。文件底部保留 `<!-- 变更链接 -->`，按相同顺序列出版本链接。首版指向 `/commits/v0.6.1`；例如下一版是 0.6.2，就在链接区最上面插入 `[0.6.2]: https://github.com/ONEGAYI/SuiBili/compare/v0.6.1...v0.6.2`。
3. 同步 `pyproject.toml`、`src/suibili/__init__.py` 和 README 快速安装链接中的版本，用 `uv lock` 刷新锁文件并检查差异。不要顺带升级无关依赖。
4. 在仓库根目录预览发布说明。以下命令以首版为例，下次发布时替换版本号。

```powershell
uv sync --locked
uv run --frozen python scripts/changelog.py
uv run --frozen python scripts/changelog.py --release 0.6.1 --output dist/notes.md
Get-Content -Encoding utf8 dist/notes.md
```

CI 允许开发段保留合规的待发布条目。正式发布还要求该段为空，输入版本与项目版本和最新正式段一致。格式错误会使检查失败；脚本不会跳过错误的新段去找旧版本。发布说明只取最新正式段的摘要、分类、条目和提示，不带文件简介、版本标题、历史或底部链接区。

## 从合并到发布

等发版 PR 的检查通过后合并，再等 **合并提交** 的 main CI 通过。可以在 [Actions](https://github.com/ONEGAYI/SuiBili/actions/workflows/release.yml) 手动触发，或在仓库根目录执行：

```powershell
gh workflow run release.yml --repo ONEGAYI/SuiBili --ref main -f version=0.6.1
```

工作流绑定触发时的提交。它构建一次 wheel，在 Windows 和 Linux 的独立环境中安装同一份包，启动 CLI 和 stdio MCP 并检查内置帮助。发布附件只有 wheel 和从已安装的 CLI 导出的 `SuiBili-tutorial.md`。不需要 B 站登录、个人配置、FFmpeg 或语音识别模型。

完成后打开 [Releases](https://github.com/ONEGAYI/SuiBili/releases)，核对标签指向合并提交、正文与预览一致、两个附件均可下载。发布不会自动升级本机运行中的 MCP，更新方法见 [README](../README.md#start)。

## 发布中断怎么办

- **main 已前移或 CI 未通过**：先确认新的提交仍是发布目标，等对应的 CI 通过后再从 main 触发。
- **日志或验包失败**：查看首个失败步骤，修复后重新走 PR，不手动跳过检查。
- **已有标签、草稿或同名发布**：工作流先创建标签，再上传附件。中途失败可能留下标签或草稿，重跑不会覆盖它们。先查看工作流日志和远端状态，核对提交与已上传的文件，再决定如何恢复；不要直接删标签、改包或反复重试。
