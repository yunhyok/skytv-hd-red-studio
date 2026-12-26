"""Run the test suite in CI and surface failures as GitHub annotations (visible without the raw log)."""
from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def esc(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")


def main() -> int:
    out_dir = os.path.join(ROOT, "ci_out")
    os.makedirs(out_dir, exist_ok=True)
    junit = os.path.join(out_dir, "junit.xml")
    code = subprocess.call(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", f"--junitxml={junit}", "-rs"], cwd=ROOT
    )
    if code < 0 or code > 5:  # pytest itself only returns 0..5: the interpreter crashed
        print(f"::error title=pytest::the test process crashed (exit code {code} = 0x{code & 0xFFFFFFFF:08X})")
    try:
        suite = ET.parse(junit).getroot()
        suite = suite if suite.tag == "testsuite" else suite.find("testsuite")
        counts = {k: int(suite.get(k, "0")) for k in ("tests", "failures", "errors", "skipped")}
        for case in suite.iter("testcase"):
            for kind in ("failure", "error"):
                node = case.find(kind)
                if node is not None:
                    name = f"{case.get('classname')}::{case.get('name')}"
                    detail = (node.get("message") or "") + "\n" + (node.text or "")
                    print(f"::error title=pytest {kind}: {name}::{esc(detail[-1800:])}")
        passed = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
        print(
            f"::notice title=pytest::{passed} passed, {counts['failures']} failed, "
            f"{counts['errors']} errors, {counts['skipped']} skipped (exit code {code})"
        )
    except (OSError, ET.ParseError, AttributeError) as exc:
        print(f"::error title=pytest::no readable junit report ({exc}); exit code {code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
