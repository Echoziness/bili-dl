"""Build and verify the Windows portable ``bili-dl.exe`` bundle with LGPL FFmpeg.

Outputs:
  dist/bili-dl/                          (strictly 3 items: bili-dl.exe, bili-dl.exe.config, _internal/)
  dist/bili-dl-v{version}-windows-x64.zip
  dist/bili-dl-v{version}-windows-x64.zip.sha256
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "tmp" / "packaging-cache"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
ICON_PATH = ROOT / "packaging" / "assets" / "bili-dl.ico"

BTBN_LGPL_TAG = "autobuild-2026-11-30-12-45"
BTBN_LGPL_FILENAME = "ffmpeg-n8.1.3-1018-g945159fc5b-win64-lgpl-8.1.zip"
ARCHIVE_MIRROR_TAG = "deps-ffmpeg-8.1"
ARCHIVE_MIRROR_URL = (
    f"https://github.com/Echoziness/bili-dl/releases/download/"
    f"{ARCHIVE_MIRROR_TAG}/{BTBN_LGPL_FILENAME}"
)
BTBN_LGPL_URL = (
    f"https://github.com/BtbN/FFmpeg-Builds/releases/download/{BTBN_LGPL_TAG}/{BTBN_LGPL_FILENAME}"
)
FFMPEG_DOWNLOAD_URLS: tuple[str, ...] = (ARCHIVE_MIRROR_URL, BTBN_LGPL_URL)
BTBN_LGPL_SHA256 = "a38f0e8a61686838186ac51e7b81afe3e23a5950b5e9346b38114689da8e02bc"
FFMPEG_SOURCE_URL = f"https://github.com/BtbN/FFmpeg-Builds/releases/tag/{BTBN_LGPL_TAG}"
LGPL_21_NOTICE = (
    "FFmpeg in this portable bundle is an unmodified LGPL build from BtbN/FFmpeg-Builds.\n"
    f"Pinned upstream tag: {BTBN_LGPL_TAG}\n"
    f"Upstream download URL: {BTBN_LGPL_URL}\n"
    f"Long-term mirror URL: {ARCHIVE_MIRROR_URL}\n"
    f"Archive SHA-256: {BTBN_LGPL_SHA256}\n"
    f"Upstream builds & source references: {FFMPEG_SOURCE_URL}\n"
    "FFmpeg source code: https://ffmpeg.org/download.html\n\n"
    "bili-dl invokes ffmpeg.exe strictly as an external command-line subprocess.\n"
    "The user may freely replace _internal/bin/ffmpeg.exe with any compatible FFmpeg binary.\n"
)
# Official .NET Framework 4.x host configuration enabling full-trust loading of
# bundled managed DLLs (Python.Runtime.dll, Microsoft.Web.WebView2.*.dll) even when
# users extract a browser-downloaded ZIP carrying Windows Mark of the Web (Zone.Identifier).
NETFX_EXE_CONFIG = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<configuration>\n"
    "  <runtime>\n"
    '    <loadFromRemoteSources enabled="true" />\n'
    "  </runtime>\n"
    "</configuration>\n"
)


def _read_version() -> str:
    init_py = (ROOT / "src" / "bili_dl" / "__init__.py").read_text(encoding="utf-8")
    for line in init_py.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("Could not read __version__ from src/bili_dl/__init__.py")


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _sdf_round_rect(
    px: float, py: float, cx: float, cy: float, w: float, h: float, r: float
) -> float:
    qx = abs(px - cx) - (w / 2.0 - r)
    qy = abs(py - cy) - (h / 2.0 - r)
    return (max(qx, 0.0) ** 2 + max(qy, 0.0) ** 2) ** 0.5 + min(max(qx, qy), 0.0) - r


def _blend_over(
    dst: tuple[int, int, int], src: tuple[int, int, int], coverage: float
) -> tuple[int, int, int]:
    a = max(0.0, min(1.0, coverage))
    return (
        int(dst[0] * (1.0 - a) + src[0] * a),
        int(dst[1] * (1.0 - a) + src[1] * a),
        int(dst[2] * (1.0 - a) + src[2] * a),
    )


def _render_icon_png(size: int) -> bytes:
    """Render the exact README 3-bar audio/media stream mark on a dark rounded square."""
    scale = size / 100.0
    bg = (17, 22, 30)  # #11161E
    border = (34, 43, 56)  # #222B38
    # Exact proportions from docs/assets/banner-dark.svg (52x60 mark centered in 100x100)
    # Offset so mark occupies 62% of the tile width for crisp visibility at 16px-256px.
    m = 62.0 / 52.0
    ox = (100.0 - 52.0 * m) / 2.0
    oy = (100.0 - 60.0 * m) / 2.0
    bars = (
        # (x, y, w, h, rx, rgb)
        (0.0, 16.0, 12.0, 44.0, 6.0, (0, 161, 214)),  # #00A1D6
        (20.0, 2.0, 12.0, 58.0, 6.0, (248, 250, 252)),  # #F8FAFC
        (40.0, 24.0, 12.0, 36.0, 6.0, (251, 114, 153)),  # #FB7299
    )

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            px = x + 0.5
            py = y + 0.5
            d_bg = _sdf_round_rect(
                px, py, size / 2.0, size / 2.0, size - 1.0, size - 1.0, size * 0.22
            )
            if d_bg > 1.0:
                rows.extend((0, 0, 0, 0))
                continue
            alpha = 255 if d_bg <= 0.0 else int(max(0.0, 1.0 - d_bg) * 255)
            rgb = bg
            stroke_w = max(1.0, size * 0.024)
            if d_bg > -stroke_w:
                rgb = _blend_over(
                    rgb, border, min(1.0, (d_bg + stroke_w) / max(1.0, stroke_w * 0.6))
                )

            for bx, by, bw, bh, br, bcol in bars:
                cx = (ox + (bx + bw / 2.0) * m) * scale
                cy = (oy + (by + bh / 2.0) * m) * scale
                d_bar = _sdf_round_rect(
                    px, py, cx, cy, bw * m * scale, bh * m * scale, br * m * scale
                )
                if d_bar < 0.8:
                    cov = 1.0 if d_bar <= -0.2 else (0.8 - d_bar)
                    rgb = _blend_over(rgb, bcol, cov)

            rows.extend((rgb[0], rgb[1], rgb[2], alpha))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def generate_icon(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    images = [(s, _render_icon_png(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = bytearray()
    payload = bytearray()
    for size, png in images:
        dim = 0 if size >= 256 else size
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    path.write_bytes(header + bytes(entries) + bytes(payload))
    print(f"[packaging] Generated icon: {path}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_lgpl_ffmpeg() -> Path:
    zip_cache = CACHE_DIR / BTBN_LGPL_FILENAME
    ffmpeg_exe = CACHE_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    need_extract = not ffmpeg_exe.is_file()
    if zip_cache.is_file() and _sha256_file(zip_cache) != BTBN_LGPL_SHA256:
        print(f"[packaging] Cached archive checksum mismatch; removing {zip_cache}")
        zip_cache.unlink()
        need_extract = True

    if not zip_cache.is_file():
        tmp_zip = zip_cache.with_suffix(".zip.part")
        errors: list[str] = []
        for url in FFMPEG_DOWNLOAD_URLS:
            print(f"[packaging] Downloading pinned LGPL FFmpeg: {url}")
            try:
                urllib.request.urlretrieve(url, tmp_zip)
                actual_sha = _sha256_file(tmp_zip)
                if actual_sha != BTBN_LGPL_SHA256:
                    tmp_zip.unlink(missing_ok=True)
                    errors.append(
                        f"{url}: SHA-256 mismatch (expected {BTBN_LGPL_SHA256}, got {actual_sha})"
                    )
                    continue
                tmp_zip.replace(zip_cache)
                need_extract = True
                break
            except (urllib.error.URLError, OSError) as exc:
                tmp_zip.unlink(missing_ok=True)
                errors.append(f"{url}: {exc}")
        else:
            detail = "\n  ".join(errors)
            raise RuntimeError(f"Failed to download verified LGPL FFmpeg archive:\n  {detail}")

    actual_sha = _sha256_file(zip_cache)
    if actual_sha != BTBN_LGPL_SHA256:
        zip_cache.unlink(missing_ok=True)
        raise RuntimeError(
            f"FFmpeg archive SHA-256 mismatch: expected {BTBN_LGPL_SHA256}, got {actual_sha}"
        )
    print(f"[packaging] Verified FFmpeg archive SHA-256: {actual_sha}")

    if need_extract:
        ffmpeg_exe.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_cache) as zf:
            members = [m for m in zf.namelist() if m.endswith("/bin/ffmpeg.exe")]
            if not members:
                raise RuntimeError("Could not find bin/ffmpeg.exe inside downloaded archive")
            with zf.open(members[0]) as src, ffmpeg_exe.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        print(f"[packaging] Extracted ffmpeg.exe ({ffmpeg_exe.stat().st_size / 1e6:.1f} MB)")

    result = subprocess.run(
        [str(ffmpeg_exe), "-L"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    banner = result.stdout + "\n" + result.stderr
    if "GNU Lesser General Public License" not in banner:
        raise RuntimeError(f"FFmpeg binary is not clearly LGPL:\n{banner[:400]}")
    for forbidden in ("--enable-gpl", "--enable-nonfree"):
        if forbidden in banner:
            raise RuntimeError(f"Forbidden FFmpeg build flag detected: {forbidden}")
    first_line = banner.splitlines()[0] if banner else "unknown"
    print(f"[packaging] Verified LGPL FFmpeg: {first_line}")

    licenses_dir = CACHE_DIR / "THIRD-PARTY-LICENSES"
    licenses_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "LICENSE", licenses_dir / "LICENSE-bili-dl.txt")
    (licenses_dir / "FFMPEG-SOURCE.txt").write_text(
        LGPL_21_NOTICE + f"\nVerified build:\n{first_line}\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(zip_cache) as zf:
        lic_members = [m for m in zf.namelist() if m.endswith("/LICENSE.txt")]
        if not lic_members:
            raise RuntimeError("Could not find upstream LICENSE.txt inside FFmpeg archive")
        with (
            zf.open(lic_members[0]) as src,
            (licenses_dir / "LICENSE-FFmpeg-LGPL.txt").open("wb") as dst,
        ):
            shutil.copyfileobj(src, dst)
    return ffmpeg_exe


def run_pyinstaller() -> Path:
    spec_path = ROOT / "packaging" / "bili-dl.spec"
    out_dir = DIST_DIR / "bili-dl"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        str(spec_path),
    ]
    print(f"[packaging] Running: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)
    return out_dir


def write_netfx_config(bundle_dir: Path) -> Path:
    cfg_path = bundle_dir / "bili-dl.exe.config"
    cfg_path.write_text(NETFX_EXE_CONFIG, encoding="utf-8", newline="\n")
    print(f"[packaging] Wrote .NET host config: {cfg_path}")
    return cfg_path


def verify_bundle(bundle_dir: Path) -> None:
    expected_entries = ["_internal", "bili-dl.exe", "bili-dl.exe.config"]
    entries = sorted(p.name for p in bundle_dir.iterdir())
    if entries != expected_entries:
        raise RuntimeError(f"Expected strictly {expected_entries}, got: {entries}")

    cfg_text = (bundle_dir / "bili-dl.exe.config").read_text(encoding="utf-8")
    if '<loadFromRemoteSources enabled="true" />' not in cfg_text:
        raise RuntimeError("bili-dl.exe.config is missing loadFromRemoteSources=true")

    internal = bundle_dir / "_internal"
    leaked = [p for p in internal.rglob("*") if "imageio_ffmpeg" in p.name.lower()]
    if leaked:
        raise RuntimeError(f"Found forbidden imageio_ffmpeg residue in bundle: {leaked[:5]}")

    bundled_ffmpeg = internal / "bin" / "ffmpeg.exe"
    if not bundled_ffmpeg.is_file():
        raise RuntimeError("Missing _internal/bin/ffmpeg.exe in bundle")

    licenses_dir = internal / "THIRD-PARTY-LICENSES"
    for required_license in (
        "LICENSE-bili-dl.txt",
        "FFMPEG-SOURCE.txt",
        "LICENSE-FFmpeg-LGPL.txt",
    ):
        if not (licenses_dir / required_license).is_file():
            raise RuntimeError(
                f"Missing required license notice in bundle: _internal/THIRD-PARTY-LICENSES/{required_license}"
            )

    res = subprocess.run(
        [str(bundled_ffmpeg), "-version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    if "--enable-gpl" in res.stdout or "--enable-nonfree" in res.stdout:
        raise RuntimeError("Bundled FFmpeg failed LGPL verification")

    total_bytes = sum(p.stat().st_size for p in bundle_dir.rglob("*") if p.is_file())
    print(f"[packaging] Verified bundle layout: {entries}")
    print(f"[packaging] Uncompressed bundle size: {total_bytes / (1024 * 1024):.1f} MB")


def create_zip_archive(bundle_dir: Path, version: str) -> Path:
    archive_path = DIST_DIR / f"bili-dl-v{version}-windows-x64.zip"
    if archive_path.exists():
        archive_path.unlink()
    with zipfile.ZipFile(
        archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zf:
        for file_path in sorted(bundle_dir.rglob("*")):
            if file_path.is_file():
                arcname = f"bili-dl/{file_path.relative_to(bundle_dir).as_posix()}"
                zf.write(file_path, arcname)

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sha_path = archive_path.with_suffix(".zip.sha256")
    sha_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")
    print(
        f"[packaging] Built archive: {archive_path} "
        f"({archive_path.stat().st_size / (1024 * 1024):.1f} MB)"
    )
    print(f"[packaging] SHA-256: {digest}")
    return archive_path


def main() -> int:
    version = _read_version()
    generate_icon(ICON_PATH)
    ensure_lgpl_ffmpeg()
    bundle_dir = run_pyinstaller()
    write_netfx_config(bundle_dir)
    verify_bundle(bundle_dir)
    create_zip_archive(bundle_dir, version)
    print("[packaging] Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
