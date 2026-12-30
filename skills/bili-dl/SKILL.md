---
name: bili-dl
description: Discover, summarize, inspect, and archive Bilibili content via the bili-dl CLI (search videos/creators/collections, extract video digests with subtitles and hot comments, export comments, or download video/audio/subtitles/covers). Use whenever the user shares a Bilibili URL, BV/AV ID, b23.tv link, or collection/favorite/UP space URL, or asks to find, read, summarize, or download Bilibili content.
---

# bili-dl CLI Skill

Use `bili-dl` as a scriptable CLI for Bilibili (`bilibili.com`, `b23.tv`, `space.bilibili.com`).

## 1. Discover Flags via `--help`

Do not guess CLI flags or memorize long option lists — run `bili-dl --help` or `bili-dl <command> --help` on demand to inspect exact options, defaults, and examples.

| Subcommand | Purpose |
| --- | --- |
| `search` | Unified discovery: global video/creator search, UP collections overview, and collection/series/favorite/space/watchlater filtering & manifest export |
| `digest` | Compact single-file video text (metadata + `[MM:SS]` subtitles + bounded hot comments; `.md` default or `--format json`) |
| `info` | Read-only video metadata, stats, and multi-part list |
| `comments` | Atomic JSON export of main comments, reply trees, or a single thread |
| `download` | Video/audio/subtitle archiving (shortcuts: `bili-dl <URL>`, `-v`, `-a`, `-s`) |
| `cover` | Download HD cover image |
| `auth` | `status` (read-only), `login` (interactive TTY), `qr-init` / `qr-complete` (stateless headless QR), `logout` |
| `config` | `init`, `show`, `path` |
| `web` / `tui` | Local Web UI / full-screen TUI for humans (never launch unattended) |

## 2. Preflight & Auth

Verify installation and login status first (`auth status` is strictly read-only):

```bash
bili-dl --version
bili-dl auth status
```

- Missing binary: suggest `uv tool install bili-dl` (or `pip install bili-dl`).
- Public global search, UP collections overview, public collections/favorites, and `info` work anonymously.
- If a command requiring login (UP space uploads, watch later, high-bitrate streams, subtitles, comments) exits with code `3`:
  - **Local interactive terminal**: ask the user to run `bili-dl auth login` (or sign in in `bili-dl web`).
  - **Headless / cloud AI (stateless two-phase, zero background process)**:
    1. Run `bili-dl --json auth qr-init --qr-image <path>.png` — exits immediately with `{"url", "qrcode_key", "qr_image"}`. Present both the PNG image and confirmation URL to the user.
    2. After the user confirms on their phone, run `bili-dl --json auth qr-complete <qrcode_key>` (defaults to `--wait 15`; `--wait 0` checks once). If it exits `3` with `code: "auth_qr_pending"`, the QR is still valid — ask the user to tap Confirm and re-run `qr-complete` with the same `qrcode_key`. If `auth_qr_expired`, start over from `qr-init`.
- Never read, print, or copy `session.json`, cookies, or proxy credentials.

## 3. Core Agent Workflows

1. **Discover → Select → Act** (never blindly archive an entire channel):
   - Use `bili-dl --json search ...` to locate videos, creators (`--type user`), or a creator's collections (`--in <uid> --type collection`).
   - Save a scope manifest to default `Documents/bili_docs` with `--save` (adds `# @dir: <title>` for automatic subfolder archiving on `--batch`), or stream it with `--manifest`. Run `bili-dl search --help` for scope URLs, sorting, and caps.
2. **Read or summarize a video**:
   - Prefer `bili-dl digest <target> --stdout` (tune `--comment-depth` or `--format json`; run `bili-dl digest --help` for levels).
3. **Batch archiving**:
   - Pass `--batch <manifest.txt>` to `download`, `digest`, `comments`, or `cover`. Files route automatically to three buckets (`bili_videos`, `bili_audio`, `bili_docs`) and honor `# @dir:` subfolders (add `--flat` to ignore `# @dir:`).

## 4. Automation Contract & Guardrails

- **Streams**: Human text goes to `stderr`; `--stdout`, `--manifest`, `--json`, `info`, and `search` go to `stdout`. `--json` emits **one clean JSON object** for read-only/stateless queries (`search`, `info`, `config`, `auth qr-init`) and **NDJSON event lines** for persistence/login tasks (`download`, `digest`, `comments`, `cover`, `search --save/-o`, `auth qr-complete`, `auth login`). Do not combine `--json` with `--stdout` or `--manifest`.
- **Exit codes**: `0` ok/skipped · `1` failed/partial · `2` invalid args/config · `3` login required · `130` cancelled.
- **Non-interactive safety**: Always pass a subcommand or URL. Bare `bili-dl` exits `2` without a TTY; do not start `web` or `tui` unless the user explicitly asks for a UI.
- **Supported scope**: Regular UGC videos (`BV`/`AV`) and public scopes/lists only; bangumi/OGV and paid courses are unsupported.
