<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg" alt="bili-dl — Cross-platform Bilibili toolkit for humans and AI agents" width="760">
</picture>

<br>

[简体中文](https://github.com/Echoziness/bili-dl/blob/main/README.md) · **English**

<p>
  <strong>A cross-platform Bilibili toolkit built for both humans and AI agents</strong><br>
  Video, audio, subtitles, covers, comments &amp; AI-ready digests · Local Web UI + Full-screen TUI + CLI + Python SDK · Bundled FFmpeg
</p>

[![PyPI](https://img.shields.io/pypi/v/bili-dl?style=flat-square&logo=pypi&logoColor=white&color=00a1d6)](https://pypi.org/project/bili-dl/)
[![Downloads](https://img.shields.io/pypi/dm/bili-dl?style=flat-square&color=fb7299&label=downloads)](https://pypi.org/project/bili-dl/)
[![CI](https://img.shields.io/github/actions/workflow/status/Echoziness/bili-dl/ci.yml?branch=main&style=flat-square&logo=github&label=CI)](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#built-for-humans-and-ai-agents">Why bili-dl</a> ·
  <a href="#ai--agent-digest-mode">AI Digest Mode</a> ·
  <a href="#python-sdk">Python SDK</a> ·
  <a href="#command-reference">Commands</a> ·
  <a href="https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md">Docs</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download.png">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download-light.png">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download.png" alt="bili-dl full-screen interactive TUI with video preview" width="100%">
</picture>

</div>

## Quick Start

Requires Python 3.11+. Both `yt-dlp` and FFmpeg are bundled automatically — ready out of the box on Windows, macOS, and Linux:

```bash
# Try immediately without installing (recommended)
uvx bili-dl auth login
uvx bili-dl

# Or install globally as a CLI tool
pipx install bili-dl          # or: uv tool install bili-dl

# Or install as a Python library
pip install bili-dl
```

Pass any Bilibili URL, BV/AV ID, `b23.tv` short link, or mobile share text:

```bash
bili-dl                                           # Launch the full-screen interactive TUI
bili-dl web                                       # Launch the minimal local Web UI (paste link for video / audio / text)
bili-dl BV1ra411d7xU                              # Download video + audio with embedded metadata & cover art
bili-dl -a BV1ra411d7xU                           # Extract audio only (original stream copy, no re-encoding)
bili-dl -s --all-subs BV1ra411d7xU                # Export all available subtitle tracks as SRT
bili-dl digest BV1ra411d7xU --stdout              # Emit video info + subtitles + top comments as one compact digest for AI
bili-dl comments BV1ra411d7xU --with-replies      # Export main comments and nested reply trees as JSON
```

## Built for Humans and AI Agents

`bili-dl` puts the exact same capabilities in the hands of **everyday users**, **AI agents / automation scripts**, and **Python developers**:

### For Humans: Clean, Visual, Ready to Play
- **Minimal Local Web UI (`bili-dl web`)**: Open directly in your browser — paste a link to auto-detect HD cover art, multi-part videos, and subtitle availability, then grab **Video / Audio / Text & AI Digest** in one click, with crisp vector QR login, collection/favorite batch extraction, light/dark themes, and password-protected LAN access for phones.
- **Full-Screen Interactive TUI (`bili-dl`)**: Run `bili-dl` to preview multi-part videos, inspect subtitles, download media, run batches with failed-only retry, save covers, export digests, and scan QR codes — with 4 themes (Dark, Gray, Light, Transparent).
- **Organized Media Out of the Box**: Downloaded videos and audio keep original streams without re-encoding and automatically embed title, creator, description, and **HD cover art** so files look right in your media library (`--no-metadata` to opt out).
- **Zero-Friction & Safe**: QR login renews automatically without touching browser cookies; existing files are skipped by default so nothing gets overwritten by accident.

### For AI Agents & Automation: One Command, Clean Structure
- **Single-File Context Package (`digest`)**: Combines video metadata, `[MM:SS]` subtitles, and bounded top comments/replies into one minimal structured `.md` document (~50% fewer tokens than indented JSON, directly readable in VS Code / Obsidian / NotebookLM, with optional `--format json`) — sized for LLM context windows without scraping an entire comment section.
- **Inspect Before Batching (`list`)**: Export a Bilibili collection, series, favorite folder, or UP space into an annotated `.txt` batch manifest (with `#` title/duration/date comments, or `--stdout` for agents) so humans can prune lines before `--batch` and AI agents can pick only the relevant videos to digest.
- **Ready-to-Use Agent Skill & Script Contract**: Ships with a standard [Agent Skill (`skills/bili-dl/SKILL.md`)](https://github.com/Echoziness/bili-dl/blob/main/skills/bili-dl/SKILL.md) for Claude Code, Cursor, Codex, and similar coding agents; every command runs non-interactively with `--json` structured output and predictable exit codes (`0` ok, `1` failed, `2` invalid arguments, `3` auth required, `130` cancelled).
- **Embeddable Python SDK**: Use `BiliClient` directly inside Python workflows, services, or custom agent tools, with optional in-memory credentials and zero UI dependencies.

## AI & Agent Digest Mode

Hand a Bilibili video directly to Claude, ChatGPT, NotebookLM, or your own AI agent with `digest`:

```bash
# Stream compact digest straight to stdout for piping into AI tools or scripts
bili-dl digest BV1ra411d7xU --stdout

# Or save to a single clean .md file (add --format json for standard indented JSON)
bili-dl digest BV1ra411d7xU

# Control how much of the comment section to sample (default: standard)
bili-dl digest BV1ra411d7xU --comment-depth none      # Metadata + subtitles only
bili-dl digest BV1ra411d7xU --comment-depth brief     # Top 20 hot comments, no replies
bili-dl digest BV1ra411d7xU --comment-depth standard  # Top 20 hot comments + top 5 threads (5 replies each)
bili-dl digest BV1ra411d7xU --comment-depth deep      # Top 50 hot comments + top 15 threads (10 replies each)
```

The single file organizes everything into three clean sections (ready to drop into VS Code, Obsidian, NotebookLM, Claude, or ChatGPT):
- **Video info**: title, creator, category, publish date, duration, description, engagement stats, and multi-part list.
- **Subtitles**: `[00:00]` timestamped lines (reports `unavailable` cleanly when a video has no official subtitles).
- **Comments**: noise-stripped hot comments and key replies, flagging pinned items, the video creator (`[UP]`), creator likes, and truncation status.

<details>
<summary><strong>More Screenshots &amp; Keybindings</strong>: Comment Export View (Gray Theme) &amp; TUI Shortcuts</summary>

<br>

<p align="center">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-comments.png" alt="bili-dl comment reply tree view in gray theme" width="100%">
</p>

| Shortcut | Action |
| --- | --- |
| `Enter` / `/` | Auto-detect video or list URL / refocus input bar |
| `v` `m` `c` / `a` / `d` `s` `r` | One-key actions after resolve: Video, All, Cover / Audio / AI Digest, Subtitles, Comments |
| `Ctrl+B` / `Ctrl+A` / `Ctrl+S` | Open Batch & List / Account & QR / Preferences modal |
| `Ctrl+T` | Cycle 4 themes (Dark / Gray / Light / Transparent) |
| `Ctrl+L` | Toggle activity log drawer |
| `Esc` | Cancel task, unfocus input, return to home stage, or dismiss modal |
| `F1` / `?` | Open keybindings & help |
| `Ctrl+Q` | Quit application |

</details>

## Python SDK

Call `bili-dl` directly from Python scripts, data pipelines, or AI agent tools:

```python
from pathlib import Path
from bili_dl import (
    BiliClient,
    CommentDepth,
    CommentRequest,
    Credential,
    DigestRequest,
    MediaMode,
    MediaRequest,
)

# Reuse your local logged-in session
with BiliClient.from_default_config() as client:
    # 1. Download video + audio (with embedded metadata & cover art)
    res = client.download_media("BV1ra411d7xU", MediaRequest(mode=MediaMode.ALL))
    print(res.status, res.artifacts)

    # 2. Build a structured digest dict in memory for AI / Agent workflows
    digest = client.build_digest(
        "BV1ra411d7xU",
        DigestRequest(comment_depth=CommentDepth.STANDARD),
    )
    print(digest["video"]["title"], digest["comments"]["fetched"])

# Or pass an in-memory credential (no local session file touched)
cred = Credential(sessdata="...", bili_jct="...")
with BiliClient(credential=cred, proxy="socks5://127.0.0.1:1080") as client:
    cmt = client.download_comments(
        "BV1ra411d7xU",
        CommentRequest(limit=100, with_replies=True, output_dir=Path("./out")),
    )
```

## Command Reference

| Task | Command |
| --- | --- |
| Launch full-screen TUI / local Web UI | `bili-dl` (or `bili-dl tui`) / `bili-dl web` |
| Quick download (video + audio) | `bili-dl URL` (alias for `bili-dl download URL`) |
| Video / Audio / Subtitles only | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| Multi-part & quality / codec selection | `bili-dl download URL -p 1-3 --quality 1080p --vcodec hevc` |
| Language preference or all subtitle tracks | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| Export AI digest / stream to stdout | `bili-dl digest URL` / `bili-dl digest URL --stdout` |
| Extract collection / favorite / UP batch list | `bili-dl list LIST_URL --max 100` / `--stdout` |
| Inspect video metadata / save HD cover | `bili-dl info URL` / `bili-dl cover URL` |
| Main comments / full reply tree / single thread | `bili-dl comments URL --limit 100` / `--with-replies` / `--root ROOT_ID` |
| Batch download / digest / comments | `bili-dl download --batch urls.txt` / `digest --batch` / `comments --batch` |
| QR login / status / logout | `bili-dl auth login` / `bili-dl auth status` / `bili-dl auth logout` |
| Initialize / inspect config | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| Structured JSON output for scripts & agents | `bili-dl --json download URL` |

Global options (`--config`, `--session-dir`, `--proxy`, `--no-color`, `-q/--quiet`, `--json`) work both before and after subcommands.

## Documentation & License

- [Usage Guide (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [Upgrading from 0.5.x](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#从-05x-升级到-10) · [Changelog](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [Issues](https://github.com/Echoziness/bili-dl/issues)
- [Development Guide (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [Troubleshooting (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [Third-Party Notices](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

Released under the [MIT License](https://github.com/Echoziness/bili-dl/blob/main/LICENSE).
