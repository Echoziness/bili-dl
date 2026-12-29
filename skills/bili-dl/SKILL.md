---
name: bili-dl
description: Search Bilibili videos, creators (UP), and collections/favorites/spaces; extract video digests (metadata + timestamped subtitles + bounded hot comments); inspect metadata; export comments; or download video/audio/subtitles/covers using the bili-dl CLI. Use whenever the user shares a Bilibili URL, BV/AV ID, b23.tv link, collection/favorite/UP space URL, or asks to find, summarize, analyze, or archive Bilibili content.
---

# bili-dl Agent Skill

`bili-dl` is a scriptable CLI for discovering, extracting structured text, and archiving media from Bilibili (`bilibili.com`, `b23.tv`, `space.bilibili.com`).

## 1. Prerequisites & Auth Check

Verify availability and login status before running authenticated commands:

```bash
bili-dl --version
bili-dl auth status
```

- If `bili-dl` is missing, suggest installing it with `uv tool install bili-dl` (or `pip install bili-dl`).
- `bili-dl auth status` is strictly read-only. Public discovery (`search` for global videos/UPs, UP collections overview, public collections/series/favorites) works even anonymously.
- If a command requiring login (e.g., UP space full uploads, watch later, high-bitrate streams, subtitles, or comments) exits with code `3`:
  - In a local interactive terminal, ask the user to run `bili-dl auth login` (or sign in via `bili-dl web`).
  - In a **headless / cloud AI environment** (no interactive TTY, e.g. Gemini Task Mode), run `bili-dl --json auth login --qr-image /path/to/bili-qr.png` in the background; as soon as the first JSON line `{"event": "qr_session", "url": "...", "qr_image": "..."}` flushes, display both the PNG image and the confirmation URL to the user and wait for the background process to emit `{"event": "login_result", ...}` and exit `0` (up to ~180s).
- `bili-dl auth logout` revokes the remote session best-effort and removes the local encrypted/isolated `session.json`. Never inspect, print, or copy `session.json`, cookies, or proxy credentials.

## 2. Core End-to-End AI Workflows

### Step A — Discover videos, creators, and collections (`search`)

`bili-dl search` unifies global search and container discovery under one orthogonal interface (`Scope × Type × Keyword × Sort × Limit`):

```bash
# 1. Global video search (structured JSON for reliable AI parsing; default max 20)
bili-dl --json search "生成式软件工程" --sort views --max 10

# 2. Find a creator (UP) to get their UID and /lists URL
bili-dl --json search "蒋炎岩" --type user --max 5

# 3. Inspect a creator's collections and series
bili-dl --json search --in 202224425 --type collection
# or directly pass the /lists URL:
bili-dl --json search "https://space.bilibili.com/202224425/lists"

# 4. Save a collection/series/favorite manifest directly into default Documents/bili_docs
#    (includes `# @dir: <title>` for automatic subfolder archiving across videos/audio/docs;
#     add `--json` to receive the exact saved path in the final `result` event)
bili-dl --json search "https://space.bilibili.com/202224425/lists?sid=8942017" --save

# Or print the manifest directly to stdout without writing a file:
bili-dl search "https://space.bilibili.com/202224425/lists?sid=8942017" --max 30 --manifest

# 5. Filter inside a favorite folder, collection, or UP space by keyword
bili-dl search "第3讲" --in "https://space.bilibili.com/202224425/lists?sid=8942017" --manifest
bili-dl search "系统" --in ml123456 --save
bili-dl search "系统" --in ml123456 -o custom.txt
```

Supported scope URLs & shorthands (`--in` or positional argument):
- Collection / series: `space.bilibili.com/<uid>/lists?sid=<id>`, `space.bilibili.com/<uid>/lists/<id>?type=season|series`, `space.bilibili.com/<uid>/channel/collectiondetail?sid=<id>`, `bilibili.com/list/<uid>?sid=<id>`
- UP collections overview: `space.bilibili.com/<uid>/lists` (or `--in <uid> --type collection`)
- UP uploads (requires login): `space.bilibili.com/<uid>/video` or `--in <uid>`
- Favorite folder: `space.bilibili.com/<uid>/favlist?fid=<id>`, `bilibili.com/list/ml<id>`, or `ml<id>`
- Watch later (requires login): `bilibili.com/watchlater` or `watchlater`

Never blindly download or summarize an entire channel. Always run `search` first, pick the relevant BV IDs (or save a manifest `.txt` to `bili_docs`), then act on selected items.

### Step B — Read or summarize a video (`digest --stdout`)

Use `digest --stdout` to get structured video text (metadata + `MM:SS` timed subtitles + bounded hot comments/replies) directly on stdout:

```bash
bili-dl digest <URL_OR_BVID> --stdout
```

Tune comment budget to match the user's question:
- `--comment-depth none` — metadata + subtitles only (fastest, lowest token cost)
- `--comment-depth brief` — top 20 hot comments, no replies
- `--comment-depth standard` — top 20 hot comments + top 5 threads × 5 replies (default)
- `--comment-depth deep` — top 50 hot comments + top 15 threads × 10 replies
- `--format json` — indented JSON (`schema_version: 1`) when structured programmatic parsing is needed
- `-p 1-3` or `-p all` — specify multi-part range

### Step C — Inspect metadata, mine comments, or archive media

```bash
# Quick metadata & parts inspection
bili-dl --json info <URL_OR_BVID>

# Deep comment export (defaults to Documents/bili_docs; --limit defaults to 200)
bili-dl comments <URL_OR_BVID> --sort hot --limit 100 --with-replies --reply-limit 20

# Archive video / audio / subtitles / cover
bili-dl <URL_OR_BVID>            # Video (bili_videos) + standalone audio (bili_audio)
bili-dl -v <URL_OR_BVID>         # Video only
bili-dl -a <URL_OR_BVID>         # Audio only (stream copy, no re-encoding)
bili-dl -s <URL_OR_BVID>         # Subtitles only (.srt alongside video)
bili-dl cover <URL_OR_BVID>      # High-res cover image

# Batch execution with automatic `# @dir:` collection subfolder archiving (use --flat to disable)
bili-dl download --batch playlist.txt
bili-dl digest --batch playlist.txt
bili-dl download --batch playlist.txt --flat
```

### Visual interfaces (when a human asks for a UI)

- `bili-dl web` — starts the local Web UI (Omni search + HD cover preview + Video / Audio / Text docs + UP collection browser + 3-bucket preferences + QR login).
- `bili-dl` — starts the full-screen terminal UI (TUI). Do **not** launch `bili-dl` or `bili-dl web` unattended inside non-interactive agent shells unless the user specifically asks to start the local web server.

## 3. Storage Buckets & Automation Contract

- **Default three-bucket storage** (configurable independently via `config.toml` `[paths]` `output_dir`, `audio_dir`, `doc_dir`):
  - `bili_videos`: `.mp4` videos, `.srt` subtitles, cover images
  - `bili_audio`: standalone `.m4a` audio
  - `bili_docs`: `digest` (`.md`/`.digest.json`), `comments` (`.json`), `search` manifests (`.txt`)
- **Streams**: Human messages go to `stderr`; `--stdout`, `--manifest`, `info`, `search`, and `--json` go to `stdout`. Read-only queries (`--json search`, `--json info`, `--json config path`) emit a single clean JSON object; persistence tasks (`--json download/digest/comments/cover/search --save`) emit NDJSON event streams. `--stdout`/`--manifest` and `--json` are mutually exclusive.
- **Exit codes**:
  - `0` — succeeded or skipped (file already exists under default `skip` policy)
  - `1` — failed or partial completion
  - `2` — invalid arguments or configuration
  - `3` — not logged in or session expired
  - `130` — cancelled
- **Non-interactive safety**: Always pass an explicit subcommand or URL. Invoking bare `bili-dl` without a TTY exits with code `2`.
- **Supported scope**: Regular user-submitted videos (`BV`/`AV`) and public scopes/lists only; bangumi/OGV and paid courses are intentionally unsupported and return a clean error.
