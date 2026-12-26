"""
Stand-in for `skytv_bda.exe --daemon` used by the engine tests. It speaks the same protocol:
one JSON event per line on stdout, TUNE/SIGNAL/STOP/QUIT on stdin, 188-byte TS packets over TCP.

    python fake_daemon.py <mode>      mode: ok | busy | silent | garbage | hang

Physical channels in "ok" mode:
    14, 15  one program each ("KBS14", "MBC15")
    20      like 14, plus an unreferenced secondary AC-3 PID (0x15) that appears 0.5 s after tuning
    30      no signal (nothing is sent)
    98      drops every TCP client once, then behaves like 14
    99      the daemon dies (simulates a driver crash)
FAKE_DAEMON_LOG=<file> receives one line per start and per TUNE command.
FAKE_NO_ACK=1 suppresses the {"event":"tuned"} acknowledgement.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.join(os.path.dirname(HERE), "src")):
    if p not in sys.path:
        sys.path.insert(0, p)


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def log(line: str) -> None:
    path = os.environ.get("FAKE_DAEMON_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "ok"
    if mode == "busy":
        emit({"event": "error", "message": "BDA tuner device not available or busy"})
        return 2
    if mode == "silent":
        return 1
    if mode == "garbage":
        sys.stdout.write("this is not json\n")
        sys.stdout.flush()
        time.sleep(30)
        return 0
    if mode == "hang":
        time.sleep(60)
        return 0

    import tsbuilder

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    clients: list = []
    lock = threading.Lock()
    state = {"phys": 0, "tuned_at": 0.0}

    def accept_loop() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with lock:
                clients.append(conn)

    def mux_for(phys: int, since: float) -> bytes:
        if phys in (14, 98):
            return tsbuilder.simple_mux(14, "KBS14", 14, source_id=1)
        if phys == 15:
            return tsbuilder.simple_mux(15, "MBC15", 15, source_id=1)
        if phys == 20:
            return tsbuilder.simple_mux(20, "EBS20", 20, source_id=3, second_audio=since > 0.5)
        return b""

    def stream_loop() -> None:
        while True:
            time.sleep(0.02)
            phys = state["phys"]
            data = mux_for(phys, time.monotonic() - state["tuned_at"]) if phys else b""
            if not data:
                continue
            with lock:
                for c in list(clients):
                    try:
                        c.sendall(data)
                    except OSError:
                        clients.remove(c)

    threading.Thread(target=accept_loop, daemon=True).start()
    threading.Thread(target=stream_loop, daemon=True).start()
    log("START")
    emit({"event": "ready", "port": srv.getsockname()[1], "tuner": "Fake Tuner", "receiver": "Fake Capture"})

    for raw in sys.stdin:
        parts = raw.split()
        if not parts:
            continue
        cmd = parts[0].upper()
        if cmd == "TUNE" and len(parts) >= 3:
            log(raw.strip())
            phys = int(parts[2])
            if phys == 99:
                os._exit(5)
            if phys == 98:
                with lock:
                    for c in clients:
                        try:
                            c.close()
                        except OSError:
                            pass
                    clients.clear()
            state["phys"] = phys
            state["tuned_at"] = time.monotonic()
            if os.environ.get("FAKE_NO_ACK") != "1":
                emit({"event": "tuned", "input": parts[1], "phys_channel": phys, "hr": 0})
        elif cmd == "SIGNAL":
            locked = state["phys"] in (14, 15, 20, 98)
            emit({"event": "signal", "locked": locked, "present": locked, "strength": 80 if locked else 0,
                  "quality": 90 if locked else 0, "ts_bytes": 0, "ts_packets": 0})
        elif cmd == "STOP":
            state["phys"] = 0
            emit({"event": "stopped"})
        elif cmd == "QUIT":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
