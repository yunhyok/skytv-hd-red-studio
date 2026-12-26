"""Repository consistency: version numbers, the signed driver package and release notes."""
from __future__ import annotations

import hashlib
import os
import re

import skytv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(rel: str, encoding: str = "utf-8-sig") -> str:
    with open(os.path.join(ROOT, rel), encoding=encoding, newline="") as f:
        return f.read()


def test_faulthandler_stays_off_while_libmpv_runs():
    # See the note in pyproject.toml: with faulthandler enabled the suite crashed intermittently
    # on Windows (access violation inside the traceback dump triggered by a LuaJIT exception).
    import faulthandler

    assert not faulthandler.is_enabled()


def test_installer_default_version_matches_the_package():
    iss = read("installer/skytv.iss")
    m = re.search(r'#define MyAppVersion "([^"]+)"', iss)
    assert m and m.group(1) == skytv.__version__


def test_installer_mutex_matches_the_application():
    iss = read("installer/skytv.iss")
    m = re.search(r'#define MyAppMutex "([^"]+)"', iss)
    assert m and m.group(1) == skytv.__instance_mutex__
    assert "AppMutex={#MyAppMutex}" in iss


def test_release_notes_exist_for_this_version():
    path = os.path.join(ROOT, "docs", "release-notes", f"v{skytv.__version__}.md")
    assert os.path.isfile(path)
    assert f"v{skytv.__version__}" in open(path, encoding="utf-8").read()


def test_driver_package_is_byte_identical_to_the_signed_original():
    # The signed catalog lists the hash of each file. If git converts the INF's CRLF line endings
    # (it did before .gitattributes marked the folder as binary) Windows refuses the driver.
    ps1 = read("driver/Install-SkyTvDriver.ps1")
    expected = dict(re.findall(r"'([\w\\.]+)'\s*=\s*'([0-9A-F]{64})'", ps1))
    assert sorted(expected) == [
        "amd64\\skytvhdred.cat", "amd64\\skytvhdred.rom", "amd64\\skytvhdred.sys", "skyhdred.inf",
    ]
    for rel, sha in expected.items():
        with open(os.path.join(ROOT, "driver", "win11_x64", *rel.split("\\")), "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest().upper() == sha, rel


def test_inf_is_listed_in_the_catalog():
    with open(os.path.join(ROOT, "driver", "win11_x64", "skyhdred.inf"), "rb") as f:
        inf = f.read()
    with open(os.path.join(ROOT, "driver", "win11_x64", "amd64", "skytvhdred.cat"), "rb") as f:
        cat = f.read()
    assert b"\r\n" in inf and b"\n" not in inf.replace(b"\r\n", b"")
    assert hashlib.sha1(inf).digest() in cat          # the catalog stores the file's SHA-1


def test_driver_folder_is_excluded_from_line_ending_conversion():
    attrs = read(".gitattributes")
    assert re.search(r"^driver/win11_x64/\*\*\s+-text", attrs, re.M)


def test_powershell_script_keeps_its_utf8_bom():
    # Windows PowerShell 5.1 reads a BOM-less script in the ANSI code page and garbles the Korean text
    with open(os.path.join(ROOT, "driver", "Install-SkyTvDriver.ps1"), "rb") as f:
        assert f.read(3) == b"\xef\xbb\xbf"


def test_uninstall_matches_only_this_driver_package():
    ps1 = read("driver/Install-SkyTvDriver.ps1")
    uninstall = ps1[ps1.index("function Get-SkyTvOemInfNames"):]
    assert "SKYDIGITAL" not in uninstall.split("return ,$names")[0].replace("SKYDIGITAL products", "")


def test_driver_script_does_not_depend_on_module_autoloading():
    # Run from a PowerShell 7 session, Windows PowerShell 5.1 cannot auto-load Get-FileHash
    # (CI caught this: the driver dialog reported the package as invalid).
    ps1 = read("driver/Install-SkyTvDriver.ps1")
    code = [ln for ln in ps1.splitlines() if not ln.strip().startswith("#")]
    assert not [ln for ln in code if "Get-FileHash" in ln]
    assert "$env:PSModulePath = " in ps1


def test_powershell_child_gets_a_clean_module_path(monkeypatch):
    from skytv import driver_manager

    monkeypatch.setenv("PSModulePath", r"C:\Program Files\PowerShell\7\Modules")
    env = driver_manager.powershell_env()
    assert not [k for k in env if k.upper() == "PSMODULEPATH"]
    assert "PATH" in {k.upper() for k in env}
