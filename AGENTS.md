# AGENTS.md — bili-dl 工程宪法与心智入口

本文件是 `bili-dl` 的常驻精简规则入口：只记录**作者工程品味、核心架构不变量、刻意不做的边界、高频命令与文档路由**，微观实现细节一律按索引**按需渐进加载**，避免先验噪音稀释判断力。

## 协作方式与工程品味（最高优先级）

以 **因果 · 清晰 · 一致 · 克制 · 安全 · 可逆 · 可审计** 为工程底色：

- **因果优先、自主推进**：区分观测事实、解释与已确认根因，先追问「为什么当前设计会允许这个问题存在」，让干预作用于成因并用结果检验；目标内必要的检查、可逆修改与验证持续完成，不反复打断确认。仅在存在真实产品取舍、扩大范围、不可逆操作，或 Git 写动作（`commit` / `push` / `merge` / `stash` / 改写历史 / 打 tag / 发版）时取得授权（改文件 ≠ 授权提交；绝不暂存或丢弃无关工作；未明确授权禁止强推，获授权时用 `--force-with-lease`）。
- **精品克制、零兼容包袱**：用最小充分复杂度解决问题，不为预想的未来过度抽象，也绝不为省事或“向后兼容”保留平行轮子、兼容壳、补丁标志位或跨前端复制粘贴；落地时同步清理改动范围内的死代码、废弃参数与旧命名。
- **独立思考、拒绝教条**：参考外部审阅或业界规范时，结合本项目定位（终端产品 + B 站协议适配 + 附带 Python SDK）独立裁决，不被底层大厂库教条牵着走（如教条 SemVer 2.0.0、为了压行数硬拆声明式 UI、或引入前端构建链）。
- **测试与门禁反自我放水（当自己的红队）**：
  - AST 架构守卫必须写通用语义约束，严禁“只匹配当前变量名/写法”的脆弱特判；
  - 协议与业务单测优先 `httpx.MockTransport` 与端到端跨层接缝测试（`tests/test_seams.py`），绝不靠过度 `FakeClient` 假绿；
  - 覆盖率以 **`--branch` 分支覆盖率**为准，高风险路径（安全校验、续期回滚、并发竞态、故障恢复）必须有真实分支验证；验证规模与改动相称，如实说明验证边界与残余限制，不虚构未执行的检查。
- **函数精悍、原子自洽交付**：控制函数长度与认知负荷（生产函数目标 `C901 <= 15`，硬门禁 `18` 零豁免），但克制不硬拆声明式 UI `compose()`；**一个逻辑改动的源码、测试、门禁快照与同步文档必须合入同一个原子 commit**（绝不把同一改动的文档拆成孤立二次提交）；改动后自审 `git diff`，交付先说结果，简洁交代改动、理由、验证与残余限制。
- **工作区与项目记忆纪律**：临时文件放 `tmp/`、实测产物放 `output/`（均不入包），只清理本任务创建且不再需要的临时文件，不例行清理无关缓存或他人文件；排障历史（现象、证据、根因与复测条件）记入 `docs/troubleshooting.md`，不把单次环境事故写成普遍规律；持续保持本文件简短精炼。

## 按需查阅索引（Progressive Disclosure）

| 涉及子域 | 按需读取 |
| --- | --- |
| CLI 命令、配置项、三桶目录与前后端行为 | [docs/usage.md](docs/usage.md) · [README.md](README.md) |
| 分层细节、认证续期、原生 DASH 媒体引擎、封装参数 | [docs/development.md](docs/development.md) |
| 排障与历史根因（FLAC editlist、Windows CFA、云机房 412） | [docs/troubleshooting.md](docs/troubleshooting.md) |
| 媒体工具与 LGPL / GPL 许可证边界 | [docs/third-party.md](docs/third-party.md) |
| 本地凭证安全模型（DPAPI / `0o600`）与漏洞披露 | [SECURITY.md](SECURITY.md) |
| 面向外部 AI Agent 的精简 `--help` 驱动技能契约 | [skills/bili-dl/SKILL.md](skills/bili-dl/SKILL.md) |
| 30 项 AST/静态门禁、SDK 契约快照与跨层接缝测试 | [tests/test_architecture_guard.py](tests/test_architecture_guard.py) · [tests/test_seams.py](tests/test_seams.py) |
| CI、原子发布、版本脚本、真网探针与便携包构建 | [.github/workflows/ci.yml](.github/workflows/ci.yml) · [.github/workflows/publish.yml](.github/workflows/publish.yml) · [scripts/release.py](scripts/release.py) · [scripts/live_smoke.py](scripts/live_smoke.py) · [packaging/build_windows.py](packaging/build_windows.py) |

## 架构边界与不变量

- **严格 4 层 DAG**（Python 3.11+、`src/` 布局、`uv.lock` 复现）：
  1. `core/`：异常、不可变模型、事件、`BiliHttpClient`、`WbiSigner`、`AppConfig`、`RequestDefaults`、`TaskQueue`、原子 `fs`、纯 `formatters`（零上层依赖）；
  2. 领域层：`auth/`、`targets/`、`media/`、`content/`（仅 `media/` 可惰性导入 `yt_dlp` / `imageio_ffmpeg`）；
  3. 统一门面：`bili_dl.BiliClient`（`client.py`，全同步、线程安全、无全局可变状态）；
  4. 三个独立平级薄前端：`cli/`、`tui/`、`web/`（含可选 Windows WebView2 桌面壳 `web/desktop.py`），彼此解耦，仅经 `BiliClient` 与 Core 原语工作；`tui/` 与 `web/` 在 CLI 入口惰性导入。
- **核心不变量**：
  - **解析一次**：入口只解析一次产出强类型不可变值对象（`ClassifiedInput`、`QueryScope`、`BatchManifest`、`QrSession`），下游严禁二次解析原始字符串；
  - **领域模型与导出 Schema 分离**：公开领域值对象全部 `frozen=True`，非致命诊断统一走 `.warnings` / `TaskResult.warnings` / `EventSink`，绝不污染 Markdown / JSON 导出 Schema；
  - **Core 唯一事实源**：跨前端共享的输入分类、三桶目录路由（`AppConfig.resolve_dir()` → `bili_{videos,audio,docs}` + `# @dir:`）、请求装配（`RequestDefaults`）、纯展示格式化（`core/formatters.py`）、任务排队（`TaskQueue`）、WBI 签名（`get_signed_json()`）、原子落盘（`staging_dir(on_warning=...)` + `atomic_publish(cancel=...)`）一律直接复用；
  - **安全与生命周期对称**：全栈强制系统 TLS 校验（无跳过开关），凭证/token/签名 URL 严禁进 `__repr__`、日志、报错或普通产物，仅 `bilibili.com` 及其子域带 Cookie（CDN/封面/字幕/短链走无 Cookie `http.public()`）；一切外部流与内存集合默认有界，开启的线程/订阅/句柄/锁须有对称幂等关闭路径；
  - **顺应框架原生机制**：Starlette 用原生 `exception_handlers` + 纯 ASGI 中间件（禁 `BaseHTTPMiddleware`）；Textual 配色走 `Theme.variables`（禁 `*` 覆写 `scrollbar-size`）；Windows 便携包 MOTW 问题走原生 `bili-dl.exe.config`。
- **CLI / 退出码契约**：人类消息发 stderr，结构化/管道输出发 stdout（只读查询发单 JSON 对象，任务/登录发 NDJSON 事件流）；无参数或 `tui` / `auth login` 统一经 `cli/context.py::is_interactive_tty()` 拒绝非 TTY 与 `TERM=dumb`（退出码 `2`），云端/无交互登录走无状态两段式 `auth qr-init` + `auth qr-complete`；退出码：`0` 成功/跳过、`1` 失败或 `PARTIAL`、`2` 用法/配置错、`3` 未登录/待确认/过期、`130` 取消。
- **30 项自动化门禁**：`pyproject.toml` 启用 Ruff `C901 <= 18`（零豁免），[tests/test_architecture_guard.py](tests/test_architecture_guard.py) 强制校验分层导入、通用 `*Service` / `.sign()` / 嵌套 `dict` 返回 / 异常文本别名分支 / `merge_overrides` 后禁读原始全局参数 / `conftest` 全量 `platformdirs` 隔离 / Web 禁裸 `bool(body.get(...))` 拦截、全量 SDK 签名与 50 个公开 dataclass 字段快照、以及 `web/static/*.js` API 路由/DOM ID 接缝一致性与零 DOM XSS 汇点。

## 刻意不做与防倒退边界（勿“好心优化”破坏）

- **范围严限 UGC（BV/AV）**：不支持番剧/影视（OGV）、付费课程、弹幕导出与非 B 站平台；`/bangumi/` 直接报 `UnsupportedTargetError`。
- **本地 Web 会话边界**：`launch_token` 保持**进程生命周期内可复用**且不设短 Session TTL（避免破坏终端反复点击或桌面壳长期挂起体验；进程退出即销毁全部令牌与内存会话）。
- **媒体流重定向不设私有 IP 黑名单**：`stream_get()` 消费 TLS 校验后的官方 `playurl` 并走无 Cookie `http.public()`，不拦截私有/保留 IP，避免误杀透明代理、Clash Fake-IP（`198.18.0.0/15`）或校园网边缘缓存。
- **不在免费云 CI 跑 B 站定时真网探针**：GitHub Actions（Azure 机房 IP）触发 B 站 WAF `HTTP 412`，真网只读探针统一在本机宽带跑 `uv run python scripts/live_smoke.py`。
- **克制依赖与结构**：不引入 Node/React/Vitest 前端构建链；不做激进多线程分片下载；公开前端任务队列默认 `max_workers=1`（FIFO 防风控，Core/SDK 保留并发能力）；`2.x` 保持单包开箱全功能（不拆 `[tui]`/`[web]`）；不为了压文件行数硬拆已满足复杂度的 `web/app.py`、`content/digest.py`、`tui/app.py`。

## 开发验证、EffVer 版本纪律与发版

所有项目工具统一通过 `uv run` 调用，不向全局 Python 安装项目依赖；Python 文件遵循 `.gitattributes` 的 LF 约定；日常实测与对外示例统一用 `https://www.bilibili.com/video/BV1ra411d7xU/`。

```bash
uv sync
uv lock --check
uv run ruff check src tests scripts packaging
uv run ruff format --check src tests scripts packaging
uv run mypy --platform linux src/bili_dl
uv run mypy --platform win32 src/bili_dl
uv run coverage run --branch -m pytest --strict-markers -q
uv run coverage report --include="src/bili_dl/*" --fail-under=80
```

- **版本纪律（标准 [EffVer](https://effver.org/) 预期升级成本三段式：`Macro.Meso.Micro`）**：
  - **Micro（`2.Y.Z`）— 零升级成本**：Bugfix、B 站协议/风控适配、文档文案、内部重构，以及**完全正交不破坏已有用法的新增选项/小功能**（现有用户与脚本零改造即可直接升级）；
  - **Meso（`2.Y.0`）— 低升级成本汇总窗口**：成组功能演进或克制的低迁移成本 Breaking Change（如变更异常类型/错误码/默认行为/删除旧项），须同步更新契约快照并在 `CHANGELOG.md` 标明 `### Breaking`；**攒车发版，不为单个小改动急着切版本**；
  - **Macro（`3.0.0`）— 高升级成本换代**：仅保留给真正的大架构重塑或高迁移成本换代。
- **提交、预演与发版解耦**：日常改动先攒在 `main` 与 `CHANGELOG.md` `[Unreleased]`；未发版实测推 `main` 后直接走 `uv tool install --force "git+https://github.com/Echoziness/bili-dl.git@main"`（零 PyPI 噪音）。便携包 FFmpeg 长期源托管在本仓库非 Latest Release `deps-ffmpeg-8.1`（tag 禁 `v` 开头且 `--latest=false`）。
- **发版顺序**（前一步未过不进下一步）：
  1. 仅改 `src/bili_dl/__init__.py` 版本号 → `uv run python scripts/release.py prepare` & `check` → `uv lock --check`；
  2. 跑通上方全量静态检查、双平台 mypy、分支覆盖率（>= 80%），并在本机宽带跑 `uv run python scripts/live_smoke.py`；
  3. `uv build` + `twine check` + 产物体检（严禁 `session.json`、`.session.lock`、`.env*`、`tmp/`、`AGENTS.md` 入包）；
  4. 推送 `main` 待 CI 全绿 → 推送注释标签 `git tag -a vX.Y.Z -m "Release vX.Y.Z"` 触发原子发布流水线（`build-dist` + `build-windows` 均绿后再顺序 `publish` → `release`）。

本文件不写入 wheel / sdist；用户与开发文档随 `docs/` 进入 sdist。
