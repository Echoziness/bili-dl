# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [EffVer](https://effver.org/) (Intended Effort Versioning, `Macro.Meso.Micro`):
`MICRO` (`X.Y.Z`) releases require zero upgrade effort (bug fixes, protocol adaptations, and orthogonal
non-breaking additions); `MESO` (`X.Y.0`) releases batch feature milestones and small, clearly documented
breaking adjustments; `MACRO` (`X.0.0`) releases are reserved for substantial high-effort transitions.

## [Unreleased]

### Breaking (CLI / SDK)

- **Unified argument/usage error taxonomy (`core/errors.py`)**:
  - Added `ErrorCode.USAGE_ERROR` (`"usage_error"`), `ErrorCode.INTERACTIVE_REQUIRED` (`"interactive_required"`), and `UsageError(BiliError)` (exported from `bili_dl`), separating caller argument/mode validation from TOML configuration errors (`ConfigError` / `ErrorCode.CONFIG_INVALID`).
  - Migrated non-config parameter/request/mode validations in `auth/qr.py`, `client.py`, `content/{search,digest}.py`, `core/queue.py`, `targets/resolver.py`, `web/{app,security}.py`, and `cli/` from `ConfigError(CONFIG_INVALID)` to `UsageError(USAGE_ERROR)` / `ErrorCode.INTERACTIVE_REQUIRED`.
  - Migrated missing `pywebview` in `web/desktop.py` to `DependencyMissingError` (`ErrorCode.DEPENDENCY_MISSING`) and local server startup timeout to `NetworkError` (`ErrorCode.NETWORK_ERROR`).

### Changed

- **Consistent single-line CLI `--json` output channel (`cli/`)**:
  - Tightened `CliPresenter.error()` to accept typed `ErrorCode` only (default `ErrorCode.USAGE_ERROR`), added `CliPresenter.present_logout_result()`, routed `auth qr-init --json` and `info --json` through `CliPresenter.emit_json()` (single-line JSON everywhere), and rejected `--json` on `bili-dl web` symmetrically with `bili-dl tui`.
  - Added AST architecture guard #28 (`test_cli_commands_do_not_read_raw_global_options_after_merge_overrides`) to prevent CLI commands from reading shadowed raw global flag parameters after `merge_overrides()`.
- **Red-team TDD test & guard hardening (`tests/`)**:
  - Expanded AST/static guards from 28 to 30 (`#29` enforcing `tests/conftest.py` isolation of all `platformdirs.user_*_dir` helpers referenced in `core/paths.py`; `#30` forbidding raw `bool(body.get(...))` coercion on Web JSON body flags).
  - Added real ASGI SSE E2E lifecycle/zero-leak seam (`GET /api/events`), slow-consumer backpressure tests, the first real-client Textual TUI cross-layer seam (`BiliClient + MockTransport`), fault-injection & concurrency tests (`TaskQueue`, `auth/refresh.py`, `WbiSigner`, `BiliHttpClient`), and adversarial path/manifest invariant matrices.

### Fixed

- Fixed `bili-dl --json auth logout` (leading global `--json`) producing empty stdout because `auth_logout` checked the shadowed local `json_mode` parameter instead of `ctx.json_mode` / `presenter.json_mode`.
- Fixed `bili-dl --json <cmd> --batch <empty.txt>` exiting 0 with empty stdout by emitting an empty `batch_result` JSON event.
- Fixed `bili-dl web` startup `OSError` reporting `"config_invalid"` with exit code `2` instead of `"network_error"` with exit code `1`.
- Fixed non-UTF-8 `session.json` and `config.toml` files raising raw `UnicodeDecodeError` instead of display-safe `AuthError(AUTH_STORE_IO)` / `ConfigError(CONFIG_PARSE)`.
- Fixed corrupt `session.json` crashing public anonymous `BiliClient.search()` before the `auth_fallback_anonymous` downgrade path could run.
- Fixed `media/stream.py` accepting empty or truncated HTTP `206` responses when total size is wildcard (`/*`) and added strict `Content-Range` bounds validation (`end >= start` and `end < total`).
- Fixed `BiliClient.run()` not short-circuiting a pre-cancelled `CancelToken` before session validation/network calls, aligning behavior with `run_batch()`.
- Fixed `web/runtime.py::EventBus` TOCTOU race when an SSE event loop closes mid-broadcast, pruning closed loops without interrupting delivery to healthy subscribers.
- Fixed `web/app.py` silently coercing non-boolean JSON flags (e.g. `"false"` → `True`) via strict `_opt_bool()` validation (HTTP 400 `usage_error`), and preserved explicit `subdir` on multi-line `text` batch requests without a `# @dir:` header.
- Fixed `core/http.py` classifying `httpx.RemoteProtocolError` (e.g. malformed redirect `Location` headers) as `ErrorCode.NETWORK_ERROR` instead of `ErrorCode.BAD_RESPONSE`.
- Fixed `core/queue.py::TaskQueue` event-ordering race where fast worker threads could emit `task_started` before the submitting thread emitted `task_queued`, by enqueuing lifecycle events under the queue condition lock and draining listeners through a serialized lock-free outbox.

## [2.1.0] - 2026-12-30

### Breaking (CLI / SDK)

- **Stateless two-phase QR login (`auth/qr.py`, `cli/commands/auth.py`)**:
  - Moved headless `--qr-image` out of blocking `bili-dl auth login` into dedicated non-blocking `bili-dl auth qr-init [--qr-image PNG]` + `bili-dl auth qr-complete KEY [--wait SEC]`; interactive `bili-dl auth login` now strictly requires a TTY (preventing turn-based AI agent deadlocks).
  - Simplified `QrSession` into a pure immutable stateless value object (`url`, `key`, `warnings`; removed live `http` handle and context-manager methods).
- **Removed unused `RequestDefaults.for_action()` monolith** (`core/requests.py`): callers construct typed requests directly via orthogonal `RequestDefaults.{media,subtitle,cover,comments,digest,search}()` methods.

### Added

- Added `BiliClient.start_qr_login()` / `complete_qr_login()`, `QrPendingError` (`ErrorCode.AUTH_QR_PENDING`, distinguishing unscanned vs. scanned-awaiting-confirmation without falsely reporting expiration), and pure dependency-free display formatters in `core/formatters.py`.

### Changed

- **Versioning policy switched to [EffVer](https://effver.org/)**: `PATCH` releases stay strictly zero-effort and backwards-compatible; `MINOR` releases allow small, clearly documented breaking improvements; `MAJOR` releases are reserved for high-effort architectural transitions.
- **Cross-layer architecture cleanup & hardened test/guard suite**:
  - Unified QR login around `start_qr_login()` + `poll_qr_login()` (`AuthService.login_qr()` composes `start_qr_login()` and `complete_qr_login()`), consolidated display formatters (`compact_path`, `format_bytes`, `format_speed`, `format_duration`, `format_count`) into `core/formatters.py`, unified CLI batch execution (`execute_cli_tasks`, `resolve_cli_targets`, `resolve_conflict`), decomposed top-complexity functions so all production code stays within `C901 <= 15`, simplified `prepare_web_server()` config-box wiring, sanitized unexpected TUI QR modal errors, and aligned legacy `list*` Web static identifiers to `scope*`.
  - Hardened `tests/test_architecture_guard.py` (27 guards, including full `BiliClient` signature/return & 50-dataclass field snapshots, alias-aware exception checks, generic `*Service`/`.sign()` interception, and a zero-build Web static API-route / DOM-ID / DOM-XSS guard), expanded protocol/fs/renewal/CLI seam tests, and upgraded CI coverage to `--branch --fail-under=80`.

### Fixed

- Enforced `TERM=dumb` detection alongside `sys.stdin.isatty()` via a single `cli/context.py::is_interactive_tty()` helper across no-arg TUI launch, `bili-dl tui`, and `bili-dl auth login`.
- Updated the missing-`pywebview` error message in `bili-dl web --app` (`web/desktop.py`) to suggest end-user installation commands (`uv tool install --force "bili-dl[desktop]"` / `pip install "bili-dl[desktop]"`) instead of repo-only `uv sync --extra desktop`.

## [2.0.0] - 2026-12-30

### Breaking (CLI / SDK / Default Paths)

- **Unified search engine replaces `list`**:
  - Removed CLI `bili-dl list`, `targets/lists.py`, `content/lists.py`, `BiliClient.fetch_list()` / `save_list()` / `export_list()`, `ListKind`, `ListRequest`, `ListItem`, `VideoList`, `ArtifactKind.LIST`, and Web `/api/tasks/list*`.
  - Replaced with orthogonal `bili-dl search` (`Scope × SearchType × Keyword × Sort × Limit`), `targets/query.py` (`QueryScope`, `parse_scope`, `resolve_scope`), `content/search.py` (`SearchService`, `SearchResult`, `VideoItem`, `UserItem`, `CollectionItem`, `render_search_manifest`), `BiliClient.search()` / `save_search()` / `export_search()`, `ArtifactKind.MANIFEST`, and Web `POST /api/search` + `POST /api/search/save`.
- **Three-bucket default directories (`bili_{videos,audio,docs}`)**:
  - Renamed default output directories from `bilibili_videos` / `bilibili_audio` to `bili_videos` / `bili_audio`, and added a dedicated `bili_docs` bucket (`Documents/bili_docs`, Linux XDG fallback to `Downloads/bili_docs`) for `digest` (`.md`/`.digest.json`), `comments` (`.json`), and `search` batch manifests (`.txt`).

### Added

- **Unified Bilibili discovery (`search`)**:
  - Global video and creator (`--type user`) search backed by lazy in-memory `buvid3`/`buvid4`/`b_nut` hydration via `/x/frontend/finger/spi` (`BiliHttpClient.ensure_device_cookies()`, zero `session.json` schema change) and explicit `v_voucher` anti-bot detection (`RateLimitedError`).
  - Full query-style & path-style scope normalization including `space.bilibili.com/<mid>/lists?sid=<id>`, bare `/lists` (creator collections/series overview via `/x/polymer/web-space/seasons_series_list`), server-side keyword filtering on favorites and UP spaces, and bounded local keyword filtering with truncation warnings (`search_local_filter_truncated`) on collections/series/watchlater.
  - Added `--save` flag on `bili-dl search` to export video manifests directly into the default `bili_docs` bucket (without passing `-o`), switched human search output to clean box-free plain text with untruncated URLs, and aligned `--json search` query mode to emit a single clean JSON object matching `info` / `config`.
- **Headless / cloud AI QR login (`--qr-image`)**:
  - Added `bili-dl auth login --qr-image PATH` generating a zero-dependency standard PNG (`struct` + `zlib`) alongside the confirmation URL (atomic write, POSIX `0o600`), permitted non-TTY execution when `--qr-image` / `--url-only` / `--json` is passed, and emitted `{"event": "qr_scanned"}` in `--json` mode.
- **Three-bucket storage & `# @dir:` batch archiving**:
  - Added `StorageBucket`, `PathsConfig.doc_dir`, `AppConfig.resolve_dir(bucket, override=..., subdir=...)` as the single source of truth across all 6 persistence services, and `BatchManifest` / `parse_batch_manifest()` / `read_batch_manifest()` supporting `# @dir: <title>` subfolder projection symmetrically across video, audio, and doc buckets (with `--flat` on CLI batch commands to opt out).
  - Split Web & TUI preferences into three independent customizable directory fields (Video / Audio / Docs), with desktop shell browse/open buttons and reveal allowlist coverage for all three roots.
- **Web & TUI dual-mode Omni search**:
  - Enter-triggered search candidate stage (`[视频 | UP 主]` + sort, Top 20, strictly offline classify on typing debounce) with direct click-to-resolve for videos and UP collection/series navigation feeding `# @dir:` manifests into the batch dialog.

### Changed

- **Renamed Chinese UI/docs copy for `digest`**: Updated Chinese UI labels and documentation from 「AI 摘要」 to **「视频文稿」** (CLI/SDK `digest` symbols unchanged).
- **Refreshed README visuals & lean `--help`-driven AI Agent Skill**: Re-rendered light/dark Web, Unified Search, and TUI showcase screenshots (`docs/assets/`), streamlined `skills/bili-dl/SKILL.md` to guide agents to `--help` on demand, and aligned CLI `--json` help text with the single-JSON query vs. NDJSON task contract.
- **CI determinism, atomic release pipeline & license metadata** (`.github/workflows/ci.yml`, `.github/workflows/publish.yml`, `LICENSE`):
  - Unified all CI jobs (`lint`, `test` matrix, `coverage`) onto `uv sync --locked` and upgraded GitHub Actions to Node 24 (`actions/checkout`, `setup-python`, `setup-uv`, `upload/download-artifact`), removing Dependabot PR noise.
  - Split `publish.yml` into pre-publish `build-dist` + `build-windows` verification gates so PyPI publication only runs after both Python distributions and the Windows portable bundle succeed.
  - Restored canonical MIT `LICENSE` text for GitHub SPDX detection.

### Fixed

- Added `biliimg.com` to cover host validation (`targets/resolver.py::_COVER_HOSTS`) and `https://*.biliimg.com` to Web CSP `img-src` so collection covers from `archive.biliimg.com` load cleanly.
- Fixed Web default-directory pass-through so blank custom path settings route `digest`/`comments`/`search` manifests to `doc_dir` instead of overriding them with `output_dir`.

## [1.5.6] - 2026-12-27

### Changed

- **Domain service cleanup & zero `C901` waivers** (`content/comments.py`, `media/postprocess.py`, `media/service.py`, `auth/service.py`, `content/{cover,digest,lists,subtitles}.py`):
  - Decomposed `CommentService.download()` into a parse-once `_CommentExportSpec`, structured `_RootReplyBatch`, streaming `_CommentJsonWriter`, and `_stream_pages()`, removing its `# noqa: C901` suppression.
  - Extracted media cover caching, FFmpeg container post-processing, and atomic publishing into `media/postprocess.py` with `EntryPublishSpec`, merged duplicated `SKIP` + `acodec` local-video reuse probing into a single pass, forwarded `max_bytes=20MiB` directly to `get_bytes()`, and tightened local test URL detection with `urlsplit()` hostname matching.
  - Decomposed `AuthService._renew_if_due_locked()` into explicit state-machine step methods, bringing production `# noqa: C901` suppressions to zero.
  - Standardized `staging_dir(..., on_warning=...)` and `atomic_publish(..., cancel=...)` propagation across all content publishers (plus 20 MiB streaming cap on `CoverService`), enforced via new AST architecture guards.
- **Cross-cutting polish & consistency cleanup** (`core/events.py`, `content/`, `targets/resolver.py`, `media/stream.py`, `cli/presenter.py`, `web/static/`):
  - Aligned `STAGE_LABELS` with all emitted `StageEvent` stages (`subtitles`, `digest_subtitles`, `digest_comments`, `digest_replies`), removed obsolete unused stage keys, and added an AST guard preventing future drift.
  - Replaced duplicated `add_warning` closures and cancel-aware sleep helpers across domain services with shared `WarningCollector` and `sleep_or_cancel()` in `core/events.py`; replaced manual domain suffix checks in `content/subtitles.py` and `targets/resolver.py` with `core/http.py::host_matches_domain`.
  - Fixed `cli/presenter.py::exit_code_for_result()` so batch failures map all structured error codes (including `EXIT_CONFIG`) identically to single-target runs.
  - Replaced the 6-tuple return and private pass-through parameters on `DigestService.build()`, bundled `ListService` page-fetcher arguments into `_PageFetchContext` and `media/stream.py` transfer arguments into `_StreamTarget`, and removed dead render-time `store.hasSubtitles` mutation in the Web UI.
- **Maintenance hardening, local protocol probe & community baseline** (`packaging/build_windows.py`, `scripts/live_smoke.py`, `.github/`, `SECURITY.md`, `pyproject.toml`):
  - Mirrored the pinned LGPL FFmpeg 8.1 Windows archive under a long-term `deps-ffmpeg-8.1` release and updated `packaging/build_windows.py` to pull from the mirror first with upstream BtbN fallback under strict SHA-256 verification.
  - Added a local read-only Bilibili protocol smoke script (`scripts/live_smoke.py`), enforced `uv lock --check` and `--fail-under=80` coverage floor in `.github/workflows/ci.yml`, added GitHub Issue/PR templates, Dependabot config, and `SECURITY.md`, refreshed documentation to match the v1.5 architecture, and graduated the PyPI classifier to `Development Status :: 5 - Production/Stable`.

## [1.5.5] - 2026-12-27

### Added

- **Core unified task queue & concurrency primitive** (`core/queue.py`, `client.py`, `bili_dl.__all__`):
  - Added protocol-driven `TaskQueue(executor_factory, *, max_workers=1, max_history=64)` and immutable snapshots (`TaskSpec`, `JobState`, `ProgressSnapshot`, `TaskSnapshot`, `QueueSnapshot`, `QueueEvent`), unifying single-target (`submit`) and batch (`submit_many` with `group_id`) execution with lazy worker startup, burst executor reuse, idle cleanup, per-job `task_id` event routing, selective/group cancellation, and auth-error group short-circuiting.
  - Added `BiliClient.create_queue(max_workers=1)` and `BiliClient.run_batch(..., max_workers=1)` (defaulting to strict sequential FIFO in public frontends while supporting bounded multi-worker concurrency in Core/SDK).
- **Web FIFO queue UI & non-blocking previews** (`web/runtime.py`, `web/app.py`, `web/static/`):
  - Replaced single-slot `TaskBusyError` (409) with Core `TaskQueue`; added `GET /api/tasks`, `POST /api/tasks/history/clear`, and selective `task_id` / `group_id` / `all` cancellation in `POST /api/tasks/cancel`.
  - Decoupled `/api/digest/preview` and `/api/tasks/list` from the download queue as non-blocking preview requests; upgraded the bottom task capsule into an expandable queue drawer while preserving flicker-free in-place progress updates.
- **TUI queue integration** (`tui/app.py`, `tui/widgets/task_dock.py`, `tui/runner.py`):
  - Migrated TUI single-action and batch execution onto Core `TaskQueue`, removing the single-slot download lock so additional tasks can be queued while downloads are running, with live queued-count badges and clean teardown.

### Breaking (SDK)

- Removed partial Bangumi (OGV) support (`TargetKind.BANGUMI`, `ParsedReference.bangumi_id`) so `/bangumi/play/...` links fail cleanly with `UnsupportedTargetError` across CLI, TUI, Web, and SDK.
- Removed unused `ArtifactKind.DANMAKU` and `ArtifactKind.METADATA` enum values.

### Changed

- **UGC-only scope, bounded queues & contract guards** (`targets/resolver.py`, `media/service.py`, `core/models.py`, `tui/views/stage.py`, `README.md`, `README.en.md`, `docs/`):
  - Switched TUI stage input handling to `parse_user_input()` so cleaned targets propagate end-to-end without re-parsing; added `max_queued` capacity bounds and context-manager lifecycle symmetry to `TaskQueue` and `WebRuntime.shutdown()`.
  - Added an architecture guard preventing frontends from reintroducing private single-slot `TaskBusyError` schedulers and expanded the public SDK contract snapshot to pin key public StrEnum members.

## [1.5.4] - 2026-12-27

### Changed

- **Web frontend ES Module split & single-source state store** (`web/static/store.js`, `views.js`, `actions.js`, `api.js`, `app.js`, `index.html`):
  - Replaced scattered global `state` and DOM-class business flags (`body.has-video`) with a single reactive `store` + `setState()` + `subscribe()` flow across 5 zero-build native ES Modules (`api.js`, `store.js`, `views.js`, `actions.js`, `app.js`).
  - Deduplicated smart-input auto-resolution against `store.resolvedInput` and cleaned Core `/api/classify` targets; removed unused `task_cancelling` SSE listener and residual `max="5000"` comment input cap; surfaced clear disconnect/401 re-auth handling on SSE errors; reset `WebRuntime._qr_state` to `idle` and broadcast on logout.
- **Public SDK contract snapshot guard** (`tests/test_architecture_guard.py`): Added an explicit contract test pinning `bili_dl.__all__` and `BiliClient` public method signatures to prevent accidental breaking changes.

### Fixed

- **Parse-don't-validate input classification seam** (`targets/lists.py`, `targets/resolver.py`, `web/app.py`): Added frozen `ClassifiedInput` + `parse_user_input()` so multi-line `#`-commented manifests and two-line mobile share text with bare BV IDs produce clean targets across `classify → resolve`; added `/list/watchlater` support, strict list `type` validation on `www.bilibili.com/list/{mid}`, and `PageMeta.part`-based part selection for non-contiguous parts.
- **Media, CDN & Content hardening** (`media/stream.py`, `media/service.py`, `media/cdn.py`, `media/ffmpeg.py`, `media/isobmff.py`, `content/`):
  - Retained slow-but-healthy non-PCDN mirrors as `slow_fallbacks` in `download_stream()` so backup UPOS hard failures recover cleanly before touching PCDN; redacted `hdnts` and `w_rid` in `sanitize_diagnostic()`.
  - Fixed `_run_with_cover_fallback` to avoid blaming cover embedding when cover-less FFmpeg also fails; respected `acodec` preference during `ALL` mode `SKIP` video reuse via ISO BMFF `stsd` inspection; preserved non-MP4 audio container extensions in compatibility fallback; stripped `\x00` in `_escape_ffmetadata()`.
  - Fixed `ListService` `truncated` accounting for filtered duplicates and mid-page caps; bounded `DigestService` `comment_limit` (`<= 2000`, strict `int`); aligned `CoverService` `SKIP` cache lookup across image extensions; normalized comment timestamps to UTC with overflow protection.
- **Core, Auth, CLI, TUI & Web security/runtime polish** (`client.py`, `core/fs.py`, `core/config.py`, `auth/store.py`, `cli/presenter.py`, `tui/`, `web/`):
  - Eliminated duplicate `/view` lookup in `BiliClient.inspect_video()` (with throttled, cancellable subtitle probing), cached short-lived session validation in `_ensure_http()`, and unified `run_batch()` cancellation result length (`len(items) == len(targets)`) with CLI exit code `130`.
  - Added Windows `PermissionError` backoff retry in `os.replace`, hardlink-based race protection for concurrent `SKIP`/`RENAME`, optional `staging_dir` cleanup failure warnings, `math.isfinite` timeout checks, `\x7f` TOML escaping, and creation-time `0o700`/`0o600` POSIX session/lock permissions.
  - Stripped IPv6 brackets in `prepare_web_server()`, bounded `SecurityManager._failed` IP tracking, guarded TUI logout with busy state, updated TUI help/account platform copy, expanded CLI `--help` smoke tests, and synced README portable bundle layout (`bili-dl.exe.config`) and reverse-proxy security guidance.

## [1.5.3] - 2026-12-27

### Breaking (SDK)

- `BiliClient.build_digest()` now returns an immutable `VideoDigest(payload, warnings)` dataclass instead of a bare `dict` (call `.to_dict()` or `.payload` for the raw mapping); `save_digest_payload()` was renamed to `save_digest()`.
- Removed legacy 5-kwarg `BiliClient.download_batch()` in favor of `BiliClient.run_batch(targets, request)`, and removed low-level `AuthService` from top-level `bili_dl.__all__`.

### Changed

- **Core single source of truth for request assembly, input classification & typed SDK value objects** (`core/requests.py`, `client.py`, `content/digest.py`, `content/lists.py`, `targets/`, `cli/`, `tui/`, `web/`, `tests/test_architecture_guard.py`):
  - Added `RequestDefaults` (`BiliClient.defaults`) as the sole request-assembly source across CLI, TUI, Web, and SDK (including unified `MediaMode.SUBTITLE` conversion), enforced by new AST architecture guards banning direct `*Request(` construction in frontends and runtime `assert` statements across `src/`.
  - Replaced bare `dict` / `(data, warnings)` tuples with symmetric immutable domain value objects: `BiliClient.build_digest()` now returns `VideoDigest(payload, warnings)` paired with `save_digest()`, and `VideoList` natively carries `warnings` propagated through `fetch_list()` / `save_list()`.
  - Consolidated batch execution onto `BiliClient.run_batch()` (removing legacy 5-kwarg `download_batch()`), raised `TypeError` on unknown `TaskRequest` types in `run()`/`run_batch()`, trimmed low-level `AuthService` from top-level `bili_dl.__all__`, added lightweight `RLock` thread safety to `BiliClient`, `BiliHttpClient`, and `WbiSigner`, and removed unused `media/cdn.py::prefer_commercial_url`.
  - Added `POST /api/classify` backed by `targets.classify_input()` and deleted the hand-rolled JS `classifyInput` regex in `web/static/app.js`; replaced closure container lists/dicts in `web/app.py` with `_ServerHandle`.

### Fixed

- **Slow UPOS mirror failover & Web cancel button stability** (`media/cdn.py`, `media/stream.py`, `web/static/app.js`): Interleaved distinct CDN hostnames within the same tier so failover switches to a different mirror pool immediately; added sustained low-speed detection (`< 512 KiB/s` over 4s after warmup when another non-PCDN mirror remains) to seamlessly resume via HTTP `Range` without ever downgrading into PCDN for slowness or aborting single-node connections; updated the Web/Desktop task dock to mutate progress text, live download speed, and progress bar in place instead of recreating the Cancel button on every SSE progress event.
- **Input classification edge cases** (`targets/lists.py`, `targets/resolver.py`): Fixed `classify_input()` and `extract_reference_text()` for two-line mobile share text (`【标题】\nhttps://b23.tv/...`) and `#`-commented single-item manifests, and expanded `_TRAILING_PUNCT` to strip CJK/ASCII quotes and book-title marks.

### Security

- **Desktop shell Win64 ctypes, reveal allowlist & pinned LGPL FFmpeg build** (`web/desktop.py`, `web/app.py`, `web/runtime.py`, `web/security.py`, `packaging/build_windows.py`, `.github/workflows/`, `pyproject.toml`):
  - Declared explicit Win64 `ctypes.WinDLL(..., use_last_error=True)` `HANDLE`/`HWND` signatures and `ctypes.get_last_error()` in `web/desktop.py`, ensuring single-instance mutex release in `finally`.
  - Restricted `reveal_in_file_manager()` to absolute `%SYSTEMROOT%\explorer.exe` while rejecting `\\` / `//` UNC paths, and restricted `POST /api/desktop/reveal` to configured `output_dir`/`audio_dir` or recorded runtime artifacts.
  - Pinned `packaging/build_windows.py` to an immutable long-term retained BtbN LGPL FFmpeg release tag (`autobuild-2026-11-30-12-45`) with mandatory SHA-256 verification and `verify_bundle()` assertions for all bundled license files; aligned CI/publish workflows (`packaging/` lint + `uv sync --locked`) and included `README.en.md` in sdist.

## [1.5.2] - 2026-12-27

### Fixed

- **Windows portable MOTW startup crash & WebView2 fallback** (`packaging/build_windows.py`, `web/desktop.py`): Added official .NET Framework host config `bili-dl.exe.config` (`<loadFromRemoteSources enabled="true" />`) alongside `bili-dl.exe` so portable `.zip` builds downloaded via browser launch cleanly without requiring manual file unblocking; scoped WebView2 startup fallback tightly to `webview.start()` failures (including `pythonnet`/`clr_loader` `RuntimeError`) without masking unrelated errors.
- **Long-title filename collisions, Windows reserved names & POSIX file permissions** (`core/fs.py`): Rewrote `render_output_path` to reserve UTF-8 byte budget for identity fields (`{bvid}`, `{part}`, `{lan}`, `{root_id}`, extension) while truncating only `{title}`/`{part_title}`/`{owner}`; prefixed Windows reserved device names (`nul.txt` → `_nul.txt`) before the first dot; tightened format specifier width to prevent OOM; restored umask-derived permissions in `atomic_write_text` when `mode=None`.
- **Media post-processing, cancel timing & multi-part partial status** (`media/`, `content/subtitles.py`): Made `extract_audio_single_pass` require an audio stream (`-map 0:a:0`) and skipped audio extraction cleanly on audio-less MP4s via ISO BMFF `hdlr` inspection; returned `TaskStatus.PARTIAL` in `ALL` mode when FFmpeg is unavailable; checked `CancelToken` before `atomic_publish`; preserved published artifacts as `PARTIAL` when multi-part media or subtitle downloads fail partway; fixed `yt-dlp` fallback default selector to `"bv+ba/b"`.
- **Comment rate-limit propagation, WBI auto-resign & reply-limit boundary** (`content/`, `core/wbi.py`, `media/playurl.py`): Preserved `RateLimitedError` in `HOT` comment sorting and treated Bilibili `-401` risk responses as rate limits to short-circuit reply loops; routed `playurl.fetch_play_info` and space archive pagination through `WbiSigner.get_signed_json()` (with header passthrough) for `-403` auto-resign; fixed off-by-one false truncation when replies equal the configured limit.
- **Auth renewal safety, proxy validation & HTTP/stream transfer checks** (`auth/`, `core/`, `media/stream.py`): Guarded `refresh_session()` against unchanged credential fingerprints before retiring the old session; cleared stale `pending_confirm_token` on deterministic server rejections while retaining it across transient network failures and re-reading store after lock timeouts; removed unsupported `socks4` scheme, validated proxy ports, and converted invalid-proxy errors into `ConfigError`; enforced streaming `max_bytes` cutoff in `get_bytes()`, restricted `resolve_redirect()` to trusted hosts/ports and stopped upon reaching `bilibili.com`; verified `expected_total` and exact written length across CDN `Range` failover with guaranteed retry after file reset.

## [1.5.1] - 2026-12-27

### Fixed

- **Web input re-resolution & partial/batch status reporting** (`web/static/app.js`, `web/runtime.py`): Fixed `submitOmni` using `&&` instead of `||` (which silently re-downloaded the previously resolved video after editing the input box), read `data.video.url` instead of the nonexistent `canonical_url`, explicitly rendered `partial` task status instead of showing "任务已完成", and surfaced the first failing item's error message on failed/partial batch runs.
- **Windows portable FFmpeg console flash & WebView2 fallback crash** (`media/ffmpeg.py`, `web/desktop.py`): Added `CREATE_NO_WINDOW`, `stdin=DEVNULL`, and `-nostdin` to FFmpeg invocations so windowless portable builds never flash black console windows or read accidental terminal input; fixed missing-WebView2 browser fallback to catch `webview.errors.WebViewException` and bind a fresh server socket instead of reusing the closed socket.
- **Clean shutdown on Ctrl+C, desktop window close, and TUI QR quit** (`web/app.py`, `tui/widgets/qr_modal.py`): Made `PreparedWebServer.request_shutdown()` and Uvicorn's `handle_exit` immediately call `runtime.shutdown()` (waking open SSE streams and cancelling active tasks) with `timeout_graceful_shutdown=2`; added `QrLoginModal.on_unmount` to cancel background QR polling immediately when quitting the TUI.
- **CLI short-link shortcut & `--json` usage errors** (`cli/app.py`, `cli/presenter.py`): Switched `DefaultDownloadGroup` shortcut detection to `validate_video_target()` so `bili-dl https://b23.tv/...` routes to `download`, and made `CliPresenter.error()` emit structured NDJSON `{"event": "error", ...}` lines under `--json` instead of empty output.
- **Single-part subtitle naming & blank subtitle cues** (`content/subtitles.py`): Aligned default single-part subtitle filenames with `DEFAULT_SINGLE_TEMPLATE` (omitting ` p1` so media players auto-load matching `.srt` files) and skipped empty/whitespace clearing cues instead of failing the whole track.

## [1.5.0] - 2026-12-26

### Added

- **Windows WebView2 desktop shell & single-entrypoint portable bundle** (`web/desktop.py`, `web/app.py`, `web/static/`, `cli/commands/web.py`, `media/ffmpeg.py`, `packaging/`):
  - Added optional `[desktop]` extra (`pywebview`) keeping PyPI default dependencies unchanged; `bili-dl web --app` opens the existing Web UI inside a native Windows WebView2 window with single-instance protection, system-matched dark/light titlebar and initial background (no white flash), isolated WebView2 storage under `%LOCALAPPDATA%\bili-dl\webview2`, close-while-busy confirmation, graceful browser fallback when WebView2 Runtime is missing, and crash log + native alert fallback.
  - Added `POST /api/preferences` (loopback-only) persisting output directory, quality, and conflict policy atomically to `config.toml`, plus native `POST /api/desktop/pick-dir` and `POST /api/desktop/reveal` (`explorer.exe /select,"..."` outside quotes to avoid Documents fallback on paths with spaces).
  - Added `find_ffmpeg()` frozen-bundle lookup (`_internal/bin/ffmpeg.exe` below explicit `IMAGEIO_FFMPEG_EXE`) and `packaging/` PyInstaller `onedir` build pipeline producing a clean 2-item root folder (`bili-dl.exe` with the README 3-bar brand icon + `_internal/`), excluding `imageio_ffmpeg` and bundling a verified pure LGPL `BtbN/FFmpeg-Builds` `win64-lgpl` binary with `THIRD-PARTY-LICENSES/`.
  - Added non-dismissible free/open-source author & official repository notice in the Web/Desktop footer and Settings dialog to warn users against third-party resellers.
  - Added `build-windows` job to `.github/workflows/publish.yml` to automatically build and attach `bili-dl-vX.Y.Z-windows-x64.zip` + `.sha256` to GitHub Releases.

## [1.4.8] - 2026-12-26

### Security

- **Session credential hardening & strict TLS everywhere** (`auth/_dpapi.py`, `auth/store.py`, `auth/refresh.py`, `auth/service.py`, `core/paths.py`, `core/http.py`, `core/config.py`, `media/`, `cli/`, `tui/`, `web/`):
  - Upgraded `FileSessionStore` to schema v2: Windows encrypts `session.json` at rest via zero-dependency native current-user DPAPI (`CryptProtectData` with `CRYPTPROTECT_UI_FORBIDDEN`, zero plaintext secrets on disk); POSIX enforces `0o700` session directories and `0o600` session/lock files.
  - Separated default `session.json` storage (`default_session_dir()`) from `config_dir()` into local non-roaming OS state directories (`%LOCALAPPDATA%\bili-dl` on Windows, `$XDG_STATE_HOME/bili-dl` on Linux) so credentials are never synced via Roaming profiles or accidentally committed with `~/.config` dotfiles.
  - Updated `logout()` (`auth logout`, TUI, Web, SDK) to best-effort revoke the remote Bilibili session via `POST /login/exit/v2` before clearing local state (always clearing local/corrupt files even offline) and return structured `LogoutResult`.
  - Removed `-k/--insecure` and `network.insecure` across the entire stack so system TLS verification is unconditionally enforced on all Bilibili API, CDN, and `yt-dlp` traffic.
  - Clarified Web UI local startup token wording to match its process-scoped lifecycle and documented credential threat boundaries in `docs/usage.md`.

### Changed

- **Native Bilibili UGC DASH download pipeline & hook-free `yt-dlp` fallback** (`media/playurl.py`, `media/stream.py`, `media/cdn.py`, `media/ffmpeg.py`, `media/service.py`, `media/ytdlp_adapter.py`, `core/http.py`):
  - Replaced `yt-dlp` private extractor subclassing (`_upos_extractor_class` / `add_info_extractor`) with a direct native UGC pipeline: WBI-signed `/x/player/wbi/playurl` → `rank_stream_urls()` (commercial UPOS → non-PCDN → PCDN) → cookie-less `http.public()` streaming with per-stream CDN failover and HTTP `Range` resume → single-pass `mux_dash_streams()` lossless MP4 muxing (embedding cover & metadata in the same pass, with FLAC `-use_editlist 0` from birth; `mode=all` directly remuxes the staged audio stream into `.m4a`).
  - Slimmed `media/ytdlp_adapter.py` down to a strictly public-API compatibility layer for Bangumi, explicit `--format` selectors, loopback URLs, and structural fallback (emitting a `native_dash_fallback` warning), enforced by a new AST architecture guardrail in `tests/test_architecture_guard.py`.
- **Web ASGI flattening, shared Core SDK helpers, and automated architecture guardrails** (`web/app.py`, `web/runtime.py`, `web/security.py`, `core/models.py`, `client.py`, `targets/`, `tests/test_architecture_guard.py`, `pyproject.toml`):
  - Flattened `create_app()` into top-level handlers backed by Starlette native `exception_handlers` and a pure ASGI security middleware (replacing `BaseHTTPMiddleware`), extracted reusable `prepare_web_server()`, structured `PasswordCheckResult`, and lifted `is_short_link` / `validate_*_target`, `VideoInspection.to_dict()`, and `BatchResult.status` into Core SDK.
  - Enabled Ruff `C901` (`max-complexity = 18`) and expanded `tests/test_architecture_guard.py` to 14 static/AST guards.

### Documentation

- **Refreshed README, adaptive Web & TUI showcase visuals, and technical docs** (`README.md`, `README.en.md`, `docs/assets/`, `docs/usage.md`, `docs/development.md`, `docs/troubleshooting.md`, `docs/third-party.md`, `skills/bili-dl/SKILL.md`):
  - Updated SVG banners (`Web · TUI · CLI · SDK`), promoted pixel-matched Light/Dark Local Web UI screenshots to the hero showcase, replaced legacy `v1.2.1` TUI screenshots with crisp new single-column TUI previews, and removed obsolete screenshot assets.
  - Synced Chinese/English READMEs (highlighting Web UI for everyday users and scriptable CLI for automation & AI agents), updated `development.md` / `troubleshooting.md` for the native DASH pipeline and DPAPI v2 sessions, added `starlette`/`uvicorn` to `third-party.md`, and refreshed `SKILL.md` and root CLI help.

## [1.4.7] - 2026-12-26

### Fixed

- **TUI single-line `Input` horizontal scrollbar overlay** (`tui/styles.tcss`, `tui/theme.py`): Moved scrollbar color tokens into Textual's native `Theme.variables` (`$scrollbar*`) and replaced `* { scrollbar-size: 1 1; }` with `Widget { scrollbar-size-vertical: 1; }`, preserving Textual's default `scrollbar-size-horizontal: 0` on `Input` and `Footer` so long pasted URLs scroll cleanly without being covered by a horizontal scrollbar.
- **TUI modal vertical rhythm & width breathing room** (`tui/styles.tcss`): Replaced split `margin-top`/`margin-bottom` utility classes with atomic `margin` rules (fixing Textual CSS resetting `margin-bottom: 1` when `.option-row` combined with `.field-gap`, which glued `执行动作` and `冲突策略` together), gave `.sheet-label` clean bottom breathing space above inputs, unified inline input/button gaps, and widened `#sheet-modal` (`width: 92; padding: 1 3`) so list URL placeholders render completely without truncation.
- **TUI input-clear shortcut discoverability** (`tui/views/stage.py`, `tui/widgets/dialogs.py`): Surfaced Textual's native `Ctrl+U` clear-input hint on the Stage 0 footer strip and in the `F1` Help modal (alongside `Ctrl+Shift+A` select-all).

## [1.4.6] - 2026-12-26

### Changed

- **Product-first Textual TUI redesign (`bili-dl` / `bili-dl tui`)** (`tui/app.py`, `tui/views/stage.py`, `tui/modals/`, `tui/styles.tcss`):
  - Replaced the 20-column left rail and 6 fragmented form pages with a centered single-column stage (`max-width: 88`, fits cleanly inside `80×24` terminals) and 1-line minimal top bar (`● bili-dl` + `Ctrl+B` Batch / `Ctrl+A` Account / `Ctrl+S` Preferences).
  - Stage 0 focuses the input immediately on startup with zero network probing and auto-routes inputs via shared `classify_input()` (single video / `b23.tv` → Stage 1 content view; collection/series/favorite/watchlater/UP URL → Batch & List modal with auto-extraction; multi-line paste → Batch queue).
  - Stage 1 presents video metadata, subtitle availability badge (auto-disabling subtitle export when no online subtitles exist), conditional multi-part info, three horizontal **Video / Audio / Text (`视 · 音 · 文`)** action rows with single-key shortcuts (`v/m/c/a/d/s/r`, `/` to refocus input, `Esc` to cancel/back), and on-demand collapsible fine-tuning options.
  - Unified Batch & List extraction modal (`Ctrl+B`) reuses Core `render_batch_manifest()` and cached `save_list()`, supports all 7 batch actions (video, audio, all, subtitle, AI digest, cover, comments), and preserves per-item status table and failed-only retry.
  - Preserved all 4 calibrated terminal themes (Dark / Gray / Light / Transparent via `Ctrl+T`), full-screen half-block QR login modal, idle-hidden `TaskDock` + `Ctrl+L` log drawer, `NO_COLOR`, and `TERM=dumb` handling, while cutting TUI code from 4,588 lines to 3,333 lines (-27%, `styles.tcss` -80%).
- **Safe default comment limit across SDK, CLI, Web, and TUI** (`core/models.py`, `cli/commands/comments.py`, `web/app.py`, `web/static/index.html`, `tui/views/stage.py`):
  - Added `DEFAULT_COMMENT_LIMIT = 200` as the default for `CommentRequest.limit` (matching `DEFAULT_REPLY_LIMIT = 20` and `DEFAULT_LIST_MAX_ITEMS = 100`) to prevent accidental unbounded scraping and Bilibili rate-limit failures on high-traffic videos; explicit `0` (CLI `--limit 0`, Web, TUI) or `limit=None` (SDK) remains available for unbounded export.

### Added

- **Unified cross-frontend Core SDK helpers** (`core/models.py`, `client.py`, `targets/lists.py`):
  - Exported `TaskRequest`, `VideoInspection`, `classify_input()`, `DEFAULT_COMMENT_LIMIT`, `BiliClient.run()`, `BiliClient.run_batch()`, and `BiliClient.inspect_video()`, eliminating duplicate request-dispatch and subtitle-probing logic across Web and TUI frontends.

## [1.4.0] - 2026-12-26

### Added

- **Minimal local Web UI (`bili-dl web`)** (`web/app.py`, `web/runtime.py`, `web/security.py`, `web/static/`, `cli/commands/web.py`):
  - Added a product-focused, thin local Web UI backed by Starlette + Uvicorn (pure Python, zero extra transitive dependencies beyond existing `anyio` / `h11` / `click`) and zero-build native HTML/CSS/ES Modules (~30 KB compressed in wheel, offline with zero CDN calls).
  - Features a centered single-input canvas that auto-detects single videos (revealing HD 16:9 cover art, multi-part chips, subtitle availability, and one-click **Video / Audio / Text & AI Digest** cards), collection/favorite/UP space lists, and multi-line batch pastes; includes inline AI digest preview with one-click copy and cached save (no duplicate Bilibili fetches), vector SVG QR login, SSE live progress/cancel, light/dark/system themes, and progressive `<dialog>` sheets for batch manifests, account, and preferences.
  - Hardened security defaults: binds to `127.0.0.1` on an ephemeral port with launch-token → `HttpOnly; SameSite=Strict` session exchange, Host DNS-rebinding checks, same-origin CSRF guards, strict CSP (`script-src 'self'`, zero raw HTML injection), and mandatory password + read-only output directory sandboxing when explicitly listening on non-loopback LAN interfaces (`--host 0.0.0.0`).
- **Cross-frontend Core reuse** (`targets/resolver.py`, `core/events.py`, `content/digest.py`, `content/lists.py`, `client.py`):
  - Extracted shared `parse_batch_text()`, canonical `STAGE_LABELS`, `DigestService.publish_payload()`, `ListService.publish_list()`, `BiliClient.save_digest_payload()`, and `BiliClient.save_list()` so CLI, TUI, and Web frontends share identical parsing, stage display, and atomic save semantics.
  - Extended `tests/test_architecture_guard.py` to enforce isolation of `bili_dl.web`, `starlette`, and `uvicorn` from Core/SDK layers and lazy loading from `cli/`.

## [1.3.5] - 2026-12-26

### Added

- **Bounded batch-manifest list extractor (`bili-dl list`)** (`targets/lists.py`, `content/lists.py`, `cli/commands/list_cmd.py`, `tui/views/tools.py`):
  - Added `parse_list_reference()`, `resolve_list_reference()`, `ListService`, `ListKind` (`collection`, `series`, `favorite`, `space`, `watchlater`), `ListRequest`, `ListItem`, `VideoList`, `render_batch_manifest()`, `BiliClient.fetch_list()`, and `BiliClient.export_list()`.
  - Exports Bilibili collections, series, favorite folders, watch-later queue, and UP space submissions into comment-annotated UTF-8 `.txt` batch manifests (with `#` title/duration/date headers, commented-out deleted/non-video entries, bounded pagination `--max` 1–1000, rate-limit `-352`/`-401` partial preservation on subsequent pages, and `--stdout` piping) directly consumable by existing `download / comments / digest --batch` and the TUI batch tab.
  - Added the `提取批量清单` utility button and limit selector (`30 / 100 / 300`) to the TUI `4 工具` toolbox view.
- **Official AI Agent Skill (`skills/bili-dl/SKILL.md`)**:
  - Shipped a concise Agent Skills specification guide teaching coding agents how to combine `auth status`, `list --stdout`, `digest --stdout`, `info`, `comments`, and media downloads cleanly with exit-code and safety rules.

### Improved

- **System `ffmpeg` fallback for Termux & non-desktop platforms** (`media/ffmpeg.py`): `find_ffmpeg()` now gracefully falls back to `shutil.which("ffmpeg")` when `imageio-ffmpeg` cannot provide a bundled binary on the current platform (strict `IMAGEIO_FFMPEG_EXE` validation unchanged).

## [1.3.0] - 2026-12-26

### Added

- **Native cover artwork embedding (`attached_pic`) for MP4 & M4A** (`media/ffmpeg.py`, `media/service.py`):
  - Automatically downloads the video cover once per task via cookie-less `http.public()` and embeds it as an `attached_pic` stream alongside container metadata tags during MP4/M4A remux and single-pass audio extraction (JPEG/PNG pass-through with zero re-encoding; WebP automatically converted to single-frame JPEG).
  - Reuses the existing `embed_metadata` / `--no-metadata` opt-out and soft-degrades with a `cover_embed_skipped` warning if cover fetch or muxing fails so media downloads are never broken.
- **Single-file AI & editor digest (`bili-dl digest`)** (`content/digest.py`, `cli/commands/digest.py`, `tui/views/tools.py`):
  - Added `DigestService`, `DigestRequest`, `DigestFormat` (`md` / `json`), `CommentDepth` (`none` / `brief` / `standard` / `deep`), `render_digest_markdown()`, `BiliClient.build_digest()`, `BiliClient.download_digest()`, and `BiliClient.download_batch(..., digest_request=...)`.
  - Exports a single clean `{title} [{bvid}].md` minimal structured document by default (combining video metadata, `[MM:SS]` subtitle lines, and bounded noise-stripped hot comments + top reply threads with pinned/UP markers and truncation status), with `--format json` for standard indented JSON (`schema_version: 1`) and `--stdout` for direct piping to AI agents/scripts.
  - Integrated digest export with comment-depth selection into the TUI `4 工具` toolbox view.

### Changed

- Rewrote `README.md`, `README.en.md`, and package metadata to focus on user clarity and dual human + AI agent usability, removing internal implementation jargon.

## [1.2.1] - 2026-12-26

### Fixed

- **CLI shortcut subcommand typo guard** (`cli/app.py`): Tightened
  `DefaultDownloadGroup` so unrecognized bare words (such as a typoed subcommand
  like `bili-dl comment <URL>` or `bili-dl inf <URL>`) no longer fall through to
  `download` and trigger unintended downloads; Click now exits with usage code
  `2` (`No such command`) while valid shortcuts (`BV...`, `av...`, URLs, share
  text, and download flags) still route seamlessly.
- **Comment reply-tree rate-limit abort** (`content/comment_api.py`): Preserved
  `RateLimitedError` (HTTP 412 / exhausted HTTP 429) in `_retry` instead of
  wrapping it as `CommentProtocolError`, ensuring `--with-replies` aborts
  immediately on risk-control responses instead of continuing to query remaining
  root comments.

### Changed

- **TUI & documentation positioning alignment**: Updated the TUI audio-only mode
  label (`仅音频`), CLI help, README (including a new English `README.en.md`
  and adaptive light/dark TUI showcase), and package metadata to accurately
  describe stream-copy audio extraction without overstating source audio
  quality.
- Reorganized the test suite by architecture layer under `tests/` (`core/`,
  `auth/`, `targets/`, `media/`, `content/`, `sdk/`, `cli/`, `tui/`) and
  expanded contract/edge-case coverage to 180+ tests.

## [1.2.0] - 2026-12-25

### Added

- **Rich video metadata inspection & automatic container metadata embedding**:
  - Enriched `VideoMeta` (`targets/resolver.py`) with `owner_mid`, `description`,
    `pubdate`, `tname` (with `tname_v2` fallback), `duration_seconds`,
    `VideoStats`, `canonical_url`, and `to_dict()` from the existing `/view`
    response (zero extra network requests).
  - Added read-only `bili-dl info <URL>` CLI command (supporting `--json`) and
    upgraded TUI preview cards to display full metadata and engagement stats.
  - Added `ContainerMetadata` (`media/ffmpeg.py`) using FFmpeg `-f ffmetadata`
    with zero-copy `-c copy -movflags +faststart` to embed public video tags
    (`title`, `artist`, `album`, `date`, `genre`, `description`, `comment`) into
    downloaded MP4 videos and extracted/repaired M4A audio by default (opt-out
    via `--no-metadata` / `MediaRequest(embed_metadata=False)`), preserving
    24-bit FLAC tail packets and AAC priming delay bit-for-bit.
- **Standalone cover image downloader tool** (`content/cover.py`):
  - Added `CoverService`, `CoverRequest`, `BiliClient.download_cover()`,
    `BiliClient.download_batch(..., cover_request=...)`, and `bili-dl cover <URL>`
    using cookie-less `http.public()` CDN downloads, MIME/URL extension detection,
    conflict policies, and atomic staging publish.
  - Added a dedicated `4 工具` (`ToolsView`) toolbox tab in the Textual TUI
    (cover extraction + metadata lookup) and a one-click `保存封面` shortcut in
    the download preview sheet.
- **Complete comment reply trees (`--with-replies`)**:
  - Extended `CommentRequest` (`with_replies=False`, `reply_limit=20` guardrail)
    and `CommentService` to export nested `kind: "comment_tree"` JSON
    (`.comments.tree.json`), skipping zero-reply roots (`rcount == 0`),
    throttling per-root reply pages, supporting `CancelToken`, honoring
    `TaskStatus.PARTIAL` on non-fatal single-root failures, and aborting
    immediately on rate limits.
  - Added CLI flags `--with-replies` / `--reply-limit N` (`0` = unlimited,
    mutually exclusive with `--root`) and TUI `完整回复树` scope selector.

### Changed

- Consolidated duplicated background SDK task workers in `tui/app.py` into a
  single `_run_sdk_task` helper while adding `ToolsView`.

## [1.1.7] - 2026-12-25

### Fixed

- **Session lock error classification** (`auth/store.py`): Separated `FileLockTimeout`
  (`ErrorCode.AUTH_LOCKED`) from filesystem `OSError` during lock directory/file
  creation (`ErrorCode.AUTH_STORE_IO`), and moved `yield` outside the lock-acquisition
  `try` block so `OSError` raised inside a `with store.lock():` critical section
  propagates untouched instead of being misreported as `AuthLockError`.
- **UPOS extractor hook resilience** (`media/ytdlp_adapter.py`): Forwarded
  `*args, **kwargs` through `_PreferUposIE.extract_formats` for forward
  compatibility with upstream `yt-dlp` signature changes, and cached the generated
  per-base subclass with per-instance stats to avoid recreating classes and
  recompiling URL regexes on every download in a batch.

## [1.1.6] - 2026-12-25

### Improved

- **Bilibili PCDN/MCDN avoidance & media transport tuning** (`media/ytdlp_adapter.py`):
  - Added pure Bilibili CDN policy module (`media/cdn.py`) and per-instance
    Bilibili extractors (`BiliBili`, `BiliBiliBangumi`, `BilibiliCheese`, zero
    global class mutation) that detect residential PCDN/MCDN edge URLs
    (`*.mcdn.bilivideo.*`, `*.mountaintoys.cn`, `*.szbdyd.com`,
    `*.ppio.bilivideo.*`, `xy*xy.*`, `*pcdn*`, non-loopback IP literals, and
    `os=mcdn`) and promote Bilibili's own signed commercial UPOS (or other
    non-PCDN) backup URLs across DASH video/audio/Dolby/FLAC and `durl` streams
    without forging hosts or breaking `format_id` selection.
  - Added automatic single-attempt fallback to unmodified URLs (with isolated
    staging cleanup and a `cdn_fallback` warning) if a promoted node fails
    before post-processing, guaranteeing strict reliability monotonicity.
  - Raised initial HTTP read buffer (`buffersize = 65536`) and forwarded
    `config.network.timeout` to `yt-dlp`'s `socket_timeout`, while redacting
    signed CDN query parameters from captured `yt-dlp` error/warning diagnostics.

## [1.1.5] - 2026-12-25

### Added

- Rebuilt `bili-dl` / `bili-dl tui` as a full-screen, borderless **Textual**
  interactive interface (`src/bili_dl/tui/`) strictly layered over `BiliClient`:
  - Slim matte left navigation rail (`LeftRail`, collapsing to a horizontal
    strip on narrow terminals) paired with a centered editorial stage and
    borderless tactile `PillGroup` selectors across five views (`下载`, `评论`,
    `批量`, `账号`, `设置`).
  - Hidden-when-idle player-style bottom `TaskDock` (stage status, full-width
    progress bar with speed/ETA, 20 Hz repaint throttling, cooperative
    `CancelToken` cancellation via button or `Esc`) plus an on-demand
    slide-open log drawer (`Ctrl+L` / `L`).
  - One-click **video metadata & multi-part preview** (`client.resolve_video`)
    and **subtitle track probing** (`client.list_subtitles`) rendered in
    progressive inline sheets, plus collapsible advanced options (part range,
    video/audio codecs, filename template).
  - Batch view supporting both multi-line URL pasting and file loading, with a
    per-target status `DataTable` and one-click retry for failed targets only.
  - Full-screen `QrLoginModal` overlay maximizing viewport space for scannable
    QR codes (with dynamic resize redraw and automatic login recovery during
    tasks), plus `HelpModal` (`F1` / `?`), `ConfirmModal`, `ExportConfigModal`,
    four calibrated themes (`暗色` / `灰调` / `亮色` / `透明` via `Ctrl+T` /
    `T`), command palette disabled (`ENABLE_COMMAND_PALETTE = False`), while
    preserving zero-network-probe startup and `--no-color` / `NO_COLOR` /
    `TERM=dumb` contracts.

### Changed

- Replaced `questionary` (and transitive `prompt_toolkit`) with `textual>=8,<9`
  (requiring `rich>=14.2,<15`), kept strictly lazy-imported inside `bili_dl.tui`
  and enforced by AST architecture guards so CLI and SDK startup remain
  unaffected.
- Updated `README.md`, `AGENTS.md`, `docs/usage.md`, `docs/development.md`, and
  `docs/third-party.md` to reflect the new Textual TUI workbench.

## [1.1.0] - 2026-12-25

> Note: `1.0.x` filenames were previously used by an unrelated deleted PyPI package; `1.1.0` is the first published v1 architecture release of `bili-dl`.

### Breaking Changes

- **Clean-break v1.0 architecture**: Rebuilt around a zero-UI, synchronous Python
  Core SDK (`bili_dl.BiliClient`) with independent CLI (`bili_dl.cli`) and guided
  TUI (`bili_dl.tui`) frontends. Internal module paths from `0.5.x` were removed.
- **Canonical CLI command tree**: Replaced legacy manual argv routing with Click
  subcommands (`download`, `comments`, `auth login|status|logout`,
  `config init|show|path`, `tui`) while keeping `bili-dl <URL>` and
  `bili-dl -a/-v/-s <URL>` shortcuts.
- **Unified `session.json` authentication**: Consolidated `cookies_bilibili.txt`
  and `auth_state.json` into a single `0600` atomic `session.json` (guarded by
  `.session.lock`). Browser `.txt` cookie scanning was removed from the CLI/TUI;
  run `bili-dl auth login` after upgrading (SDK callers retain
  `Credential.from_netscape()` and `Credential.from_cookies()`).
- **Versioned grouped `config.toml` (`version = 1`)**: Replaced flat keys with
  `[paths]`, `[network]`, `[download]`, `[subtitles]`, and `[comments]` sections;
  use `bili-dl config init` to generate a v1 template.
- **Safer naming and conflict defaults**: Outputs now default to
  `{title} [{bvid}]` (with `p{part}` for multi-part videos) and
  `ConflictPolicy.SKIP` instead of overwriting existing files (pass `--overwrite`
  or `--conflict rename` to change).

### Added

- Public Python SDK (`BiliClient`, `Credential`, `FileSessionStore`,
  `MemorySessionStore`, `CancelToken`, immutable progress/stage/warning/artifact
  events, typed `BiliError` / `ErrorCode`, and `TaskResult` / `BatchResult`).
- Machine-readable `--json` NDJSON event stream across CLI commands and stable
  exit codes (`0` success/skip, `1` failed/partial, `2` usage/config error,
  `3` auth error, `130` cancelled).
- Multi-part selection (`-p 1-3,5` / `-p all`), quality and codec preferences
  (`--quality`, `--vcodec`, `--acodec`, `--format`), safe relative filename
  templates (`--template`), and multi-track subtitle selection (`--sub-lang`,
  `--all-subs`) plus unified batch support for media, subtitles, and comments.
- Native HTTP / HTTPS / SOCKS4 / SOCKS5 proxy support via `httpx[socks]` and
  cross-platform OS directory resolution via `platformdirs`.
- AST-enforced architecture boundary tests and global host-environment test
  isolation (`tests/conftest.py`).

### Changed

- Replaced two-phase `yt-dlp` subprocesses with in-process `yt_dlp.YoutubeDL`,
  in-memory domain-scoped `CookieJar` bridging (no Netscape `.txt` written to
  disk), same-volume hidden staging directories, and atomic publishing.
- Collapsed audio extraction + container repair into a single-pass lossless
  FFmpeg remux (`extract_audio_single_pass`) while preserving Hi-Res FLAC tail
  recovery, bounded ISO BMFF box parsing (`media/isobmff.py`), and AAC
  encoder-delay handling.
- In `all` mode with `skip`, existing non-empty local videos are reused directly
  to extract missing audio without re-downloading.
- Replaced full-screen `prompt_toolkit` layout overrides and dual UI stacks with
  an independent lightweight Rich guided TUI featuring live progress bars and
  `Ctrl+C` cancellation.
- Updated `README.md`, `AGENTS.md`, `docs/usage.md`, `docs/development.md`,
  `docs/troubleshooting.md`, and `docs/third-party.md` for v1.0.

### Fixed

- Added WBI signing to subtitle track discovery (`/x/player/wbi/v2`) while
  keeping subtitle CDN and `b23.tv` redirect resolution cookie-less.
- Returned `TaskStatus.PARTIAL` (exit code `1`) instead of success when
  post-processing fails after video download.
- Caught `OSError` alongside `TOMLDecodeError` when loading `config.toml`, and
  expanded `~` and environment variables uniformly across config, CLI, and TUI.

### Removed

- Removed legacy two-phase `yt-dlp` subprocess runner, hand-rolled `urllib`
  transport, browser `.txt` cookie auto-discovery, and `ui.py` / `terminal.py`
  full-screen layout patches.

## [0.5.2] - 2026-11-17

### Fixed

- Explicitly use the MP4 muxer for lossless M4A audio extraction and container
  repair, allowing Hi-Res FLAC tracks instead of rejecting them with the
  extension-selected iPod muxer. Audio codecs and sample data are preserved.
- Preserve the final packet of fragmented FLAC tracks with missing durations
  by disabling FLAC edit lists, while retaining AAC encoder-delay handling.
- Restore FLAC tail packets hidden by yt-dlp's MP4 merger before returning
  videos or extracting audio; preserve video packets and presentation timing.

## [0.5.1] - 2026-10-22

### Changed

- Install yt-dlp and platform-provided FFmpeg with bili-dl's Python dependencies.
  Media tasks invoke yt-dlp in the same Python environment and explicitly share
  one FFmpeg executable for merging, audio extraction and container repair.
- Honor `IMAGEIO_FFMPEG_EXE` before bundled FFmpeg, with Conda / system fallback
  on other platforms. Invalid explicit overrides are reported as unavailable.
- Isolate media tasks from standalone yt-dlp configuration, and reject multiple
  predicted output paths before downloading unsupported legacy split videos.
- Simplify installation help and documentation, document platform coverage and
  third-party licenses, and validate real media processing in the three-OS CI matrix.

### Fixed

- Decode captured FFmpeg diagnostics as UTF-8 with replacement for malformed bytes,
  preventing Windows locale decoding errors from hiding failures on Unicode paths.

## [0.5.0] - 2026-10-20

### Added

- Guided Chinese interactive menus for media, subtitles, comments, reply
  threads, batch downloads, explicit QR login, account status and session
  settings. Task summaries, structured output lists, login recovery and
  failed-only batch retries make the workflow discoverable without CLI syntax.
- Explicit configuration export creates a new TOML file without overwriting
  existing settings or persisting proxy authentication.

### Changed

- The interactive home opens without login, network or downloader checks.
  Rich and Questionary provide presentation and input, with numbered menus
  for dumb terminals or redirected output and clean cancellation back to home.
- Interactive navigation now refreshes the current page and shows a location
  breadcrumb. Forms retain concise answers; informational results wait for
  return, while failed native downloads keep their diagnostics visible.
- Terminal zoom and resizing reflow the page and input together, preserving
  menu selection and typed text. Compact cards and scrollable page content
  keep small viewports usable; login never displays a clipped QR image.
- Media downloads retain the UTF-8 pre-query and yt-dlp's native progress;
  live UI updates stop before the subprocess owns the terminal. CLI and
  interactive controllers share operations without importing UI in backends.
- Reorganized all four help pages into examples, options, usage notes and
  default directories. Chinese text, paths and usage lines wrap to terminal
  display width; repeated explanations are condensed.
- Rebuilt the Chinese README around an actual interactive-menu preview,
  installation and task examples; detailed behavior lives in a separate guide.

## [0.4.9] - 2026-10-19

### Changed

- All four CLI help pages now use Chinese task-oriented examples and grouped
  options, with login guidance, configuration precedence and built-in paths.
  Clarified that `-v` keeps the video's sound without extracting a separate
  audio file, how to find a reply thread's root ID, and each command's limits.
- Help now shows symbolic directory defaults for Windows, macOS and Linux,
  without expanding personal paths. Documented which files are generated and
  the boundaries of platform directory support.
- Project guidance now uses symbolic home-directory examples and aligns its
  development and release commands with the existing toolchain.

## [0.4.8] - 2026-10-15

### Fixed

- SRT subtitles now use UTF-8 with BOM and CRLF line endings on all platforms.
  This resolves the reported garbled text and all-at-once subtitle display in
  the user's Microsoft player, while preserving cue text and timestamps.

## [0.4.7] - 2026-09-28

### Changed

- Release preparation now derives the dated changelog heading and comparison
  links from the package version. After the tag publishes to PyPI, the release
  workflow creates the GitHub Release from that version's changelog section.

## [0.4.6] - 2026-09-28

### Added

- `bili-dl login` now displays Bilibili's temporary confirmation link and offers
  `--url-only` for terminals that cannot show a QR code. The terminal QR uses
  half-height Unicode blocks and a solid black-on-white background where ANSI
  colors are available; it is omitted when it cannot fit in the visible terminal.

### Fixed

- Login now reports the first "scanned but unconfirmed" state once and explains
  how to restart after switching App accounts. Ctrl+C during login reports an
  interrupted login instead of an interrupted download.

## [0.4.5] - 2026-09-21

### Fixed

- The `--full` flag's help text was unusable on Python 3.14: argparse started
  validating `%`-sequences in help strings at `add_argument` time, and the
  literal "~5%" text was parsed as a bad octal format specifier, crashing the
  `comments`/`replies` commands on startup. Help text no longer uses literal
  `%`. A regression test formats every parser's help so all supported Python
  versions catch this class of bug.
- CI test matrix now includes Python 3.14 on Ubuntu (single extra job), closing
  the version-behavior blind spot for newest-Python-only checks with minimal CI
  cost.

## [0.4.4] - 2026-09-21

### Changed

- `comments`/`replies` now save lean, reading-oriented records by default
  (`schema_version: 2`): reply-tree IDs, epoch `ctime` plus a local-timezone
  readable `time`, like/reply counts, author `mid`/`uname` with `level` and
  official verification when present, message text and picture URLs, plus inline
  `pinned`, UP-liked and IP-location marks when applicable. Protocol noise such
  as avatar/pendant/nameplate/VIP rendering config — about 95% of the raw
  response bytes — is dropped after protocol validation, shrinking real exports
  ~20x and ending editor stalls on multi-KB single-line records. The reply tree,
  completeness semantics and atomic streaming format are unchanged.

### Added

- `--full` flag on `comments`/`replies` keeps the raw Bilibili comment objects
  (embedded child reply previews are still removed in both modes).

## [0.4.3] - 2026-09-21

### Added

- `bili-dl comments URL` downloads API-visible main comments to atomic UTF-8
  JSON. It defaults to newest order, supports the website-style
  session-bound hot order with `--sort hot`, and accepts `--limit N` for an exact
  cap on unique comments.
- `bili-dl replies URL ROOT_ID` downloads a root comment and its child replies;
  the default is the complete visible thread, while `--limit N` includes the root
  in the requested count.
- Native WBI key extraction and signing, including strict key-source validation,
  JavaScript-compatible query encoding, key refresh after signature rejection,
  bounded transient retries and sequential request pacing.

### Changed

- Moved BV/AV, short-link and video-metadata resolution into a shared content
  boundary used by subtitles and comments. Comment commands reuse the existing
  Cookie, automatic-renewal, proxy, config and video-output settings without
  requiring yt-dlp or ffmpeg.
- Comment JSON is streamed to a same-directory temporary file and atomically
  published only after a successful run. Result metadata distinguishes the
  API-reported total from the actually enumerable count and records whether the
  run reached the end or stopped at the requested limit.

### Tests

- Added fixed WBI vectors plus pagination, deduplication, pinned-comment, limit,
  retry, key-refresh, atomic-output, error-privacy and CLI coverage. Live smoke
  tests exercised newest/hot main pages and a multi-page reply thread without a
  browser.

### Fixed

- Remove embedded reply previews from comment records so root-only and limited
  downloads cannot silently include extra child comment bodies. Validate page
  numbers, root ownership, cursor flags and list types before saving.
- Confirm thread completion with an empty page instead of trusting mutable
  counters. Do not replay failed hot-order requests whose server-side progress
  is unknown; refresh signatures on safe retries and detect cursor cycles.
- Cover header writing, record writing, replacement and cancellation with one
  atomic file transaction. Ctrl+C returns 130; failed runs preserve old output.
- Split comment protocol handling from a shared download loop, reuse video API
  response handling for subtitles, and report actual progress without treating
  API totals (which may include children) as main-comment totals.
- Treat truncated HTTP bodies and malformed UTF-8 as safe transport failures;
  malformed WBI/video URLs no longer escape the safe error boundary.

## [0.4.2] - 2026-09-20

### Added

- `-s` / `--subtitle` selects subtitle-only downloads in one-shot, batch and
  interactive modes (`s`, also available as the configured default). It saves
  only the first returned track as UTF-8 SRT with cue start/end timestamps,
  respects the selected video part, and supports BV/AV inputs and short links.
- Subtitle downloads reuse the existing login, renewal, proxy and output-dir
  settings without requiring yt-dlp or ffmpeg. No-track, login and request
  failures are reported explicitly; failed downloads preserve existing output.

### Changed

- Split media execution and subtitle fetching behind the common download
  dispatcher and shared config/result contracts. Output directories are prepared
  only for the selected mode; existing media download and post-processing
  behavior remains in the media backend.
- Share CookieJar loading through the HTTP transport for session renewal and
  authenticated content requests. Subtitle CDN requests carry no session cookie.

## [0.4.1] - 2026-09-19

### Fixed

- Decode gzip-compressed Bilibili authentication responses before parsing them.
  The `correspond` renewal endpoint may return gzip even when the client requests
  `identity`; treating those bytes as UTF-8 made an otherwise valid session report
  that Bilibili had not returned a renewal credential.
- Force UTF-8 only for yt-dlp's machine-readable filename prediction. This keeps
  characters outside the Windows system code page, such as `⧸`, aligned with the
  Unicode filename yt-dlp writes to disk without changing terminal encoding or the
  real download process.
- Remove an inherited `PYTHONHOME` only from yt-dlp subprocesses. This prevents
  `uv run bili-dl` from starting an externally installed yt-dlp with uv's different
  Python standard library and failing with `SRE module mismatch`.

## [0.4.0] - 2026-09-11

### Added — Browser-independent QR login and Web-session renewal

- `bili-dl login` opens an isolated Bilibili Web QR-login session. It never
  reads a browser profile or browser cookies, and does not require a specific
  browser to exist on the user's machine.
- QR rendering and the audited RSA-OAEP implementation (`qrcode`,
  `cryptography`) are bundled runtime dependencies. Login and renewal work
  after the normal installation; users do not need to choose or install an
  extra feature package.
- The received Bilibili-only cookie set is checked with `nav` before an
  atomic replacement of `cookies_bilibili.txt`; a failed or unreachable check
  leaves any existing cookie file untouched.
- Successful QR login persists the returned refresh credential separately in
  Git-ignored `auth_state.json`. Before downloading, Bilibili's `cookie/info`
  endpoint is checked at most once per UTC day. If it requests renewal, the
  tool follows `correspond → refresh → confirm`, validates the returned Cookie
  before replacing the old file, then confirms the old refresh credential.
- Renewal state is bound to its Cookie session with a one-way SESSDATA
  fingerprint. Re-login, manual Cookie imports, and partial write failures can
  no longer make the tool send an old refresh token with a different session.
- Download validity and renewal capability are now distinguished: a session
  without `bili_jct` may still download, but it cannot be reported as eligible
  for automatic renewal.
- If confirming the old refresh token fails after a successful refresh, the
  pending confirmation is kept in `auth_state.json` and retried before a later
  daily renewal check instead of being silently forgotten.
- Login and renewal writes are serialized across processes with `filelock`.
  Lock contention skips only the current renewal attempt, so an already valid
  download session is not blocked.
- A failed renewal check never interrupts a currently valid download session
  or triggers an implicit QR prompt. Bilibili can still expire or revoke a
  session, in which case the user explicitly runs `bili-dl login` again.
- `bili-dl --status` shows only user-meaningful state: the logged-in account,
  Bilibili's current renewal requirement, and whether automatic renewal is
  enabled. It needs no download tools and never downloads, prompts, or
  refreshes a session.
- `bili-dl login` now reads `config.toml` (or `--config FILE`) so a configured
  `cookie_dir` is shared consistently by login, status checks, and downloads.

### Changed — Unified authentication transport

- QR login, `nav` validation, renewal checks, refresh, and confirmation now
  use one internal HTTP transport for browser headers, timeouts, Cookie jars,
  JSON decoding, and display-safe error classification. Protocol modules no
  longer maintain subtly different urllib wrappers.
- Proxy resolution is now a single CLI/config/environment policy shared by
  downloads and every Bilibili session API. `bili-dl login` accepts
  `--proxy`; an explicit empty config value still disables environment proxy
  inheritance. yt-dlp now receives its documented empty proxy argument for
  direct connections instead of silently re-reading inherited proxy variables.
- Proxy parameters are keyword-only at the authentication/store boundary so
  future call sites cannot silently confuse transport policy with paths or
  credentials. `--insecure` remains deliberately limited to yt-dlp: login and
  session APIs never disable TLS verification.

### Fixed — Deterministic release artifacts

- The source distribution now uses an explicit allowlist, so local research,
  generated output, `.env` files, Cookies, and authentication state cannot be
  captured from a developer's working tree and uploaded to PyPI.
- The publish workflow now checks package metadata, rejects forbidden sdist
  entries, installs and starts the built wheel, and verifies that the Git tag
  exactly matches the package version before invoking PyPI trusted publishing.

### Tests

- Added protocol and transaction coverage for QR refresh-token receipt,
  refresh-state atomic storage, daily no-refresh checks, staged Cookie
  replacement, session-binding rejection, old-token confirmation,
  transport error safety, and end-to-end proxy propagation (218 tests; total
  coverage 87%, shared transport 96%).

## [0.3.0] - 2026-08-14

### Changed — Line-ending normalization

- Added `.gitattributes` (`* text=auto` + `*.py text eol=lf`) so all Python
  files are committed and checked out as **LF** regardless of platform.
  Previously the repo relied solely on `core.autocrlf=true`, which left the
  working tree in a mixed CRLF/LF state: `git status` reported phantom
  modifications (index stat cached CRLF sizes) that `git diff` showed as
  empty — confusing on both Windows and WSL.
- Renormalized the whole tree (`git add --renormalize`) and rebuilt the two
  stale CRLF files (`src/bili_dl/__init__.py`, `tests/test_paths.py`) as LF.

### Docs — Windows Controlled Folder Access caveat

- Added a README section explaining that Windows Defender CFA silently
  blocks unsigned `ffmpeg`/`yt-dlp` from writing library folders
  (`~/Videos`, `~/Music`), failing with a misleading `Could not write header
  ... No such file or directory`. Includes how to whitelist the binaries and
  the pitfall that the `current` junction path does **not** match CFA's
  resolved real path (AGENTS.md §2.24). No code change — a user's CFA
  setting is a system config, not a product bug; changing default output
  dirs to dodge it would be over-fitting to a machine-specific setup.

### Added — Error diagnosis (self-explaining failures)

- **CFA detection on ffmpeg write failure**: `ffmpeg.py` gains
  `_cfa_enabled()` (registry probe of `EnableControlledFolderAccess`) and
  `_cfa_hint()` (fires only when the target parent dir exists *and* is
  writable *and* CFA is on — the exact "silently disguised denial"
  signature). Both `repair_audio_container` and `extract_audio` now append
  a targeted hint to their failure messages, so a blocked write says
  "可能被 Windows 受控文件夹访问拦截" instead of a bare
  `No such file or directory`.
- **Top-level unexpected errors now print a full stack trace + environment**
  info (`bili-dl <version> | Python <ver> | <platform>`) instead of only the
  exception message — users can copy the complete trace to an issue instead
  of pasting a one-liner.

### Tests

- 8 new tests (160 → 167): `_cfa_enabled` (non-Windows / registry 1 / 0),
  `_cfa_hint` (fires only when blocked, non-Windows, missing parent),
  repair/extract failure messages carry the hint, top-level exception prints
  traceback + env info.
- Coverage stays at 98% (was 98%).

## [0.2.9] - 2026-06-28

### Fixed — Follow-up from third-party review (3 issues)

- **Config `proxy = ""` semantics**: `settings.load` no longer coerces an
  explicit empty proxy string to `None`. A user writing `proxy = ""` in
  `config.toml` means "I want no proxy" — previously `""` was silently
  normalised to `None`, which triggered the environment-variable fallback
  (`HTTPS_PROXY`/`HTTP_PROXY`) and caused the tool to use a system proxy
  despite the explicit disable. Now `""` is preserved through the merge chain
  and blocks the env fallback.
- **Docstring priority**: `cli.py` module docstring now correctly states CLI >
  config > env (matching the actual `_merge_settings` implementation and
  AGENTS.md §2.17). Previously it claimed env took precedence over config,
  which was the opposite of reality.
- **Phase 1 exit-code alignment**: `downloader.py` Phase 1 (predict) no longer
  fails when yt-dlp returns a non-zero exit code but stdout contains a valid
  path — same "trust the artifact, not the exit code" philosophy as Phase 2
  (§2.11). Returncode ≠ 0 now triggers a warning instead of abandoning the
  download.
- **AGENTS.md test count**: synced stale `159→158→159` after removing and
  re-adding tests across two commits.

## [0.2.7] - 2026-06-28

### Fixed — Audit optimisation

After a comprehensive review found a coverage gap (63% vs claimed 87%),
missing CI fail-under gate, and 5 minor issues, every finding was addressed:

- Proxy env vars now accept lowercase (`https_proxy`/`http_proxy`) alongside
  uppercase, matching curl/git/requests convention.
- `settings.load` type-checks `insecure`: non-bool values (e.g. `"yes"`, `1`)
  are coerced to `None` so downstream `cfg.insecure or False` can't pick up a
  truthy string.
- `_extract_sessdata` now matches by Netscape column 6 (`fields[5] ==
  "SESSDATA"`) instead of substring `"SESSDATA" in line` — a cookie value
  containing `"SESSDATA"` would previously have falsely matched.
- `cookiesource`: shared `_first_bili_source()` helper eliminates the
  duplicated scan loop between `find_source` and `import_cookie`.
- `ffmpeg` temp file name gets a random `uuid` suffix, preventing same-stem
  concurrent-repair collisions.

### Changed

- CI: `coverage report --include="src/bili_dl/*" --fail-under=70` gates the
  coverage job — a drop below 70% now fails CI (previously reported without
  enforcing a floor).

### Tests

- Coverage raised from 63% to **98%** (107 → 159 tests). Backfilled branch
  tests for every module: `cli` (+19), `ui` (+11), `ffmpeg` (+8),
  `cookiesource` (+13), `cookiestore` (+8), `downloader` (+3), `settings`
  (+2), `paths` (+2).

## [0.2.6] - 2026-06-28

### Fixed — Audit follow-up (11 issues)
Comprehensive review identified 11 issues across code, tests, docs, and
project metadata. All fixed in this release.

**Code:**
- `ui.prompt`: prompt text now goes to **stderr** (was stdout via `input`).
  The prompt is messaging, not primary output — keeps `bili-dl | grep`
  clean even in the REPL. (clig.dev §Output)
- `cookiestore._nav_probe`: `JSONDecodeError` (B站 returns HTML instead of
  JSON) now classified as `"badjson"`, not lumped into `"network"`.
  `validate` reports "B 站返回非 JSON 内容（可能被风控或接口变更）" instead
  of the misleading "网络/SSL 错误". (AGENTS.md §2.20)
- `cookiesource.import_cookie`: removed duplicate directory glob. The
  candidate scan logic is now in a shared `_candidates()` helper used by
  both `find_source` and `import_cookie`; `import_cookie` no longer calls
  `find_source` then re-globs.

**Metadata:**
- `pyproject.toml`: removed `Python :: 3.14` classifier (CI only tests
  3.11 + 3.13 — declaring an untested version is misleading).

**Docs:**
- README: added **Limitations** section declaring `--no-playlist` (single
  video only), sequential batch downloads, re-download overwrites, and the
  Windows CJK filename trade-off.
- AGENTS.md: synced stale descriptions — `.python-version` (3.9→3.11),
  `uv venv` command (3.9→3.11), §2.16 CI matrix note (added v0.2.0
  3.11+3.13 clarification), §7 release flow (`3平台×5版本`→`3平台×2版本`,
  `curl -k`→`gh release create`).
- AGENTS.md §6: updated SteamTools/MITM note — `gh` CLI is now usable
  directly (curl -k workaround retired, history retained for recurrence).
- CHANGELOG v0.2.4: fixed self-contradictory `--retries 10` wording.

### Added
- `uv.lock` committed for reproducible builds.
- 2 new tests: `test_nav_probe_badjson`, `test_validate_degrades_on_badjson`.
- `test_prompt_reads_stdin` now asserts prompt text goes to stderr.

## [0.2.5] - 2026-06-28

### Fixed
- Cookie directory (`%APPDATA%\bili-dl\` on Windows) is now created at
  startup alongside video/audio directories. Previously the folder didn't
  exist until the user manually created it — making the "put your cookie
  file here" instruction impossible to follow on a fresh install.

## [0.2.4] - 2026-06-28

### Fixed — Comprehensive robustness audit (8 issues)

After a user experienced a bare `[失败]` on a friend's machine with no
way to diagnose the cause, a full robustness audit was performed across
all source files. Every error path now either includes the actual error
detail or degrades gracefully — no bare messages, no unhandled crashes.

**Error messages now include the actual failure reason:**
- Phase 1 predict failure: includes yt-dlp's stderr last line
  (`[失败] 无法获取视频信息: <yt-dlp error>`)
- ffmpeg repair/extract failure: includes ffmpeg's stderr
  (`[失败] 容器修复失败: <ffmpeg error>，保留原文件`)
- File-not-found in repair: includes the path
  (`[失败] 待修复的音频文件不存在: <path>`)

**Unhandled exceptions now caught (no more stack traces):**
- `cookiestore._nav_probe`: `json.JSONDecodeError` caught (B站 returns
  HTML instead of JSON)
- `cli.main`: top-level try/except catches any unexpected exception,
  prints friendly message + issues URL instead of stack trace
- `cli.ensure_dir`: OSError caught (permission denied / disk full /
  path too long)
- `cli._read_batch_urls`: OSError caught (file unreadable)
- `ffmpeg.extract_audio`: `mkdir` OSError caught
- `ffmpeg.repair_audio_container`: `replace`/`stat` OSError caught
  (WinError 32 file locking, permission denied)
- `cookiesource.import_cookie`: `write_text` OSError caught

**Download resilience:**
- yt-dlp now gets `--retries 10` (explicit, ensuring both fragment and
  .part-rename retries are at 10 rather than relying on defaults). More
  chances to recover from transient WinError 32 file locking.

### Tests
- `test_ffmpeg.py` rewritten: mocks `subprocess.run` (was `subprocess.call`),
  tests stderr in error messages, tests mkdir failure.
- 105 tests total (up from 104).

## [0.2.3] - 2026-06-28

### Fixed — Error message UX
Phase 2 failure message changed from bare `[失败]` to
`[失败] 下载未完成 — 请查看上方 yt-dlp 输出获取详细错误信息`.
A bare `[失败]` with no context is hostile UX (clig.dev §Errors:
"Catch errors and rewrite them for humans"). yt-dlp's error output
scrolls by above; the new message directs the user to look there.

## [0.2.2] - 2026-06-28

### Fixed — Phase 2 returncode regression (friend's machine bug)
v0.1.8 introduced `returncode != 0` as a Phase 2 failure condition. yt-dlp
returns non-zero exit codes for warnings (merge warnings, version diffs,
transient issues) even when the file is written correctly. This caused `[失败]`
on some machines where yt-dlp's exit behaviour differs — the download actually
succeeded but was reported as failure with no detail.

Fix: Phase 2 now only checks `not out_path.exists()`. File exists = success.
Non-zero returncode appends a `[警告]` message but does not block the download
or post-processing. The file is the ground truth; exit codes are advisory.

Phase 1 predict is unchanged (there's no file to check, so returncode +
stdout are needed). (AGENTS.md §2.11 updated.)

### Added
- `test_download_phase2_nonzero_but_file_exists`: returncode≠0 + file exists
  → success with warning. (104 tests total.)

## [0.2.1] - 2026-06-28

### Changed — clig.dev compliance (essential rules)
Audited against [clig.dev](https://clig.dev/) and fixed 4 essential violations.

- **stdout/stderr separation**: all terminal messages now go to `stderr`
  (`ui.*` uses `print(..., file=sys.stderr)`). The primary output is files
  on disk; all text is messaging. `bili-dl URL | grep` is now clean.
- **`NO_COLOR` env var**: `ui._init()` checks `NO_COLOR` (non-empty) and
  `TERM=dumb` to disable colors (no-color.org standard).
- **`--no-color` flag**: explicit `ui.disable_color()` before any output.
- **stdin TTY guard**: if `stdin` is not a TTY and no URL is given, error
  out instead of entering REPL (clig.dev §Interactivity).
- **`HTTP_PROXY`/`HTTPS_PROXY` env vars**: proxy precedence is now
  CLI `--proxy` > config `proxy` > `HTTPS_PROXY` > `HTTP_PROXY` > empty.
- **help text**: added 4 examples + GitHub issues link (clig.dev §Help).

### Added
- 8 new tests (103 total): stdin TTY guard, env var proxy fallback,
  `--no-color` flag, help text validation, stderr assertion.

## [0.2.0] - 2026-06-28

### Added — Two feature modules
- **TOML config file** (`config.toml`): set defaults for `mode`, `proxy`,
  `insecure`, `video_dir`, `audio_dir`, `cookie_dir` without repeating CLI
  flags. CLI flags always override config values. Use `--config FILE` to
  override the config path. New module: `src/bili_dl/settings.py`.
- **Batch download** (`--batch-file FILE`): download a list of URLs from a
  text file (one URL per line, `#` comments). Reports success/failure count;
  exit code 0 if all succeed, 1 if any fail.

### Changed
- **Minimum Python version raised to 3.11** (was 3.9). `tomllib` is stdlib
  since 3.11, preserving the zero-dependency constraint. TOML is used instead
  of INI because it is the Python ecosystem standard (PEP 518/621).
- CI Python matrix: 3.11 + 3.13 (was 3.9 + 3.13).
- `--insecure` and `--proxy` now use `default=None` to distinguish "not
  specified" from "explicitly set", enabling proper config-file fallback.

### Tests
- `tests/test_settings.py` (6 tests): missing/complete/partial/empty config,
  empty-proxy handling, malformed TOML error.
- `tests/test_cli.py` expanded (10 new): config merge precedence, config
  file loading in main(), batch file parsing, batch download success/failure,
  empty batch file.
- Total: 92 tests (up from 76).

## [0.1.9] - 2026-06-28

### Removed — Simplification (KISS regression)
Inspired by Bryan Cantrill's "The Peril of Laziness Lost": LLMs lack the
virtue of laziness — work costs nothing, so they stack more rather than
simplify. This release does the opposite: removes abstractions that made
the system *larger* without making it *simpler*.

- **`MsgLevel` Literal type** deleted. 4 string values don't warrant a
  `Literal` type alias imported across 5 files. `_EMITTERS` runtime
  `KeyError` catches typos; `str` is simpler. (AGENTS.md §2.16)
- **`NavProbeResult` dataclass** deleted. Used in exactly one function and
  one caller — a `tuple[Optional[dict], Optional[str]]` return is lighter.
  The HTTP-vs-network error distinction (v0.1.8) is preserved.
- **25 tautological tests** deleted (101 → 76). These tested Python itself
  (dict lookup, dataclass defaults, `==` operator) not our code. Coverage
  91% → 87% — the lost 4% was zero-signal noise.
- **CI Python matrix** trimmed from 5 versions (3.9-3.13) to 2 (3.9 + 3.13).
  A zero-dependency 500-line package with no version-specific code gets no
  signal from intermediate versions.

### Changed
- `_nav_probe` `except Exception` fallback merged with `URLError` into
  `except (URLError, OSError)` — same behaviour, less code.

## [0.1.8] - 2026-06-28

### Changed — Type safety & error precision
- **mypy strict enforced**: all source files pass `mypy --strict`. CI lint job
  and publish prerequisite now run mypy. `pyproject.toml` `[tool.mypy]` set to
  `strict=true, python_version="3.10"`.
- **`MsgLevel` Literal type**: all `*Result.messages` levels are now
  `Literal["info","ok","warn","error"]` (defined in `config.py`). `cli._EMITTERS`
  typed as `dict[MsgLevel, Callable[[str], None]]`. Typos in message levels are
  caught at type-check time.
- **`_nav_probe` error classification** (AGENTS.md §2.6 follow-up): `except Exception`
  replaced with separate `HTTPError` / `URLError` handlers. Returns
  `NavProbeResult(data, error)` where error is `"network"` or `"http:{status}"`.
  `validate` now reports "HTTP 412（可能被风控）" instead of the misleading
  "网络/SSL 错误" when Bilibili returns an HTTP error.
- **REPL EOFError handling**: `cli._repl` catches `EOFError` from `input()` so
  `bili-dl` exits cleanly when stdin is closed/redirected.

### Added — Test coverage (63% → 91%)
- `tests/test_ffmpeg.py` (10 tests): mock subprocess for repair/extract branches.
- `tests/test_ui.py` (14 tests): _init TTY/VT, colorize ANSI, mode_label.
- `test_downloader.py` expanded (7 new): mock subprocess for download() Phase 1/2.
- `test_cookiestore.py` expanded (8 new): mock urllib for _nav_probe
  success/HTTP-error/URL-error; mock _nav_probe for validate message precision.
- `test_cli.py` expanded (9 new): mock dependencies for main() flow, EOF exit.
- Total: 101 tests (up from 53).

### CI
- Python matrix expanded: 3.9, 3.10, 3.11, 3.12, 3.13 (was 3.9, 3.13).
- New `coverage` job: runs on ubuntu with `coverage report`.
- `lint` job now runs `mypy src/bili_dl` in addition to ruff.
- `publish.yml` test prerequisite now includes mypy.

## [0.1.7] - 2026-06-28

### Changed — Architecture refactoring
- **Layered separation**: logic modules (`cookiesource`, `cookiestore`, `ffmpeg`,
  `downloader`) no longer call `ui.*` directly. They return `*Result` dataclass
  objects with structured `messages: list[tuple[str, str]]`. The controller
  (`cli.py`) is the sole presentation layer, mapping messages to colored output
  via `_emit()`.
- **Module split**: `cookies.py` split into `cookiesource.py` (source detection
  + import) and `cookiestore.py` (validation + `ensure_cookie` orchestration).
  Each module now has a single responsibility.
- **Domain encapsulation**: `cookiestore.ensure_cookie()` encapsulates the
  validate → import → re-validate flow. `cli.py` calls one function instead of
  coordinating internal module details.
- **Parameter object**: `download()` reduced from 11 keyword args to
  `download(url, cfg: DownloadConfig)`. New fields can be added to
  `DownloadConfig` without breaking call sites.

### Added
- `tests/test_cookiesource.py` (12 tests) + `tests/test_cookiestore.py` (7 tests)
  replacing `test_cookies.py`.
- `test_downloader.py` updated for `DownloadConfig` interface (9 tests).
- Total test count: 53 (up from 43).

### Removed
- `cookies.py` (split into `cookiesource.py` + `cookiestore.py`).
- `test_cookies.py` (split into `test_cookiesource.py` + `test_cookiestore.py`).
- Dead code: `suspect_cookie_files()` and `find_ffprobe()` (never called).

## [0.1.6] - 2026-06-28

### Changed
- Version is now sourced dynamically from `__init__.py` via hatchling's
  `dynamic = ["version"]`, eliminating the manual two-place version sync
  that caused the v0.1.1 incident.
- README cookie wording now says "Bilibili-domain entries" instead of
  specifically `.bilibili.com`, matching the actual filter behaviour
  (`www.bilibili.com` entries are kept too).

### Fixed
- nav API probe no longer makes a redundant second request just to fetch
  the username — both `isLogin` and `uname` come from a single call.
- Phase 2 download now checks yt-dlp's return code; a non-zero exit is
  reported as failure even if a partial file was written to disk.

### Added
- Unit tests for `downloader._common_args`, `_template_for`, `_format_for`
  and `cli._build_parser` (previously untested pure logic).
- `test_www_bilibili_kept` asserting `www.bilibili.com` entries are kept.

### CI
- `publish.yml` now requires the test job to pass before publishing to PyPI.

## [0.1.5] - 2026-06-28

### Changed
- Cookie source auto-detection: any `.txt` file containing Bilibili entries is
  automatically recognised — no longer requires a specific filename. The old
  `cookies_all.txt` is still picked up transparently.
- Error message for missing cookies now prints the full target directory path
  and removes the specific browser extension recommendation.

### Removed
- `ALL_COOKIE_FILENAME` constant (no longer needed with auto-detection).

## [0.1.4] - 2026-06-28

### Removed
- Dead constant `MERGED_MODES` from `config.py` (never referenced).

## [0.1.3] - 2026-06-28

### Changed
- Linux: audio download directory changed from `~/.local/share/bili-dl/audio` to `~/Downloads/bilibili_audio`, symmetric with video path.

## [0.1.2] - 2026-06-28

### Fixed
- #HttpOnly_ cookie lines from browser exports (Cookie-Editor etc.) are no longer treated as comments and skipped. SESSDATA with this prefix is now correctly extracted and validated.

## [0.1.1] - 2026-06-27

### Fixed
- Fix version string in `__init__.py` after v0.1.0 release.

## [0.1.0] - 2026-06-27

### Added
- Initial public release.
- Three download modes: `all` (video+audio merged to MP4), `v` (video only),
  `a` (audio only, M4A).
- Cookie management: extract only `.bilibili.com` entries from a
  `cookies_all.txt` Netscape export into a dedicated `cookies_bilibili.txt`,
  with on-disk backup before overwrite.
- Online Cookie validity check via the Bilibili `/x/web-interface/nav` API
  with graceful degradation to local-only validation on network errors.
- Audio container standardization via ffmpeg zero-copy remux
  (`-c:a copy -movflags +faststart`) for both `all` and `a` paths —
  produces `moov`-first ISOM containers friendly to foobar2000 and others.
- Cross-platform path defaults (Windows Videos/Music, macOS Movies/Music,
  Linux `~/Downloads/bilibili_videos` / `~/.local/share/bili-dl/audio`).
- Interactive REPL mode plus one-shot non-interactive mode (`bili-dl <URL>`).
- CLI flags: `--all/-v/-a` modes, `--proxy`, `--insecure/-k`,
  `--output-dir/--audio-dir`, `--cookie-dir`.
- TLS certificate verification enabled by default; opt-out via `-k`.
- MIT-licensed, zero runtime Python dependencies (stdlib only).

### Fixed
- nav API probe now sends a browser User-Agent; previously Bilibili returned
  HTTP 412 to `Python-urllib/x.y` and the broad `except` silently degraded to
  local-only validation, masking the real cause as a "network/SSL error".

### Changed
- `--version` is now exposed as `-V` (capital), since `-v` is taken by
  `--video`. Matches yt-dlp / curl / pip convention.

[Unreleased]: https://github.com/Echoziness/bili-dl/compare/v2.1.0...HEAD
[2.1.0]: https://github.com/Echoziness/bili-dl/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Echoziness/bili-dl/compare/v1.5.6...v2.0.0
[1.5.6]: https://github.com/Echoziness/bili-dl/compare/v1.5.5...v1.5.6
[1.5.5]: https://github.com/Echoziness/bili-dl/compare/v1.5.4...v1.5.5
[1.5.4]: https://github.com/Echoziness/bili-dl/compare/v1.5.3...v1.5.4
[1.5.3]: https://github.com/Echoziness/bili-dl/compare/v1.5.2...v1.5.3
[1.5.2]: https://github.com/Echoziness/bili-dl/compare/v1.5.1...v1.5.2
[1.5.1]: https://github.com/Echoziness/bili-dl/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/Echoziness/bili-dl/compare/v1.4.8...v1.5.0
[1.4.8]: https://github.com/Echoziness/bili-dl/compare/v1.4.7...v1.4.8
[1.4.7]: https://github.com/Echoziness/bili-dl/compare/v1.4.6...v1.4.7
[1.4.6]: https://github.com/Echoziness/bili-dl/compare/v1.4.0...v1.4.6
[1.4.0]: https://github.com/Echoziness/bili-dl/compare/v1.3.5...v1.4.0
[1.3.5]: https://github.com/Echoziness/bili-dl/compare/v1.3.0...v1.3.5
[1.3.0]: https://github.com/Echoziness/bili-dl/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/Echoziness/bili-dl/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/Echoziness/bili-dl/compare/v1.1.7...v1.2.0
[1.1.7]: https://github.com/Echoziness/bili-dl/compare/v1.1.6...v1.1.7
[1.1.6]: https://github.com/Echoziness/bili-dl/compare/v1.1.5...v1.1.6
[1.1.5]: https://github.com/Echoziness/bili-dl/compare/v1.1.0...v1.1.5
[1.1.0]: https://github.com/Echoziness/bili-dl/compare/v0.5.2...v1.1.0
[0.5.2]: https://github.com/Echoziness/bili-dl/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/Echoziness/bili-dl/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/Echoziness/bili-dl/compare/v0.4.9...v0.5.0
[0.4.9]: https://github.com/Echoziness/bili-dl/compare/v0.4.8...v0.4.9
[0.4.8]: https://github.com/Echoziness/bili-dl/compare/v0.4.7...v0.4.8
[0.4.7]: https://github.com/Echoziness/bili-dl/compare/v0.4.6...v0.4.7
[0.4.6]: https://github.com/Echoziness/bili-dl/compare/v0.4.5...v0.4.6
[0.4.5]: https://github.com/Echoziness/bili-dl/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/Echoziness/bili-dl/compare/v0.4.3...v0.4.4
[0.4.3]: https://github.com/Echoziness/bili-dl/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/Echoziness/bili-dl/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/Echoziness/bili-dl/compare/v0.4.0...v0.4.1
[0.1.0]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.0
[0.1.1]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.1
[0.1.2]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.2
[0.1.3]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.3
[0.1.4]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.4
[0.1.5]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.5
[0.1.6]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.6
[0.1.7]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.7
[0.1.8]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.8
[0.1.9]: https://github.com/Echoziness/bili-dl/releases/tag/v0.1.9
[0.2.0]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.0
[0.2.1]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.1
[0.2.2]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.2
[0.2.3]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.3
[0.2.4]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.4
[0.2.5]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.5
[0.2.6]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.6
[0.2.7]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.7
[0.2.8]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.8
[0.2.9]: https://github.com/Echoziness/bili-dl/releases/tag/v0.2.9
[0.3.0]: https://github.com/Echoziness/bili-dl/releases/tag/v0.3.0
[0.4.0]: https://github.com/Echoziness/bili-dl/releases/tag/v0.4.0
