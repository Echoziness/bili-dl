---
name: bili-dl
description: Extract Bilibili video digests (metadata + timestamped subtitles + bounded hot comments), list videos from collections/favorites/UP spaces, inspect metadata, export comments, or download video/audio/subtitles/covers using the bili-dl CLI. Use whenever the user shares a Bilibili URL, BV/AV ID, b23.tv link, collection/favorite/UP space URL, or asks to summarize, analyze, or save Bilibili content.
---

# bili-dl Agent Skill

`bili-dl` is a scriptable CLI for extracting structured text and media from Bilibili (`bilibili.com`, `b23.tv`, `space.bilibili.com`).

## 1. Prerequisites & Auth Check

Verify availability and login status before running content commands:

```bash
bili-dl --version
bili-dl auth status
```

- If `bili-dl` is missing, suggest installing it with `uv tool install bili-dl` (or `pip install bili-dl`).
- `bili-dl auth status` is strictly read-only. If it exits with code `3` (not logged in / session expired), **do not** run `bili-dl auth login` unattended—ask the user to run `bili-dl auth login` in their terminal (or sign in via `bili-dl web`) and scan the QR code, then retry.
- `bili-dl auth logout` revokes the remote session best-effort and removes the local encrypted/isolated `session.json`. Never inspect, print, or copy `session.json`, cookies, or proxy credentials.

## 2. Core AI Workflows

### Summarize or analyze a single video (preferred)

Use `digest --stdout` to get minimal structured Markdown (video metadata + `MM:SS` subtitles + bounded hot comments/replies) directly on stdout:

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

### Browse a collection, series, favorite folder, or UP space first

Never pull or summarize an entire channel blindly. Extract a bounded, annotated list first, pick the relevant BV IDs, then run `digest` or `download` on selected items:

```bash
# Inspect up to 30 items on stdout (BV IDs with # title/duration/date comments)
bili-dl list "<COLLECTION_OR_FAV_OR_SPACE_URL>" --max 30 --stdout

# Or export a reusable --batch .txt manifest
bili-dl list "<URL>" --max 100 -o playlist.txt
bili-dl digest --batch playlist.txt
```

Supported list URLs:
- Collection / series: `space.bilibili.com/<uid>/channel/collectiondetail?sid=<id>`, `space.bilibili.com/<uid>/lists/<id>?type=season|series`
- Favorite folder: `space.bilibili.com/<uid>/favlist?fid=<id>`, `bilibili.com/list/ml<id>`, or `ml<id>`
- Watch later: `bilibili.com/watchlater` or `bilibili.com/list/watchlater`
- UP space: `space.bilibili.com/<uid>/video`

### Inspect metadata & parts quickly

```bash
bili-dl --json info <URL_OR_BVID>
```

### Deep comment mining

When bounded `digest` comments are not enough, export comments explicitly (`--limit` defaults to `200` to avoid rate limits; pass `--limit 0` only when the user explicitly wants an unbounded export):

```bash
bili-dl comments <URL_OR_BVID> --sort hot --limit 100 --with-replies --reply-limit 20
```

### Visual interfaces (when a human asks for a UI)

- `bili-dl web` — starts the minimal local Web UI in the user's browser (paste link for HD cover, Video / Audio / Text & AI Digest, QR login, and batch lists).
- `bili-dl` — starts the full-screen terminal UI (TUI). Do **not** launch `bili-dl` or `bili-dl web` unattended inside non-interactive agent shells unless the user specifically asks to start the local web server.

### Save video, audio, subtitles, or cover

```bash
bili-dl <URL_OR_BVID>            # Video + standalone audio (default)
bili-dl -v <URL_OR_BVID>         # Video only
bili-dl -a <URL_OR_BVID>         # Audio only (stream copy, no re-encoding)
bili-dl -s <URL_OR_BVID>         # Subtitles only (.srt)
bili-dl cover <URL_OR_BVID>      # High-res cover image
```

## 3. Automation Contract

- **Streams**: Human messages go to `stderr`; `--stdout`, `info`, and `--json` (line-delimited JSON events) go to `stdout`. `--stdout` and `--json` are mutually exclusive.
- **Exit codes**:
  - `0` — succeeded or skipped (file already exists under default `skip` policy)
  - `1` — failed or partial completion
  - `2` — invalid arguments or configuration
  - `3` — not logged in or session expired
  - `130` — cancelled
- **Non-interactive safety**: Always pass an explicit subcommand or URL. Invoking bare `bili-dl` without a TTY exits with code `2`.
- **Supported scope**: Regular user-submitted videos (`BV`/`AV`) and public lists only; bangumi/OGV and paid courses are intentionally unsupported and return a clean error.
