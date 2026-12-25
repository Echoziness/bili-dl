<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg" alt="bili-dl — Cross-platform Bilibili media, lossless Hi-Res audio, subtitle & comment-tree toolkit" width="760">
</picture>

<br>

[简体中文](https://github.com/Echoziness/bili-dl/blob/main/README.md) · **English**

<p>
  <strong>Batteries-included cross-platform Bilibili media &amp; content toolkit</strong><br>
  Zero-UI synchronous Python SDK · Machine-readable NDJSON CLI · Borderless Textual TUI · Bundled FFmpeg
</p>

[![PyPI](https://img.shields.io/pypi/v/bili-dl?style=flat-square&logo=pypi&logoColor=white&color=00a1d6)](https://pypi.org/project/bili-dl/)
[![Downloads](https://img.shields.io/pypi/dm/bili-dl?style=flat-square&color=fb7299&label=downloads)](https://pypi.org/project/bili-dl/)
[![CI](https://img.shields.io/github/actions/workflow/status/Echoziness/bili-dl/ci.yml?branch=main&style=flat-square&logo=github&label=CI)](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#one-core-three-interfaces">Architecture</a> ·
  <a href="#engineering-highlights">Highlights</a> ·
  <a href="#python-sdk">Python SDK</a> ·
  <a href="#command-reference">Commands</a> ·
  <a href="https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md">Docs</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download.png">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download-light.png">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download.png" alt="bili-dl full-screen Textual TUI download and video preview" width="100%">
</picture>

</div>

## Quick Start

Requires Python 3.11+. Both `yt-dlp` and a platform-native FFmpeg binary (via `imageio-ffmpeg`) are bundled automatically — zero manual setup on Windows, macOS, and Linux:

```bash
# Try instantly without installing (recommended)
uvx bili-dl auth login
uvx bili-dl

# Or install globally as a CLI tool
pipx install bili-dl          # or: uv tool install bili-dl

# Or add as a Python SDK dependency
pip install bili-dl
```

Pass any Bilibili URL, BV/AV ID, `b23.tv` short link, or share text:

```bash
bili-dl                                           # Launch borderless full-screen TUI (4 calibrated themes)
bili-dl BV1Got26ZE5K                              # Download video + lossless audio with native MP4/M4A metadata tags
bili-dl -a BV1Got26ZE5K                           # Extract lossless audio only (repairs 24-bit FLAC tail packets, preserves AAC delay)
bili-dl -s --all-subs BV1Got26ZE5K                # Export all WBI-signed subtitle tracks as UTF-8 BOM + CRLF SRT
bili-dl comments BV1Got26ZE5K --with-replies      # Export nested comment + reply tree JSON with rate-limit guardrails
bili-dl --json info BV1Got26ZE5K                  # Machine-readable JSON / NDJSON output for scripts, CI & AI agents
```

## One Core, Three Interfaces

Built on Clean Architecture with **AST-enforced zero UI dependencies** in the core SDK (`tests/test_architecture_guard.py`). Both CLI and TUI are thin, independent peer frontends consuming the same public SDK:

| Workflow | Interface | Highlights |
| --- | --- | --- |
| **Interactive Workbench** | `bili-dl` / `bili-dl tui` | Borderless full-screen Textual TUI: 4 themes (Dark / Gray / Light / Transparent), full-screen QR modal, inline metadata preview & one-click cover save, failed-only batch retry |
| **Automation / CI / AI Agents** | `bili-dl --json <cmd>` | Structured subcommands, line-delimited NDJSON event stream on stdout, explicit exit-code contract (`0` ok / `1` failed or partial / `2` usage / `3` auth / `130` cancelled) |
| **Python Embedding** | `from bili_dl import BiliClient` | Synchronous, stateless-global-free Core SDK with `CancelToken`, immutable events, and pluggable `Credential` / `SessionStore` |

## Engineering Highlights

- **Atomic Publish & PCDN Avoidance**: Invokes `yt_dlp.YoutubeDL` in-process with per-instance UPOS promotion (avoiding throttled PCDN/MCDN nodes with automatic single-shot fallback). Every output writes to a same-volume staging directory and publishes atomically — interruptions never corrupt existing files. Default `skip` conflict policy; `all` mode reuses existing local video to extract missing audio without re-downloading.
- **Bit-Accurate Lossless Hi-Res Audio & Container Metadata**: Single-pass `-c:a copy -f mp4 -movflags +faststart` remuxing backed by a bounded pure-Python ISO BMFF parser that restores hidden 24-bit FLAC tail packets while preserving AAC encoder priming delay and video PTS. Embeds `title`, `artist`, `album`, `date`, `genre`, `description`, and `comment` natively without re-encoding (`--no-metadata` to opt out).
- **Complete Comment Reply Trees, WBI Subtitles & Utilities**: Streams `schema_version: 2` JSON for main comments, specific reply threads, or full `--with-replies` trees (deduplicated, skips zero-reply roots, aborts immediately on HTTP 412 risk control). Includes WBI-signed multi-track subtitles, `info` metadata inspection, and cookie-less `cover` extraction.
- **Isolated QR Auth & Privacy**: Pure QR login with a 4-step atomic daily renewal state machine stored in a single `0600` `session.json` (guarded by cross-process file locks). Injects cookies into `yt-dlp` purely in memory — zero plaintext Netscape files on disk. Short links, subtitle CDNs, and cover CDNs never receive cookies. Unified `httpx[socks]` transport supporting HTTP / HTTPS / SOCKS4 / SOCKS5 and explicit direct connections (`--proxy ""`).

<details>
<summary><strong>More Screenshots &amp; Keybindings</strong>: Comment Reply Tree View (Gray Theme) &amp; TUI Shortcuts</summary>

<br>

<p align="center">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-comments.png" alt="bili-dl comment reply tree view in gray theme" width="100%">
</p>

| Shortcut | Action |
| --- | --- |
| `1` – `6` | Switch views (Download / Comments / Batch / Tools / Account / Settings) |
| `Ctrl+T` | Cycle 4 calibrated themes (Dark / Gray / Light / Transparent) |
| `Ctrl+L` | Toggle live activity log drawer |
| `Esc` | Cancel active task or dismiss modal |
| `F1` / `?` | Open keybindings & help modal |
| `Ctrl+Q` | Quit application |

</details>

## Python SDK

`BiliClient` is synchronous, UI-agnostic, and free of global mutable state — drop it straight into scripts, pipelines, AI agent tools, or background worker threads:

```python
from pathlib import Path
from bili_dl import (
    BiliClient,
    CancelToken,
    CommentRequest,
    Credential,
    MediaMode,
    MediaRequest,
    QualityPreference,
)

# Option 1: Reuse local config.toml & session.json (with automatic daily renewal)
cancel = CancelToken()
with BiliClient.from_default_config() as client:
    res = client.download_media(
        "BV1Got26ZE5K",
        MediaRequest(mode=MediaMode.ALL, quality=QualityPreference.FHD_1080),
        on_event=lambda ev: print(ev.to_dict()),
        cancel=cancel,
    )
    print(res.status, res.artifacts)

# Option 2: Stateless in-memory Credential (zero disk side effects)
cred = Credential(sessdata="...", bili_jct="...")
with BiliClient(credential=cred, proxy="socks5://127.0.0.1:1080") as client:
    meta = client.resolve_video("BV1Got26ZE5K")
    cmt = client.download_comments(
        "BV1Got26ZE5K",
        CommentRequest(limit=100, with_replies=True, reply_limit=20, output_dir=Path("./out")),
    )
```

## Command Reference

| Task | Command |
| --- | --- |
| Launch full-screen TUI | `bili-dl` (or `bili-dl tui`) |
| Quick download (video + lossless audio) | `bili-dl URL` (alias for `bili-dl download URL`) |
| Video / Audio / Subtitles only | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| Multi-part & quality / codec selection | `bili-dl download URL -p 1-3 --quality 1080p --vcodec hevc` |
| Language preference or all subtitle tracks | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| Inspect video metadata / save HD cover | `bili-dl info URL` / `bili-dl cover URL` |
| Custom filename template & conflict policy | `bili-dl download URL --template "{title} [{bvid}]/{title}" --overwrite` |
| Main comments / full reply tree / single thread | `bili-dl comments URL --limit 100` / `--with-replies` / `--root ROOT_ID` |
| Batch media or comments | `bili-dl download --batch urls.txt` / `bili-dl comments --batch urls.txt` |
| QR login / read-only status / logout | `bili-dl auth login` / `bili-dl auth status` / `bili-dl auth logout` |
| Initialize / inspect config | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| Machine-readable NDJSON stream | `bili-dl --json download URL` |

Global options (`--config`, `--session-dir`, `--proxy`, `--no-color`, `-q/--quiet`, `--json`) work both before and after subcommands.

## Documentation & License

- [Usage Guide (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [Upgrading from 0.5.x](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#从-05x-升级到-10) · [Changelog](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [Issues](https://github.com/Echoziness/bili-dl/issues)
- [Development Guide (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [Troubleshooting (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [Third-Party Notices](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

Released under the [MIT License](https://github.com/Echoziness/bili-dl/blob/main/LICENSE).
