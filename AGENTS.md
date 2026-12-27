# AGENTS.md — bili-dl 项目约定

本文件补充全局指令，记录开发时必须保留的项目架构边界与行为约束。使用方法见 [README](README.md) 和[使用指南](docs/usage.md)；实现细节见[开发说明](docs/development.md)，历史问题见[排障记录](docs/troubleshooting.md)。

## 项目入口与分层

- Python 3.11+、`src/` 布局、hatchling 构建；依赖及工具配置以 `pyproject.toml` 为准，开发环境由 `uv.lock` 复现。
- **Core / SDK 优先**：`bili_dl.BiliClient`（`client.py`）是统一业务门面，编排 `core/`、`auth/`、`targets/`、`media/`、`content/`。
- **独立平级前端**：`cli/`（Click + Rich / `--json`）、`tui/`（Textual 全屏响应式工作台）与 `web/`（Starlette + Uvicorn 极薄本地 Web 界面，零前端构建链，含可选 Windows WebView2 桌面壳 `web/desktop.py`）均为只消费公开 SDK 接口的薄前端，彼此不耦合；`tui/` 与 `web/` 在 CLI 入口惰性导入，CLI 快捷命令与 SDK 不加载二者。
- `tests/test_architecture_guard.py` 通过 AST 静态强制守卫：Core/领域层严禁导入 UI/CLI/Web 依赖（`click`/`rich`/`textual`/`prompt_toolkit`/`questionary`/`qrcode`/`starlette`/`uvicorn`/`webview`/`bili_dl.cli`/`bili_dl.tui`/`bili_dl.web`），`yt_dlp` 与 `imageio_ffmpeg` 仅允许在 `media/` 中惰性导入；前端仅能经 `BiliClient` 门面消费业务服务。

## 工程红线与门禁

- **先对齐再动手**：新增子系统、跨层改动或较大重构前，先明确边界、复用点与取舍并对齐方案，不急着堆代码。
- **根因优先与演进复利**：修 Bug 或重构前先追问「为什么当前设计会允许这个问题存在」，优先修复根因模型与抽象边界，拒绝用局部兜底、兼容壳或把运行期诊断塞进外部导出 Schema 来打补丁；每次改动都须让后续扩展（新内容域、新前端）复用同一模式、零特例，而不是累加分散复杂度。
- **零历史包袱原则**：不为不存在的旧调用方保留双轨过渡层或平行旧入口；当旧接口破坏对称性与类型安全时，优先对齐业界最佳实践一次性收口，保持整套 SDK 像一个模子刻出来的一样一致。
- **领域模型与导出 Schema 分离**：内存领域值对象（`VideoMeta`/`VideoInspection`/`VideoDigest`/`VideoList`，全部 `frozen=True`）与外部导出格式（Markdown/JSON Schema）职责严格分离，运行期非致命诊断统一走 `.warnings: tuple[WarningInfo, ...]`、`TaskResult.warnings` 与 `EventSink`，绝不污染导出 Schema。
- **Core 唯一事实源**：跨前端（CLI/TUI/Web/桌面壳）共享的输入校验、输入解析与分类（`targets.parse_user_input` / Web `POST /api/classify`）、短链判定、请求装配（`core/requests.py::RequestDefaults`）、状态归约、序列化、默认上限与请求派发一律下沉 Core SDK，禁止前端各自复制判断、手写正则或直接构造 `*Request(`；跨领域横切原语（如 `core/http.py::unwrap_api_data`/`host_matches_domain`/`is_bili_domain`、`core/wbi.py::WbiSigner.get_signed_json`、`core/events.py::WarningCollector`/`sleep_or_cancel`/`STAGE_LABELS`、`core/fs.py::staging_dir(on_warning=...)`/`atomic_publish(cancel=...)`）一律直接复用，禁止在领域层或前端复制平行 helper。
- **顺应框架原生机制**：Starlette 使用原生 `exception_handlers` 与纯 ASGI 中间件（禁止 `BaseHTTPMiddleware`）；Textual 配色走 `Theme.variables`，样式做精确覆写（禁止 `*` 通配符覆写 `scrollbar-size`，且 Textual 的单边 `margin-*` 会重置四边，组合类必须用原子 `margin`）；Windows 便携包与 WebView2/.NET 依赖走微软官方原生配置（`bili-dl.exe.config`），不以未文档化环境变量或外围补丁掩盖根因。
- **扁平、清晰、可审计**：拒绝巨型嵌套闭包工厂、用自然语言/异常文案做分支判断、以及运行时 `assert` 替代类型安全构造；错误与限流状态一律用结构化字段/错误码表达。
- **克制膨胀、即刻清理与提交前自审**：不造平行轮子，改动落地时同步删除被替代的旧代码、僵尸参数与冗余辅助函数；每批改动跑绿测试后须自查 `git diff`，清理补丁式标志位与重复代码，让后续迭代更轻松而非更沉重。
- **自动化门禁强制生效**：`pyproject.toml` 启用 Ruff `C901`（`max-complexity = 18`），`tests/test_architecture_guard.py`（26 项守卫）强制校验分层依赖、前端禁直连底层 `*Service`、顶层 `bili_dl.__all__` 禁泄露 `*Service`、公开 SDK 契约与 `StrEnum` 快照、`BiliClient` 公开方法禁返裸 `dict`、公开领域值对象必须 `frozen=True` 且两段式构建产物与 `TaskResult` 统一暴露 `warnings`、前端禁直接构造 `*Request(`（统一经 `RequestDefaults`）、前端禁自造 `TaskBusyError` 单槽调度（统一消费 Core `TaskQueue`）、`src/` 禁运行时 `assert` 与 `# noqa: C901` 豁免、所有 `staging_dir()` / `atomic_publish()` 必须透传 `on_warning=` / `cancel=`、所有 `StageEvent` 字面量必须注册于 `STAGE_LABELS`、单函数嵌套定义上限（`<= 4`）、前端禁写 `"b23.tv"` 字符串比较、`web/` 禁 `BaseHTTPMiddleware`、`tui/styles.tcss` 禁 `*` 覆写 `scrollbar-size`、`media/` 禁 Hook `yt_dlp` 内部提取器、`src/` 禁异常文本 `in str(exc)` 分支、以及 WBI 接口统一走 `get_signed_json()`。

## 架构与关键行为

### SDK、事件与展示

- Core 全同步、线程安全（`BiliClient`/`BiliHttpClient`/`WbiSigner` 内置轻量 `RLock`）、无全局可变状态：查询/内存构建型方法（`resolve_video`/`list_subtitles`/`inspect_video`/`build_digest`→`VideoDigest`/`fetch_list`→`VideoList`）抛 `BiliError` 并通过不可变领域值对象承载 `.warnings`；执行/落盘型方法（`download_*`/`save_digest`/`save_list`/`export_list`/`run`/`run_batch`）返回类型化 `TaskResult`/`BatchResult`，配合 `CancelToken` 与 `EventSink` 直接运行在异步 TUI/GUI 工作线程。
- **Core 统一任务调度（`core/queue.py::TaskQueue`）**：通过 `TaskExecutor` Protocol（`BiliClient` 天然结构匹配，零循环依赖）统一 Web、TUI 与 SDK 的任务排队与取消；单下（`submit`）与批量（`submit_many` + `group_id`）走同一执行通道，公开端默认严格 `max_workers=1`（FIFO 串行防风控），Core 与 `BiliClient.run_batch(..., max_workers=1)` / `create_queue(max_workers=...)` 一等保留并发扩展能力与按 `task_id` 隔离事件。Web 预览型请求（`/api/resolve`、`/api/digest/preview`、`/api/tasks/list`）与下载队列分离，互不阻塞。
- CLI 人类消息发到 stderr，帮助、版本、`config show/path` 和 `--json` NDJSON 事件流发到 stdout；遵循 `--no-color`、`NO_COLOR`、`TERM=dumb`。
- 规范子命令树：`download` / `comments` / `info` / `cover` / `digest` / `list` / `web` / `auth (login|status|logout)` / `config (init|show|path)` / `tui`；同时通过 `DefaultDownloadGroup` 支持 `bili-dl <URL>` / `bili-dl -a/-v/-s <URL>` 快捷直达。无参数且 stdin 为 TTY 时打开全屏 Textual 交互工作台，不预先探测网络、登录或媒体工具；非 TTY 或 `TERM=dumb` 直接报用法错误（退出码 `2`）。
- 退出码契约：`0` 成功/跳过、`1` 失败或 `PARTIAL` 部分完成、`2` 参数/配置错误、`3` 未登录或会话失效、`130` 取消。

### 媒体与文件

- 普通 UGC 音视频下载走原生直线主链路：`media/playurl.py`（WBI 签名 `/x/player/wbi/playurl` + 画质/编码选流 + `media/cdn.py::rank_stream_urls()` 官方候选流排序）→ `media/stream.py`（无 Cookie `http.public()` 流式下载、单流级节点故障转移与 `Range` 断点续传）→ `media/postprocess.py` + `media/ffmpeg.py::mux_dash_streams()` 单遍无损封装与封面惰性缓存（20 MiB 流式截断，视+音+封面+元数据一次落盘，FLAC 源头 `-use_editlist 0`；`mode=ALL` 直接复用 staging 原始音频流封装 `.m4a`）。`media/ytdlp_adapter.py` 严禁 Hook `yt-dlp` 内部提取器，仅作为 `--format` 自定义选择器、本地测试直链及非标准 DASH 流告警回退的纯公开 API 兼容层（登录凭证纯内存桥接 `ydl.cookiejar`，磁盘不写 Netscape 文件）；项目仅支持普通投稿视频（BV/AV），明确不支持番剧/影视（OGV）与付费课程。
- 所有写入（媒体、字幕、评论）先落同卷隔离 `staging_dir`，全部校验完成后经 `atomic_publish` 原子替换；默认冲突策略为 `skip`（支持 `overwrite`/`rename`），后处理失败返回 `TaskStatus.PARTIAL` 而非 `SUCCEEDED`。
- FFmpeg 由 `media/ffmpeg.py::find_ffmpeg()` 惰性解析：`IMAGEIO_FFMPEG_EXE`（须通过 `-version` 校验）优先，其次冻结便携包 `_internal/bin/ffmpeg.exe`、imageio-ffmpeg 包内/Conda/PATH，并在无内置二进制平台（如 Termux / Alpine）自动回退 `shutil.which("ffmpeg")`；同一路径同时传给 `yt-dlp` 的 `ffmpeg_location` 和项目音频处理。捕获 FFmpeg 诊断固定 UTF-8 + `errors="replace"`，Windows 统一传 `CREATE_NO_WINDOW`、`stdin=DEVNULL` 与 `-nostdin`。
- 音频提取（`extract_audio_single_pass`）与音频修复（`repair_audio_container`）均显式 `-f mp4 -movflags +faststart`，避免 `.m4a` 选中不支持 FLAC/E-AC-3 的 iPod 封装器；`media/isobmff.py` 通过有边界 ISO BMFF box 解析仅对 `fLaC` 设 `-use_editlist 0`，保留 AAC 编码延迟处理。
- 含 FLAC 的合并视频经 `repair_flac_video_container()` 以 `-ignore_editlist 1` + `-movflags +faststart+negative_cts_offsets` 恢复被编辑列表隐藏的尾包，保留视频呈现时间线；失败保留视频，不提取不完整音轨。下载 MP4/M4A 时默认经无 Cookie `http.public()` 惰性缓存封面并以 `attached_pic` 与容器元数据一并写入（WebP 自动转单帧 JPEG；失败软降级告警，随 `--no-metadata` 统一关闭）。
- 字幕经 `WbiSigner` 签名请求 `/x/player/wbi/v2`，支持默认首轨、按语言偏好选轨或全轨导出；CDN 与短链请求使用 cookie-less `http.public()`。SRT 固定 UTF-8 BOM + CRLF，测试验证原始字节。
- 评论保留去重、上限、归属校验与完整性语义；`hot` 失败不重放；`lean` 与 `full` 均剥离内嵌回复预览；流式写入 staging 后原子发布，取消或失败保留旧文件。
- 摘要服务（`content/digest.py`、`bili-dl digest`）将视频元数据、`MM:SS` 字幕与按 `CommentDepth`（`none`/`brief`/`standard`/`deep`）有界采样的高赞评论/楼中楼汇总为单文件极简结构化 `.md`（默认，单后缀）或标准缩进 JSON（`--format json`，`schema_version: 1`；支持 `--stdout` 管道输出，与 `--json` 事件流互斥），绝不做无上限全量拉取。
- 批量清单服务（`targets/lists.py`、`content/lists.py`、`bili-dl list`）将合集、系列、收藏夹与 UP 主投稿按有界分页（默认 `100`，上限 `1000`）导出为带 `#` 注释元信息的 UTF-8 `.txt` 批量清单（失效或非视频条目自动注释跳过），直接兼容 `read_batch_file()` 与各命令 `--batch` 及 `--stdout` 管道，绝不隐式展开主链路单视频命令。

### 认证、传输与配置

- 用户侧以扫码登录 + 每日自动续期为唯一主路径；SDK 侧采用 `Credential` + `SessionStore` Protocol（默认 `FileSessionStore` 存于与 `config.toml` 分离的本机状态目录 `default_session_dir()`，落盘单一原子 `session.json`（schema v2：Windows 当前用户原生 DPAPI 加密封装，POSIX 目录 `0o700` + 文件/锁 `0o600`）+ `.session.lock` 跨进程锁；支持 `MemorySessionStore` 内存注入）。退出登录（`logout`）先尽力调用 B 站 `passport.bilibili.com/login/exit/v2` 吊销远端会话再清除本地文件（断网或文件损坏均不阻塞清除）。
- `is_bili_domain()` 严格匹配 `bilibili.com` 及其子域；`Credential.__repr__` 与异常消息永不暴露凭证、续期 token、签名 URL 或响应正文。
- 全部 B 站认证、内容 API、CDN 与 `yt-dlp` 均始终强制启用系统 TLS 校验（全栈无 `--insecure` / `nocheckcertificate` 绕过开关）；HTTP 请求统一经 `core/http.py::BiliHttpClient`（基于 `httpx[socks]` + `ssl.create_default_context()`），支持 HTTP/HTTPS/SOCKS5/5h，`proxy=""` 显式设 `trust_env=False` 直连且传给 `yt-dlp`。
- 续期事务沿用四步原子状态机（先补完 `pending_confirm_token` → UTC 日限频检查 → `correspond` RSA-OAEP + `refresh` → `nav` 强校验 → 落盘新会话+待确认旧凭证 → `confirm` → 清除待确认）；锁竞争或网络失败降级告警，不阻断已有有效会话。`auth status` 严格只读。
- 配置采用带版本号（`version = 1`）的分组 `config.toml` 与 `platformdirs` 跨平台路径，统一展开 `~` 与环境变量；加载严格校验类型并捕获 `TOMLDecodeError`/`OSError`，导出默认不覆盖已有文件且剥离代理认证信息。

## 开发与验证

所有项目开发工具通过 `uv run` 使用，不向全局 Python 环境安装项目工具：

```bash
uv sync
uv run ruff check src tests scripts packaging
uv run ruff format --check src tests scripts packaging
uv run mypy src/bili_dl
uv run pytest
```

- 依赖变更同步 `pyproject.toml` 与 `uv.lock`；开发依赖放 dev 组。
- `tests/conftest.py` 自动隔离 `APPDATA` / `XDG_*` / `platformdirs` 与代理环境变量，确保单测绝不读取宿主真实配置。
- 协议测试优先使用 `httpx.MockTransport` 注入；真实媒体集成测试通过 `uv run pytest -m media` 验证真实进程内 `yt-dlp` 与内置 FFmpeg。对外 README 示例与日常实测统一使用 `https://www.bilibili.com/video/BV1ra411d7xU/`。
- CI 门禁包含 `uv lock --check` 与覆盖率检查 `uv run coverage run -m pytest -q`、`uv run coverage report --include="src/bili_dl/*" --fail-under=80`；发版前可在本地运行 `uv run python scripts/live_smoke.py` 对 `BV1ra411d7xU` 做只读真网协议冒烟。
- Python 文件遵循 `.gitattributes` 的 LF 约定。临时脚本放 `tmp/`，实测报告放 `output/`，二者均不入发布包。

## 发布流程

涉及提交、推送、标签和外部发布的步骤须有对应授权。前一步检查未通过，不进入后一步。

1. 日常用户可见变化写到 `CHANGELOG.md` 的 `[Unreleased]`。发版时只在 `src/bili_dl/__init__.py` 手填包版本，再运行 `uv run python scripts/release.py prepare` 与 `check`。
2. 运行全量 lint、格式、mypy、pytest 与覆盖率检查。
3. `uv build` 后检查当前版本的 wheel / sdist、`twine check` 及隔离安装验证；确保 `session.json`、`.session.lock`、Cookie、`.env*`、临时目录不得入包。
4. 提交后推 `main` 等 CI 全绿，再打带注释标签 `git tag -a vX.Y.Z -m "Release"` 并推送触发 Publish 工作流。

本文件不写入 wheel / sdist；用户与开发文档随 `docs/` 进入 sdist。发布工作流以 `.github/workflows/publish.yml` 为准。
