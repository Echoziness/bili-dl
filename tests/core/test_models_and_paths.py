"""Unit tests for core errors, cancellation tokens, events, models, and platform paths."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from bili_dl.core import (
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BatchResult,
    CancelledError,
    CancelToken,
    ErrorCode,
    ErrorInfo,
    HttpStatusError,
    ProgressEvent,
    StageEvent,
    TaskResult,
    TaskStatus,
    WarningEvent,
    WarningInfo,
    emit_event,
    expand_path,
    paths,
)


def test_error_info_and_exception_conversion() -> None:
    err = HttpStatusError(502)
    info = err.to_info()
    assert info.code == ErrorCode.HTTP_STATUS
    assert info.status == 502
    assert info.to_dict() == {"code": "http_status", "message": "HTTP 502", "status": 502}


def test_cancel_token_wakes_immediately() -> None:
    token = CancelToken()
    assert not token.is_cancelled

    def trigger() -> None:
        time.sleep(0.02)
        token.cancel()

    worker = threading.Thread(target=trigger)
    worker.start()
    started = time.monotonic()
    assert token.wait(5.0) is True
    assert time.monotonic() - started < 1.0
    worker.join()
    with pytest.raises(CancelledError) as exc_info:
        token.raise_if_cancelled("stopped")
    assert exc_info.value.code == ErrorCode.CANCELLED


def test_events_emit_and_serialize(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    art = Artifact(ArtifactKind.VIDEO, tmp_path / "demo.mp4", metadata={"codec": "hevc"})
    for event in (
        StageEvent("t1", "downloading", "p1"),
        ProgressEvent("t1", "video", 50, 100, speed=12.5, eta_seconds=4.0),
        WarningEvent("t1", "w1", "heads up"),
        ArtifactEvent("t1", art),
    ):
        emit_event(lambda ev: seen.append(ev.to_dict()), event)
    assert [item["event"] for item in seen] == ["stage", "progress", "warning", "artifact"]


def test_task_and_batch_result_status_aggregation(tmp_path: Path) -> None:
    art = Artifact(ArtifactKind.VIDEO, tmp_path / "demo.mp4")
    r_ok = TaskResult("BV1", TaskStatus.SUCCEEDED, artifacts=(art,))
    r_skip = TaskResult("BV2", TaskStatus.SKIPPED)
    r_partial = TaskResult(
        "BV3",
        TaskStatus.PARTIAL,
        artifacts=(art,),
        warnings=(WarningInfo("extract_failed", "audio extract failed"),),
        error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "audio extract failed"),
    )
    r_fail = TaskResult(
        "BV4", TaskStatus.FAILED, error=ErrorInfo(ErrorCode.DOWNLOAD_FAILED, "boom")
    )
    assert r_ok.ok and r_skip.ok
    assert not r_partial.ok and not r_fail.ok

    batch = BatchResult((r_ok, r_skip, r_partial, r_fail))
    assert not batch.ok
    assert batch.succeeded == 1 and batch.skipped == 1 and batch.partial == 1 and batch.failed == 1
    assert batch.failed_targets == ("BV3", "BV4")
    assert batch.to_dict()["counts"]["total"] == 4


def test_expand_path_expands_quotes_env_and_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BILI_TEST_ROOT", str(tmp_path))
    assert expand_path('"$BILI_TEST_ROOT/sub"') == tmp_path / "sub"
    assert expand_path("~/demo") == Path.home() / "demo"


def test_paths_uses_platformdirs_per_os(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths.sys, "platform", "win32")
    assert paths.default_video_dir().name == "bili_videos"
    assert paths.default_audio_dir().name == "bili_audio"
    assert paths.default_doc_dir().name == "bili_docs"

    monkeypatch.setattr(paths.sys, "platform", "linux")
    assert paths.default_video_dir().parent.name == "downloads"
    assert paths.default_audio_dir().parent.name == "downloads"
    assert paths.default_doc_dir().name == "bili_docs"

    # Linux fallback when user_documents_dir degrades to $HOME
    monkeypatch.setattr(paths.platformdirs, "user_documents_dir", lambda: str(Path.home()))
    assert paths.default_doc_dir() == Path(paths.platformdirs.user_downloads_dir()) / "bili_docs"

    # Linux XDG Documents honored when configured separately from $HOME
    xdg_docs = tmp_path / "xdg_docs"
    monkeypatch.setattr(paths.platformdirs, "user_documents_dir", lambda: str(xdg_docs))
    assert paths.default_doc_dir() == xdg_docs / "bili_docs"

    created = paths.ensure_dir(tmp_path / "nested" / "dir")
    assert created.is_dir()


def test_config_resolve_dir_three_buckets_and_safe_subdir(tmp_path: Path) -> None:
    from bili_dl.core import AppConfig, PathsConfig, StorageBucket, load_config, write_config

    vdir = tmp_path / "v"
    adir = tmp_path / "a"
    ddir = tmp_path / "d"
    cfg = AppConfig(paths=PathsConfig(output_dir=vdir, audio_dir=adir, doc_dir=ddir))

    assert cfg.resolve_dir(StorageBucket.VIDEO) == vdir
    assert cfg.resolve_dir(StorageBucket.AUDIO) == adir
    assert cfg.resolve_dir(StorageBucket.DOC) == ddir

    assert cfg.resolve_dir(StorageBucket.VIDEO, subdir="南京大学课程") == vdir / "南京大学课程"
    assert cfg.resolve_dir(StorageBucket.DOC, subdir="  南京大学\t课程  ") == ddir / "南京大学 课程"
    # Traversal-only subdir collapses safely to bucket root
    assert cfg.resolve_dir(StorageBucket.DOC, subdir="..") == ddir
    assert cfg.resolve_dir(StorageBucket.DOC, subdir="   ") == ddir
    # Slashes/illegal chars collapse into a single safe child segment
    safe = cfg.resolve_dir(StorageBucket.VIDEO, subdir="../../evil:name")
    assert safe.parent == vdir

    # Override wins over bucket root while still honoring subdir
    ov = tmp_path / "custom"
    assert cfg.resolve_dir(StorageBucket.DOC, override=ov, subdir="合集A") == ov / "合集A"

    # TOML round-trip preserves doc_dir
    toml_path = tmp_path / "config.toml"
    write_config(toml_path, cfg)
    reloaded = load_config(toml_path)
    assert reloaded.paths.output_dir == vdir
    assert reloaded.paths.audio_dir == adir
    assert reloaded.paths.doc_dir == ddir
