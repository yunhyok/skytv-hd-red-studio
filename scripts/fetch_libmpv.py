"""Download official Windows x86_64 libmpv-2.dll into vendor/mpv/."""
import json
import os
import subprocess
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "vendor", "mpv")
DLL_PATH = os.path.join(OUT_DIR, "libmpv-2.dll")


def ensure_libmpv() -> str:
    if os.path.isfile(DLL_PATH) and os.path.getsize(DLL_PATH) > 10_000_000:
        return DLL_PATH
    os.makedirs(OUT_DIR, exist_ok=True)
    req = urllib.request.Request(
        "https://api.github.com/repos/zhongfly/mpv-winbuild/releases/latest",
        headers={"User-Agent": "SKYTV-HD-RED-Studio"},
    )
    rel = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
    asset = next(
        a for a in rel.get("assets", [])
        if a["name"].startswith("mpv-dev-x86_64-20") and a["name"].endswith(".7z")
    )
    with tempfile.TemporaryDirectory() as tmp:
        arc = os.path.join(tmp, asset["name"])
        print(f"Downloading {asset['name']} ({asset['size'] // 1024 // 1024} MB)...")
        urllib.request.urlretrieve(asset["browser_download_url"], arc)
        subprocess.run(["tar.exe", "-xf", arc, "-C", OUT_DIR, "libmpv-2.dll"], check=True)
    if not os.path.isfile(DLL_PATH):
        raise RuntimeError("Failed to extract libmpv-2.dll")
    print(f"Ready: {DLL_PATH} ({os.path.getsize(DLL_PATH)} bytes)")
    return DLL_PATH


if __name__ == "__main__":
    ensure_libmpv()
