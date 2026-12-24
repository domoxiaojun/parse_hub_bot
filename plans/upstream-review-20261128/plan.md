# 上游同步评估 · 2026-11-28

- [x] ✅ 确认 Bot 与 Worker 的远端分支和本地基线。
- [x] ✅ 核对 Bot 上游增量、ParseHub 发布版本和 Git 合并冲突。
- [x] ✅ 验证影响 Worker 和交互 Bot 的兼容点，记录同步优先级与验证范围。

## 分支和依赖

2026-11-28 核对两个 Git 远端和 PyPI。Fork 的 `main` 与共同基线为 `1e1d671`（9 月 19 日），`worker` 与 `origin/worker` 为 `477444a`。Bot 上游 `z-mio/parse_hub_bot` 的 `main` 为 `47e3568`，上游独有 112 个提交（70 个非合并提交），Worker 独有 25 个。相对共同基线上游变动 61 个文件，含 16 份翻译和依赖锁。模拟三方合并时仅 `pyproject.toml`、`uv.lock` 冲突。

解析库 `z-mio/ParseHub` 的 `master` 和 `v2.4.4` 同为 `ee7d20f`，PyPI 于 11 月 21 日发布 2.4.4。Worker 锁定 2.4.0。升级能带来煎蛋、B 站国际版、Instagram 视频的 H.264 优先，以及抖音和快手部分失败场景的备用解析路径。Bot 上游另有后台解析、游客模式、管理员 Cookie 健康中心、普通聊天富媒体与音乐发送。

## 建议同步范围

1. 先将镜像 `main` 快进至 `47e3568`，从 Worker 建集成分支合入该基线。以该上游锁文件为起点，保留 Worker 的直接依赖 `aiohttp` 和 ParseHub `<2.5` 边界，使用 `kurigram[fast]`。本次临时环境成功锁定 ParseHub 2.4.4、Kurigram 2.2.28、yt-dlp 2026.11.23。正式合并时保留 Fork 的静态检查设置。
2. 补 `ext/platform_links.py` 中的 `jandan.net` 与 `bilibili.tv`，验证 Worker 识别入口与 `/capabilities`。离线验证中，两类链接在原版 2.4.4 上识别成功，安装 Fork 挂钩后均返回空；带语言前缀的 `bilibili.com` 样例正常。
3. `ext/worker/engine.py` 首先匹配 `ContentUnavailableError`。2.4.4 的 `LoginRequiredError`、`InvalidUrlError`、`UnsupportedError` 均继承该类。离线注入三个具体异常后都得到 `content_unavailable`。优先按具体异常及最终回退原因映射到已有的凭据或链接错误码，让调用方能提示重新提供凭据、检查链接或识别确实不可用的作品。
4. `ext/parsehub_compat.py` 整体替换 `ParseService.parse`，覆盖上游普通解析的 Cookie 成功、失败与回退统计。用模拟 Cookie 测同一次解析成功，原版调用 `record_success` 一次，安装 Fork 挂钩后为零。应复用上游解析核心，同时保留抖音画质处理、Worker 下载并发和已有重试契约。
5. 交互 Bot 单独验收。Fork 的普通聊天处理器接管 `handle_parse`，现有普通媒体发送路径未读取上游新增的 `rich_media_mode` 和 `rich_slideshow`。游客插件又使用上游的 inline / 富媒体辅助函数。按产品需要接入普通聊天开关，并分别验收游客和缓存命中时的展示。Kurigram 的限流异常在 2.2.28 实测 `.seconds` 与 `.value` 返回相同秒数，可随适配改用上游采用的 `.seconds`。

## 验证记录

- 将模拟合并的 Git 树导出至临时目录，在独立 uv 虚拟环境完成 `uv lock`、`uv sync --frozen`、`uv lock --check` 与 `taplo lint pyproject.toml uv.lock`。依赖清单仅用于兼容性评估。
- 使用合成凭据运行 `uv run --frozen pytest -q test`，240 项通过，3 项失败，1 项跳过。1 项失败为缺少煎蛋域名，另 2 项为 YouTube 直播和待播仍按预期拒绝，但测试绑定旧错误文字。当前 2.4.0 基线的对应 4 个参数化用例全部通过。
- 跳过项依赖 `.git`。单独用 `git diff --exit-code` 核对模拟合并树与上游提交，项目测试所列的上游自有路径完全一致。
- 本次验证覆盖本地识别、错误映射、Cookie 统计调用和离线回归。真实平台解析与 Telegram 投递仍待上线前验收。工作仓库仅刷新上游跟踪引用并新增本评估，业务分支合并与部署均属于后续实施。
