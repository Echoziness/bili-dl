# 开发排障记录

更新于 2026-12-26（对齐当前 v1.4+ 架构）。本文分为两部分：第一部分记录当前架构下仍需守卫的排障经验与外部边界；第二部分归档 `0.5.x` 历史故障及其在 v1 重构中的根因消除方式。未注明实测日期的案例仅保留历史背景，不视为当前环境结论。

[开发说明](development.md) · [面向使用者的常见问题](usage.md#常见问题)

## 当前 v1 架构仍适用的排障与边界

### Hi-Res 音频下载成功但容器整理失败 / FLAC 尾包被编辑列表隐藏

- **范围与现象**：2026-11-17，bili-dl 0.5.1、包内 FFmpeg 7.1，BV1Rc1gBaERq 下载的 M4A 实际为 48 kHz / 24-bit / 双声道 FLAC。整理时提示 `Could not write header ... Invalid argument`，原文件仍保留。同一 FLAC 样本含 2689 包且包时长为零，直接 MP4 重封装时自动编辑列表会隐藏末尾 18 字节的 FLAC 包；视频合并路径同样隐藏该尾包。
- **已确认原因**：仅根据 `.m4a` 后缀推断封装器会命中不支持 FLAC / E-AC-3 的 iPod 封装器；而默认编辑列表会裁掉零时长 FLAC 尾包，全局禁用编辑列表又会破坏 AAC 的编码延迟处理。
- **修复与现状**：原生 UGC 主链路（`media/ffmpeg.py::mux_dash_streams`）在检测到 FLAC 音频流时从源头设 `-use_editlist 0` 一次性封装；兼容层与复用提取路径（`extract_audio_single_pass` / `repair_audio_container`）均显式 `-f mp4 -movflags +faststart`，并通过 `media/isobmff.py` 的有边界盒解析仅对含 `fLaC` 的文件设 `-use_editlist 0`；含 `fLaC` 的兼容层合并视频经 `repair_flac_video_container()` 以 `-ignore_editlist 1 -c copy -use_editlist 0 -movflags +faststart+negative_cts_offsets` 恢复尾包并保留视频帧与 PTS。
- **验证入口**：`tests/media/test_integration.py::test_inprocess_ytdlp_and_single_pass_ffmpeg_pipeline`（96 kHz / 24-bit FLAC、ALAC 与 48 kHz 5.1 E-AC-3 压缩包及解码 PCM SHA-256 + 视频 PTS 回归）、`tests/media/test_integration.py::test_repair_preserves_aac_encoder_delay`、`tests/media/test_ffmpeg_and_isobmff.py::test_isobmff_nonexistent_and_non_mp4`。E-AC-3 合成样本不等于真实 Atmos/JOC 轨道实测。
- **使用边界**：v1.0 提供 `--acodec flac|aac` 等偏好选项，但实际可用音轨仍受账号权限与视频源限制；标题含“杜比”或“Hi-Res”不代表当前账号可获取对应音轨。

### FFmpeg 失败时 Unicode 路径触发解码异常

- **范围与现象**：2026-10-22，Windows CP936、Python 3.11.16、imageio-ffmpeg 0.6.0 的 FFmpeg 7.1；修复名含中文 / emoji 的损坏 M4A 时，诊断读取抛出 `UnicodeDecodeError`。
- **已确认原因**：FFmpeg 输出 UTF-8 诊断，`subprocess.run(text=True)` 默认按系统 GBK 解码。
- **有效修复**：仅对捕获 FFmpeg 输出的调用显式设置 `encoding="utf-8", errors="replace"`，保留原文件并返回 `PostProcessError` / `TaskStatus.PARTIAL`，不修改全局 stdio。
- **验证入口**：`tests/media/test_ffmpeg_and_isobmff.py::test_ffmpeg_diagnostics_decode_unicode_and_cfa_hint`、`tests/media/test_integration.py::test_invalid_unicode_audio_keeps_original_and_raises`。

### 配置显式直连仍使用环境代理

- **范围与现象**：v0.2.9 起修正，v1.0 迁移至 `httpx[socks]` 与进程内 `yt-dlp` 后继续固化；`proxy = ""` 若被 `or None` 归一，或未同步传给 `yt-dlp`，会导致环境变量 `HTTP_PROXY` / `HTTPS_PROXY` 再次生效。
- **有效修复**：`core/config.py::resolve_proxy()` 严格区分 `None`（未配置，回退环境代理）与 `""`（显式直连）；`core/http.py::BiliHttpClient`（同时服务 API 与原生 `media/stream.py` 下载）在直连时显式 `trust_env=False`，`media/ytdlp_adapter.py` 兼容层同样显式透传 `proxy=""` 给 `yt_dlp.YoutubeDL`。
- **验证入口**：`tests/core/test_config.py::test_resolve_proxy_precedence_and_validation`、`tests/core/test_http_and_wbi.py::test_http_client_supports_socks5_and_direct_config`、`tests/media/test_integration.py::test_direct_proxy_blocks_env_proxy_and_conflict_and_cancel_policies`。

### FFmpeg 写文件失败但目录看起来可写（Windows CFA）

- **范围与现象**：v0.3.0 原 Windows 环境；视频下载后提取音频报 `Bad file descriptor`、`No such file or directory`，Windows Defender 受控文件夹访问（CFA）日志事件 1123 记录实际被拦截的 FFmpeg 可执行文件路径。
- **有效处理**：确认事件证据后由使用者放行实际 FFmpeg 路径（升级包后需重新检查）；不能把所有 IO 错误一概归因为 CFA，也不因单机拦截更改默认媒体库目录。
- **验证入口**：`tests/media/test_ffmpeg_and_isobmff.py::test_ffmpeg_diagnostics_decode_unicode_and_cfa_hint`；系统诊断可读 `Microsoft-Windows-Windows Defender/Operational` 的 1123 事件。

### 字幕播放器乱码或整段显示

- **证据范围**：2026-10-15，使用者确认 UTF-8 BOM + CRLF 组合解决本机微软播放器案例；播放器版本未记录，两个因素没有独立隔离验证。
- **当前约定**：全平台统一导出 UTF-8 BOM + CRLF SRT，测试校验原始字节。不能据此宣称所有播放器均已实测兼容。
- **验证入口**：`tests/content/test_subtitles.py::test_subtitle_service_uses_wbi_signing_drops_cdn_cookies_and_writes_bom_crlf`。

### 本地 sdist 混入未跟踪临时目录或会话文件

- **范围与现象**：v0.4.0 修正；本地构建曾包含 `output/` / `tmp/` 中的未跟踪文件（含 `.env*`）。Git 未跟踪不能保证打包排除。
- **有效修复**：Hatch sdist 使用显式 `include` 白名单；`.github/workflows/publish.yml` 在发布前扫描 `.tar.gz`，阻断 `tmp`、`output`、`session.json`、`.session.lock`、旧版凭证文件名及 `.env*` 进入归档。
- **复测条件**：执行 `uv build` 后同时检查当前版本的 wheel 与 sdist 成员列表，不复用真实凭证测试泄露防护。

### `session.json` 跨用户/旧版明文文件无法读取

- **范围与现象**：将 Windows 本机 DPAPI 加密封装的 `session.json`（schema v2）复制到其他用户/机器，或手动向会话目录放回旧版明文 v1 `session.json` 时，登录检查会安全拒绝并提示重新扫码。
- **设计原因**：Windows DPAPI 密钥绑定当前系统用户，跨用户/跨机器无法解密属于预期保护；同时 v2 不再静默接受明文会话文件。遇到该提示直接执行 `bili-dl auth login` 重新扫码即可（执行 `bili-dl auth logout` 也可在不阻塞的情况下清理损坏文件）。
- **验证入口**：`tests/auth/test_credential_and_store.py`。

### 原生下载出现 `native_dash_fallback` 告警

- **范围与现象**：少数非标准 DASH 编码、试看流或旧版分段流在原生主链路无法直接匹配时，任务会发出 `native_dash_fallback` 告警并自动切换到 `yt-dlp` 公开 API 兼容层继续完成下载。
- **处理方式**：属于正常的可靠回退行为；仅当常规 UGC 视频频繁触发该告警时，再核对 B 站 `/x/player/wbi/playurl` 返回字段变化。
- **验证入口**：`tests/media/test_playurl_and_stream.py`。

### Git 状态显示修改而内容 diff 为空

- **范围与现象**：v0.3.0 原 Windows 工作区；`autocrlf` 与工作区 / index 的行尾及 stat 缓存不一致。
- **当前约定**：`.gitattributes` 声明 `*.py text eol=lf`；复测时分别检查原始字节与属性，不为清状态覆盖未提交修改。

## 0.5.x 历史故障归档（已在 v1.0 架构重构中根治）

以下条目曾是旧架构的典型痛点，v1.0 已移除对应实现路径，仅留作演进参考：

- **双阶段子进程预查询文件名丢失 Unicode 字符（v0.4.1）**：旧版调用 `--print filename` 预测文件名并依赖 `out_path.exists()` 判成功，在 Windows CP936 下出现编码漂移与写坏旧文件风险。v1.0 改为进程内 `yt_dlp.YoutubeDL` 落入同卷隔离 `staging_dir` 的固定安全文件名 `download.%(ext)s`，后处理校验通过后经 `atomic_publish` 原子发布。
- **外部 `yt-dlp` 启动时报 `SRE module mismatch`（v0.4.1）**：旧版跨解释器子进程受 `PYTHONHOME` 继承污染。v1.0 改为同进程调用 `yt_dlp.YoutubeDL`，不再派生外部 `yt-dlp` 子进程。
- **`urllib` 栈下的 `nav` HTTP 412 降级与 `correspond` gzip 未解压（v0.4.1）**：旧版手写 `urllib` 传输层缺自动解压、连接池与 SOCKS5 支持。v1.0 统一迁移至 `core/http.py::BiliHttpClient`（`httpx[socks]`），自动处理标准压缩与 HTTP 状态分类（见 `tests/core/test_http_and_wbi.py::test_http_client_requests_error_classification_and_secret_redaction`、`tests/auth/test_qr_and_renewal.py::test_auth_service_qr_login_requires_online_verification_and_preserves_old_session`）。
- **Python 3.14 下 `argparse` 裸 `%` 触发 help 崩溃（v0.4.5）**：v1.0 CLI 迁至 Click，并继续由 `tests/cli/test_dispatch_and_exit_codes.py::test_every_cli_command_formats_help_and_version_cleanly` 与 CI Python 3.14 矩阵共同守卫。
- **交互界面缩放错位（v0.5.0）**：旧版基于 `prompt_toolkit` 内部对象魔改全屏布局并叠加独立 `ui.py`。v1.0 删除 `ui.py` 与全屏魔改，改为独立全屏 Textual 交互工作台 `tui/`（见 `tests/tui/`）。

## 网络与工具链的旧环境记录

原记录中，某 WSL 开发环境曾因 SteamTools 中间人代理导致 GitHub TLS 失败，另有 SSH 22 连接受限、镜像发布延迟。这些记录未注明日期，未在当前环境复测，不能当作仓库或其他机器的默认网络状态。

再次遇到问题时记录当时的代理、证书 issuer、端点、错误和工具版本；检查仓库实际 remote 与工具所在环境。不要沿用关闭 TLS 校验或添加 `trusted-host` 作为默认解决办法。项目开发工具由 `uv sync` 安装到 `.venv`，避免 `uv run` 意外找到全局旧工具。
