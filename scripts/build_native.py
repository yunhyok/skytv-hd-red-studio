"""
Compile native/skytv_bda.cpp into src/skytv/bin/skytv_bda.exe using local MSVC + Windows SDK.

    python scripts/build_native.py [--out <path\\skytv_bda.exe>]

--out builds somewhere else (CI uses it to check that the source still compiles without
replacing the committed binary).
"""
import argparse
import glob
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_CPP = os.path.join(ROOT, "native", "skytv_bda.cpp")
OUT_DIR = os.path.join(ROOT, "src", "skytv", "bin")
OUT_EXE = os.path.join(OUT_DIR, "skytv_bda.exe")


def find_toolchain():
    vswhere = r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"
    vs_paths = []
    if os.path.isfile(vswhere):
        out = subprocess.check_output(
            [vswhere, "-all", "-products", "*", "-property", "installationPath"],
            text=True,
        )
        vs_paths = [p.strip() for p in out.splitlines() if p.strip()]

    cl_exe = None
    msvc_inc = None
    msvc_lib = None
    for vp in sorted(vs_paths, reverse=True):
        cls = sorted(glob.glob(os.path.join(vp, "VC", "Tools", "MSVC", "*", "bin", "Hostx64", "x64", "cl.exe")), reverse=True)
        if not cls:
            continue
        cand_cl = cls[0]
        msvc_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(cand_cl))))
        cand_inc = os.path.join(msvc_root, "include")
        cand_lib = os.path.join(msvc_root, "lib", "x64")
        if not os.path.isdir(cand_inc):
            cand_inc = os.path.join(vp, "SDK", "ScopeCppSDK", "vc15", "VC", "include")
        if not os.path.isdir(cand_lib):
            cand_lib = os.path.join(msvc_root, "lib", "onecore", "x64")
            scope_lib = os.path.join(vp, "SDK", "ScopeCppSDK", "vc15", "VC", "lib")
            if os.path.isdir(scope_lib):
                cand_lib = cand_lib + ";" + scope_lib
        if os.path.isdir(cand_inc):
            cl_exe, msvc_inc, msvc_lib = cand_cl, cand_inc, cand_lib
            break

    if not cl_exe:
        raise RuntimeError("MSVC x64 cl.exe not found")

    sdk_root = r"C:\Program Files (x86)\Windows Kits\10"
    sdk_vers = sorted(
        [d for d in os.listdir(os.path.join(sdk_root, "Include")) if d.startswith("10.0.")],
        reverse=True,
    )
    sdk_ver = sdk_vers[0]
    return cl_exe, msvc_inc, msvc_lib, sdk_root, sdk_ver


def build(out_exe: str = OUT_EXE) -> str:
    out_exe = os.path.abspath(out_exe)
    os.makedirs(os.path.dirname(out_exe), exist_ok=True)
    build_tmp = os.path.join(ROOT, "native", "build")
    os.makedirs(build_tmp, exist_ok=True)

    cl_exe, msvc_inc, msvc_lib, sdk_root, sdk_ver = find_toolchain()
    env = os.environ.copy()
    env["PATH"] = f"{os.path.dirname(cl_exe)};{sdk_root}\\bin\\{sdk_ver}\\x64;" + env.get("PATH", "")
    env["INCLUDE"] = ";".join([
        msvc_inc,
        f"{sdk_root}\\Include\\{sdk_ver}\\ucrt",
        f"{sdk_root}\\Include\\{sdk_ver}\\um",
        f"{sdk_root}\\Include\\{sdk_ver}\\shared",
        f"{sdk_root}\\Include\\{sdk_ver}\\km",
    ])
    env["LIB"] = ";".join([
        msvc_lib,
        f"{sdk_root}\\Lib\\{sdk_ver}\\ucrt\\x64",
        f"{sdk_root}\\Lib\\{sdk_ver}\\um\\x64",
    ])
    obj_path = os.path.join(build_tmp, "skytv_bda.obj")
    cmd = [
        cl_exe, "/nologo", "/O2", "/MD", "/EHsc", "/utf-8",
        SRC_CPP,
        f"/Fo:{obj_path}",
        f"/Fe:{out_exe}",
    ]
    print("Building:", " ".join(cmd))
    subprocess.run(cmd, env=env, check=True)
    print(f"Built {out_exe} ({os.path.getsize(out_exe)} bytes)")
    return out_exe


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT_EXE, help="output exe path (default: src/skytv/bin/skytv_bda.exe)")
    build(ap.parse_args().out)
