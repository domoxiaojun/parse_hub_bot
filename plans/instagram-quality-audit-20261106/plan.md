# Instagram 媒体质量分析

## 目标与范围

分析本地 Worker 使用的 ParseHub 2.4.0 对 Instagram 单视频、轮播和图片的选源、凭据传递、下载及元数据处理。只读取实现、编写离线分析探针与结论，不修改生产实现或现有选流偏好，不部署、不访问真实平台或运行数据。

## 任务

- [x] ✅ 核对当前工作区、ParseHub 与 yt-dlp 的 Instagram 入口，确认现有 Worker 未安装 Instagram 专属质量挂钩。
- [x] ✅ 梳理匿名、Cookie、GraphQL、Embed、yt-dlp 的解析及下载分支。
- [x] ✅ 用合成响应验证候选选择、轮播顺序、凭据传递、下载回退和元数据一致性，probe.py 断言全部通过，结果保存至 results.json。
- [x] ✅ 根据已验证证据给出分阶段修改建议，区分确定缺陷和仍需真实样本验证的部分，见下文。

## 原则

Python 使用 uv 和现有虚拟环境。探针只使用临时目录、合成数据和模拟网络入口；不读取 Cookie 原文，不发送 Telegram 消息，不安装数据库或使用 Docker。

## 当前链路

版本：ParseHub 2.4.0，yt-dlp 2026.11.04.232659dev。

1. Worker 原 ParseService 的兼容方法传入平台 Cookie 和代理，InstagramParser 仍先匿名请求。只有特定 InstagramRestrictedError 才转 Cookie 分支；匿名正常返回时不会再请求登录版本，普通匿名错误也不会自动尝试 Cookie。
2. 匿名 API 先走新版 GraphQL（返回 v1 数据形状），失败后走 Embed；Cookie API 走 media info。缺少部分视频字段时，再尝试 Embed 补齐。
3. from_v1 / from_graph 把原始媒体压缩成六个字段：is_video、display_url、video_url、width、height、duration；原候选列表、媒体 ID、DASH 清单未保留。
4. 单视频额外调用 InstagramYtParse，成功时由 YtVideoParseResult 下载其 info_json；失败时才选择 provider 直链。轮播和图片直接使用 provider 的已选地址。
5. Worker 的 preview 走现有媒体准备；raw / zip 跳过媒体预处理。Instagram 没有抖音那样的候选实测与质量结果验证。

## 已验证的问题与限制

### 1. 候选提前丢失，排序和尺寸来源不一致

- `_v1_media` 固定取 image_versions2.candidates[0]、video_versions[0]，没有比较分辨率或码率。
- 探针把 640×360 放在 1920×1080 之前，图片和视频均选中前者；但 original_width / original_height 使输出元数据仍为 1920×1080。
- `_graph_media` 只读 display_url / display_src / video_url；探针提供的更大 display_resources 候选未使用。
- 这证明代码在候选乱序时会选低质量，不证明真实 Instagram 当前一定按低到高返回。最终 preview 可能通过重新读取文件修正尺寸，所以不能据此断言每次 Telegram 显示尺寸都错误。

### 2. 部分轮播视频会被当作图片

- `_v1_media` 使用是否有 video_url 判断 is_video，没有独立保留原 media_type。
- 当轮播中 media_type=2 的子项暂时缺少 video_versions 时，它会变成 is_video=False。Embed 补齐逻辑随后跳过此项，最终 SIDECAR 分支生成 ImageRef。
- 已用一条视频子项及可提供有效视频地址的模拟 Embed 响应复现：Embed 调用 0 次，输出 ImageRef。属于内容完整性问题，应先于纯画质提升修复。
- 正常混合轮播的图片/视频顺序目前能保留；问题不是所有轮播都会乱序或遗漏。

### 3. 单视频的登录上下文没有传给 yt-dlp

- 当前调用只给 InstagramYtParse 传 proxy；该类也没有实现 Cookie 转换，继承的 get_cookie_text 返回 None。
- 探针确认外层有合成 Cookie 时，底层 `_run_ytdlp_json` 收到 cookie_text=None，代理则正常传递。
- 这可能影响受限内容或可见格式集合；是否会提高某条真实素材的清晰度，需要真实样本验证，不能泛化为“登录必然更清晰”。

### 4. 单视频已有高质量路径，但下载失败回退缺失

- yt-dlp 成功后，实际下载使用 `dl.info_json`；`result.media.url` 仍可指向 provider 的另一条低清直链。不能仅看 result.media.url 就认定下载的是低清文件。
- 当前仅在 yt-dlp 解析失败时回退直链。探针模拟解析成功、下载失败：yt-dlp 下载尝试 1 次，已有 provider 直链尝试 0 次。外层流水线重试会重复相同下载路径，不会自动切换来源。

### 5. 通用 yt-dlp 适配器不能直接替代轮播解析

- 轮播当前不会进入 yt-dlp。探针确认正常混合轮播产生 ImageRef、VideoRef，yt-dlp 调用 0 次。
- 通用 YtParser 收到 playlist 时仅保留 entries[0]，探针已验证。直接把整条 Ins 轮播交给这个适配器会丢失其他项。
- 当前已安装的 yt-dlp Instagram extractor 能保留 video_versions 的多个格式，探针确认两个清晰度均在 formats 中；源码还支持解析内联 video_dash_manifest。可以复用，但 DASH 路径本轮只检查源码，未做真实媒体验收。
- 轮播融合应依赖媒体 ID/原始位置和媒体类型，不应把可能不同来源的列表盲目按下标拼接。现有 Embed 补齐采用下标关联，返回顺序不同的风险尚需真实响应验证。

### 6. 当前缺乏最高质量的下载后证据

- VideoFile 在 width 和 duration 非零时信任传入值；探针确认此时不会调用 MediaInfoReader。
- preview 的媒体处理可读取实际宽高/时长，但这不等于比较候选分辨率、帧率、编码、码率并确认实际文件与选中流一致。
- 不应把“能下载”“显示 1080p”或“yt-dlp 成功”直接标成最高质量已验证。

## 建议的实施顺序

### 第一阶段：直接收益和内容完整性

1. 在 ext 中保留原始候选、媒体 ID、媒体类型和顺序；不要修改已安装库或上游 Bot 目录。
2. 图片按候选像素尺寸选择；视频先按分辨率和帧率，在可比编码内再看码率；无候选时显式记录失败，不根据 URL 参数臆造原图或 4K。
3. 把视频类型与是否已有直链分开，缺地址时尝试正确的恢复路径；恢复失败不能静默当成封面图片。
4. 选中地址的尺寸来自该候选，并在落盘后读文件确认；保留原有 raw / zip 字节输出。

### 第二阶段：单视频与轮播高质量下载

1. 给 Instagram 的 yt-dlp 分支传递同次授权上下文中的 Cookie/代理；Cookie 应按域限定，不作为全局请求头散播。是否改成 Cookie 优先，应根据实测收益决定，不默认给每个帖子增加两轮请求。
2. 保留每个媒体项的直链候选与可用 DASH 格式，复用 yt-dlp 合并音视频；按媒体 ID/位置映射回轮播，保证图片视频顺序和数量。
3. 下载级有界回退：同一媒体项的 yt-dlp 路径失败后，才尝试已知直链；若降级，记录所选分辨率和原因，不宣称仍为最高。
4. 复用现有 ffprobe 能力，区分候选最高、探测未完成、下载后匹配、降级；实施后再增加缓存版本，避免旧结果掩盖新策略。

## 验证与来源

- 可重跑命令：`PYTHON_DOTENV_DISABLED=1 uv run --frozen --no-sync python plans/instagram-quality-audit-20261106/probe.py`。
- 11 组离线观察及断言通过，结果为合成样本，不代表真实 Instagram 在线接口验收。
- 主要源码位置均在本项目 `.venv/lib/python3.12/site-packages/`：
  - `parsehub/provider_api/instagram.py:29-84,110-190,353-388`：媒体结构、获取路径、补齐条件、候选选择。
  - `parsehub/parsers/parser/instagram.py:34-105,126-127`：单视频/轮播分支和 Cookie 回退。
  - `parsehub/parsers/base/ytdlp.py:303-329,404-412,429-438,470-543`：下载参数、playlist 截断、Cookie、文件模型。
  - `parsehub/types/media_file.py:43-48`：非零元数据不重新探测。
  - `yt_dlp/extractor/instagram.py:150-182,208-222,439-445`：多格式、DASH 和登录提取路径。
- Worker 侧：`ext/worker/upstream_adapter.py` 选择原流水线与 raw / zip；`ext/worker/engine.py` 仅给抖音附加质量报告。
- 本轮只新增本分析目录，未修改 Instagram 或其他平台实现，未提交、推送、部署或重启。
