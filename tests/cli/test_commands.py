"""CLI subcommand behavior tests (config, download, comments, info, cover, auth, presenter)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pytest
from click.testing import CliRunner

from bili_dl.auth import AuthStatus, LoginResult, LogoutResult, QrSession
from bili_dl.cli import cli, main
from bili_dl.cli.presenter import CliPresenter, render_qr_matrix, render_qr_png, write_qr_png
from bili_dl.core import (
    Artifact,
    ArtifactEvent,
    ArtifactKind,
    BatchResult,
    ConflictPolicy,
    ErrorCode,
    ErrorInfo,
    StageEvent,
    TaskResult,
    TaskStatus,
    WarningEvent,
    WarningInfo,
)
from bili_dl.targets import PageMeta, VideoMeta, VideoStats

BV = "BV1Got26ZE5K"
BV2 = "BV1cSec6tEux"


def test_config_init_show_path_and_no_overwrite(tmp_path: Path) -> None:
    runner = CliRunner()
    cfg_file = tmp_path / "my.toml"

    r_init = runner.invoke(cli, ["config", "init", "--path", str(cfg_file)])
    assert r_init.exit_code == 0 and cfg_file.is_file()

    assert runner.invoke(cli, ["config", "init", "--path", str(cfg_file)]).exit_code == 1
    assert runner.invoke(cli, ["config", "init", "--path", str(cfg_file), "--force"]).exit_code == 0

    r_show = runner.invoke(cli, ["--config", str(cfg_file), "config", "show", "--json"])
    assert r_show.exit_code == 0
    payload = json.loads(r_show.stdout)
    assert payload["version"] == 1
    assert payload["download"]["conflict"] == "skip"

    r_show_text = runner.invoke(cli, ["config", "show", "--config", str(cfg_file)])
    assert r_show_text.exit_code == 0 and "version = 1" in r_show_text.stdout

    r_path = runner.invoke(cli, ["config", "path", "--config", str(cfg_file), "--json"])
    assert r_path.exit_code == 0
    assert json.loads(r_path.stdout)["config_exists"] is True

    r_path_text = runner.invoke(cli, ["config", "path", "--config", str(cfg_file)])
    assert r_path_text.exit_code == 0 and "config_file:" in r_path_text.stdout


def test_download_shortcuts_subtitles_and_batch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def run(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            if hasattr(req, "mode"):
                captured.append(
                    {
                        "proxy": self.kwargs["proxy"],
                        "target": target,
                        "mode": req.mode.value,
                        "embed_metadata": req.embed_metadata,
                    }
                )
            else:
                captured.append({"op": "sub", "target": target, "all_tracks": req.all_tracks})
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED)

        def run_batch(self, targets: list[str], _req: Any, **_kw: Any) -> BatchResult:
            captured.append({"op": "batch", "targets": list(targets)})
            return BatchResult(
                tuple(TaskResult(target=t, status=TaskStatus.SUCCEEDED) for t in targets)
            )

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)
    runner = CliRunner()

    r1 = runner.invoke(cli, ["--proxy", "socks5://127.0.0.1:1080", "-a", "--no-metadata", BV])
    assert r1.exit_code == 0
    assert captured[-1] == {
        "proxy": "socks5://127.0.0.1:1080",
        "target": BV,
        "mode": "audio",
        "embed_metadata": False,
    }

    r_sub = runner.invoke(cli, ["-s", "--all-subs", BV])
    assert r_sub.exit_code == 0
    assert captured[-1] == {"op": "sub", "target": BV, "all_tracks": True}

    batch_file = tmp_path / "batch.txt"
    batch_file.write_text(f"{BV}\n{BV2}\n", encoding="utf-8")
    assert runner.invoke(cli, ["download", "--batch", str(batch_file)]).exit_code == 0
    assert captured[-1] == {"op": "batch", "targets": [BV, BV2]}

    empty_batch = tmp_path / "empty.txt"
    empty_batch.write_text("# comment only\n", encoding="utf-8")
    assert runner.invoke(cli, ["download", "--batch", str(empty_batch)]).exit_code == 0
    assert runner.invoke(cli, ["download"]).exit_code == 2


def test_comments_cli_options_batch_and_mutual_exclusions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def run(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            captured.append(
                {
                    "target": target,
                    "root_id": req.root_id,
                    "limit": req.limit,
                    "with_replies": req.with_replies,
                    "reply_limit": req.reply_limit,
                }
            )
            return TaskResult(target=target, status=TaskStatus.SUCCEEDED)

        def run_batch(self, targets: list[str], _req: Any, **_kw: Any) -> BatchResult:
            captured.append({"op": "batch", "targets": list(targets)})
            return BatchResult(
                tuple(TaskResult(target=t, status=TaskStatus.SUCCEEDED) for t in targets)
            )

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)
    runner = CliRunner()

    assert runner.invoke(cli, ["comments", BV, "--root", "12345", "--limit", "50"]).exit_code == 0
    assert captured[-1] == {
        "target": BV,
        "root_id": "12345",
        "limit": 50,
        "with_replies": False,
        "reply_limit": 20,
    }

    assert (
        runner.invoke(cli, ["comments", BV, "--with-replies", "--reply-limit", "0"]).exit_code == 0
    )
    assert (
        captured[-1]["with_replies"] is True
        and captured[-1]["reply_limit"] is None
        and captured[-1]["limit"] == 200
    )

    assert runner.invoke(cli, ["comments", BV, "--limit", "0"]).exit_code == 0
    assert captured[-1]["limit"] is None

    # Mutual exclusions -> exit 2
    assert runner.invoke(cli, ["comments", BV, BV2, "--root", "123"]).exit_code == 2
    assert runner.invoke(cli, ["comments", BV, "--with-replies", "--root", "123"]).exit_code == 2

    batch_file = tmp_path / "batch.txt"
    batch_file.write_text(f"{BV}\n{BV2}\n", encoding="utf-8")
    assert runner.invoke(cli, ["comments", "--batch", str(batch_file)]).exit_code == 0
    assert captured[-1] == {"op": "batch", "targets": [BV, BV2]}


def test_info_and_cover_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded: list[tuple[str, Any]] = []

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def resolve_video(self, target: str, *, parts: Optional[str] = None) -> VideoMeta:
            recorded.append(("info", (target, parts)))
            p1 = PageMeta(part=1, cid=11, title="第一集", duration_seconds=90)
            return VideoMeta(
                aid=1001,
                bvid=BV,
                title="元数据演示",
                owner_name="作者",
                owner_mid=42,
                pages=(p1,),
                selected_parts=(p1,),
                cover_url="https://i0.hdslb.com/cover.jpg",
                description="简介内容",
                pubdate=1700000000,
                tname="科技",
                duration_seconds=90,
                stats=VideoStats(view=12000, like=500),
            )

        def run(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            recorded.append(("cover", (target, req.conflict)))
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.COVER, tmp_path / "cover.jpg"),),
            )

        def run_batch(self, targets: list[str], _req: Any, **_kw: Any) -> BatchResult:
            recorded.append(("cover_batch", list(targets)))
            return BatchResult(tuple(TaskResult(t, TaskStatus.SUCCEEDED) for t in targets))

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)

    assert main(["--json", "info", BV]) == 0
    info_json = json.loads(capsys.readouterr().out)
    assert info_json["bvid"] == BV and info_json["stats"]["view"] == 12000

    assert main(["info", BV]) == 0
    assert "元数据演示" in capsys.readouterr().out

    assert main(["cover", BV, "--overwrite"]) == 0
    capsys.readouterr()
    assert ("cover", (BV, ConflictPolicy.OVERWRITE)) in recorded

    batch_file = tmp_path / "covers.txt"
    batch_file.write_text(f"{BV}\n{BV2}\n", encoding="utf-8")
    assert main(["cover", "--batch", str(batch_file)]) == 0
    capsys.readouterr()
    assert ("cover_batch", [BV, BV2]) in recorded


def test_digest_cli_stdout_depths_batch_and_exclusions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded: list[tuple[str, Any]] = []

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def build_digest(self, target: str, req: Any, **_kw: Any) -> Any:
            from bili_dl import VideoDigest

            recorded.append(
                (
                    "build",
                    target,
                    req.output_format.value,
                    req.comment_depth.value,
                    req.comment_limit,
                )
            )
            return VideoDigest(
                payload={
                    "schema_version": 1,
                    "video": {
                        "bvid": target,
                        "title": "测试标题",
                        "url": f"https://www.bilibili.com/video/{target}",
                    },
                    "subtitles": {"status": "unavailable", "tracks": []},
                    "comments": {"status": "disabled", "depth": "none", "items": []},
                }
            )

        def run(self, target: str, req: Any, **_kw: Any) -> TaskResult:
            recorded.append(
                (
                    "download",
                    target,
                    req.output_format.value,
                    req.comment_depth.value,
                    req.comment_limit,
                )
            )
            return TaskResult(
                target,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.DIGEST, tmp_path / "out.md"),),
            )

        def run_batch(self, targets: list[str], _req: Any, **_kw: Any) -> BatchResult:
            recorded.append(("batch", list(targets)))
            return BatchResult(tuple(TaskResult(t, TaskStatus.SUCCEEDED) for t in targets))

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)

    assert main(["digest", BV, "--stdout", "--comment-depth", "deep"]) == 0
    stdout_md = capsys.readouterr().out
    assert stdout_md.startswith("# 测试标题")
    assert ("build", BV, "md", "deep", None) in recorded

    assert main(["digest", BV, "--stdout", "--format", "json"]) == 0
    stdout_json = capsys.readouterr().out
    assert "\n" in stdout_json.strip()
    assert json.loads(stdout_json)["video"]["bvid"] == BV
    assert ("build", BV, "json", "standard", None) in recorded

    assert main(["digest", BV, "--comments", "0"]) == 0
    capsys.readouterr()
    assert ("download", BV, "md", "none", 0) in recorded

    batch_file = tmp_path / "digests.txt"
    batch_file.write_text(f"{BV}\n{BV2}\n", encoding="utf-8")
    assert main(["digest", "--batch", str(batch_file)]) == 0
    capsys.readouterr()
    assert ("batch", [BV, BV2]) in recorded

    # Mutual exclusions & invalid options -> exit 2
    assert main(["--json", "digest", BV, "--stdout"]) == 2
    assert main(["digest", BV, BV2, "--stdout"]) == 2
    assert main(["digest", "--batch", str(batch_file), "--stdout"]) == 2
    assert main(["digest", BV, "--comments", "-5"]) == 2
    assert main(["digest", BV, "--comment-depth", "none", "--comments", "5"]) == 2
    assert main(["digest"]) == 2
    capsys.readouterr()


def test_search_cli_global_scope_manifest_json_and_exclusions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from bili_dl import (
        GLOBAL_SCOPE,
        CollectionItem,
        QueryScope,
        ScopeKind,
        SearchResult,
        SearchType,
        UserItem,
        VideoItem,
    )

    recorded: list[tuple[Any, ...]] = []

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def search(self, req: Any, *, on_event: Any = None, **_kw: Any) -> SearchResult:
            if on_event is not None:
                on_event(StageEvent("s1", "searching", req.scope or req.keyword))
            recorded.append(
                (
                    "search",
                    req.scope,
                    req.keyword,
                    req.search_type.value if req.search_type else None,
                    req.sort.value,
                    req.max_items,
                )
            )
            if req.search_type == SearchType.USER:
                return SearchResult(
                    scope=GLOBAL_SCOPE,
                    result_kind=SearchType.USER,
                    keyword=req.keyword,
                    sort=req.sort,
                    title=f"UP 主搜索：{req.keyword}",
                    items=(UserItem(mid=202224425, uname="绿导师", fans=100000, videos=50),),
                )
            if req.search_type == SearchType.COLLECTION:
                return SearchResult(
                    scope=QueryScope(
                        ScopeKind.SPACE,
                        "https://space.bilibili.com/202224425/lists",
                        mid=202224425,
                        default_type=SearchType.COLLECTION,
                    ),
                    result_kind=SearchType.COLLECTION,
                    keyword=req.keyword,
                    sort=req.sort,
                    title="UP 主合集与系列",
                    items=(
                        CollectionItem(
                            kind="collection",
                            list_id=8942017,
                            mid=202224425,
                            title="生成式软件工程",
                            total_count=19,
                            canonical_url="https://space.bilibili.com/202224425/lists/8942017?type=season",
                        ),
                    ),
                )
            scope_obj = (
                QueryScope(ScopeKind.FAVORITE, "https://www.bilibili.com/list/ml123", list_id=123)
                if req.scope
                else GLOBAL_SCOPE
            )
            return SearchResult(
                scope=scope_obj,
                result_kind=SearchType.VIDEO,
                keyword=req.keyword,
                sort=req.sort,
                title="测试收藏夹" if req.scope else f"全站搜索：{req.keyword}",
                total_count=1,
                items=(
                    VideoItem(bvid=BV, title="示例视频", owner_name="UP", duration_seconds=241),
                ),
            )

        def export_search(self, req: Any, **_kw: Any) -> TaskResult:
            recorded.append(
                (
                    "export",
                    req.scope,
                    req.keyword,
                    req.max_items,
                    req.output_dir,
                    req.output_file,
                    req.conflict.value,
                )
            )
            return TaskResult(
                req.scope or req.keyword,
                TaskStatus.SUCCEEDED,
                artifacts=(Artifact(ArtifactKind.MANIFEST, tmp_path / "list.txt"),),
            )

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)

    # Positional scope URL auto-detected and canonicalized once at entry
    assert main(["search", "ml123", "--max", "25", "--manifest"]) == 0
    out_txt = capsys.readouterr().out
    assert BV in out_txt and "# @dir: 测试收藏夹" in out_txt
    assert ("search", "https://www.bilibili.com/list/ml123", "", None, "default", 25) in recorded

    # Global keyword search -> Rich table & JSON
    assert main(["search", "生成式软件工程", "--sort", "views"]) == 0
    assert BV in capsys.readouterr().out
    assert ("search", None, "生成式软件工程", None, "views", None) in recorded

    assert main(["--json", "search", "绿导师", "--type", "user"]) == 0
    user_json = json.loads(capsys.readouterr().out)
    assert user_json["result_kind"] == "user" and user_json["items"][0]["mid"] == 202224425

    assert main(["search", "--in", "202224425", "--type", "collection"]) == 0
    col_out = capsys.readouterr().out
    assert "生成式软件工程" in col_out
    assert "https://space.bilibili.com/202224425/lists/8942017?type=season" in col_out

    # --save exports directly to default doc_dir (output_dir=None, output_file=None)
    assert main(["search", "ml123", "--save"]) == 0
    capsys.readouterr()
    assert (
        "export",
        "https://www.bilibili.com/list/ml123",
        "",
        None,
        None,
        None,
        "skip",
    ) in recorded

    explicit_file = tmp_path / "my.txt"
    assert main(["search", "ml123", "-o", str(explicit_file), "--overwrite"]) == 0
    capsys.readouterr()
    assert (
        "export",
        "https://www.bilibili.com/list/ml123",
        "",
        None,
        None,
        explicit_file,
        "overwrite",
    ) in recorded

    assert main(["search", "ml123", "-o", str(tmp_path)]) == 0
    capsys.readouterr()
    assert (
        "export",
        "https://www.bilibili.com/list/ml123",
        "",
        None,
        tmp_path,
        None,
        "skip",
    ) in recorded

    # Exclusions & missing args -> exit 2
    assert main(["search"]) == 2
    assert main(["--json", "search", "ml123", "--manifest"]) == 2
    assert main(["search", "ml123", "--manifest", "--save"]) == 2
    assert main(["search", "ml123", "--manifest", "-o", str(explicit_file)]) == 2
    # Bangumi / unsupported URLs / single video URL must fail fast instead of searching as keywords
    before_count = len(recorded)
    assert main(["search", "https://www.bilibili.com/bangumi/play/ep12345"]) == 1
    assert main(["search", f"https://www.bilibili.com/video/{BV}"]) == 2
    assert main(["search", "https://space.bilibili.com/202224425/favlist?ftype=collect&fid=1"]) == 1
    assert len(recorded) == before_count
    capsys.readouterr()


def test_auth_cli_status_login_and_logout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def auth_status(self) -> AuthStatus:
            captured.append({"proxy": self.kwargs["proxy"], "op": "status"})
            return AuthStatus(
                logged_in=True,
                online_verified=True,
                uname="bob",
                renewal_required=False,
                auto_renewal_enabled=True,
            )

        def start_qr_login(self) -> QrSession:
            captured.append({"op": "qr_init"})
            return QrSession(
                url="https://passport.bilibili.com/scan?qrcode_key=init_key_1",
                key="init_key_1",
            )

        def complete_qr_login(
            self,
            qrcode_key: str,
            *,
            wait_seconds: float = 15.0,
            on_scanned: Any = None,
            **_kw: Any,
        ) -> LoginResult:
            captured.append({"op": "qr_complete", "key": qrcode_key, "wait": wait_seconds})
            if qrcode_key == "pending_key":
                from bili_dl.core import QrPendingError

                raise QrPendingError(scanned=True)
            if on_scanned is not None:
                on_scanned()
            return LoginResult(uname="bob", auto_renewal_enabled=True)

        def login_qr(self, *, on_session: Any, on_scanned: Any, **_kw: Any) -> LoginResult:
            on_session(
                QrSession(
                    url="https://passport.bilibili.com/scan?qrcode_key=abc",
                    key="abc",
                )
            )
            on_scanned()
            return LoginResult(uname="bob", auto_renewal_enabled=True)

        def logout(self) -> LogoutResult:
            captured.append({"op": "logout"})
            return LogoutResult(had_session=True, remote_revoked=True)

    monkeypatch.setattr("bili_dl.cli.context.BiliClient", FakeClient)
    runner = CliRunner()

    r_status_json = runner.invoke(cli, ["--proxy", "", "auth", "status", "--json"])
    assert r_status_json.exit_code == 0 and json.loads(r_status_json.stdout)["uname"] == "bob"
    assert runner.invoke(cli, ["auth", "status", "--proxy", "http://127.0.0.1:7890"]).exit_code == 0

    # Interactive auth login rejects non-TTY shells immediately with interactive_required
    assert runner.invoke(cli, ["auth", "login"]).exit_code == 2
    r_login_non_tty = runner.invoke(cli, ["auth", "login", "--url-only", "--json"])
    assert r_login_non_tty.exit_code == 2
    login_err = json.loads(r_login_non_tty.stdout.strip())
    assert login_err["event"] == "error" and login_err["code"] == "interactive_required"

    # Interactive auth login succeeds when stdin is a TTY
    monkeypatch.setattr("bili_dl.cli.commands.auth.is_interactive_tty", lambda: True)
    r_login = runner.invoke(cli, ["auth", "login", "--url-only", "--json"])
    assert r_login.exit_code == 0
    events = [json.loads(line) for line in r_login.stdout.strip().splitlines()]
    assert [e["event"] for e in events] == ["qr_session", "qr_scanned", "login_result"]
    assert events[-1]["uname"] == "bob"
    monkeypatch.setattr("bili_dl.cli.commands.auth.is_interactive_tty", lambda: False)

    # Stateless two-phase login works in non-TTY shells (cloud AI / automation) with single-line JSON
    qr_png = tmp_path / "qr" / "login.png"
    r_init = runner.invoke(cli, ["--json", "auth", "qr-init", "--qr-image", str(qr_png)])
    assert r_init.exit_code == 0
    init_lines = r_init.stdout.strip().splitlines()
    assert len(init_lines) == 1
    init_obj = json.loads(init_lines[0])
    assert init_obj["qrcode_key"] == "init_key_1"
    assert Path(init_obj["qr_image"]) == qr_png.resolve()
    assert qr_png.is_file() and qr_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    qr_png2 = tmp_path / "login2.png"
    r_init_human = runner.invoke(cli, ["auth", "qr-init", "--qr-image", str(qr_png2)])
    assert r_init_human.exit_code == 0 and qr_png2.is_file()

    r_complete = runner.invoke(cli, ["--json", "auth", "qr-complete", "init_key_1", "--wait", "0"])
    assert r_complete.exit_code == 0
    comp_events = [json.loads(line) for line in r_complete.stdout.strip().splitlines()]
    assert [e["event"] for e in comp_events] == ["qr_scanned", "login_result"]
    assert captured[-1] == {"op": "qr_complete", "key": "init_key_1", "wait": 0.0}

    r_pending = runner.invoke(cli, ["--json", "auth", "qr-complete", "pending_key", "--wait", "0"])
    assert r_pending.exit_code == 3
    err_obj = json.loads(r_pending.stdout)
    assert err_obj["event"] == "error" and err_obj["code"] == "auth_qr_pending"
    assert err_obj["details"] == {"scanned": True}

    r_logout = runner.invoke(cli, ["auth", "logout"])
    assert r_logout.exit_code == 0 and captured[-1] == {"op": "logout"}

    # Leading and trailing --json on auth logout both emit identical single-line JSON events
    for argv in (["--json", "auth", "logout"], ["auth", "logout", "--json"]):
        r_logout_json = runner.invoke(cli, argv)
        assert r_logout_json.exit_code == 0
        logout_lines = r_logout_json.stdout.strip().splitlines()
        assert len(logout_lines) == 1
        logout_obj = json.loads(logout_lines[0])
        assert logout_obj["event"] == "logout" and logout_obj["ok"] is True
        assert logout_obj["had_session"] is True and logout_obj["remote_revoked"] is True


def test_presenter_human_and_qr_rendering(tmp_path: Path) -> None:
    import struct
    import zlib

    url = "https://passport.bilibili.com/scan?qrcode_key=test"
    qr_text = render_qr_matrix(url)
    assert "█" in qr_text or "▀" in qr_text or "▄" in qr_text

    png = render_qr_png(url, scale=4, border=2)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    # Parse IHDR + IDAT and verify valid zlib payload and dimensions
    ihdr_len = struct.unpack(">I", png[8:12])[0]
    assert png[12:16] == b"IHDR" and ihdr_len == 13
    width, height, bit_depth, color_type = struct.unpack(">IIBB", png[16:26])
    assert width == height and width > 0 and bit_depth == 8 and color_type == 0
    idat_offset = 8 + 12 + ihdr_len
    idat_len = struct.unpack(">I", png[idat_offset : idat_offset + 4])[0]
    assert png[idat_offset + 4 : idat_offset + 8] == b"IDAT"
    raw_scanlines = zlib.decompress(png[idat_offset + 8 : idat_offset + 8 + idat_len])
    assert len(raw_scanlines) == height * (1 + width)

    out_png = write_qr_png(tmp_path / "sub" / "qr.png", url)
    assert out_png.is_file() and out_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    p = CliPresenter(no_color=True)
    p.on_event(WarningEvent("t1", "w", "warn msg"))
    p.on_event(StageEvent("t1", "downloading", "BV1"))
    p.on_event(ArtifactEvent("t1", Artifact(ArtifactKind.VIDEO, tmp_path / "v.mp4", skipped=True)))
    p.present_task_result(TaskResult(BV, TaskStatus.SKIPPED))
    p.present_task_result(
        TaskResult(BV, TaskStatus.PARTIAL, error=ErrorInfo(ErrorCode.POSTPROCESS_FAILED, "err"))
    )
    p.present_task_result(TaskResult(BV, TaskStatus.CANCELLED))
    p.present_batch_result(BatchResult((TaskResult(BV, TaskStatus.SUCCEEDED),)))
    p.present_auth_status(
        AuthStatus(
            logged_in=True,
            online_verified=True,
            uname="alice",
            renewal_required=True,
            auto_renewal_enabled=True,
            pending_confirmation=True,
            warnings=(WarningInfo("w", "note"),),
        )
    )
    p.present_auth_status(AuthStatus(logged_in=False, online_verified=True))
    p.present_qr("https://passport.bilibili.com/scan?qrcode_key=test", url_only=True)
