# 开发说明

[项目首页](../README.md) · [使用指南](usage.md) · [排障记录](troubleshooting.md)

## 分层架构与依赖边界

| 层 | 包路径 | 职责 |
| --- | --- | --- |
| 独立前端层 | `cli/`、`tui/`、`web/` | Click + Rich 命令行（含 `--json`）、全屏 Textual 交互工作台与 Starlette + Uvicorn 本地轻量 Web 界面；彼此平级解耦，只消费公开 SDK |
| Public SDK 门面 | `__init__.py`、`client.py` | `BiliClient` 统一编排、连接池生命周期与批量调度 |
| 领域层 | `auth/`、`targets/`、`media/`、`content/` | 认证与续期事务、目标/列表与多 P 解析、进程内媒体引擎、字幕/封面/评论/摘要/批量清单 |
| 核心基础设施 | `core/` | 类型化异常/事件/模型、`httpx[socks]` 传输、WBI 签名、安全命名与原子 staging、`platformdirs` 路径与分组配置 |

`tests/test_architecture_guard.py` 通过 AST 强制约束：

- `core/`、`auth/`、`targets/`、`media/`、`content/`、`client.py`、`__init__.py` 严禁导入 `click`、`rich`、`textual`、`prompt_toolkit`、`questionary`、`qrcode`、`starlette`、`uvicorn`、`bili_dl.cli`、`bili_dl.tui`、`bili_dl.web`。
- `yt_dlp` 与 `imageio_ffmpeg` 仅允许在 `media/` 中惰性导入，保证纯字幕/评论/认证 SDK 调用无媒体启动开销。
- `tui/`、`web/` 严禁导入 `cli/` 或彼此内部模块；`cli/` 仅在入口惰性导入 `tui/` 与 `web/`；`core/` 严禁反向依赖上层领域包。

## 执行模型与事件契约

Core 全部为同步阻塞接口且无全局可变状态，通过 `CancelToken`（`threading.Event`）支持即时协作取消，通过 `EventSink` 发出不可变事件（`StageEvent`、`ProgressEvent`、`WarningEvent`、`ArtifactEvent`），所有错误收口为 display-safe 的 `BiliError` 异常树（`ErrorCode`）。异步 TUI / GUI 可直接在工作线程中运行 `BiliClient` 并将回调转发回 UI 线程。

## 认证与会话事务（`auth/`）

- 行业标准 `Credential` + `SessionStore` Protocol：磁盘默认使用 `FileSessionStore`，存放于独立本机状态目录（与 `config.toml` 分离），把凭证与续期元数据原子保存在单一 `session.json`（Windows 使用当前用户原生 DPAPI 加密封装、POSIX 强制目录 `0700` 与文件 `0600`，由同目录 `.session.lock` 串行化）；退出登录先尽力吊销服务端会话再清除本地文件；SDK 调用方可直接传入内存 `Credential`（`MemorySessionStore`）或自定义 Store。
- `is_bili_domain()` 是全项目唯一 B 站域名判定函数，严格匹配 `bilibili.com` 及其子域；`Credential.__repr__` 与 `RenewalState.__repr__` 绝不打印凭证值。
- 每日续期采用四步事务：优先重试 `pending_confirm_token` → UTC 日限频查询 `cookie/info` → RSA-OAEP `correspond` + `cookie/refresh` → `nav` 强校验（不降级）→ 原子写入新会话与待确认旧 token → `confirm` → 清除待确认标记。锁竞争与暂态错误发出 `WarningInfo` 并继续使用现有有效会话。
- 面向 `yt-dlp` 的 Cookie 兼容通过 `Credential.to_cookie_jar(ydl.cookiejar)` 在内存中完成，磁盘不写 Netscape `.txt` 文件。

## 网络传输与 WBI（`core/http.py`、`core/wbi.py`）

- 所有 B 站认证与内容 API 统一经 `BiliHttpClient`（基于 `httpx[socks]` + `ssl.create_default_context()`），自动复用连接池与标准压缩解码，统一支持 `http` / `https` / `socks4` / `socks5` / `socks5h`。
- `proxy=""` 明确设 `trust_env=False` 屏蔽环境变量；`http.public()` 返回无 Cookie 的同代理客户端，专用于 `b23.tv` 重定向（`HEAD` + `405` 回退流式 `GET`）与字幕 CDN。
- `WbiSigner` 缓存任务期密钥并在 `-403` 时至多刷新一次，同时服务评论主接口与字幕 `/x/player/wbi/v2`。

## 媒体引擎与无损容器处理（`media/`）

- `media/ytdlp_adapter.py` 在进程内通过 `yt_dlp.YoutubeDL` 执行单阶段下载（废除旧版 `--print filename` 预查询与终端抢占）：下载落入同卷隔离 `staging_dir` 的固定安全文件名 `download.%(ext)s`，通过 `progress_hooks` 产出字节流 `ProgressEvent` 并响应 `CancelToken`，从 `requested_downloads` 校验唯一路径后交给后处理与 `atomic_publish`；配合纯函数策略模块 `media/cdn.py` 在 `YoutubeDL` 实例上注册局部 B 站提取器（仅覆写 `extract_formats`，不修改全局类），在 `baseUrl` 命中 PCDN/MCDN 节点时优先提升 B 站下发的商业 UPOS（或非 PCDN）备用签名地址，失败自动清理临时目录并回退原始节点一次，同时设置 `buffersize=65536` 与 `socket_timeout` 并对诊断信息中的签名查询串脱敏。
- `media/isobmff.py` 提供有边界的纯 Python ISO BMFF box 解析（不依赖 `ffprobe`），检查 `stsd` 中的 `fLaC` sample entry。
- `media/ffmpeg.py`：
  - `find_ffmpeg()` 优先严格验证 `IMAGEIO_FFMPEG_EXE`（`-version`，5s 超时，无效不静默回退），其次由 `imageio-ffmpeg` 解析包内/Conda/PATH，并在无预编译二进制的平台（如 Termux / Alpine）自动回退 `shutil.which("ffmpeg")`，同一路径传入 `yt-dlp` 的 `ffmpeg_location`。捕获 stderr 固定 UTF-8 + `errors="replace"`。
  - `repair_audio_container()`、单遍 `extract_audio_single_pass()`、`repair_flac_video_container()` 与非 FLAC 场景的 `embed_media_metadata()` 均通过临时 `-f ffmetadata` 文件 + `-c copy -movflags +faststart` 写入公开容器元数据，并支持同步内嵌 `attached_pic` 高清封面（JPEG/PNG 零重编码直通，WebP 自动转单帧 JPEG；单次任务经 cookie-less `http.public()` 惰性缓存复用，失败软降级告警，可通过 `--no-metadata` / `embed_metadata=False` 统一关闭），仅为 `fLaC` 设 `-use_editlist 0`（保留 AAC 编码延迟处理）。
  - `repair_flac_video_container()` 仅对含 `fLaC` 的合并视频执行 `-ignore_editlist 1 -c copy -use_editlist 0 -movflags +faststart+negative_cts_offsets`，恢复隐藏尾包并保持视频帧哈希与 PTS。
  - `all` 模式搭配 `ConflictPolicy.SKIP` 时，若本地目标视频已存在且非空而音频缺失，直接复用本地视频执行单遍音频提取，不重复触发下载。
  - 后处理失败保留已落盘视频并返回 `TaskStatus.PARTIAL`（退出码 `1`），不再伪装为成功。

## 命名、冲突与配置（`core/fs.py`、`core/paths.py`、`core/config.py`）

- 命名模板经 `render_output_path()` 校验允许占位符、逐段清洗跨平台非法字符与 Windows 保留设备名、截断 UTF-8 字节并校验路径不越出 `root_dir`。
- `ConflictPolicy` 默认 `skip`（仅跳过非空文件），支持 `overwrite` 与 `rename`。
- `core/paths.py` 基于 `platformdirs` 遵循 Windows Known Folders、macOS 标准目录与 Linux XDG / `user-dirs.dirs`；`config.toml`（`version = 1`）与所有路径参数统一展开 `~` 与环境变量。

## 测试策略

- `tests/conftest.py` 全局隔离宿主 `APPDATA` / `XDG_*` / `platformdirs` 与代理环境变量。
- HTTP 与协议单测通过 `httpx.MockTransport` 注入确定响应，避免 monkeypatch 内部实现。
- `tests/media/test_integration.py`（`uv run pytest -m media`）用内置 FFmpeg 生成 H.264/AAC/FLAC/ALAC/E-AC-3 样本，经本机 loopback 验证真实进程内 `yt-dlp`、单遍无损提取、FLAC 尾包与 AAC 延迟 PCM SHA-256、`proxy=""` 屏蔽环境代理、冲突策略、取消清理与内存 Cookie 作用域隔离。
- 本地全量门禁与三平台 CI（`.github/workflows/ci.yml`）覆盖 `ruff check`、`ruff format --check`、`mypy --strict`、`scripts/release.py check`、`pytest`（Windows / macOS / Linux × Python 3.11 / 3.13 / 3.14）与覆盖率下限（`--fail-under=70`）。
