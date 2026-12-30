<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-dark.svg?v=1.4.8">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg?v=1.4.8">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg?v=1.4.8" alt="bili-dl — Cross-platform Bilibili toolkit for humans and AI agents" width="760">
</picture>

<h3>Cross-platform Bilibili toolkit for humans and AI agents</h3>

<p>
  Search · Video · Audio · Subtitles · Covers · Comments · Video Digests<br>
  Local Web UI · Full-screen TUI · Scriptable CLI · Python SDK · Bundled FFmpeg
</p>

<p>
  <a href="https://pypi.org/project/bili-dl/"><img src="https://img.shields.io/pypi/v/bili-dl?style=flat-square&logo=pypi&logoColor=white&color=00a1d6" alt="PyPI"></a>
  <a href="https://pypi.org/project/bili-dl/"><img src="https://img.shields.io/pypi/dm/bili-dl?style=flat-square&color=fb7299&label=downloads" alt="Downloads"></a>
  <a href="https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Echoziness/bili-dl/ci.yml?branch=main&style=flat-square&logo=github&label=CI" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a href="https://github.com/Echoziness/bili-dl/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square" alt="License: MIT"></a>
</p>

<p>
  <a href="https://github.com/Echoziness/bili-dl/blob/main/README.md">简体中文</a> · <strong>English</strong>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="#quick-start">Quick Start</a> ·
  <a href="#built-for-humans-and-ai-agents">Why bili-dl</a> ·
  <a href="#unified-search--collection-archiving">Search</a> ·
  <a href="#ai--agent-digest-mode">AI Digest</a> ·
  <a href="#python-sdk">SDK</a> ·
  <a href="#command-reference">Commands</a> ·
  <a href="https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md">Docs</a>
</p>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-dark.png?v=3">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-light.png?v=3">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-light.png?v=3" alt="bili-dl local Web UI showing auto-detected cover art, subtitles, and one-click Video / Audio / Docs actions" width="100%">
</picture>

</div>

## Quick Start

### Everyday Users: Windows Portable Bundle (Recommended)
No Python or environment setup required. Download `bili-dl-v*-windows-x64.zip` from [GitHub Releases](https://github.com/Echoziness/bili-dl/releases/latest) → **right-click "Extract All"** → double-click **`bili-dl.exe`** (the extracted folder contains only `bili-dl.exe`, `bili-dl.exe.config`, and `_internal/` — keep them together; FFmpeg is pre-bundled).

> On first launch, Windows SmartScreen may warn because the open-source binary is unsigned — click **"More info → Run anyway"**.  
> **Free & Open Source**: `bili-dl` is completely free under the MIT license. Official repository: `https://github.com/Echoziness/bili-dl`.

### Developers & AI Agents: CLI / Python Install
Requires Python 3.11+. FFmpeg and media helpers are bundled automatically — ready out of the box on Windows, macOS, and Linux:

```bash
# Try immediately without installing — opens the local Web UI
uvx bili-dl web

# Or install globally (Web UI, TUI, and CLI)
uv tool install bili-dl       # or: pipx install bili-dl
# Optional: native desktop window support (Windows WebView2)
uv tool install "bili-dl[desktop]"

# Or install as a Python library
pip install bili-dl
```

Sign in once by scanning the QR code in the Web UI (or running `bili-dl auth login`). Pass any Bilibili URL, BV/AV ID, `b23.tv` short link, or mobile share text:

```bash
bili-dl web                                       # Launch the local Web UI in your browser
bili-dl                                           # Launch the full-screen interactive TUI
bili-dl search "generative software engineering"  # Unified search across videos, creators, and collections/spaces
bili-dl BV1ra411d7xU                              # Download video + audio with embedded metadata & cover art
bili-dl -a BV1ra411d7xU                           # Extract audio only (original stream copy, no re-encoding)
bili-dl -s --all-subs BV1ra411d7xU                # Export all available subtitle tracks as SRT
bili-dl digest BV1ra411d7xU --stdout              # Emit video info + subtitles + top comments as one compact digest for AI
bili-dl comments BV1ra411d7xU --with-replies      # Export main comments and nested reply trees as JSON
```

## Built for Humans and AI Agents

`bili-dl` puts the exact same capabilities in the hands of **everyday users**, **AI agents / automation scripts**, and **Python developers**:

### For Humans: Clean, Visual, Ready to Play
- **Local Web UI (`bili-dl web`)**: One Omni bar for both pasting URLs and pressing Enter to search videos or creators; auto-detects HD cover art, multi-part videos, and subtitle availability for one-click **Video / Audio / Text** actions; browse a creator's collections and send them with `# @dir:` into the batch queue; built-in FIFO task queue drawer, three independent customizable folders (`bili_videos`, `bili_audio`, `bili_docs`), vector QR login, automatic light/dark themes, and password-protected LAN mode.
- **Full-Screen Terminal UI (`bili-dl`)**: Focuses the input immediately on launch for video URLs, scopes, or Enter-triggered keyword search; three horizontal **Video · Audio · Text** rows with single-key actions (`v` video, `a` audio, `d` digest), on-demand modals (`Ctrl+B` batch & lists, `Ctrl+A` account & QR, `Ctrl+S` 3-bucket preferences), and 4 themes.
- **Three-Bucket Storage & Collection Archiving**: Videos/subtitles/covers go to `bili_videos`, standalone audio to `bili_audio`, and digests/comments/manifests to `bili_docs` (each independently customizable); manifests exported from collections/series/favorites/spaces include `# @dir: <title>` to auto-create matching subfolders symmetrically across all three buckets (`--flat` to disable).
- **Safe by Default**: QR sessions renew automatically without reading browser cookies, are stored securely per OS user (encrypted at rest on Windows, `0600` on POSIX), and revoke remotely on logout; existing files are skipped by default so nothing is overwritten by accident.

### For AI Agents & Automation: Scriptable CLI, Clean Structure
- **Scriptable CLI Made for Automation & AI Agents**: Every feature works non-interactively from the command line with `--stdout` / `--manifest` piping, `--json` structured output (single clean JSON object for read-only/stateless queries; NDJSON event stream for persistence/login tasks), stateless non-blocking cloud QR login (`auth qr-init --qr-image qr.png` → `auth qr-complete <key>`), and predictable exit codes (`0` ok, `1` failed, `2` invalid arguments, `3` auth required, `130` cancelled).
- **Unified Discovery (`search`)**: One command searches global videos/creators, lists a creator's collections/series, or extracts bounded manifests from collections (`lists?sid=...`), series, favorites, watch later, and UP spaces (`--in`, `--type`, `--sort`, `--save`, `--manifest`, `--json`).
- **Single-File Video Digest (`digest`)**: Combines video metadata, `[MM:SS]` subtitles, and bounded top comments/replies into one minimal structured `.md` document (~50% fewer tokens than indented JSON, readable in VS Code / Obsidian / NotebookLM, with optional `--format json`).
- **Ready-to-Use Agent Skill & Python SDK**: Ships with a standard [Agent Skill (`skills/bili-dl/SKILL.md`)](https://github.com/Echoziness/bili-dl/blob/main/skills/bili-dl/SKILL.md) for Claude Code, Cursor, Codex, and similar coding agents; Python developers can embed `BiliClient` directly in workflows or custom agent tools with optional in-memory credentials.

## Unified Search & Collection Archiving

Type keywords into the Web UI or TUI Omni bar and press Enter to search Bilibili videos and creators, drill into a creator's collections/series, or send a whole collection with `# @dir:` directly into the batch queue for automatic subfolder archiving:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-search-dark.png?v=1">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-search-light.png?v=1">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-search-light.png?v=1" alt="bili-dl unified search UI showing global video/creator search, sorting, and collection discovery" width="100%">
</picture>

CLI users and AI agents share the exact same `search` workflow from discovery to batch archiving:

```bash
bili-dl search "generative software engineering"                                # Global video search (--sort views/newest/favorites)
bili-dl search "蒋炎岩" --type user                                             # Find a creator (UP) and get their UID
bili-dl search --in 202224425 --type collection                                 # List all collections and series of a creator
bili-dl search "https://space.bilibili.com/202224425/lists?sid=8942017" --save  # Save a # @dir: batch manifest into default bili_docs
```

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

## Full-Screen Terminal UI (TUI)

Prefer keyboard-first control or working over SSH? Run `bili-dl` to open the borderless full-screen TUI built around the same Video · Audio · Text workflow:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-dark.png?v=3">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-light.png?v=3">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-dark.png?v=3" alt="bili-dl full-screen terminal UI with single-column stage and one-key Video / Audio / Docs actions" width="100%">
</picture>

<details>
<summary><strong>View TUI Keybindings</strong></summary>

<br>

| Shortcut | Action |
| --- | --- |
| `Enter` / `/` | Resolve video, open collection/space, or search videos & creators / refocus input bar |
| `Ctrl+U` | Clear the input bar in one keystroke |
| `v` `m` `c` / `a` / `d` `s` `r` | One-key actions after resolve: Video, All, Cover / Audio / Video Digest, Subtitles, Comments |
| `Ctrl+B` / `Ctrl+A` / `Ctrl+S` | Open Batch & Manifest / Account & QR / Preferences modal |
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

    # 2. Build a structured VideoDigest in memory for AI / Agent workflows
    digest = client.build_digest(
        "BV1ra411d7xU",
        DigestRequest(comment_depth=CommentDepth.STANDARD),
    )
    print(digest.payload["video"]["title"], digest.payload["comments"]["fetched"])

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
| Launch local Web UI / full-screen TUI | `bili-dl web` / `bili-dl` (or `bili-dl tui`) |
| Quick download (video + audio) | `bili-dl URL` (alias for `bili-dl download URL`) |
| Video / Audio / Subtitles only | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| Multi-part & quality / codec selection | `bili-dl download URL -p 1-3 --quality 1080p --vcodec hevc` |
| Language preference or all subtitle tracks | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| Unified search (global videos/UPs, UP collections, scope manifests) | `bili-dl search "query"` / `--type user` / `--in UID --type collection` / `SCOPE_URL --save` (or `--manifest`) |
| Export video digest / stream to stdout | `bili-dl digest URL` / `bili-dl digest URL --stdout` |
| Inspect video metadata / save HD cover | `bili-dl info URL` / `bili-dl cover URL` |
| Comments / full reply tree / single thread (default cap 200; `--limit 0` unlimited) | `bili-dl comments URL` / `--with-replies` / `--root ROOT_ID` |
| Batch download / digest / comments (auto `# @dir:` subfolder, `--flat` to disable) | `bili-dl download --batch urls.txt` / `digest --batch` / `comments --batch` |
| QR login / stateless headless login / status / logout | `bili-dl auth login` / `auth qr-init --qr-image qr.png` → `auth qr-complete KEY` / `auth status` / `auth logout` |
| Initialize / inspect config | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| Structured JSON output for scripts & agents | `bili-dl --json search "query"` / `bili-dl --json download URL` |

Global options (`--config`, `--session-dir`, `--proxy`, `--no-color`, `-q/--quiet`, `--json`) work both before and after subcommands.

## Documentation & License

- [Usage Guide (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [Security Policy](https://github.com/Echoziness/bili-dl/blob/main/SECURITY.md) · [Changelog](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [Issues](https://github.com/Echoziness/bili-dl/issues)
- [Development Guide (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [Troubleshooting (ZH)](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [Third-Party Notices](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

Released under the [MIT License](https://github.com/Echoziness/bili-dl/blob/main/LICENSE). Intended strictly for personal study, offline archiving, and AI text summarization of regular user-submitted videos (BV/AV); please respect creator copyrights and platform terms of service, and do not use this tool for commercial redistribution or copyrighted OGV/paid content.
