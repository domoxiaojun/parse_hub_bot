# ParseHub 上游同步与 Worker 跟进评估

## 目标

拉取 `/Users/kkl/Documents/claude/ParseHub` 上游，检查主要更新，并根据 Worker 实际锁定依赖和调用方式判断是否需要跟进。保留两个仓库既有未提交改动。

## 任务

- [x] ✅ 检查两个仓库分支、远端和未提交改动。ParseHub 为 master，拉取前 HEAD 为 d312675；Worker 为 worker，存在既有兼容适配改动。
- [x] ✅ 安全执行 ParseHub git pull：d312675 → 75a99d6（v2.4.0），129 个提交（含合并提交），56 个文件。三份源码/测试补丁完成无冲突三方合并并恢复；原有 2.2.5 版本号修改被上游 2.4.0 取代。所有原始补丁保留于 stash 9c3c7ad058798c60b527239f7b8abad289adf558 和 ParseHub 的 `.git/codex-backups/pull-20261106-a5dm7edx/`，原有 build 目录未动。
- [x] ✅ 对照上游变化、Worker 锁定依赖及适配层，完成必要兼容调整和可选功能更新评估，见下文。
- [x] ✅ 完成最小必要离线验证：当前依赖 60 项通过；官方 2.4.0 临时环境 59 项通过、1 项失败。ParseHub 合并后本地源码的离线核心测试 36 项与 104 个子测试通过，TOML 与差异检查通过。

## 范围

本轮先完成同步与评估，不提交、推送或部署 Worker，不修改运行数据；Python 使用 uv 和虚拟环境。

## 上游主要变化

- 最新拉取的 master 为 75a99d6fc46e15c4b994d5245ea4518404088c99，v2.4.0，提交时间为 2026-11-02 23:40:34（UTC+8）。对比本地旧基线包含合并提交在内共 129 个提交。
- 新增 Bangumi、今日头条、Medium、微信视频号；2.4.0 新增 Bilibili 音乐，以及 MusicRef、MusicFile、MusicParseResult、PostType.MUSIC。
- 小红书增加游客 session / 移动端回退，修复新图片 CDN 404 和页面 new Set 数据；其编码组选择仍直接索引 h264 等字段，现有 ext/xhs_compat.py 仍有保留价值。
- Instagram 重做匿名 GraphQL、embed 兜底和视频时长，单视频优先 yt-dlp 下载最高画质；TikTok 改为网页解析；B站动态现取匿名指纹并修复多P时长；最右新增 s.izuiyou.com 短链。
- 多文件下载默认 concurrency=4，保留输入顺序；新增 backup_urls 与下载回退；错误有 ContentUnavailableError、FallbackError、DownloadFallbackError 和 Cookie 上下文。
- Twitter 配置 Cookie 后直接走 Cookie 路径，不再回退匿名。微信视频号要求腾讯元宝登录 Cookie，并非单纯增加 URL 即可使用。
- 新增 curl-cffi、xhshow 依赖，并提高 yt-dlp 预发布版本下限至 2026.10.26.220202.dev0。

## Worker 跟进建议

结论：建议升级到 2.4.0，但应包含一轮小范围兼容适配；现有 HTTP、任务、租约和投递主流程可以复用。本轮没有修改 Worker 实现或锁定版本。

1. 必需：调整 pyproject.toml 的 `parsehub>=2.2.4,<2.3`，更新 uv.lock（当前和现有虚拟环境均为 2.2.4）。拉取兄弟目录的源码不会改变 Worker 安装的 PyPI 包。
2. 必需：补齐 ext/platform_links.py 的 bangumi、medium、toutiao、weixin_channels 域名，以及最右 izuiyou.com。离线探针确认这些链接在原版 2.4.0 可识别，安装当前工作区 hooks 后全部被拒绝。此白名单适配当前属于已有未提交修改，应与正式升级一并纳入版本。
3. 必需：识别 ContentUnavailableError，并适配回退异常和下载 status_code。探针确认无附加消息的 ContentUnavailableError 被当前 Worker 误判为 upstream_contract。上游停止重试不等于外层 ParseService 的三次重试也会停止，升级时应同步检查。
4. 必需：抖音画质钩子更换 media.url 时，同步处理 backup_urls，确保备用地址与选定画质一致。探针确认选中高清主地址后仍保留旧低清备用地址；发生回退时可能触发已有 douyin_quality_mismatch 验证失败。
5. 新功能适配：将 MusicFile 映射到 audio，当前 Worker 预览描述将它当作 document；已有交付类型支持 audio，可复用。补充对应缓存和投递验证后再宣称支持音乐播放器。
6. 容量评估：Worker 全局准备并发 2 与 ParseHub 每项最多 4 文件并发会叠加。升级时明确下载并发配置并验证取消收口，不必重写已经实现的任务并发机制。

## 验证依据

- 测试范围：test_upstream_hooks、test_content_compat、test_xhs_compat、test_worker_engine、test_youtube_quality、test_douyin_quality_integration，共 60 项；同一工作区分别使用旧依赖和临时 2.4.0 依赖。
- 当前 2.2.4：60 passed；临时官方 2.4.0：59 passed / 1 failed，失败为 test_every_registered_provider_has_domains。两次均有既存 Pyrogram 事件循环弃用警告。
- 使用 `uv run --frozen --no-sync --with 'parsehub==2.4.0' --with 'yt-dlp[default]==2026.10.26.220202.dev0'` 构造临时依赖覆盖；显式声明 yt-dlp 预发布版本用于解决 uv 的传递依赖预发布选择限制，未重写项目环境和锁文件。
- 离线探针：新增四平台与最右短链在 hooks 后不再识别；ContentUnavailableError → upstream_contract；MusicFile → document；抖音高清主 URL 与旧画质备用 URL 并存。
- ParseHub 恢复本地补丁后 `test/test_core_offline.py`：36 passed / 104 subtests passed。`taplo check pyproject.toml uv.lock`、`git diff --check` 通过。
- 测试使用临时目录和合成凭据；没有平台真实请求、真实 Telegram 发送、数据库服务安装、部署或重启。测试通过不代表各平台线上解析已验收。
- 完整备份、验证脚本和 Worker 对照日志：ParseHub 的 `.git/codex-backups/pull-20261106-a5dm7edx/`。原补丁 stash 仍保留，不应直接再次整体 apply 到已恢复补丁的工作区。
