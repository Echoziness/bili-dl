"""Unit tests for filesystem sanitization, filename templates, and atomic staging."""

from __future__ import annotations

from pathlib import Path

import pytest

from bili_dl.core import (
    ConfigError,
    ConflictPolicy,
    MediaError,
    atomic_publish,
    atomic_write_text,
    render_output_path,
    resolve_destination,
    sanitize_segment,
    staging_dir,
)


def test_sanitize_segment_handles_windows_reserved_and_utf8_byte_cap() -> None:
    assert sanitize_segment("CON") == "_CON"
    assert sanitize_segment("nul.txt") == "_nul.txt"
    assert sanitize_segment("a:b/c*d?e") == "a_b_c_d_e"
    assert sanitize_segment("   ...  ") == "item"

    long_cjk = "测" * 80
    trimmed = sanitize_segment(long_cjk, max_bytes=30)
    assert len(trimmed.encode("utf-8")) <= 30
    assert trimmed.encode("utf-8").decode("utf-8") == trimmed


def test_render_output_path_sanitizes_values_and_preserves_subdirectories(tmp_path: Path) -> None:
    out = render_output_path(
        tmp_path,
        "{title} [{bvid}]/p{part:02d}-{part_title}",
        {"title": "演示:视频", "bvid": "BV1Got26ZE5K", "part": 2, "part_title": "第二集"},
        extension="mp4",
    )
    assert out == tmp_path / "演示_视频 [BV1Got26ZE5K]" / "p02-第二集.mp4"


@pytest.mark.parametrize(
    "bad_template",
    [
        "",
        "../escape/{title}",
        "/abs/{title}",
        r"win\backslash",
        "C:/drive/{title}",
        "{unknown_field}",
        "{title!r}",
        "{part:invalid}",
        "{part:9999999999d}",
    ],
)
def test_render_output_path_rejects_unsafe_or_invalid_templates(
    tmp_path: Path, bad_template: str
) -> None:
    with pytest.raises(ConfigError):
        render_output_path(tmp_path, bad_template, {"title": "ok", "part": 1}, extension="mp4")


def test_render_output_path_preserves_identity_fields_on_long_cjk_titles(tmp_path: Path) -> None:
    long_title = "超长标题测试" * 20  # 120 CJK chars = 360 UTF-8 bytes
    p1 = render_output_path(
        tmp_path,
        "{title} [{bvid}] p{part}",
        {"title": long_title, "bvid": "BV1ra411d7xU", "part": 1},
        extension="mp4",
    )
    p2 = render_output_path(
        tmp_path,
        "{title} [{bvid}] p{part}",
        {"title": long_title, "bvid": "BV1ra411d7xU", "part": 2},
        extension="mp4",
    )
    assert p1 != p2
    assert p1.name.endswith("[BV1ra411d7xU] p1.mp4")
    assert p2.name.endswith("[BV1ra411d7xU] p2.mp4")
    assert len(p1.name.encode("utf-8")) <= 255

    zh = render_output_path(
        tmp_path,
        "{title} [{bvid}] p{part}.{lan}",
        {"title": long_title, "bvid": "BV1ra411d7xU", "part": 1, "lan": "zh-CN"},
        extension="srt",
    )
    en = render_output_path(
        tmp_path,
        "{title} [{bvid}] p{part}.{lan}",
        {"title": long_title, "bvid": "BV1ra411d7xU", "part": 1, "lan": "en-US"},
        extension="srt",
    )
    assert zh != en
    assert zh.name.endswith("[BV1ra411d7xU] p1.zh-CN.srt")
    assert en.name.endswith("[BV1ra411d7xU] p1.en-US.srt")
    assert len(zh.name.encode("utf-8")) <= 255


def test_resolve_destination_handles_skip_overwrite_rename_and_zero_byte(tmp_path: Path) -> None:
    dest = tmp_path / "clip.mp4"
    assert resolve_destination(dest, ConflictPolicy.SKIP) == (dest, False)

    # Zero-byte leftover is not treated as a complete artifact to skip.
    dest.write_bytes(b"")
    assert resolve_destination(dest, ConflictPolicy.SKIP) == (dest, False)

    dest.write_bytes(b"existing-valid-content")
    assert resolve_destination(dest, ConflictPolicy.SKIP) == (dest, True)
    assert resolve_destination(dest, ConflictPolicy.OVERWRITE) == (dest, False)
    assert resolve_destination(dest, ConflictPolicy.RENAME) == (tmp_path / "clip (1).mp4", False)

    # Rename increments past occupied numbered siblings.
    (tmp_path / "clip (1).mp4").write_bytes(b"first")
    assert resolve_destination(dest, ConflictPolicy.RENAME) == (tmp_path / "clip (2).mp4", False)

    as_dir = tmp_path / "folder"
    as_dir.mkdir()
    with pytest.raises(MediaError):
        resolve_destination(as_dir, ConflictPolicy.OVERWRITE)


def test_staging_dir_and_atomic_publish_protect_existing_files(tmp_path: Path) -> None:
    dest = tmp_path / "clip.mp4"
    dest.write_bytes(b"existing-valid-content")

    with staging_dir(tmp_path) as stage:
        assert stage.is_dir() and stage.parent == tmp_path
        staged = stage / "new.mp4"
        staged.write_bytes(b"new-bytes")
        published, skipped = atomic_publish(staged, dest, ConflictPolicy.RENAME)
        assert not skipped and published == tmp_path / "clip (1).mp4"
        assert published.read_bytes() == b"new-bytes"
        assert dest.read_bytes() == b"existing-valid-content"
    assert not stage.exists()


def test_staging_dir_cleans_up_on_exception(tmp_path: Path) -> None:
    leaked_stage: Path | None = None
    with pytest.raises(RuntimeError), staging_dir(tmp_path) as stage:
        leaked_stage = stage
        (stage / "partial.part").write_bytes(b"123")
        raise RuntimeError("abort")
    assert leaked_stage is not None and not leaked_stage.exists()


def test_atomic_write_text_preserves_bom_and_crlf(tmp_path: Path) -> None:
    txt = tmp_path / "note.txt"
    atomic_write_text(txt, "hello\n", encoding="utf-8-sig", newline="\r\n")
    assert txt.read_bytes() == b"\xef\xbb\xbfhello\r\n"


def test_atomic_publish_honors_cancel_token_and_cleans_staged_file(tmp_path: Path) -> None:
    from bili_dl.core import CancelledError, CancelToken

    dest = tmp_path / "out.mp4"
    staged = tmp_path / "staged.mp4"
    staged.write_bytes(b"data")
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        atomic_publish(staged, dest, ConflictPolicy.OVERWRITE, cancel=token)
    assert not dest.exists()
    assert not staged.exists()


def test_staging_dir_emits_warning_when_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bili_dl.core.fs as fs_mod

    warnings: list[tuple[str, str]] = []
    real_rmtree = fs_mod.shutil.rmtree
    created: list[Path] = []

    def fail_rmtree(path: object, *_args: object, **_kwargs: object) -> None:
        if _kwargs.get("ignore_errors"):
            return
        raise OSError("locked")

    monkeypatch.setattr(fs_mod.shutil, "rmtree", fail_rmtree)
    monkeypatch.setattr(fs_mod.time, "sleep", lambda _s: None)
    with fs_mod.staging_dir(tmp_path, on_warning=lambda c, m: warnings.append((c, m))) as stage:
        created.append(stage)
    assert len(warnings) == 1 and warnings[0][0] == "staging_cleanup_failed"
    real_rmtree(created[0])


def test_atomic_publish_concurrent_skip_and_rename_races(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bili_dl.core.fs as fs_mod

    # 1) SKIP race: destination appears non-empty right at hardlink time -> skipped=True & cleanup
    dest_skip = tmp_path / "race.mp4"
    staged_skip = tmp_path / "staged_skip.mp4"
    staged_skip.write_bytes(b"new-payload")

    def race_link_skip(_src: Path, dst: Path) -> bool:
        dst.write_bytes(b"concurrent-winner")
        raise FileExistsError("concurrent winner")

    monkeypatch.setattr(fs_mod, "_link_without_overwrite", race_link_skip)
    published, skipped = atomic_publish(staged_skip, dest_skip, ConflictPolicy.SKIP)
    assert skipped is True and published == dest_skip
    assert dest_skip.read_bytes() == b"concurrent-winner"
    assert not staged_skip.exists()

    # 2) RENAME race: first candidate collides concurrently -> retries with incremented suffix
    dest_ren = tmp_path / "ren.mp4"
    staged_ren = tmp_path / "staged_ren.mp4"
    staged_ren.write_bytes(b"renamed-payload")
    attempts = 0
    real_replace = fs_mod.os.replace

    def race_link_rename(src: Path, dst: Path) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            dst.write_bytes(b"first-slot-taken")
            raise FileExistsError("slot taken")
        real_replace(src, dst)
        return True

    monkeypatch.setattr(fs_mod, "_link_without_overwrite", race_link_rename)
    published_ren, skipped_ren = atomic_publish(staged_ren, dest_ren, ConflictPolicy.RENAME)
    assert skipped_ren is False
    assert published_ren == tmp_path / "ren (1).mp4"
    assert published_ren.read_bytes() == b"renamed-payload"
    assert dest_ren.read_bytes() == b"first-slot-taken"


def test_replace_with_retry_recovers_from_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bili_dl.core.fs as fs_mod

    src = tmp_path / "src.tmp"
    dst = tmp_path / "dst.mp4"
    src.write_bytes(b"fresh")
    dst.write_bytes(b"stale")
    real_replace = fs_mod.os.replace
    tries = 0

    def flaky_replace(s: Path, d: Path) -> None:
        nonlocal tries
        tries += 1
        if tries < 3:
            raise PermissionError("Windows AV lock")
        real_replace(s, d)

    monkeypatch.setattr(fs_mod.os, "name", "nt")
    monkeypatch.setattr(fs_mod.os, "replace", flaky_replace)
    monkeypatch.setattr(fs_mod.time, "sleep", lambda _s: None)
    fs_mod._replace_with_retry(src, dst)
    assert tries == 3
    assert dst.read_bytes() == b"fresh"


_ADVERSARIAL_SEGMENTS = [
    "",
    "   ",
    ".",
    "..",
    "...",
    "../escape",
    r"..\escape",
    "../../etc/passwd",
    "a/../b/../../c",
    "/etc/passwd",
    r"C:\Windows\System32",
    "C:/Windows/win.ini",
    r"\\evil-host\share\payload",
    "//evil-host/share",
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM9",
    "LPT1",
    "LPT9",
    "con.txt",
    "LPT1.mp4",
    "nul.",
    "hello\x00world",
    "ctrl\x01\x02\x1f\x7fchars",
    "line1\r\nline2\tline3",
    "超长多字节标题🚀" * 40,
]

_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


@pytest.mark.parametrize("evil", _ADVERSARIAL_SEGMENTS)
def test_adversarial_sanitize_resolve_dir_and_render_path_invariants(
    tmp_path: Path, evil: str
) -> None:
    from bili_dl.core import AppConfig, PathsConfig, StorageBucket

    # 1) sanitize_segment invariants
    seg = sanitize_segment(evil, max_bytes=80)
    assert seg
    assert len(seg.encode("utf-8")) <= 80
    assert seg.encode("utf-8").decode("utf-8") == seg
    assert seg not in {".", ".."}
    assert "/" not in seg and "\\" not in seg
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in seg)
    assert seg.split(".", 1)[0].upper() not in _WIN_RESERVED

    # 2) AppConfig.resolve_dir(subdir=evil) never escapes bucket root and stays <= 1 level deep
    root = (tmp_path / "bucket").resolve()
    cfg = AppConfig(paths=PathsConfig(output_dir=root, audio_dir=root, doc_dir=root))
    for bucket in (StorageBucket.VIDEO, StorageBucket.AUDIO, StorageBucket.DOC):
        resolved = cfg.resolve_dir(bucket, subdir=evil).resolve()
        assert resolved.is_relative_to(root)
        assert resolved == root or resolved.parent == root
        assert not str(resolved).startswith("\\\\")

    # 3) render_output_path invariants under adversarial title values
    out = render_output_path(
        root,
        "{title} [{bvid}]",
        {"title": evil, "bvid": "BV1ra411d7xU"},
        extension="mp4",
    )
    assert out.resolve().is_relative_to(root)
    assert out.parent.resolve() == root
    assert out.name.endswith("[BV1ra411d7xU].mp4")
    assert len(out.name.encode("utf-8")) <= 255
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in out.name)
