# AGENTS.md — bili-dl 项目约定

本文件是每次新会话或上下文压缩后的**最高优先级心智对齐入口**。默认只需先读本文件掌握架构边界与工程红线，涉及具体子域时再按下方索引**按需渐进加载**，避免盲目全量读档。

## 按需查阅索引（Progressive Disclosure）

| 涉及任务 | 按需读取 |
| --- | --- |
| CLI 命令、配置项、前后端功能与用户行为 | [docs/usage.md](docs/usage.md) · [README.md](README.md) |
| 分层细节、认证事务、媒体引擎与封装参数 | [docs/development.md](docs/development.md) |
| 历史根因、FLAC editlist、Windows CFA、云机房 412 等边界 | [docs/troubleshooting.md](docs/troubleshooting.md) |
| 媒体工具与 LGPL / GPL 许可证边界 | [docs/third-party.md](docs/third-party.md) |
| 本地凭证安全模型与漏洞披露流程 | [SECURITY.md](SECURITY.md) |
| 面向外部 AI Agent 的 CLI 技能契约 | [skills/bili-dl/SKILL.md](skills/bili-dl/SKILL.md) |
| 26 项 AST 架构守卫、SDK 契约快照与跨层接缝测试 | [tests/test_architecture_guard.py](tests/test_architecture_guard.py) · [tests/test_seams.py](tests/test_seams.py) |
| CI、原子发布流水线、版本脚本与 Windows 便携包构建 | [.github/workflows/ci.yml](.github/workflows/ci.yml) · [.github/workflows/publish.yml](.github/workflows/publish.yml) · [scripts/release.py](scripts/release.py) · [scripts/live_smoke.py](scripts/live_smoke.py) · [packaging/build_windows.py](packaging/build_windows.py) |

## 项目入口与分层

- Python 3.11+、`src/` 布局、hatchling 构建；依赖与工具配置以 `pyproject.toml` 为准，开发环境由 `uv.lock` 复现。
- **Core / SDK 优先**：`bili_dl.BiliClient`（`client.py`）是统一业务门面，编排 `core/`、`auth/`、`targets/`、`media/`、`content/`。
- **独立平级前端**：`cli/`（Click + Rich / `--json`）、`tui/`（Textual 全屏响应式工作台）与 `web/`（Starlette + Uvicorn 零前端构建链本地 Web 界面，含可选 Windows WebView2 桌面壳 `web/desktop.py`）均为只消费公开 SDK 接口的薄前端，彼此不耦合；`tui/` 与 `web/` 在 CLI 入口惰性导入，CLI 快捷命令与 SDK 不加载二者。
- `tests/test_architecture_guard.py` 通过 AST 强制守卫：Core/领域层严禁导入 UI/CLI/Web 依赖（`click`/`rich`/`textual`/`prompt_toolkit`/`questionary`/`qrcode`/`starlette`/`uvicorn`/`webview`/`bili_dl.cli`/`bili_dl.tui`/`bili_dl.web`），`yt_dlp` 与 `imageio_ffmpeg` 仅允许在 `media/` 中惰性导入；前端仅能经 `BiliClient` 门面消费业务服务。

## 工程红线与自动化门禁

- **先对齐再动手**：新增子系统、跨层改动或较大重构前，先明确边界、复用点与取舍并对齐方案，不急着堆代码。
- **根因优先与演进复利**：修 Bug 或重构前先追问「为什么当前设计会允许这个问题存在」，优先修复根因模型与抽象边界，拒绝用局部兜底、兼容壳或把运行期诊断塞进外部导出 Schema 来打补丁；每次改动都须让后续扩展复用同一模式、零特例。
- **解析一次、生命周期对称、默认有界**：入口只解析一次产出强类型不可变值对象（如 `targets/query.py::parse_user_input` → `ClassifiedInput`、`targets/resolver.py::parse_batch_manifest` → `BatchManifest`），下游严禁二次解析原始字符串；开启的线程/订阅/句柄/锁须有对称且幂等的关闭路径；一切外部流与内存集合必须默认有界（网络流在读入内存前流式截断，如封面 `max_bytes=20MiB`，队列/缓存/评论/检索设上限）。
- **领域模型与导出 Schema 分离**：内存领域值对象（`VideoMeta`/`VideoInspection`/`VideoDigest`/`SearchResult`/`QueryScope`/`BatchManifest`，全部 `frozen=True`）与外部导出格式（Markdown/JSON Schema）严格分离，非致命诊断统一走 `.warnings: tuple[WarningInfo, ...]`、`TaskResult.warnings` 与 `EventSink`，绝不污染导出 Schema。
- **Core 唯一事实源**：跨前端共享的输入校验与解析（`targets/query.py::parse_user_input` / Web `POST /api/classify`）、短链判定、三桶目录与 `# @dir:` 子目录解析（`core/config.py::AppConfig.resolve_dir()`）、请求装配（`core/requests.py::RequestDefaults`）、任务调度（`core/queue.py::TaskQueue`）、默认上限与派发一律下沉 Core SDK，禁止前端各自复制；跨领域横切原语（`core/http.py::unwrap_api_data`/`host_matches_domain`/`is_bili_domain`/`ensure_device_cookies`、`core/wbi.py::WbiSigner.get_signed_json`、`core/events.py::WarningCollector`/`sleep_or_cancel`/`STAGE_LABELS`、`core/fs.py::staging_dir(on_warning=...)`/`atomic_publish(cancel=...)`）一律直接复用。
- **顺应框架原生机制**：Starlette 使用原生 `exception_handlers` 与纯 ASGI 中间件（禁 `BaseHTTPMiddleware`）；Textual 配色走 `Theme.variables`，精确覆写样式（禁 `*` 覆写 `scrollbar-size`，组合类用原子 `margin`）；Windows 便携包 .NET/WebView2 MOTW 问题走微软原生 `bili-dl.exe.config`。
- **克制膨胀、即刻清理与提交前自审**：不造平行轮子，改动落地时同步删除被替代的旧代码、僵尸参数与冗余辅助函数；每批改动跑绿测试后须自查 `git diff`，清理补丁式标志位与重复代码；跨层 Bug 回归至少补一条串接上下游的接缝测试（`tests/test_seams.py`）。
- **自动化门禁（26 项）**：`pyproject.toml` 启用 Ruff `C901`（`max-complexity = 18`），`tests/test_architecture_guard.py` 强制校验分层依赖、前端禁直连底层 `*Service`、顶层 `bili_dl.__all__` 禁泄露 `*Service`、公开 SDK 契约与 `StrEnum` 快照、`BiliClient` 公开方法禁返裸 `dict`、公开领域值对象 `frozen=True` 且暴露 `warnings`、前端禁直接构造 `*Request(`、前端禁自造 `TaskBusyError` 单槽调度、`src/` 禁运行时 `assert` 与 `# noqa: C901` 豁免、所有 `staging_dir()` / `atomic_publish()` 透传 `on_warning=` / `cancel=`、所有 `StageEvent` 字面量注册于 `STAGE_LABELS`、单函数嵌套定义 `<= 4`、前端禁手写 `"b23.tv"` 比较、`web/` 禁 `BaseHTTPMiddleware`、`tui/styles.tcss` 禁 `*` 覆写 `scrollbar-size`、`media/` 禁 Hook `yt_dlp` 内部提取器、`src/` 禁异常文本 `in str(exc)` 分支、WBI 接口统一走 `get_signed_json()`。

## 刻意不做与防倒退边界（勿“好心优化”破坏）

以下设计均经过实测或产品定位权衡，新会话**不得擅自推翻**：

- **产品范围严格限定 UGC（BV/AV）**：明确不支持番剧/影视（OGV）、付费课程、弹幕导出与非 B 站平台；`/bangumi/` 链接应直接报 `UnsupportedTargetError`。
- **本地 Web 会话边界**：`launch_token` 保持**进程生命周期内可复用**且不设短 Session TTL（桌面与 CLI 用户会从终端反复点击 `/?token=...` 或长时间后台挂起 `bili-dl.exe`，改为一次性消费或短 TTL 会直接破坏正常体验；进程退出即自动销毁全部随机令牌与内存会话）。
- **媒体流重定向不设私有 IP 黑名单**：`core/http.py::stream_get()` 消费经 TLS 校验的官方 `playurl` 并走无 Cookie `http.public()`，不做 DNS 私有/保留 IP 拦截，避免误杀透明代理、Clash Fake-IP（`198.18.0.0/15`）或校园网边缘缓存用户。
- **不在免费云 CI 跑 B 站定时真网探针**：GitHub Actions（Azure 机房 IP）实测访问 `/x/web-interface/view` 即被 B 站 WAF 返回 `HTTP 412`，真网只读探针统一在本机宽带运行 `uv run python scripts/live_smoke.py`。
- **克制架构与打包边界**：不引入 Node/React/Vitest 前端构建链；不做激进多线程分片下载；公开前端任务队列默认 `max_workers=1`（FIFO 防风控，Core/SDK 保留并发能力）；`2.x` 保持单包开箱全功能（不拆 `[tui]`/`[web]` 可选依赖）；不为了压文件行数硬拆已满足 `C901 <= 18` 的 `web/app.py`、`content/digest.py`、`tui/app.py`。

## 架构与关键行为摘要

### SDK、任务调度与展示

- Core 全同步、线程安全（`BiliClient`/`BiliHttpClient`/`WbiSigner` 内置轻量 `RLock`）、无全局可变状态：查询/内存构建型方法（`resolve_video`/`list_subtitles`/`inspect_video`/`build_digest`→`VideoDigest`/`search`→`SearchResult`）抛 `BiliError`；执行/落盘型方法返回类型化 `TaskResult`/`BatchResult`，配合 `CancelToken` 与 `EventSink` 运行在异步 TUI/GUI 工作线程。
- **Core 统一任务调度（`core/queue.py::TaskQueue`）**：通过 `TaskExecutor` Protocol（`BiliClient` 结构匹配，零循环依赖）统一 Web、TUI 与 SDK 的单条/批量排队与取消；公开端默认 `max_workers=1`，Core 与 `BiliClient.run_batch(..., max_workers=...)` / `create_queue(max_workers=...)` 保留并发扩展能力与 `task_id` 事件隔离；Web 预览与搜索端点和下载队列分离互不阻塞。
- CLI 人类消息发 stderr，帮助、版本、`config show/path`、`--stdout`、`--manifest`、`info`、`search` 列表与 `--json`（只读/无状态查询发单 JSON 对象，落盘/登录任务发 NDJSON 事件流）发 stdout；规范子命令树：`download` / `comments` / `info` / `cover` / `digest` / `search`（支持 `--save` 落默认 `bili_docs`）/ `web` / `auth (login|qr-init [--qr-image PATH]|qr-complete KEY [--wait SEC]|status|logout)` / `config (init|show|path)` / `tui`（另经 `DefaultDownloadGroup` 支持 `bili-dl <URL>` / `-a/-v/-s`）。无参数且 TTY 启动 TUI（零启动网络/工具探测）；非 TTY 或 `TERM=dumb` 报用法错误（退出码 `2`）。
- 退出码契约：`0` 成功/跳过、`1` 失败或 `PARTIAL`、`2` 参数/配置错误、`3` 未登录或会话失效、`130` 取消。

### 媒体、内容与文件

- 原生 UGC 直线主链路：`media/playurl.py`（WBI `/x/player/wbi/playurl` + 画质/编码选流 + `media/cdn.py::rank_stream_urls()`）→ `media/stream.py`（无 Cookie `http.public()` 流式下载、单流故障转移、慢节点切换与 `Range` 续传）→ `media/postprocess.py` + `media/ffmpeg.py::mux_dash_streams()`（封面 20 MiB 流式惰性缓存、视+音+封面+元数据单遍无损封装，FLAC 源头 `-use_editlist 0`；`mode=ALL` 直接复用 staging 原始音频流）。`media/ytdlp_adapter.py` 严禁 Hook 内部提取器，仅作 `--format`、本地测试直链与非标准流告警回退的纯公开 API 兼容层（纯内存 `ydl.cookiejar`，不写 Netscape 文件）。
- 所有落盘先写同卷隔离 `staging_dir(..., on_warning=...)`，校验通过后经 `atomic_publish(..., cancel=...)` 原子替换；默认冲突策略 `skip`（支持 `overwrite`/`rename`），后处理失败返回 `TaskStatus.PARTIAL`。
- FFmpeg 由 `media/ffmpeg.py::find_ffmpeg()` 惰性解析（`IMAGEIO_FFMPEG_EXE` 优先 → 便携包 `_internal/bin/ffmpeg.exe` → `imageio-ffmpeg` → `shutil.which("ffmpeg")`），诊断固定 UTF-8 + `errors="replace"`，Windows 统一 `CREATE_NO_WINDOW`、`stdin=DEVNULL`、`-nostdin`。音频封装显式 `-f mp4 -movflags +faststart`，`media/isobmff.py` 仅对 `fLaC` 设 `-use_editlist 0`；兼容层含 FLAC 视频经 `repair_flac_video_container()` 恢复尾包。
- **三桶存储与 `# @dir:` 子目录归档**：`AppConfig.resolve_dir(StorageBucket.{VIDEO,AUDIO,DOC}, override=..., subdir=...)` 统一路由三桶默认目录（`bili_videos` 放视频/字幕/封面、`bili_audio` 放独立 `.m4a`、`bili_docs` 放视频文稿/评论 JSON/批量清单 `.txt`），Web/TUI 偏好设置将三目录独立分开；容器类清单自动写 `# @dir: <title>`（经 `sanitize_segment()` 清洗防穿越，对称作用于三桶，CLI 批量加 `--flat` 忽略）。
- 字幕经 WBI `/x/player/wbi/v2` 与 cookie-less CDN 导出固定 UTF-8 BOM + CRLF SRT；评论支持去重、上限、`hot` 禁重放与原子流式落盘到 `bili_docs`；视频文稿（`content/digest.py`，CLI/SDK 保持 `digest`）产出极简 `.md` 或缩进 JSON（`schema_version: 1`，支持 `--stdout`）；统一检索引擎（`targets/query.py` + `content/search.py`，取代旧 `list`）覆盖全站视频/UP 主（内存注水 `buvid3`/`buvid4`/`b_nut` + `v_voucher` 拦截）、UP 合集总览、合集（含 `lists?sid=`）、系列、收藏夹与稍后再看，支持 `.to_manifest()` 兼容 `--batch`。

### 认证、传输与配置

- 无状态两段式扫码登录（纯不可变 `QrSession` + `start_qr_login()` / `complete_qr_login()`，交互式 `login_qr()` 直接由二者组合）+ 每日四步原子续期状态机（补完 `pending_confirm_token` → UTC 日限频 → RSA-OAEP `correspond` + `refresh` → `nav` 强校验 → 落盘新会话+待确认旧凭证 → `confirm` → 清除待确认）；`auth status` 严格只读；`logout` 先尽力调用 `passport.bilibili.com/login/exit/v2` 吊销远端会话再清本地。
- `Credential` + `SessionStore` Protocol：默认 `FileSessionStore` 存于与 `config.toml` 分离的状态目录 `default_session_dir()`，单一 `session.json`（schema v2：Windows 原生 DPAPI 加密，POSIX 目录 `0o700` + 文件/锁 `0o600`）+ `.session.lock`；凭证/token/签名 URL 永不泄露到 `__repr__` 与报错。
- 全栈强制系统 TLS 校验（无跳过开关），HTTP 统一走 `core/http.py::BiliHttpClient`（`httpx[socks]`），`proxy=""` 显式 `trust_env=False` 直连；`is_bili_domain()` 严格匹配 `bilibili.com` 及其子域；配置采用 `version = 1` 分组 `config.toml` + `platformdirs`，导出不覆盖已有文件并剥离代理认证信息。

## 开发与验证

所有开发工具通过 `uv run` 使用，不向全局 Python 安装项目工具：

```bash
uv sync
uv lock --check
uv run ruff check src tests scripts packaging
uv run ruff format --check src tests scripts packaging
uv run mypy --platform linux src/bili_dl
uv run mypy --platform win32 src/bili_dl
uv run coverage run -m pytest --strict-markers -q
uv run coverage report --include="src/bili_dl/*" --fail-under=80
```

- 依赖变更同步 `pyproject.toml` 与 `uv.lock`；`.github/workflows/ci.yml` 全矩阵统一使用 `uv sync --locked` 与 `--fail-under=80`。
- `tests/conftest.py` 自动隔离 `APPDATA` / `XDG_*` / `platformdirs` 与代理环境变量；协议单测优先 `httpx.MockTransport`；真实媒体集成测试运行 `uv run pytest -m media`；对外示例与日常实测统一使用 `https://www.bilibili.com/video/BV1ra411d7xU/`。
- Python 文件遵循 `.gitattributes` 的 LF 约定；临时脚本放 `tmp/`、实测报告放 `output/`，二者均不入发布包。

## 稳定期版本纪律与发布流程

涉及提交、推送、标签和外部发布的步骤须有对应授权。前一步检查未通过，不进入后一步。

- **版本纪律（自 `v2.0.0` `Production/Stable` 起）**：
  - `2.0.x`（Patch）：仅限 Bugfix、B 站协议适配、内部重构与工程/文档优化，**严守 `tests/test_architecture_guard.py` 公开 SDK 契约快照，零破坏性变更**；
  - `2.1.0+`（Minor）：向后兼容的新功能与新选项（契约只增不减）；
  - `3.0.0`（Major）：仅当确需破坏性变更公开 SDK/CLI 契约时升级。
- **提交与发版解耦**：日常改动先攒在 `main` 与 `CHANGELOG.md` 的 `[Unreleased]`，不因小修频繁打 tag。
- **便携包 FFmpeg 长期源**：`packaging/build_windows.py` 优先从本仓库非 Latest 长期归档 Release（`deps-ffmpeg-8.1`，tag 严禁以 `v` 开头且必须 `--latest=false`）拉取固定 SHA-256 的纯 LGPL FFmpeg 并回退 BtbN 上游。
- **发版步骤**：
  1. 仅在 `src/bili_dl/__init__.py` 更新版本号，运行 `uv run python scripts/release.py prepare`、`check` 与 `uv lock --check`。
  2. 运行全量 lint、格式、双平台 mypy、pytest + 80% 覆盖率，并在本机宽带运行 `uv run python scripts/live_smoke.py` 及 5 分钟真机冒烟。
  3. `uv build` 检查当前版本的 wheel / sdist、`twine check` 与隔离安装验证，确保 `session.json`、`.session.lock`、Cookie、`.env*`、临时目录与 `AGENTS.md` 不入包。
  4. 提交并推送 `main` 等 CI 全绿，再打带注释标签 `git tag -a vX.Y.Z -m "Release vX.Y.Z"` 并推送触发 `.github/workflows/publish.yml`（先并行 `build-dist` + `build-windows` 均绿灯，再顺序执行 `publish` → `release`）。

本文件不写入 wheel / sdist；用户与开发文档随 `docs/` 进入 sdist。
