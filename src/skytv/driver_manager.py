"""Windows 11 64-bit SKYTV HD RED Driver Diagnostics, Backup, and Elevated Installation."""
from __future__ import annotations

import json
import os
import subprocess
from typing import Dict

from .storage import get_app_root


def _no_window_flags() -> int:
    """CREATE_NO_WINDOW exists only on Windows."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def get_driver_script_path() -> str:
    root = get_app_root()
    cand = os.path.join(root, "driver", "Install-SkyTvDriver.ps1")
    if os.path.isfile(cand):
        return cand
    # PyInstaller _internal fallback
    internal = os.path.join(root, "_internal", "driver", "Install-SkyTvDriver.ps1")
    return internal if os.path.isfile(internal) else cand


def diagnose_driver() -> Dict[str, object]:
    script = get_driver_script_path()
    if not os.path.isfile(script):
        return {
            "PackageValid": False,
            "Error": f"드라이버 스크립트를 찾을 수 없습니다: {script}",
        }
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                script,
                "-Action",
                "Diagnose",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_no_window_flags(),
        )
        line = next((ln.strip() for ln in reversed(proc.stdout.splitlines()) if ln.strip().startswith("{")), "")
        if line:
            return json.loads(line)
        return {"PackageValid": False, "Error": proc.stderr.strip() or proc.stdout.strip() or "진단 실패"}
    except Exception as exc:
        return {"PackageValid": False, "Error": str(exc)}


def run_driver_action(action: str, backup_dir: str = "") -> tuple[bool, str]:
    """Run Install / Backup / Uninstall via Install-SkyTvDriver.ps1 (triggers UAC prompt when needed)."""
    script = get_driver_script_path()
    if not os.path.isfile(script):
        return False, f"드라이버 패키지가 없습니다: {script}"
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        script,
        "-Action",
        action,
    ]
    if backup_dir:
        cmd.extend(["-BackupDir", backup_dir])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            # Install/Uninstall wait for the UAC prompt and for pnputil; 2 minutes was too short
            timeout=120 if action == "Backup" else 900,
            creationflags=_no_window_flags(),
        )
        msg = (proc.stdout + "\n" + proc.stderr).strip()
        if proc.returncode == 0:
            return True, msg or f"{action} 작업이 완료되었습니다."
        return False, msg or f"작업 실패 (종료 코드 {proc.returncode})"
    except subprocess.TimeoutExpired:
        return False, "작업이 제한 시간 안에 끝나지 않았습니다. 관리자 권한 확인 창이 열려 있는지 확인하십시오."
    except Exception as exc:
        return False, str(exc)


def open_core_isolation_settings() -> None:
    os.startfile("windowsdefender://coreisolation")
