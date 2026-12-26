"""
Download the Windows x86_64 libmpv-2.dll into vendor/mpv/ and record where it came from.

Source: GitHub releases of zhongfly/mpv-winbuild (daily builds of mpv master). That project keeps
only about a month of releases, so a permanent version pin is not possible; instead the download
is verified against the SHA-256 digest GitHub publishes for the asset, and the exact build
(tag, archive hash, DLL hash) is written to vendor/mpv/libmpv-source.json.

    python scripts/fetch_libmpv.py [--tag 2026-12-26-b7b815eabe] [--force]

GITHUB_TOKEN (optional) is used for the API request to avoid anonymous rate limits.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "vendor", "mpv")
DLL_PATH = os.path.join(OUT_DIR, "libmpv-2.dll")
INFO_PATH = os.path.join(OUT_DIR, "libmpv-source.json")
REPO = "zhongfly/mpv-winbuild"
MIN_DLL_BYTES = 10_000_000


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def is_x64_pe(path: str) -> bool:
    """True for a PE image whose machine type is AMD64."""
    with open(path, "rb") as f:
        head = f.read(4096)
    if len(head) < 0x40 or head[:2] != b"MZ":
        return False
    pe_off = struct.unpack_from("<I", head, 0x3C)[0]
    if pe_off + 6 > len(head) or head[pe_off:pe_off + 4] != b"PE\0\0":
        return False
    return struct.unpack_from("<H", head, pe_off + 4)[0] == 0x8664


def pick_asset(release: dict) -> dict:
    """The generic x86_64 developer archive (not the AVX2-only "x86_64-v3" one)."""
    for a in release.get("assets", []):
        name = a.get("name", "")
        if name.startswith("mpv-dev-x86_64-20") and name.endswith(".7z"):
            return a
    raise RuntimeError("No mpv-dev-x86_64-*.7z asset in release " + str(release.get("tag_name")))


def _api_get(url: str) -> dict:
    headers = {"User-Agent": "libmpv-fetch", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract(archive: str, dest: str) -> None:
    errors = []
    for cmd in (
        ["7z", "e", "-y", f"-o{dest}", archive, "libmpv-2.dll"],
        ["tar.exe", "-xf", archive, "-C", dest, "libmpv-2.dll"],
    ):
        if shutil.which(cmd[0]) is None:
            errors.append(f"{cmd[0]}: not found")
            continue
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0 and os.path.isfile(os.path.join(dest, "libmpv-2.dll")):
            return
        errors.append(f"{cmd[0]}: exit {proc.returncode} {proc.stderr.strip()[:200]}")
    raise RuntimeError("Could not extract libmpv-2.dll (" + "; ".join(errors) + ")")


def ensure_libmpv(tag: str = "", force: bool = False) -> str:
    if not force and os.path.isfile(DLL_PATH) and os.path.getsize(DLL_PATH) > MIN_DLL_BYTES:
        print(f"Already present: {DLL_PATH}")
        return DLL_PATH
    os.makedirs(OUT_DIR, exist_ok=True)
    api = f"https://api.github.com/repos/{REPO}/releases/" + (f"tags/{tag}" if tag else "latest")
    release = _api_get(api)
    asset = pick_asset(release)
    expected = str(asset.get("digest") or "")
    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, asset["name"])
        print(f"Downloading {asset['name']} ({asset.get('size', 0) // 1024 // 1024} MB) from {release.get('tag_name')}...")
        urllib.request.urlretrieve(asset["browser_download_url"], archive)
        archive_sha = sha256_file(archive)
        if expected.startswith("sha256:"):
            if archive_sha != expected.split(":", 1)[1].lower():
                raise RuntimeError(f"SHA-256 mismatch for {asset['name']}: got {archive_sha}, GitHub says {expected}")
            print(f"SHA-256 verified: {archive_sha}")
        else:
            print(f"WARNING: GitHub published no digest for this asset; downloaded SHA-256 = {archive_sha}")
        unpack = os.path.join(tmp, "unpack")
        os.makedirs(unpack)
        _extract(archive, unpack)
        dll_tmp = os.path.join(unpack, "libmpv-2.dll")
        if os.path.getsize(dll_tmp) < MIN_DLL_BYTES or not is_x64_pe(dll_tmp):
            raise RuntimeError("Extracted libmpv-2.dll is not a valid x64 DLL")
        shutil.copyfile(dll_tmp, DLL_PATH)
    info = {
        "source": f"https://github.com/{REPO}/releases/tag/{release.get('tag_name')}",
        "tag": release.get("tag_name"),
        "asset": asset["name"],
        "archive_sha256": archive_sha,
        "digest_verified": expected.startswith("sha256:"),
        "dll_sha256": sha256_file(DLL_PATH),
        "dll_bytes": os.path.getsize(DLL_PATH),
    }
    with open(INFO_PATH, "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
    print(f"Ready: {DLL_PATH} ({info['dll_bytes']} bytes) from {info['tag']}")
    return DLL_PATH


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", default="", help="release tag of zhongfly/mpv-winbuild (default: latest)")
    ap.add_argument("--force", action="store_true", help="download even if vendor/mpv/libmpv-2.dll exists")
    args = ap.parse_args()
    ensure_libmpv(args.tag, args.force)
