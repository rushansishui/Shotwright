"""Exercise the frozen local HTTP service only in a new temporary workspace."""

import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen


def get(port, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = Request(
        f"http://127.0.0.1:{port}/api/v2/{path}", data=data, headers={"Content-Type": "application/json"}
    )
    with urlopen(req, timeout=20) as resp:
        return json.load(resp)


def main():
    exe = Path("dist/Shotwright/Shotwright.exe").resolve(strict=True)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        env = dict(
            os.environ,
            SHOTWRIGHT_HOME=temp,
            SHOTWRIGHT_CONFIG=str(root / "config.toml"),
            SHOTWRIGHT_STORAGE=str(root / "storage" / "projects"),
            SHOTWRIGHT_DATABASE_MODE="on",
        )
        (root / "config.toml").write_text(
            'auto_fetch_visuals=false\n[database]\nmode="on"\n', encoding="utf8"
        )
        processes = []

        def start():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen(
                [str(exe), "serve", "--host", "127.0.0.1", "--port", str(port)],
                cwd=temp,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            processes.append(proc)
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError(f"exit {proc.returncode}")
                try:
                    if get(port, "health")["status"] == "ok":
                        return port
                except OSError:
                    pass
                time.sleep(0.25)
            raise TimeoutError("Server failed to start")

        def close():
            while processes:
                child = processes.pop()
                child.terminate()
                child.wait(timeout=20)

        try:
            first = start()
            p = get(
                first,
                "projects",
                {"mode": "split", "script": "Release test.", "voice": {"provider": "silent"}},
            )
            assert get(first, "workspace/maintenance", {})["consistent"]
            second = start()
            assert get(second, "projects/" + p["id"])["id"] == p["id"]
            close()
            reopened = start()
            assert get(reopened, "workspace/projects")["items"][0]["id"] == p["id"]
            assert get(reopened, "workspace/maintenance", {})["project_index"] == 1
            print("Portable service: create, two instances, reopen and health checks passed")
        finally:
            close()


if __name__ == "__main__":
    main()
