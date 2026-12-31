# 开发说明

[项目首页](../README.md) · [使用指南](usage.md) · [排障记录](troubleshooting.md)

## 分层架构与依赖边界

| 层 | 包路径 | 职责 |
| --- | --- | --- |
| 独立前端层 | `cli/`、`tui/`、`web/` | Click + Rich 命令行（含 `--json`）、全屏 Textual 交互工作台与 Starlette + Uvicorn 本地轻量 Web 界面；彼此平级解耦，只消费公开 SDK |
| Public SDK 门面 | `__init__.py`、`client.py` | `BiliClient` 统一编排、任务派发（`run` / `run_batch` / `inspect_video`）、连接池生命周期与批量调度 |
| 领域层 | `auth/`、`targets/`、`media/`、`content/` | 认证与续期事务、目标/查询范围与多 P 解析、原生 DASH 媒体引擎与兼容层、字幕/封面/评论/视频文稿/统一检索引擎 |
| 核心基础设施 | `core/` | 类型化异常/事件/模型、`httpx[socks]` 传输、WBI 签名、纯展示格式化（`formatters.py`）、安全命名与原子 staging、`platformdirs` 路径与分组配置 |

代码质量与架构边界由两套自动化门禁强制守卫：

- `pyproject.toml` 启用 Ruff `C901`（`max-complexity = 18`），生产代码保持零 `# noqa: C901` 豁免（且全仓实测均收敛至 `<= 15`）。
- `tests/test_architecture_guard.py` 通过 30 项 AST / 静态 / 契约守卫强制校验：
  - `core/`、`auth/`、`targets/`、`media/`、`content/`、`client.py`、`__init__.py` 严禁导入 `click`、`rich`、`textual`、`prompt_toolkit`、`questionary`、`qrcode`、`starlette`、`uvicorn`、`webview`、`bili_dl.cli`、`bili_dl.tui`、`bili_dl.web`。
  - `yt_dlp` 与 `imageio_ffmpeg` 仅允许在 `media/` 中惰性导入，保证纯字幕/评论/认证/摘要 SDK 调用无媒体启动开销。
  - `tui/`、`web/` 严禁导入 `cli/` 或彼此内部模块；`cli/` 仅在入口惰性导入 `tui/` 与 `web/`；`core/` 严禁反向依赖上层领域包。
  - 前端严禁直连底层 `*Service`、直接构造 `*Request(`、自造 `TaskBusyError` 单槽调度或手写 `"b23.tv"` 字符串判断，跨前端共享校验、请求装配与调度统一收敛在 Core/SDK。
  - 完整公开 SDK 契约快照（`bili_dl.__all__`、`BiliClient` 参数种类/默认值/返回注解、全部公开 dataclass 字段与公共 `StrEnum` 成员）、公开领域值对象 `frozen=True` 且暴露 `warnings`、生产代码禁运行时 `assert` 与异常文本分支（含别名）、CLI 命令调用 `merge_overrides()` 后禁读原始全局参数名、`tests/conftest.py` 全量隔离 `core/paths.py` 使用的所有 `platformdirs.user_*_dir`、Web JSON 布尔参数禁裸 `bool(body.get(...))` 强转、所有 `staging_dir()` / `atomic_publish()` 必须透传 `on_warning=` / `cancel=`、所有 `StageEvent` 字面量必须在 `STAGE_LABELS` 中注册、单函数嵌套定义上限 `<= 4`、`web/` 禁 `BaseHTTPMiddleware`、`web/static/*.js` API 路由与 DOM ID 接缝一致性及零 DOM XSS 汇点、`tui/styles.tcss` 禁 `*` 覆写 `scrollbar-size`、`media/` 禁 Hook `yt_dlp` 内部提取器、以及 WBI 接口统一走 `get_signed_json()`。

## 执行模型、任务队列与事件契约

Core 全部为同步阻塞接口且无全局可变状态，通过 `CancelToken`（`threading.Event`）支持即时协作取消，通过 `EventSink` 发出不可变事件（`StageEvent`、`ProgressEvent`、`WarningEvent`、`ArtifactEvent`），所有错误收口为 display-safe 的 `BiliError` 异常树（`ErrorCode`）。

`core/queue.py::TaskQueue` 通过依赖倒置的 `TaskExecutor` Protocol（由 `BiliClient` 天然结构匹配）提供跨前端统一的任务调度引擎：单条（`submit`）与批量（`submit_many` + `group_id`）统一走同一队列，默认 `max_workers=1` 严格 FIFO 串行防风控，同时在 Core `TaskQueue` 与 `BiliClient.run_batch(..., max_workers=1)` / `create_queue()` 层面完整保留多线程并发与按 `task_id` 隔离事件的扩展能力。异步 TUI、本地 Web 端及 Windows WebView2 桌面壳（`web/desktop.py`）均直接消费 Core `TaskQueue` 并将事件转发回 UI 层；`web/app.py::prepare_web_server()` 提供可复用的无 CLI 副作用服务装配入口。

## 认证与会话事务（`auth/`）

- **纯无状态两段式扫码协议（`auth/qr.py`）**：`QrSession(url, key, warnings=())` 为不持有网络句柄的不可变值对象（`__repr__` 脱敏）；`start_qr_login()` 请求二维码后立即关闭连接，`poll_qr_login(session_or_key, ...)` 在独立短连接中按时间窗或全量轮询并区分 `QrPendingError`（未确认仍有效）与 `QrExpiredError`（已过期）；`AuthService.login_qr()` 直接组合 `start_qr_login()` 与 `complete_qr_login()`，零重复逻辑。
- 行业标准 `Credential` + `SessionStore` Protocol：磁盘默认使用 `FileSessionStore`，存放于与 `config.toml` 分离的本机非漫游状态目录（`core/paths.py::default_session_dir()`），把凭证与续期元数据原子保存在单一 `session.json`（schema v2：Windows 经零依赖 `auth/_dpapi.py` 调用系统原生当前用户 DPAPI `CryptProtectData` / `CryptUnprotectData` 加密封装、POSIX 强制目录 `0o700` 与会话/锁文件 `0o600`，由同目录 `.session.lock` 串行化）；SDK 调用方可直接传入内存 `Credential`（`MemorySessionStore`）或自定义 Store。
- 退出登录（`AuthService.logout()`）在锁内先尽力调用 B 站 `POST https://passport.bilibili.com/login/exit/v2`（`auth/refresh.py::revoke_session()`）吊销远端会话，再清除本地文件（断网或文件损坏均不阻塞本地清理），返回结构化 `LogoutResult`。
- `is_bili_domain()` 是全项目唯一 B 站域名判定函数，严格匹配 `bilibili.com` 及其子域；`Credential.__repr__` 与 `RenewalState.__repr__` 绝不打印凭证值。
- 每日续期采用四步事务：优先重试 `pending_confirm_token` → UTC 日限频查询 `cookie/info` → RSA-OAEP `correspond` + `cookie/refresh` → `nav` 强校验（不降级）→ 原子写入新会话与待确认旧 token → `confirm` → 清除待确认标记。锁竞争与暂态错误发出 `WarningInfo` 并继续使用现有有效会话。`auth status` 严格只读。
- 面向 `yt-dlp` 兼容层的 Cookie 桥接通过 `Credential.to_cookie_jar(ydl.cookiejar)` 在内存中完成，磁盘不写 Netscape `.txt` 文件。

## 网络传输与 WBI（`core/http.py`、`core/wbi.py`）

- 所有 B 站认证、内容 API、原生 CDN 媒体流与 `yt-dlp` 兼容层均始终强制启用系统 TLS 校验（全栈无跳过证书校验开关），统一经 `BiliHttpClient`（基于 `httpx[socks]` + `ssl.create_default_context()`），自动复用连接池与标准压缩解码，统一支持 `http` / `https` / `socks5` / `socks5h`。
- `proxy=""` 明确设 `trust_env=False` 屏蔽环境变量；`http.public()` 返回无 Cookie 的同代理客户端，专用于原生 DASH 媒体流下载、封面原图、字幕 CDN 与 `b23.tv` 重定向（`HEAD` + `405` 回退流式 `GET`）。
- `WbiSigner` 缓存任务期密钥并在 `-403` 时至多刷新一次，同时服务评论主接口、字幕 `/x/player/wbi/v2` 与播放流 `/x/player/wbi/playurl`。

## 媒体引擎与原流封装（`media/`）

- **原生 UGC DASH 直线主链路**：
  - `media/playurl.py` 通过 `WbiSigner` 请求 `/x/player/wbi/playurl`，依据 `QualityPreference`、`VideoCodecPreference`、`AudioCodecPreference` 选出目标 DASH 视频流与音频流（支持普通音轨、Hi-Res FLAC 与杜比音轨），并交给纯函数策略模块 `media/cdn.py::rank_stream_urls()` 按「商业 UPOS → 其他非 PCDN → PCDN/MCDN」排序候选签名地址。
  - `media/stream.py` 经无 Cookie `http.public()` 流式拉取各候选节点，支持单流级 CDN 节点故障转移、HTTP `Range` 断点续传、协作取消与实时字节进度上报，并对诊断信息中的签名查询串脱敏。
  - `media/postprocess.py` 承载封面惰性缓存（cookie-less，流式 `max_bytes=20MiB` 截断）、FFmpeg 单遍无损封装（`media/ffmpeg.py::mux_dash_streams()`，FLAC 源头设 `-use_editlist 0`；`mode=all` 直接复用 staging 原始音频流封装 `.m4a`）与 `atomic_publish(cancel=...)` 原子发布；`media/service.py` 专注任务编排与跳过复用决策。
- **纯公开 API 兼容层（`media/ytdlp_adapter.py`）**：
  - 严禁 Hook `yt-dlp` 内部提取器，仅用于显式 `--format` 自定义选择器、本地测试直链，以及原生 DASH 遇非标准/未知结构时的自动告警回退（发出 `native_dash_fallback` 警告）。项目仅支持普通投稿视频（BV/AV），不提供番剧/影视或付费课程下载。
- **ISO BMFF 与 FFmpeg 工具层（`media/isobmff.py`、`media/ffmpeg.py`）**：
  - `media/isobmff.py` 提供有边界的纯 Python ISO BMFF box 解析（不依赖 `ffprobe`），检查 `stsd` 中的 `fLaC` sample entry。
  - `find_ffmpeg()` 优先严格验证 `IMAGEIO_FFMPEG_EXE`（`-version`，5s 超时，无效不静默回退），其次在冻结便携包环境下探测 `_internal/bin/ffmpeg.exe`（`sys._MEIPASS/bin/` 与同级 `bin/`），再由 `imageio-ffmpeg` 解析包内/Conda/PATH，并在无预编译二进制的平台（如 Termux / Alpine）自动回退 `shutil.which("ffmpeg")`，同一路径传入 `yt-dlp` 的 `ffmpeg_location`。Windows 下调用统一附加 `CREATE_NO_WINDOW`、`stdin=DEVNULL` 与 `-nostdin`，捕获 stderr 固定 UTF-8 + `errors="replace"`。
  - `mux_dash_streams()`、`repair_audio_container()`、单遍 `extract_audio_single_pass()`、`repair_flac_video_container()` 与 `embed_media_metadata()` 均通过临时 `-f ffmetadata` 文件 + `-c copy -movflags +faststart` 写入公开容器元数据，并支持同步内嵌 `attached_pic` 高清封面（JPEG/PNG 零重编码直通，WebP 自动转单帧 JPEG；单次任务经 cookie-less `http.public()` 惰性缓存复用，失败软降级告警，可通过 `--no-metadata` / `embed_metadata=False` 统一关闭），仅为 `fLaC` 设 `-use_editlist 0`（保留 AAC 编码延迟处理）。
  - `all` 模式搭配 `ConflictPolicy.SKIP` 时，若本地目标视频已存在且非空而音频缺失，直接复用本地视频执行单遍音频提取，不重复触发下载。
  - 后处理失败保留已落盘视频并返回 `TaskStatus.PARTIAL`（退出码 `1`），不再伪装为成功。

## 命名、冲突与配置（`core/fs.py`、`core/paths.py`、`core/config.py`）

- 命名模板经 `render_output_path()` 校验允许占位符、逐段清洗跨平台非法字符与 Windows 保留设备名、截断 UTF-8 字节并校验路径不越出 `root_dir`。
- `ConflictPolicy` 默认 `skip`（仅跳过非空文件），支持 `overwrite` 与 `rename`；评论默认上限 `DEFAULT_COMMENT_LIMIT = 200`（`0` / `None` 为不限），单条楼中楼默认 `DEFAULT_REPLY_LIMIT = 20`，全站搜索默认 `DEFAULT_GLOBAL_SEARCH_LIMIT = 20`（上限 `100`），范围内检索默认 `DEFAULT_SCOPE_SEARCH_LIMIT = 100`（上限 `1000`）。
- 三桶存储（`StorageBucket.{VIDEO,AUDIO,DOC}`）由 `AppConfig.resolve_dir(bucket, override=..., subdir=...)` 唯一解析：视频/字幕/封面走 `bili_videos`，独立音频走 `bili_audio`，视频文稿/评论 JSON/检索清单走 `bili_docs`（`Documents/bili_docs`，Linux 若 `user_documents_dir()` 退化为 `$HOME` 则回退 `Downloads/bili_docs`）；`BatchManifest` 经 `parse_batch_manifest()` 一次解析 `# @dir:` 指令并经 `sanitize_segment()` 清洗后对称作用于三桶。
- `core/paths.py` 基于 `platformdirs` 遵循 Windows Known Folders、macOS 标准目录与 Linux XDG（含 `XDG_STATE_HOME` / `user_state_dir` 状态隔离）；`config.toml`（`version = 1`）支持 `[paths]` `output_dir` / `audio_dir` / `doc_dir` / `session_dir` 独立配置，并统一展开 `~` 与环境变量。

## 测试策略

- `tests/conftest.py` 全局隔离宿主 `APPDATA` / `LOCALAPPDATA` / `XDG_*`（含 `XDG_STATE_HOME`）/`platformdirs` 与代理环境变量，确保单测绝不触碰宿主真实会话与配置。
- HTTP、原生 DASH 与协议单测通过 `httpx.MockTransport` 注入确定响应，避免 monkeypatch 内部实现。
- `tests/media/test_integration.py`（`uv run pytest -m media`）用内置 FFmpeg 生成 H.264/AAC/FLAC/ALAC/E-AC-3 样本，经本机 loopback 验证真实进程内媒体链路、单遍提取、FLAC 尾包与 AAC 延迟 PCM SHA-256、`proxy=""` 屏蔽环境代理、冲突策略、取消清理与内存 Cookie 作用域隔离。
- 本地全量门禁与三平台 CI（`.github/workflows/ci.yml`）全矩阵统一使用 `uv sync --locked`，覆盖 `uv lock --check`、`ruff check`、`ruff format --check`、`mypy`、`scripts/release.py check`、`pytest`（Windows / macOS / Linux × Python 3.11 / 3.13 / 3.14）与分支覆盖率下限（`--branch --fail-under=80`）；发布流水线（`.github/workflows/publish.yml`）先并行完成 `build-dist` 与 `build-windows` 校验，全部通过后再顺序执行 PyPI 发布与 GitHub Release 创建。发版前可在本地宽带运行 `uv run python scripts/live_smoke.py` 对公开测试视频 `BV1ra411d7xU` 做只读真网协议冒烟。
