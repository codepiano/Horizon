"""Local process control for one release. The release adapter serializes operations."""
import http.client
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".runtime"
PID = STATE / "horizon.json"
TOKEN = STATE / "mcp.token"
CONFIG = ROOT / "data/config.json"
PORT, = json.loads((ROOT / "control-panel.json").read_text())["ports"]
if type(PORT) is not int or not 1 <= PORT <= 65535:
    raise ValueError("Expected one registered local TCP port")


def create_private(path, data):
    try:
        with path.open("x", encoding="utf-8") as out:
            out.write(data)
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"Not a regular file: {path.name}")


def initialize():
    STATE.mkdir(exist_ok=True, mode=0o700)
    (ROOT / "data").mkdir(exist_ok=True, mode=0o700)
    create_private(TOKEN, secrets.token_urlsafe(48) + "\n")
    if TOKEN.stat().st_mode & 0o077:
        raise RuntimeError("The service token must only be readable by its owner")
    create_private(CONFIG, (ROOT / "tooling/service-config.example.json").read_text())


def identity(pid):
    if type(pid) is not int or pid < 2:
        raise RuntimeError("Invalid Horizon PID")
    proc = subprocess.run(
        ["ps", "-ww", "-p", str(pid), "-o", "lstart=", "-o", "command="],
        capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}, timeout=3,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError("Cannot verify the service PID")
    return proc.stdout.strip() or None


def owned(record):
    current = identity(record["pid"])
    return (current is not None and current == record["identity"]
            and current.endswith(f"-m src.mcp.http_server --instance {record['instance']}"))


def ready(pid):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=1)
    try:
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(4096))
        return (data.get("service"), data.get("pid"), data.get("status")) == ("horizon", pid, "running")
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return False
    finally:
        conn.close()


def terminate(record):
    for sig, grace in ((signal.SIGTERM, 20), (signal.SIGKILL, 3)):
        if not owned(record):
            break
        try:
            os.kill(record["pid"], sig)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and owned(record):
            time.sleep(0.15)
    if owned(record):
        raise RuntimeError("Horizon is still running")
    PID.unlink(missing_ok=True)


def start():
    initialize()
    instance = secrets.token_hex(16)
    with (STATE / "horizon.log").open("ab") as log:
        proc = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), "-EsB", "-m", "src.mcp.http_server", "--instance", instance],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            cwd=ROOT, start_new_session=True,
        )
    try:
        deadline = time.monotonic() + 50
        while time.monotonic() < deadline and proc.poll() is None:
            # On macOS the venv launcher execs the framework interpreter.
            # Capture the final command only once our own listener is ready.
            if ready(proc.pid):
                sig = identity(proc.pid)
                if not sig or not sig.endswith(f"-m src.mcp.http_server --instance {instance}"):
                    raise RuntimeError("Cannot verify the running Horizon instance")
                record = {"pid": proc.pid, "identity": sig, "instance": instance}
                tmp = PID.with_suffix(".tmp")
                tmp.write_text(json.dumps(record))
                tmp.replace(PID)
                return
            time.sleep(0.2)
        raise RuntimeError("Horizon failed to start. Check .runtime/horizon.log and the reserved port.")
    except BaseException:
        # The unreaped child is owned by this exact invocation, even before PID publication.
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        PID.unlink(missing_ok=True)
        raise


def main(action):
    os.umask(0o077)
    if action == "init":
        initialize()
        return
    record = json.loads(PID.read_text()) if PID.is_file() else None
    running = record is not None and owned(record)
    if action == "status":
        sys.exit(0 if running and ready(record["pid"]) else 1)
    if action == "stop":
        if record:
            terminate(record)
    elif action == "start":
        if running:
            if not ready(record["pid"]):
                raise RuntimeError("Horizon exists but is not ready")
        else:
            start()
    else:
        raise ValueError("Unknown command")


if __name__ == "__main__":
    main(sys.argv[1])
